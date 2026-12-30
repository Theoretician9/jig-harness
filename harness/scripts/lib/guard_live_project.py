"""Часть scripts/hooks/guard_bash.py: живой проект продукта — его контейнеры, файлы и строки базы (И-1).

Отдельно не импортируется: точка входа исполняет её в своём пространстве имён по кортежу PARTS.
Боевой проект назван именами продукта и его каталогом; продукт не объявлен — правила молчат.
"""
import typing

_SQL_CLIENTS = frozenset({"psql", "mysql", "mariadb", "sqlite3"})
# Начало слова либо слитный ключ клиента: -c'TRUNCATE …', -e'DELETE …'.
_SQL_WORD = r"(?:(?<!\w)|(?<=-[ce]))"
_TRUNCATE_SQL = re.compile(_SQL_WORD + r"truncate\s+(?:table\s+)?(?:only\s+)?[\w\"`$.]", re.IGNORECASE)
_DELETE_SQL = re.compile(_SQL_WORD + r"delete\s+from\s", re.IGNORECASE)
# Комментарий и строковое значение: слова в них базу не меняют.
_SQL_COMMENT = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)
_SQL_COMMENT_OR_STRING = re.compile(rf"'(?:[^']|'')*'|{_SQL_COMMENT.pattern}", re.DOTALL)
# Файл compose длиннее не читается: разбор держал бы каждую команду docker.
_COMPOSE_MAX_BYTES = 128 * 1024
# `docker ps` без фильтра, отданный целиком: в $(…), в `…` или через xargs.
_EVERY_CONTAINER = _CONTAINER_LIST + r"(?:\s+(?:-[aq]+|--all|--quiet|--no-trunc))*(?=\s*(?:[)`]|\|\s*xargs\b))"
_COMPOSE_CONTAINERS = r"\bdocker(?:\s+|-)compose\b[^|;&\n)`]*?\sps\b"
# Имена в тексте файла compose, который не разобран: метка и якорь перед значением — не имя.
_NAME_VALUE = r"""name["']?\s*:\s*(?:[!&]\S*\s+)*["']?([\w.-]+)"""
_CONTAINER_NAMES = re.compile("container_" + _NAME_VALUE)
_PROJECT_NAMES = re.compile(r"""^\ufeff?\{?\s?["']?""" + _NAME_VALUE, re.MULTILINE)
_VOLUME_NAMES = re.compile(r"(?<!\w)" + _NAME_VALUE + r"""|([\w.-]+)["']?\s*:\s*\{?\s*["']?external\b""")
_REMOVE_VERB = re.compile(rf"docker\s+(?:container\s+)?(?!{_REREAD_KILL})(?:rm|kill)\b")


class _Live(typing.NamedTuple):
    """Имена живого проекта: проекты compose, службы, контейнеры и тома, названные в его файлах прямо.
    `unread` — файлы compose, которых прочесть нельзя: чей контейнер, по ним не видно."""
    projects: set[str]
    services: set[str]
    containers: set[str]
    volumes: set[str]
    unread: set[str]


def _live_names() -> set[str]:
    """Имена боевых проектов compose: продукт и PROTECTED_PROJECTS."""
    return _product_names() | _protected_projects()


def _product_names() -> set[str]:
    """Имена продукта и имя его каталога."""
    names = [*имена_продукта(), os.path.basename(путь_продукта().rstrip("/"))]
    return {name for raw in names if (name := _имя_compose(raw))}


def _names_in_spec(spec: dict) -> tuple[set[str], ...]:
    """Проект, службы, контейнеры и тома разобранного файла compose."""
    services, volumes = spec.get("services") or {}, spec.get("volumes") or {}
    name = str(spec.get("name") or "")
    return ({name if "$" in name else _имя_compose(name)}, set(map(str, services)),
            {str(service.get("container_name") or "") for service in services.values() if service},
            {str(volume.get("name") or key) for key, volume in volumes.items()
             if volume and (volume.get("name") or volume.get("external"))})


