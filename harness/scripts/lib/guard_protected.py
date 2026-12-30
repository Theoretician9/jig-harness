"""Часть scripts/hooks/guard_bash.py: строгий режим PROTECTED_PROJECTS — боевой проект docker только смотрят (И-1).

Отдельно не импортируется: точка входа исполняет её в своём пространстве имён по кортежу PARTS.
Меняющая команда проходит, если её цель видна из текста и цель не боевая. Ключ пуст — правило молчит.
"""

_OWN = "\0own"          # слово вместо контейнеров, про которые доказано, что они не боевые
_HIDDEN, _PROTECTED, _HOST = "hidden", "protected", "host"
_ONE_OFF = ("stand-", "throwaway-", *door_subjects.PROBE_PREFIXES)      # так зовут стенды и одноразовые базы
_DOCKER_LIKE = frozenset({"docker", "docker-compose", "podman", "nerdctl"})
_BARE_RUNTIMES = frozenset({"ctr", "runc", "crictl"})
_SERVICE_STOPS = frozenset({"stop", "restart", "try-restart", "reload-or-restart", "force-reload", "kill"})
_VIEWS = frozenset({"ps", "ls", "list", "logs", "stats", "port", "events", "inspect", "top", "wait", "version", "info",
                    "images", "history", "df", "config", "convert", "help"})
_CONTAINER_CHANGES = frozenset({"rm", "remove", "stop", "start", "restart", "kill", "pause", "unpause", "update",
                                "rename", "attach", "commit", "export", "diff", "cp"})
_STOP_VALUED = frozenset({"-t", "--time", "--timeout", "-s", "--signal"})
_VALUED = {"stop": _STOP_VALUED, "restart": _STOP_VALUED, "kill": _STOP_VALUED, "exec": _EXEC_С_ДОВОДОМ,
           "start": frozenset({"--detach-keys", "--checkpoint", "--checkpoint-dir"}), "attach": frozenset({"--detach-keys"}),
           "commit": frozenset({"-a", "-m", "-c", "--author", "--message", "--change"}), "export": frozenset({"-o", "--output"})}
# У run, create и update почти все ключи с доводом: названы те, что без него.
_RUN_PLAIN = frozenset({"-d", "-i", "-t", "-P", "-q", "-T", "--detach", "--interactive", "--tty", "--rm", "--init", "--privileged",
                        "--publish-all", "--read-only", "--sig-proxy", "--no-healthcheck", "--oom-kill-disable", "--quiet",
                        "--build", "--no-deps", "--service-ports", "--use-aliases", "--remove-orphans", "--quiet-pull"})
_ALL_PLAIN = frozenset({"--all", "-a", "--force", "-f", "--help", "--pull", "--no-cache", "--push", "--load", "--quiet", "-q", "--rm"})
_TEXT_PROGRAMS = frozenset({"echo", "printf", "grep", "egrep", "fgrep", "rg", "git", "gh", "man", "which", "type", "apt", "apt-get"})
# Программы, которые исполняют свой довод: команда docker внутри него судится как команда.
_RUNS_ITS_ARGUMENT = frozenset({"tmux", "screen", "trap", "watch", "su", "sg", "runuser", "parallel", "coproc"})
_CODE_RUNNER = re.compile(r"python[\d.]*|perl|ruby|node|php|g?awk")
_CODE_RUNS_SHELL = re.compile(r"system|subprocess|[ps]open|exec|spawn|`|\bsh\b")
_PIPE_FILTERS = frozenset({"grep", "egrep", "awk", "head", "tail", "sort", "uniq", "cut", "tr", "cat"})
_UNKNOWN = re.compile(r"[$`{*?\[]")
_SUBSTITUTION = re.compile(r"\$\{__sub(\d+)\}")
_CHANGES_VARIABLE = r"(?:(?<![\w$]){0}\+?=|\b(?:read|for|select|mapfile|readarray|unset|printf\s+-v)\b[^;|&\n]*\b{0}\b)"


# Дешёвая примета: без неё команда не разбирается.
_STRICT_AT_SIGHT = re.compile(r"docker|podman|nerdctl|\b(?:ctr|runc|crictl)\b")
_RUNS_VARIABLE = re.compile(r"(?:^|[;&|(\n])\s*[\"']?\$")


