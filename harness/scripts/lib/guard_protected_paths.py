"""Часть scripts/hooks/guard_bash.py: строгий режим — пути PROTECTED_PATHS на хосте и файлы compose, которые их монтируют (И-1).

Отдельно не импортируется: точка входа исполняет её в своём пространстве имён по кортежу PARTS.
Зовёт её guard_protected.py; при пустом PROTECTED_PROJECTS она молчит.
"""

# Пишущих программ не перечесть, поэтому свободны читающие: прочей программе защищённый путь не дают.
_READERS = frozenset(
    "ls stat du df blkid lsblk cat zcat head tail less more grep egrep fgrep zgrep rg wc file find tree sha1sum sha256sum sha512sum "
    "md5sum cksum diff cmp cut sort uniq tr awk gawk sed jq yq strings od xxd hexdump readlink realpath dirname basename test [ [[ "
    "cd pushd popd echo printf true false : export local declare readonly alias trap read for select case git gh mountpoint findmnt "
    "lsof fuser getfacl namei smartctl man which . source tmux docker docker-compose podman nerdctl xargs ssh".split())
_TAKES_PARENTS = frozenset({"rm", "rmdir", "mv", "find", "chown", "chgrp", "chmod", "chattr", "umount", "shred"})
_WRITES_BARE_WORDS = _TAKES_PARENTS | {"touch", "mkdir", "tee", "truncate", "ln", "unlink"}
_COPIES = frozenset({"cp", "install", "ln", "rsync", "scp"})
_BLOCK_DEVICE = re.compile(r"/dev/(?:loop|sd|nvme|vd|xvd|dm-|mapper/|disk/|md|mmcblk)")
_CODE_WRITES = re.compile(r"rmtree|unlink|remove|rename|replace|write|open\([^)]*['\"][wax]|truncate|chmod|chown|mkdir|copy|move|system|subprocess|popen|exec|rm\s")
_CHANGES_DIRECTORY = re.compile(r"\benv\s+(?:-C|--chdir)[\s=]+([^\s;|&]+)|\bsudo\s[^;|&]*?(?:-D|--chdir)[\s=]+([^\s;|&]+)")
_TAR_MODES = {"--extract": "x", "--get": "x", "--create": "c", "--list": "t", "--append": "r", "--update": "u"}
_COMPOSE_CREATES = frozenset({"up", "create", "run", "watch"})


def _paths_at_sight(cmd: str, roots: list[str], place: str | None) -> bool:
    """Дешёвая примета: назван корень или каталог над ним, хоть от места запуска, устройство, место внутри корня либо путь из переменной."""
    if not roots:
        return False
    above = {os.path.dirname(root) for root in roots} - {"/"}
    here = os.path.realpath(place or МЕСТО_СЕССИИ or os.getcwd())
    return (any(path in cmd for path in [*roots, *above]) or bool(_BLOCK_DEVICE.search(cmd))
            or any(_внутри(here, root) or _внутри(root, here) and os.path.relpath(root, here).split("/")[0] in cmd for root in roots)
            or "/*" in cmd and "$" in cmd)


def _path_of(word: str, place: str | None) -> str | None:
    """Путь слова; незаданная переменная — пустая строка, как её и раскроет оболочка. Пустым путь не бывает."""
    if re.search(r"\$\{\w+:?\?", word):        # ${X:?} оборвёт команду сама
        return None
    bare = re.sub(r"\$(?:\{[^}]*\}|\w+)", "", word)
    bare = re.sub(r"/[*?]+$", "/", bare) if bare.startswith("/") else bare
    if not bare or bare == "/" and not word.endswith("*"):
        return None
    return _реальный_путь(bare, place or "/")


def _touches(word: str, place: str | None, scene: _Scene, above: bool = False) -> bool:
    if path := _path_of(word, place):
        braces = re.search(r"\{([^{}]*,[^{}]*)\}", word)
        if braces and "$" not in word:
            return any(_touches(word[:braces.start()] + part + word[braces.end():], place, scene, above) for part in braces[1].split(","))
        paths = _реальные_пути(word, place or "/") if "$" not in word else [path]
        return any(_внутри(path, root) or above and _внутри(root, path) for path in paths for root in scene.roots)
    return False