def _names_in_text(text: str) -> tuple[set[str], ...]:
    """То же из текста файла, который не разобран: лишнее имя запретит лишнее, пропавшее сотрёт данные."""
    return (set(map(_имя_compose, _PROJECT_NAMES.findall(text))), set(re.findall(r"[\w.-]+", text)),
            set(_CONTAINER_NAMES.findall(text)), {word for pair in _VOLUME_NAMES.findall(text) for word in pair})


def _linked_files(spec: dict) -> list[str]:
    """Файлы, которые compose подключает из этого: include и extends."""
    entries = [entry.get("path") if isinstance(entry, dict) else entry for entry in spec.get("include") or []]
    entries += [service["extends"].get("file") for service in (spec.get("services") or {}).values()
                if service and isinstance(service.get("extends"), dict)]
    return [str(path) for entry in entries for path in (entry if isinstance(entry, list) else [entry]) if path]


def _read_compose(text: str) -> tuple[tuple[set[str], ...], list[str]]:
    """(имена, подключённые файлы) файла compose; не разобран или слишком длинный — по его тексту."""
    try:
        if len(text) > _COMPOSE_MAX_BYTES:
            raise ValueError("файл длиннее предела")
        import yaml_fast
        spec = yaml_fast.load_compose(text) or {}
        return _names_in_spec(spec), _linked_files(spec)
    except Exception:      # чужой вид файла не роняет сторожа
        return _names_in_text(text), re.findall(r"[\w./-]+\.ya?ml\b", text)


def _live_project(names: set[str] | None = None) -> _Live:
    """Живой проект по harness.conf и файлам compose продукта, вместе с подключёнными."""
    live = _Live(set(_live_names() if names is None else names), set(), set(), set(), set())
    home = путь_продукта()
    if not live.projects or not home:
        return live
    listed = (_dotenv(os.path.join(home, ".env")) or {}).get("COMPOSE_FILE", "").split(":")
    waiting, seen = [os.path.join(home, name) for name in (*_COMPOSE_FILES, *listed) if name], set()
    while waiting:
        path = os.path.normpath(waiting.pop())
        if path in seen or not os.path.lexists(path):
            continue
        seen.add(path)
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                found, linked = _read_compose(fh.read())
        except OSError:
            live.unread.add(path)
            continue
        waiting += [os.path.join(os.path.dirname(path), name) for name in linked]
        for known, words in zip(live, found):
            known |= {word for word in words if word and "$" not in word}
    return live


def _maybe_live(name: str, live: _Live) -> bool:
    """Файл compose не прочитан, а по имени проекта, контейнера или тома не видно, что это стенд."""
    return bool(name and live.unread) and not name.startswith(("-", *door_subjects.PROBE_PREFIXES)) \
        and not re.search(r"[-_]stand(?![a-zA-Z0-9])", name)


def _live_container(name: str, live: _Live) -> bool:
    """`<проект>-<служба>-<номер>`, то же через «_» или container_name службы. Разделитель внутри службы
    отличает её от чужого проекта `<проект>-stand` только по списку служб продукта."""
    if name.lstrip("/") in live.containers:
        return True
    for project in live.projects:
        found = re.fullmatch(rf"/?{re.escape(project)}([-_])(.+)\1\d+", name)
        if found and (found[1] not in found[2] or found[2] in live.services):
            return True
    return _maybe_live(name, live)


def _live_source(source: str, place: str, live: _Live) -> bool:
    """Том проекта или каталог данных внутри каталога продукта, смонтированный путём."""
    if source in live.volumes or any(source.startswith(f"{project}_") for project in live.projects):
        return True
    path = re.sub(r"^\$(?:\(pwd\)|PWD\b|\{PWD\})", lambda _: place, source)
    if not path.startswith(("/", ".")) or not путь_продукта():
        return bool(re.match(r"\w", path)) and _maybe_live(path, live)
    path, product = _реальный_путь(path, place), os.path.realpath(путь_продукта())
    return _строго_внутри(path, product) and _protected_component(os.path.relpath(path, product))