class _Scene(typing.NamedTuple):
    """Что известно о команде: боевые имена, корни PROTECTED_PATHS, свои переменные, экспорт, подстановки и `read`."""
    projects: set[str]
    names: set[str]
    roots: list[str]
    own_vars: set[str]
    exported: dict[str, str]
    substitutions: list[tuple[str, str | None]]     # (текст, каталог) всех уровней: номер внешней виден вложенной команде
    reads: dict[str, list]
    place: str | None
    paths: bool             # названы ли в команде защищённые пути: без этого путей не судим
    product: _Live          # живой проект продукта: `unread` непуст — не все его контейнеры известны
    judged: set             # уже судимые вложенные команды с их каталогом и значениями переменных


def _docker_at_glance(cmd: str, projects: set[str]) -> bool:
    return bool(_STRICT_AT_SIGHT.search(cmd)) or any(project in cmd.lower() for project in projects)


def _protected_name(name: str, scene: _Scene) -> bool:
    """`<проект>` и всё, что начинается с него через «-» или «_», кроме стенда `<проект>-stand`."""
    return name in scene.names or any(
        re.match(rf"{re.escape(project)}(?![a-zA-Z0-9.])(?![-_]stand(?![a-zA-Z0-9]))", name, re.IGNORECASE) for project in scene.projects)


def _target(word: str, scene: _Scene) -> str | None:
    """Чем опасна цель: боевая, не видна из текста или None. Номер контейнера — тоже не видна."""
    if word == _OWN:
        return None
    word = word.lstrip("/")
    known = _UNKNOWN.split(word)[0]
    if _protected_name(known, scene):
        return _PROTECTED
    if known != word:
        return _HIDDEN if not known or any(project.startswith(known.lower()) for project in scene.projects) else None
    is_id = re.fullmatch(r"[0-9a-f]{2,64}", word) and (re.search(r"\d", word) or len(word) >= 12)
    return _HIDDEN if is_id or not re.fullmatch(r"[\w.-]+", word) else None


def _container_target(word: str, scene: _Scene) -> str | None:
    """То же о контейнере. Файл compose продукта не прочитан — свободны стенд и `<чужой проект>-<служба>-<номер>`."""
    danger = _target(word, scene)
    if danger or word == _OWN or not _maybe_live(name := word.lstrip("/"), scene.product):
        return danger
    return None if re.fullmatch(r"[^-_].*([-_]).+\1\d+\$?", name) else _HIDDEN


def _worst(dangers) -> str | None:
    found = set(dangers)
    return next((danger for danger in (_PROTECTED, _HOST, _HIDDEN) if danger in found), None)


def _split_options(args: list[str], valued: frozenset | None = None, plain: frozenset = frozenset(), mixed: bool = False):
    """([(ключ, значение)], слова). `valued` — ключи с доводом; None — с доводом все, кроме `plain`. `mixed` — ключи и после слов."""
    options, words, i = [], [], 0
    takes = (lambda flag: flag in valued) if valued is not None else (lambda flag: flag not in plain)
    while i < len(args):
        word = args[i]
        i += 1
        if word == "--" or not word.startswith("-") or word == "-":
            words += args[i:] if word == "--" else [word]
            if word == "--" or not mixed:
                return options, words if word == "--" else words + args[i:]
            continue
        name, equals, value = word.partition("=")
        flags = [name] if word.startswith("--") else [f"-{letter}" for letter in word[1:]]
        for position, flag in enumerate(flags, start=2):
            if not takes(flag):
                options.append((flag, value if word.startswith("--") else ""))
                continue
            if not word.startswith("--"):
                value = word[position:].removeprefix("=")
            if not value and not (word.startswith("--") and equals):
                value, i = args[i] if i < len(args) else "", i + 1
            options.append((flag, value))
            break
    return options, words


# ── Откуда взялась цель: подстановка, труба, переменная ─────────────────────