def _mentions(pipeline: list[list[str]], place: str | None, scene: _Scene) -> bool:
    """Назван ли защищённый путь теми, кто печатает: `ls -d <путь>/*`, `find <над ним>`, `cat <путь>/список`."""
    for argv in filter(None, pipeline):
        program, words = os.path.basename(argv[0]), _не_флаги(argv[1:])
        words = words[1:] if program in ("grep", "egrep", "rg") else words
        if any("/" in word and _touches(word, place, scene, above=program in ("find", "ls")) for word in words):
            return True
    return False


def _written_words(program: str, argv: list[str]) -> list[str]:
    """Слова, по которым программа пишет: у копирующих — цель, у dd — of=, у читающих — ничего."""
    words = argv[1:]
    if program == "find":
        inner = _до_конца_exec(words)
        changes = "-delete" in words or inner and os.path.basename(inner[0]) not in _READERS
        return _голова_find(argv) + [after for word, after in zip(words, words[1:]) if word.startswith("-fprint")] if changes else []
    if program == "sed":
        return _не_флаги(words) if any(re.match(r"-[A-Za-z]*i|--in-place", word) for word in words) else []
    if program == "sort":
        return [value for value in [_flag_value(argv, "-o", "--output")] if value]
    if program == "tar":
        mode = next((_TAR_MODES.get(word, word) for word in words if word in _TAR_MODES or re.fullmatch(r"-?[A-Za-z]*[cxtru][A-Za-z]*", word)), "")
        archive = next((after for word, after in zip(words, words[1:]) if re.fullmatch(r"-?[A-Za-z]*f", word)), "")
        return [] if "t" in mode else [archive] if "c" in mode and "x" not in mode else words
    if program == "dd":
        return [word[3:] for word in words if word.startswith("of=")]
    if program in _COPIES:
        target = _flag_value(argv, "-t", "--target-directory")
        return [target] if target else [word for word in _не_флаги(words)[-1:] if not re.match(r"[^/]*:", word)]
    if program in _READERS or _CODE_RUNNER.fullmatch(program) or program in _ОБОЛОЧКИ_СО_ВХОДОМ or "/" in argv[0] and not argv[0].startswith(("/bin", "/usr", "/sbin")):
        return []           # сценарий копии и что он пишет, из команды не видно
    return [part for word in words for part in {word, word.partition("=")[2]} if part]


def _path_danger(link: dict, argv: list[str], place: str | None, pipeline: list, scene: _Scene, cmd: str) -> str | None:
    """Пишет ли звено в PROTECTED_PATHS или в блочное устройство. Удаление, открытое кнопкой, свободно."""
    if not scene.paths:
        return None
    if any(_touches(word, place, scene) or _BLOCK_DEVICE.match(word) for word in link["пишет"]):
        return _PROTECTED
    if not argv:
        return None
    program = os.path.basename(argv[0])
    fed, inside = False, any(_внутри(place or "/", root) for root in scene.roots)
    if program == "xargs":
        inner = _флаги_пропущены(argv[1:], _XARGS_СО_ЗНАЧЕНИЕМ)
        program = os.path.basename(inner[0]) if inner else "echo"
        fed = program not in _READERS and (inside or _mentions(pipeline[:-1], place, scene))
        argv = inner or ["echo"]
    if fed or program not in _READERS and any(
            _внутри(_реальный_путь("".join(found), place or "/"), root) for found in _CHANGES_DIRECTORY.findall(cmd) for root in scene.roots):
        return _PROTECTED
    if program == "docker" and argv[1:2] == ["cp"]:
        return _PROTECTED if any(_touches(word, place, scene) for word in argv[-1:] if not re.match(r"[^/]*:", word)) else None
    for word in _written_words(program, argv):
        for path in _expanded(word, scene):
            hidden = _SUBSTITUTION.match(path) or re.fullmatch(r"\$\{?(\w+)\}?", path)
            if hidden and (inside or _mentions(_sources(hidden, scene), place, scene)):
                return _PROTECTED
            if not hidden and path not in ПРОПУЩЕНО_КНОПКОЙ and (_BLOCK_DEVICE.match(path) or (
                    "/" in path or program in _WRITES_BARE_WORDS or os.path.lexists(os.path.join(place or "/", path)))
                    and not _opened(path, place) and _touches(path, place, scene, above=program in _TAKES_PARENTS)):
                return _PROTECTED
    return None


def _opened(word: str, place: str | None) -> bool:
    """Открыла ли этот путь дверь данных: «Да» владельца кнопкой."""
    return bool(ПРОПУЩЕНО_КНОПКОЙ) and _реальный_путь(word, place or "/") in ПРОПУЩЕНО_КНОПКОЙ