def _flag_value(argv: list[str], *flags: str) -> str | None:
    """Последнее значение ключа: `-w /d`, `-w/d`, `--workdir=/d`; ключа нет — None."""
    found = None
    for word, following in zip(argv, [*argv[1:], ""]):
        name, equals, value = word.partition("=")
        if name in flags:
            found = value if equals else following
        elif word[:2] in flags:
            found = word[2:]
    return found


def _live_mounts(argv: list[str], place: str, live: _Live) -> list[str]:
    """Куда docker run монтирует на запись тома и каталоги данных боевого проекта."""
    mounts = []
    for word, following in zip(argv, [*argv[1:], ""]):
        name, _, value = word.partition("=")
        short = re.fullmatch(r"-(?!-)[A-Za-z]*?v=?(.*)", word)
        if name == "--volumes-from" and _live_container((value or following).split(":")[0], live):
            mounts.append("/")
        elif name == "--mount":
            fields = dict(part.partition("=")[::2] for part in (value or following).split(","))
            source, target = fields.get("source") or fields.get("src", ""), fields.get("target") or fields.get("dst") or fields.get("destination", "")
            options = [key for key in ("readonly", "ro") if fields.get(key, "false") in ("", "1", "true")]
        elif name == "--volume" or short:
            source, target, *options = [*((short[1] if short else value) or following).split(":"), ""][:3]
            options = ",".join(options).split(",")
        else:
            continue
        if name != "--volumes-from" and not {"ro", "readonly"} & set(options) and _live_source(source, place, live):
            mounts.append(target)
    return mounts


def _reread_only(verb: str, args: list[str]) -> bool:
    """kill с сигналом, по которому служба перечитывает настройки: она остаётся работать."""
    return verb == "kill" and bool(re.fullmatch(_REREAD_SIGNAL, _flag_value(args, "-s", "--signal") or ""))


def _live_entries(argv: list[str], env: dict[str, str], place: str, live: _Live):
    """Обращения звена к живому проекту: (действие, команда внутри, тома).

    Команда None — сносится сам контейнер. Тома None — команда идёт в боевом контейнере, и вся его ФС боевая."""
    compose = _compose(argv)
    entry = shlex.split(_flag_value(argv, "--entrypoint") or "")
    if compose:
        options, words = compose
        named = (options.get("-p") or options.get("--project-name") or [env.get("COMPOSE_PROJECT_NAME", "")])[-1]
        if not words or not (_maybe_live(named, live) or _проект_compose_боевой(
                options, {"env": env, "каталог": place}, live.projects, путь_продукта())):
            return
        action = f"docker compose {words[0]}"
        if words[0] in ("down", "rm", "kill") and not _reread_only(*words[:1], words[1:]):
            yield action, None, None
        elif words[0] in ("exec", "run"):
            for _, *inner in _after_options(words[1:]):
                yield action, [*entry, *inner], None
        return
    for noun, *rest in _after_options(argv[1:]):
        for verb, *args in _after_options(rest) if noun == "container" else [(noun, *rest)]:
            if verb in ("rm", "remove", "kill") and not _reread_only(verb, args) and any(_live_container(word, live) for word in args):
                yield f"docker {verb}", None, None
            elif verb == "exec":
                for target, *inner in _after_options(args):
                    if _live_container(target, live):
                        yield "docker exec", inner, None
            elif verb == "run" and (mounts := _live_mounts(args, place, live)):
                for _, *inner in _after_options(args):
                    yield "docker run", [*entry, *inner], mounts