def _own_pattern(pattern: str, scene: _Scene) -> bool:
    """Не совпадёт ли образец имени с боевым контейнером. Без «^» он ищется и внутри имени: свои лишь приставки стенда."""
    pattern = pattern.strip("\"'")
    depth, parts = 0, [""]
    for symbol in pattern:
        depth += (symbol == "(") - (symbol == ")")
        if symbol == "|" and not depth:
            parts.append("")
        else:
            parts[-1] += symbol
    if len(parts) > 1:
        return all(_own_pattern(part, scene) for part in parts)
    literal = re.match(r"\^?/?([\w.-]*)", pattern)[1]
    if _protected_name(literal, scene):
        return False
    if pattern.startswith("^"):
        return bool(literal) and _container_target(literal + "$", scene) is None
    return literal.startswith(_ONE_OFF) or bool(re.search(r"\w[-_]stand(?![a-zA-Z0-9])", literal))


def _own_filters(options: list[tuple[str, str]], scene: _Scene) -> bool:
    """Отбирают ли фильтры только своё. Фильтры имени docker складывает по «или», метки — по «и»."""
    filters = [value.partition("=")[::2] for flag, value in options if flag in ("-f", "--filter")]
    names = [value for key, value in filters if key == "name"]
    if names and all(_own_pattern(name, scene) for name in names):
        return True
    for label in (value for key, value in filters if key == "label"):
        key, _, value = label.partition("=")
        if key == "com.docker.compose.project" and value and _target(value, scene) is None:
            return True
        if not key.startswith("com.docker.compose") and not _protected_name(key.split(".")[0], scene) and not _UNKNOWN.search(label):
            return True
    return False


def _printed(pipeline: list[list[str]], scene: _Scene) -> list[str] | None:
    """Слова, которые напечатает труба; [_OWN] — только свои контейнеры; None — не видно."""
    head = pipeline[0] if pipeline and pipeline[0] else [""]
    program, words = os.path.basename(head[0]), None
    if program in _DOCKER_LIKE:
        compose = _compose(head)
        noun, *args = (compose[1] if compose else _опции(head[1:], _DOCKER_С_ДОВОДОМ)[1]) or [""]
        if noun == "container" and args:
            noun, *args = args
        if compose:
            own = noun == "ps" and _compose_project(compose[0], {}, scene)[0] is None
        elif noun in ("run", "create"):
            own = True
        else:
            own = noun in ("ps", "ls", "list") and _own_filters(
                _split_options(args, frozenset({"-f", "--filter", "--format", "-n", "--last"}), mixed=True)[0], scene)
        words = [_OWN] if own else None
    elif program == "echo" or program == "printf" and not re.search(r"%[^sn%]|\w%|%s\w", head[1] if len(head) > 1 else ""):
        words = [found for word in _текст_печати(head).split() for found in _expanded(word, scene)]
    elif program == "mktemp":
        words = [os.path.join(tempfile.gettempdir(), "mktemp")]
    elif program == "pwd" and scene.place:
        words = [scene.place]
    elif program in ("realpath", "readlink", "dirname"):
        words = [os.path.dirname(word) if program == "dirname" else word for word in _не_флаги(head[1:])]
    for argv in pipeline[1:]:
        name, args = os.path.basename(argv[0]) if argv else "", argv[1:]
        if name not in _PIPE_FILTERS or name == "awk" and not re.fullmatch(r"\s*\{\s*print \$\d+;?\s*\}\s*", args[-1] if args else ""):
            return None
        if name in ("grep", "egrep"):
            options, patterns = _split_options(args, frozenset({"-e", "-m", "-A", "-B", "-C"}))
            flags = {flag for flag, _ in options}
            patterns = [value for flag, value in options if flag == "-e"] or patterns[:1]
            if not flags & {"-v", "--invert-match"} and patterns and all(_own_pattern(p, scene) for p in patterns):
                words = [_OWN]
    return words


def _expanded(word: str, scene: _Scene) -> list[str]:
    """Слово с раскрытыми подстановками, `read` и своими переменными; что не раскрылось, остаётся с «$»."""
    def one(found: re.Match) -> str:
        words = _substituted(int(found[1]), scene)
        return words[0] if words and len(words) == 1 and words[0] != _OWN else found[0]

    if whole := _SUBSTITUTION.fullmatch(word):
        words = _substituted(int(whole[1]), scene)
        return [word] if words is None else words
    variable = re.fullmatch(r"\$\{?(\w+)\}?", word)
    if variable and variable[1] in scene.own_vars:
        return [_OWN]
    if variable and variable[1] in scene.reads:
        words = _printed(scene.reads[variable[1]], scene)
        return [word] if words is None else words
    return [_SUBSTITUTION.sub(one, word)]