def _sources(hidden: re.Match, scene: _Scene) -> list[list[str]]:
    """Кто даёт слову значение: команды подстановки или труба перед read."""
    if hidden.re is _SUBSTITUTION:
        return [argv for _, argv, *_ in _pipelines(*scene.substitutions[int(hidden[1])])]
    return scene.reads.get(hidden[1], [])


def _code_danger(code: str, scene: _Scene) -> str | None:
    """Код в команде называет защищённый путь и умеет писать. Читать кодом свободно."""
    return _PROTECTED if any(_path_named(root, code) for root in scene.roots) and _CODE_WRITES.search(code) else None


# ── Файлы compose ───────────────────────────────────────────────────────────

def _dotenv(path: str) -> dict[str, str] | None:
    """Переменные файла .env; не прочитан — None."""
    try:
        lines = _regular_text(path, limit=_COMPOSE_MAX_BYTES).splitlines()
    except (OSError, ValueError):
        return None
    pairs = (re.match(r"""\s*(?:export\s+)?(\w+)\s*[=:]\s*(?:"([^"]*)"|'([^']*)'|(.*?))\s*(?:\s#.*)?$""", line) for line in lines)
    return {pair[1]: pair[2] or pair[3] or pair[4] or "" for pair in pairs if pair}


def _hidden_dotenv(path: str) -> bool:
    """.env есть, а значения не видны: нет права чтения, канал, устройство, гнездо. Каталог compose пропускает сам."""
    return os.path.exists(path) and not os.path.isdir(path) and _dotenv(path) is None


def _interpolated(text: str, values: dict[str, str]) -> str:
    """Подстановка compose: ${X}, ${X:-слово}, ${X:+слово}; незаданная — пустая строка, ${X:?} без значения остаётся с «$»."""
    def one(found: re.Match) -> str:
        value, op, word = values.get(found["braced"] or found["plain"]), found["op"] or "", found["word"] or ""
        absent = value is None or not value and op.startswith(":")
        if op.endswith("+"):
            return "" if absent else word
        if op.endswith("?") and absent:
            return found[0]
        return word if op.endswith("-") and absent else value or ""

    return _EXPANSION.sub(one, text)


class _ComposeFiles(typing.NamedTuple):
    """Прочитанные файлы compose: разобранные тексты, их каталог, значения подстановок; `hidden` — файл не виден."""
    specs: list[dict]
    folder: str
    values: dict[str, str]
    hidden: bool


def _compose_files(options: dict[str, list[str]], env: dict[str, str], scene: _Scene) -> _ComposeFiles:
    """Файлы compose так, как их найдёт он сам: -f, COMPOSE_FILE, иначе каталог проекта и выше."""
    place = scene.place or "/"
    outer = {**os.environ, **scene.exported, **env}
    named = options.get("-f") or [name for name in outer.get("COMPOSE_FILE", "").split(":") if name]
    folder = _реальный_путь(options["--project-directory"][-1], place) if options.get("--project-directory") else ""
    paths = [_реальный_путь(name, place) for name in named]
    if not named:
        look = folder or os.path.realpath(place)
        while not (paths := [path for name in _COMPOSE_FILES if os.path.exists(path := os.path.join(look, name))]) and look != "/":
            look = os.path.dirname(look)
    folder = folder or (os.path.dirname(paths[0]) if paths else os.path.realpath(place))
    values, hidden = {}, scene.place is None or any(name == "-" or "$" in name for name in named)
    for name in options.get("--env-file", []):
        found = _dotenv(_реальный_путь(name, place))
        hidden |= found is None
        values |= found or {}
    if not options.get("--env-file"):
        dotenv = os.path.join(folder, ".env")
        values, hidden = _dotenv(dotenv) or {}, hidden or _hidden_dotenv(dotenv)
    values = {**values, **outer}
    specs = []
    for path in paths:
        try:
            import yaml_fast
            if os.path.getsize(path) > _COMPOSE_MAX_BYTES:
                raise ValueError("файл длиннее предела")
            spec = yaml_fast.load_compose(_regular_text(path)) or {}
            specs.append(spec if isinstance(spec, dict) else {})
        except Exception:           # чужой вид файла не роняет сторожа: что в нём, не видно
            hidden = True
    return _ComposeFiles(specs, folder, values, hidden)