def _fed_texts(cmd: str) -> list[str]:
    """Что команда подаёт на вход соседу: вывод echo и printf, here-string, тела heredoc."""
    fed = [body for _, body in _heredoc_разобран(cmd)[1]]
    for link in _звенья(cmd):
        if link["argv"] and os.path.basename(link["argv"][0]) in ("echo", "printf"):
            fed.append(_текст_печати(link["argv"]))
        if link["строка_на_вход"] is not None:
            fed.append(link["строка_на_вход"])
    return fed


def _inner_links(text: str, place: str | None, fed: list[str]):
    """Звенья команды внутри контейнера, с оболочками и исполнителями до дна: (argv, каталог, вход)."""
    for _, argv, _, here, *_ in _звенья_на_местах(text, place):
        if not argv:
            continue
        yield argv, here, fed
        name, args = _исполнитель(argv)
        if name in _ОБОЛОЧКИ_СО_ВХОДОМ:
            if _читает_вход(argv):
                for script in fed:
                    yield from _inner_links(script, here, _fed_texts(script))
                continue
            flag = next((i for i, word in enumerate(args) if re.fullmatch(r"-\w*c", word)), len(args))
            payload = " ".join(args[flag + 1:flag + 2])
        elif name == "eval":
            payload = " ".join(args)
        elif name in ("su", "runuser"):
            payload = shlex.join(_после_разделителя(args)) or _flag_value(args, "-c", "--command")
        elif name in ("gosu", "su-exec"):
            payload = shlex.join(args[1:])
        else:
            payload = _НАГРУЗКА_ИСПОЛНИТЕЛЯ[name](args) if name in _НАГРУЗКА_ИСПОЛНИТЕЛЯ else ""
        if payload:
            yield from _inner_links(payload, here, fed + _fed_texts(payload))


def _erased(argv: list[str]) -> list[str | None]:
    """Цели стирания внутри контейнера; None — придут со входа."""
    if os.path.basename(argv[0]) == "truncate":
        return [word for before, word in zip(argv, argv[1:]) if not word.startswith("-") and before not in ("-s", "--size", "-r", "--reference")]
    targets = _цели_удаления(argv)
    # find стирает то, что под корнем обхода: `find /tmp … -delete` остаётся внутри /tmp.
    return [f"{root}/*" for root in targets] if os.path.basename(argv[0]) == "find" else targets


def _hits_live_files(target: str | None, place: str | None, mounts: list[str] | None) -> bool:
    """Задевает ли стирание боевые файлы. Недоказуемая цель — задевает; в боевом контейнере свободен только /tmp."""
    if target is None or place is None and not target.startswith("/"):
        return True
    path = os.path.normpath(os.path.join(place or "/", target))
    if mounts is None:
        return not any(_строго_внутри(path, root) for root in ("/tmp", "/var/tmp"))
    fixed = re.split(r"[*?\[{]", path)[0]
    return "$" in path or any(
        _внутри(path, mount) or _внутри(mount, path) or fixed != path and mount.startswith(fixed) for mount in map(os.path.normpath, mounts))


def _wipes_rows(sql: str) -> bool:
    """TRUNCATE или DELETE, в чьём операторе нет WHERE. В строке для EXECUTE бывает команда, а при \\' и $$ конец
    строки по одиночным кавычкам не найти: там строки остаются."""
    sql = re.sub(r"^--[\w-]+=", "", sql)
    hidden = _SQL_COMMENT if re.search(r"\bexecute\b|\\'|\$\w*\\?\$", sql, re.IGNORECASE) else _SQL_COMMENT_OR_STRING
    sql = hidden.sub(" ", sql)
    return bool(_TRUNCATE_SQL.search(sql)) or any(
        not re.search(r"\bwhere\b", sql[found.end():].split(";")[0], re.IGNORECASE) for found in _DELETE_SQL.finditer(sql))


def _removed_by_list(cmd: str, compose_listed: bool) -> bool:
    """Снос по списку: все контейнеры машины (`docker ps -q`) или `compose ps` боевого проекта."""
    text = кавычки_погашены(heredoc_вырезан(cmd))
    return bool(_stopped_selection(text, "", _EVERY_CONTAINER) or compose_listed and _REMOVE_VERB.search(text)
                and _stopped_selection(text, "", _COMPOSE_CONTAINERS))