def _substituted(number: int, scene: _Scene) -> list[str] | None:
    links = list(_pipelines(*scene.substitutions[number]))
    one_pipeline = links and all(_после_трубы(link["переход"]) for link, *_ in links[1:])
    return _printed(links[-1][-1], scene) if one_pipeline else None


def _pipelines(text: str, place: str | None):
    """Звенья текста: (звено, argv, env, каталог, труба до него вместе с ним)."""
    pipeline: list[list[str]] = []
    for link, argv, env, here, *_ in _звенья_на_местах(text, place):
        if link["повтор"] and pipeline:
            pipeline = [*pipeline[:-1], argv]
        elif _после_трубы(link["переход"]):
            pipeline = [*pipeline, argv]
        else:
            pipeline = [argv]
        yield link, argv, env, here, pipeline


def _cut_substitutions(cmd: str, first: int) -> tuple[str, list[str]]:
    """(команда, где каждая внешняя $(…) и `…` стала ${__subN}, тексты подстановок). N идёт с `first`. Тела heredoc вырезаны."""
    code, spans = _без_комментариев(heredoc_вырезан(cmd)), []
    if not re.search(r"`|\$\(", code):
        return code, []
    visible = кавычки_погашены(code, spans)
    for opening in re.finditer(r"\$\(", visible):      # без кавычек: скобки внутри чужих кавычек уже погашены
        depth, end = 1, opening.end()
        while end < len(visible) and depth:
            depth += (visible[end] == "(") - (visible[end] == ")")
            end += 1
        spans.append((opening.end(), end - (depth == 0)))
    texts, parts, last = [], [], 0
    for start, end in sorted(set(spans)):
        if start < last:            # вложенная: её разберёт рекурсия
            continue
        opening = start - (1 if code[start - 1:start] == "`" else 2)
        parts += [code[last:opening], f"${{__sub{first + len(texts)}}}"]
        texts.append(code[start:end])
        last = end + 1
    return "".join(parts) + code[last:], texts


# ── Суд команды docker ──────────────────────────────────────────────────────

def _source_danger(source: str, place: str | None, scene: _Scene, inside_only: bool = False) -> str | None:
    """Источник монтирования: путь под PROTECTED_PATHS или над ним, том проекта, доступ ко всей машине."""
    dangers = []
    for word in _expanded(source, scene):
        if word.startswith("$"):
            dangers.append(_HIDDEN)
        elif word.startswith(("/", ".", "~")) or "/" in word:
            path = _реальный_путь(word, place or "/")
            if any(_внутри(path, root) or not inside_only and _внутри(root, path) for root in scene.roots):
                dangers.append(_PROTECTED)
            elif not inside_only and re.fullmatch(r"/|/(?:proc|dev|sys|run|var/run|var/lib/docker)(?:/(?!shm(?:/|$)).*)?", path):
                dangers.append(_HOST)
        elif _protected_name(word, scene):
            dangers.append(_PROTECTED)
    return _worst(dangers)


def _shared(value: str, scene: _Scene) -> str | None:
    """--network, --pid, --ipc: чужое пространство имён даёт тот же доступ, что вход в контейнер."""
    kind, colon, name = value.partition(":")
    if kind == "container" and colon:
        return _worst(_container_target(word, scene) for word in _expanded(name, scene))
    return _PROTECTED if _protected_name(value, scene) else None


def _run_danger(options: list[tuple[str, str]], place: str | None, scene: _Scene) -> str | None:
    """docker run|create: что новый контейнер возьмёт у боевого проекта или у машины."""
    dangers = []
    for flag, value in options:
        if flag in ("-v", "--volume") and ":" in value:
            dangers.append(_source_danger(value.split(":")[0] if not value.startswith("${") else re.split(r"(?<=\}):", value)[0], place, scene))
        elif flag == "--mount":
            fields = [field.partition("=")[::2] for field in value.split(",")]
            dangers += [_source_danger(text.rpartition("=")[2], place, scene) for key, text in fields if key in ("source", "src", "volume-opt")]
        elif flag in ("--network", "--net", "--pid", "--ipc", "--uts"):
            dangers.append(_HOST if flag == "--pid" and value == "host" else _shared(value, scene))
        elif flag == "--volumes-from":
            dangers += [_container_target(word, scene) for word in _expanded(value.split(":")[0], scene)]
        elif flag == "--name":
            dangers.append(_PROTECTED if _protected_name(value, scene) else None)
        elif flag == "--env-file":
            dangers.append(_source_danger(value, place, scene, inside_only=True) if "/" in value else None)
        elif flag == "--privileged" and value != "false" or flag == "--device" or flag == "--cap-add" and re.search("ADMIN|ALL", value):
            dangers.append(_HOST)
    return _worst(dangers)