def _compose_project(options: dict[str, list[str]], env: dict[str, str], scene: _Scene) -> tuple[str | None, _ComposeFiles | None]:
    """(опасность проекта, прочитанные файлы). Порядок имени — как у compose: -p, COMPOSE_PROJECT_NAME, name:, каталог."""
    explicit = (options.get("-p") or [env.get("COMPOSE_PROJECT_NAME") or scene.exported.get("COMPOSE_PROJECT_NAME") or os.environ.get("COMPOSE_PROJECT_NAME", "")])[-1]
    if explicit:
        names = _expanded(explicit, scene)
        known = [name if _UNKNOWN.search(name) or name == _OWN else _имя_compose(name) for name in names]
        # Имя проекта — слово, а не номер контейнера: «$» в хвосте своего имени не мешает.
        return _worst(_target(name + "-", scene) if name != _OWN else None for name in known), None
    files = _compose_files(options, env, scene)
    if files.hidden:
        return _HIDDEN, files
    named = [str(spec["name"]) for spec in files.specs if spec.get("name")]
    name = files.values.get("COMPOSE_PROJECT_NAME") or (_interpolated(named[-1], files.values) if named else os.path.basename(files.folder))
    return (_HIDDEN if "$" in name else _PROTECTED if _protected_name(_имя_compose(name), scene) else None), files


def _compose_danger(options: dict[str, list[str]], words: list[str], env: dict[str, str], scene: _Scene) -> str | None:
    """docker compose: меняет ли боевой проект и не поднимет ли свой стенд на боевых путях."""
    if not words or words[0] in _VIEWS or words[-1] == "--help" and words[0] not in ("exec", "run"):
        return None
    if _UNKNOWN.match(words[0]):
        return _HIDDEN
    danger, files = _compose_project(options, env, scene)
    if danger or words[0] not in _COMPOSE_CREATES:
        return danger
    files = files or _compose_files(options, env, scene)
    flags = _split_options(words[1:], None, _RUN_PLAIN)[0] if words[0] == "run" else []
    return _worst([_HIDDEN if files.hidden else None, _run_danger(flags, scene.place, scene),
                   *(_spec_danger(spec, files, scene) for spec in files.specs)])


def _spec_danger(spec: dict, files: _ComposeFiles, scene: _Scene) -> str | None:
    """Что поднимет файл compose: монтирования, сеть и права его служб."""
    def each(value) -> list:
        return value if isinstance(value, list) else [value] if value else []

    def source(value) -> str | None:
        return _source_danger(_interpolated(str(value or ""), files.values), files.folder, scene)

    def named(section: str) -> list[dict]:
        return [entry for entry in (spec.get(section) or {}).values() if isinstance(entry, dict)]

    try:
        dangers = [_HIDDEN if spec.get("include") else None]
        for service in named("services"):
            extends = service.get("extends")
            dangers.append(_HIDDEN if isinstance(extends, dict) and extends.get("file") else None)
            for volume in each(service.get("volumes")):
                text = str(volume.get("source") or "") if isinstance(volume, dict) else _interpolated(str(volume), files.values)
                if isinstance(volume, dict) or ":" in text:
                    dangers.append(source(text if isinstance(volume, dict) else text.split(":")[0]))
            for entry in each(service.get("env_file")):
                dangers.append(_source_danger("./" + str(path) if not str(path := entry.get("path") if isinstance(entry, dict) else entry).startswith("/")
                                              else _interpolated(str(path), files.values), files.folder, scene, inside_only=True))
            for key in ("pid", "ipc", "network_mode"):
                value = str(service.get(key) or "")
                dangers.append(_HOST if key == "pid" and value == "host" else _shared(value, scene) if value else None)
            dangers += [_container_target(str(name).removeprefix("container:").split(":")[0], scene) for name in each(service.get("volumes_from"))
                        if str(name).startswith("container:")]
            dangers.append(_HOST if service.get("privileged") or service.get("devices")
                           or re.search("ADMIN|ALL", str(service.get("cap_add") or "")) else None)
        dangers += [source(device) for volume in named("volumes") if (device := (volume.get("driver_opts") or {}).get("device"))]
        dangers += [source(entry["file"]) for section in ("secrets", "configs") for entry in named(section) if entry.get("file")]
        dangers += [_PROTECTED for section in ("volumes", "networks") for entry in named(section)
                    if entry.get("name") and _protected_name(_interpolated(str(entry["name"]), files.values), scene)]
        return _worst(dangers)
    except Exception:       # чужой вид файла: что он поднимет, не видно
        return _HIDDEN