def _live_damage(cmd: str, место: str | None, live: _Live) -> tuple[str, str] | None:
    """(действие, что теряется: контейнеры | файлы | строки) первого звена, которое бьёт по живому проекту."""
    exported = [value for value in _значения_в_команде(cmd, _звенья(cmd)).get("COMPOSE_PROJECT_NAME", []) if value]
    compose_listed = False
    for argv, env, place in _links_with_substitutions(cmd, место):
        program = os.path.basename(argv[0]) if argv else ""
        # Снос томов уже рассудил volume_wipe_refusal: сюда он доходит только открытым кнопкой.
        if program not in ("docker", "docker-compose") or _wipes_volumes(argv):
            continue
        env = {"COMPOSE_PROJECT_NAME": exported[-1], **env} if exported else env
        place = place or МЕСТО_СЕССИИ or os.getcwd()
        options, words = _compose(argv) or ({}, [])
        compose_listed |= words[:1] == ["ps"] and _проект_compose_боевой(
            options, {"env": env, "каталог": place}, live.projects, путь_продукта())
        for action, inner, mounts in _live_entries(argv, env, place, live):
            if inner is None:
                if argv[-1] == "--help" and "--" not in argv:
                    continue
                return action, "контейнеры"
            workdir = _flag_value(argv, "-w", "--workdir")
            for words, here, fed in _inner_links(shlex.join(inner), workdir, _fed_texts(cmd)):
                if any(_hits_live_files(target, here, mounts) for target in _erased(words)):
                    return action, "файлы"
                if mounts is None and os.path.basename(words[0]) in _SQL_CLIENTS and any(map(_wipes_rows, [*words[1:], *fed])):
                    return action, "строки"
    return ("снос по списку контейнеров", "контейнеры") if _removed_by_list(cmd, compose_listed) else None


_LIVE_REFUSALS = {
    "контейнеры": "сносит контейнеры живого проекта продукта — инвариант И-1: сервис ляжет, и поднять его некому.\n"
                  "Пересобрать и поднять проект — только ./scripts/deploy.sh (ворота, тег, автооткат).\n"
                  "Остановить и запустить без сноса (stop, start) можно свободно. Свой стенд называй\n"
                  "иначе (docker compose -p <имя>-stand …) — он этим правилом не задет. Перечитать настройки:\n"
                  "docker kill -s HUP <контейнер>. Список контейнеров сужай фильтром по своему имени.\n",
    "файлы": "стирает файлы живого проекта продукта, в его контейнере или томе, — инвариант И-1:\n"
             "там база и загрузки, отката из сессии нет. Свободно: удаление в /tmp контейнера,\n"
             "чтение и том, смонтированный только на чтение (:ro).\n",
    "строки": "стирает строки базы живого проекта продукта (TRUNCATE или DELETE без WHERE) — инвариант И-1:\n"
              "вернуть их можно только из копии. Назови строки: DELETE FROM … WHERE …\n",
}


def live_project_refusal(cmd: str, место: str | None = "") -> str | None:
    """Отказ команде docker, которая сносит контейнеры, файлы или строки базы боевого проекта, или None."""
    live = _live_project() if "docker" in cmd else None
    damage = _live_damage(cmd, место, live) if live and live.projects else None
    if not damage:
        return None
    action, loss = damage
    unread = f"Файл compose продукта не прочитан ({', '.join(sorted(live.unread))}): чьё это, не видно.\n" if live.unread else ""
    return (f"«{action}» {_LIVE_REFUSALS[loss]}{unread}"
            "Кнопки «Да» на эту команду нет: дверь удаления открывает только пути и тома.\n"
            "Если это правда нужно, команду выполняет сам владелец на сервере.")