def _image_danger(verb: str, args: list[str], place: str | None, scene: _Scene) -> str | None:
    """Образ `<проект>/…`: снести нельзя никакой, а `latest` — и подменить: с него поднимутся боевые службы."""
    options, words = _split_options(args, None, _ALL_PLAIN, mixed=True)
    if verb == "load":
        return _HIDDEN
    if verb == "build":
        paths = [value.rpartition("=")[2] for flag, value in options if flag in ("--build-context", "--secret", "-f", "--file")]
        if danger := _worst(_source_danger(path, place, scene, inside_only=True) for path in [*paths, *words] if "/" in path):
            return danger
        words = [value for flag, value in options if flag in ("-t", "--tag")]
    ours = [word for word in words if "/" in word and _protected_name(word.split("/")[0], scene)]
    replaced = [word for word in ours if verb in ("rm", "remove", "rmi") or word.endswith(":latest") or ":" not in word]
    return _PROTECTED if replaced else None


def _docker_danger(argv: list[str], env: dict[str, str], place: str | None, scene: _Scene) -> str | None:
    """Чем опасно звено docker; None — смотрит или меняет своё."""
    if compose := _compose(["docker", *argv[1:]] if os.path.basename(argv[0]) != "docker-compose" else argv):
        return _compose_danger(*compose, env, scene._replace(place=place))
    noun, *args = _опции(argv[1:], _DOCKER_С_ДОВОДОМ | {"-n", "--namespace"})[1] or [""]
    group = noun if noun in ("container", "image", "network", "volume", "system", "service", "stack", "builder", "buildx") else ""
    if group and args:
        noun, *args = args
    if _UNKNOWN.match(noun):
        return _HIDDEN
    if noun in _VIEWS or group in ("builder",) or argv[-1] == "--help" and noun not in ("exec", "run"):
        return None
    if noun == "prune":
        safe = group == "image" or _own_filters(_split_options(args, frozenset({"--filter"}))[0], scene)
        return None if safe else _HIDDEN
    if noun in ("run", "create") and group in ("", "container", "service"):
        return _run_danger(_split_options(args, None, _RUN_PLAIN)[0], place, scene)
    if noun in ("build", "rmi", "tag", "import", "load", "pull") or group == "image":
        return _image_danger(noun, args, place, scene)
    if noun not in _CONTAINER_CHANGES | {"exec"} and not group:
        return None
    options, words = _split_options(args, None if noun == "update" or group else _VALUED.get(noun, frozenset()), _ALL_PLAIN, mixed=noun != "exec")
    if noun == "commit" and _image_danger("tag", words[1:], place, scene):
        return _PROTECTED
    if noun in ("exec", "commit"):
        words = words[:1]
    elif noun == "cp":
        # Локальную сторону судит правило путей.
        words = [word.split(":")[0] for word in words if re.match(r"[^/.:][^/:]*:", word)]
    devices = [value.rpartition("device=")[2] for _, value in options if "device=" in value]
    judge = _container_target if group in ("", "container") else _target
    return _worst([*(judge(found, scene) for word in words for found in _expanded(word, scene)),
                   *(_source_danger(path, place, scene) for path in devices)])


def _link_danger(link: dict, argv: list[str], env: dict[str, str], place: str | None, pipeline: list, scene: _Scene) -> str | None:
    """Суд звена: docker под любой обёрткой, xargs со входом из трубы, программа из переменной, среда мимо docker."""
    if argv and re.search(r"\s", argv[0]):              # D="docker rm -f"; $D имя
        argv = [*argv[0].split(), *argv[1:]]
    program = os.path.basename(argv[0]) if argv else ""
    if not program or program in _TEXT_PROGRAMS:
        return None
    if program in ("xargs", "parallel"):
        fed = [link["строка_на_вход"]] if link["строка_на_вход"] is not None else None
        words = fed[0].split() if fed else _printed(pipeline[:-1], scene) if len(pipeline) > 1 else None
        options, inner = _split_options(argv[1:], _XARGS_СО_ЗНАЧЕНИЕМ | {"-I", "-n", "-P", "-L", "-d"})
        mark = next((value for flag, value in options if flag in ("-I", "--replace")), None)
        words = ["${__stdin}"] if words is None else words
        argv = [found for word in inner for found in (words if word == mark else [word])] + ([] if mark else words)
        program = os.path.basename(argv[0]) if argv else ""
    if program.startswith("$"):
        return _PROTECTED if any(_protected_name(word, scene) for word in argv[1:]) else None
    if program in ("systemctl", "service"):         # служба docker гасит все контейнеры машины, и боевые тоже
        stops = _SERVICE_STOPS & set(argv) and {"docker", "docker.service", "docker.socket"} & set(argv)
        return _PROTECTED if stops else None
    if program in _BARE_RUNTIMES and re.search(r"\b(?:kill|exec|rm|delete|stop|pause|update)\b", " ".join(argv)):
        return _HIDDEN
    if program == "curl" and "docker.sock" in " ".join(argv) and re.search(r"\s(?:-X|--request|-d|--data\S*)[\s=]*(?!GET\b)", " ".join(argv)):
        return _HOST
    start = next((i for i, word in enumerate(argv) if os.path.basename(word) in _DOCKER_LIKE), None)
    if start is None or _wipes_volumes(argv[start:]):   # снос томов рассудил volume_wipe_refusal: дошёл — открыт кнопкой
        return None
    return _docker_danger(argv[start:], env, place, scene)


def _inline_code(argv: list[str], bodies: list[str]) -> str:
    """Код, который интерпретатор берёт из довода -c/-e или со входа; файл сценария не читается."""
    if not argv or not _CODE_RUNNER.fullmatch(os.path.basename(argv[0])):
        return ""
    if os.path.basename(argv[0]).endswith("awk"):
        return " ".join(argv[1:2])
    code = _flag_value(argv, "-c", "-e", "--eval")
    return code if code is not None else "\n".join(bodies) if set(argv[1:]) <= {"-"} else ""


def _strict_danger(cmd: str, place: str | None, scene: _Scene, depth: int = 0) -> str | None:
    """Самая тяжёлая опасность команды со всем, что она запускает: обёртки, подстановки, код в доводах."""
    if depth > 8:
        return _HIDDEN
    key = (cmd, place, repr(OUTER_VALUES))
    if key in scene.judged or depth and not (_docker_at_glance(cmd, scene.projects) or scene.paths or _RUNS_VARIABLE.search(cmd)):
        return None
    scene.judged.add(key)
    text, substitutions = _cut_substitutions(cmd, len(scene.substitutions))
    scene.substitutions.extend((sub, place) for sub in substitutions)
    scene = scene._replace(reads={}, exported=dict(scene.exported), place=place)
    bodies = _heredoc_разобран(cmd)[1]
    dangers, inner, aliases, shell = [], [], {}, {}
    links = list(_pipelines(text, place))
    everything = [argv for _, argv, *_ in links]
    if text.strip() and not links and _STRICT_AT_SIGHT.search(text):       # кавычки не сошлись: звеньев нет
        dangers.append(_PROTECTED if any(_protected_name(word, scene) for word in re.findall(r"[\w.-]+", text)) else None)
    for link, argv, env, here, pipeline in links:
        if not argv:
            shell |= env
            scene.exported.update((name, value) for name, value in env.items() if name in scene.exported)
        if argv[:1] == ["export"]:
            for name, equals, value in (word.partition("=") for word in argv[1:]):
                scene.exported[name] = value if equals else shell.get(name, "")
        if argv[:1] == ["read"]:
            source = [["echo", link["строка_на_вход"]]] if link["строка_на_вход"] is not None else pipeline[:-1]
            scene.reads.update({name: source or [["", *sum(everything, [])]] for name in argv[1:] if name.isidentifier()})
        if argv[:1] == ["alias"]:
            aliases |= {name: value for name, equals, value in (word.partition("=") for word in argv[1:]) if equals}
        if argv and argv[0] in aliases:
            argv = [*aliases[argv[0]].split(), *argv[1:]]
        dangers.append(_link_danger(link, argv, env, here, pipeline, scene._replace(place=here)))
        dangers.append(_path_danger(link, argv, here, pipeline, scene._replace(place=here), cmd))
        program = os.path.basename(argv[0]) if argv else ""
        if program in _RUNS_ITS_ARGUMENT:
            inner += [(word, here) for word in argv[1:] if re.search(r"\s", word)]
        code = _inline_code(argv, [body for _, body in bodies])
        dangers.append(_code_danger(code, scene) if code else None)
        if _CODE_RUNS_SHELL.search(code) and "docker" in code:
            # Из кода видно лишь имя: переменные чужого языка — не довод для отказа.
            found = _strict_danger(re.sub(r"[\"'\[\](),]+", " ", code), here, scene, depth + 1)
            dangers.append(found if found == _PROTECTED else None)
    inner += [(payload, where) for payload, _, where, told in вложенные_нагрузки(cmd, place) if payload != cmd and not told]
    inner += [(sub, place) for sub in substitutions]
    inner += [('"' + body.replace('"', "") + '"', place) for opening, body in bodies
              if re.search(r"`|\$\(", body) and not _МАРКЕР_В_КАВЫЧКАХ.search(opening)]
    with nested_values(text):
        dangers += [_strict_danger(payload, where, scene, depth + 1) for payload, where in inner]
    return _worst(dangers)


_STRICT_REFUSALS = {
    _PROTECTED: "Команда меняет боевой проект из PROTECTED_PROJECTS, входит в его контейнер либо берёт его тома, сеть,\n"
                "образ или пути PROTECTED_PATHS{root} — инвариант И-1: боевой проект руками не трогают.",
    _HIDDEN: "Из команды не видно, какой контейнер или проект docker она меняет, а на машине есть боевой\n"
             "(PROTECTED_PROJECTS) — инвариант И-1. Номер, выборка «все» и переменная без значения целью не считаются.",
    _HOST: "Команда получает доступ ко всей машине (сокет docker, /, /proc, /dev, --privileged, --pid host), а значит\n"
           "и к боевому проекту из PROTECTED_PROJECTS — инвариант И-1.",
}


def protected_refusal(cmd: str, место: str | None = "") -> str | None:
    """Отказ строгого режима или None. Зовётся на всей команде: вложенные он разбирает сам."""
    projects = _protected_projects()
    if not projects:
        return None
    conf = read_conf(os.environ.get("HARNESS_CONF") or HARNESS_CONF_PATH)
    # Только PROTECTED_PATHS: у секретов и копий харнеса правила свои.
    roots = door_subjects.protected_roots({**read_conf(), "SECRETS_DIR": "", "BACKUP_DIR": ""},
                                          {"PROTECTED_PATHS": conf.get("PROTECTED_PATHS") or ""})[0]
    paths = _paths_at_sight(cmd, roots, место)
    if not (paths or _docker_at_glance(cmd, projects)):
        return None
    product = _live_project(_product_names())
    # Имена из файлов compose продукта боевые, только когда продукт и есть защищённый проект.
    # Файл не прочитан — имя проекта могло пропасть вместе с ним.
    names = product.containers | product.volumes if product.projects & projects or product.unread else set()
    own = {name for name in re.findall(r"\w+", conf.get("PROTECTED_PROJECTS_OWN_VARS") or "")
           if not re.search(_CHANGES_VARIABLE.format(re.escape(name)), cmd)}
    place = (МЕСТО_СЕССИИ or os.getcwd()) if место == "" else место
    danger = _strict_danger(cmd, place, _Scene(projects, names, roots, own, {}, [], {}, place, paths, product, set()))
    if not danger:
        return None
    return (_STRICT_REFUSALS[danger].format(root=f" ({', '.join(roots)})" if roots else "") + "\n"
            f"{_unread_note(product) if danger == _HIDDEN else ''}"
            "Свободно: смотреть (ps, logs, stats, port, events, inspect), стенды stand-<имя> и <имя>-stand, свой контейнер по имени.\n"
            "Цель называй прямо: docker rm -f <имя>, --filter name=^<приставка>, docker compose -p <стенд> …\n"
            "Изменить боевой проект — только ./scripts/deploy.sh; кнопки «Да» у этого правила нет.")


