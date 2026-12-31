"""Часть scripts/hooks/guard_bash.py: живой проект продукта — его контейнеры, файлы и строки базы (И-1).

Отдельно не импортируется: точка входа исполняет её в своём пространстве имён по кортежу PARTS.
Боевой проект назван именами продукта и его каталогом; продукт не объявлен — правила молчат.
"""
import collections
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
# Выборка по имени: `docker ps -f name=x`, `docker inspect x`, `echo x`, со всей трубой до конца фразы.
_NAMED_SELECTION = r"\b(?:docker\s+(?:container\s+)?(?:ps|ls|list|inspect)|echo|printf)\b[^;&\n)`]*"
_COMPOSE_CONTAINERS = r"\bdocker(?:\s+|-)compose\b[^|;&\n)`]*?\sps\b"
# Имена в тексте файла compose, который не разобран. Поиск идёт по тексту один раз: срок сторожа вышел бы на длинном
# слове, поэтому слово берётся только с его начала. Метка и якорь перед значением — не имя, их снимает _YAML_MARK.
_YAML_MARK = re.compile(r"""(?<![^\s:,\[{])(?:!<[^>\s]{0,200}>|[!&][^\s,{}\[\]"']*)""")
_NAME_VALUE = r"""name["']?\s*:\s*["']?([\w.-]+)"""
_CONTAINER_NAMES = re.compile("container_" + _NAME_VALUE)
_PROJECT_NAMES = re.compile(r"""^\ufeff?\{?\s?["']?""" + _NAME_VALUE, re.MULTILINE)
_VOLUME_NAMES = re.compile(r"(?<!\w)" + _NAME_VALUE + r"""|(?<![\w.-])([\w.-]+)["']?\s*:\s*(?:\{\s*)?["']?external\b""")
_YAML_PATHS = re.compile(r"(?<![\w./-])[\w./-]+\.ya?ml\b")
# Ключ include и строки под ним: с отступом, пунктом списка, комментарием или пустые.
_INCLUDE_BLOCK = re.compile(r"""\binclude["']?[ \t]*:.*(?:\n(?:[ \t#-].*)?(?=\n|\Z))*""")
_REMOVE_VERB = re.compile(rf"docker\s+(?:container\s+)?(?!{_REREAD_KILL})(?:rm|kill)\b")


class _Live(typing.NamedTuple):
    """Имена живого проекта: проекты compose, службы, контейнеры и тома, названные в его файлах прямо.
    `unread` — файлы compose, которых прочесть нельзя либо чей include ведёт неизвестно куда: чей контейнер, не видно.
    `guessed` — файлы, взятые по маске и принятые за живые: чем выкат поднимает продукт, не названо."""
    projects: set[str]
    services: set[str]
    containers: set[str]
    volumes: set[str]
    unread: set[str]
    guessed: set[str]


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
    return ({name}, set(map(str, services)),
            {str(service.get("container_name") or "") for service in services.values() if service},
            {str(volume.get("name") or key) for key, volume in volumes.items()
             if volume and (volume.get("name") or volume.get("external"))})


def _names_in_text(text: str) -> tuple[set[str], ...]:
    """То же из текста файла, который не разобран: лишнее имя запретит лишнее, пропавшее сотрёт данные."""
    text = _YAML_MARK.sub("", text)
    return (set(map(_имя_compose, _PROJECT_NAMES.findall(text))), set(re.findall(r"[\w.-]+", text)),
            set(_CONTAINER_NAMES.findall(text)), {word for pair in _VOLUME_NAMES.findall(text) for word in pair})


class _Linked(typing.NamedTuple):
    """Файл, который compose подключает из другого; каталог и env_file бывают только у include, имя проекта — у выката."""
    path: str
    folder: str = ""
    env_files: tuple[str, ...] = ()
    project: str = ""


def _linked_files(spec: dict, values: dict[str, str]) -> list[_Linked]:
    """Файлы, которые compose подключает из этого: include и extends, с раскрытой подстановкой."""
    def filled(value) -> tuple[str, ...]:
        return tuple(_interpolated(str(word), values) for word in (value if isinstance(value, list) else [value]) if word)

    entries = [entry if isinstance(entry, dict) else {"path": entry} for entry in spec.get("include") or []]
    entries += [{"path": service["extends"].get("file")} for service in (spec.get("services") or {}).values()
                if service and isinstance(service.get("extends"), dict)]
    return [_Linked(path, "".join(filled(entry.get("project_directory"))), filled(entry.get("env_file")))
            for entry in entries for path in filled(entry.get("path"))]


def _with_dotenv(values: dict[str, str], *files: str) -> dict[str, str]:
    """Значения подстановок, дополненные из файлов .env; уже известное важнее."""
    found: dict[str, str] = {}
    known = collections.ChainMap(values, found, os.environ)
    for path in files:
        for name, value in (_dotenv(path) or {}).items():
            found[name] = _interpolated(value, known)
    return {**found, **values}


def _links_in_text(text: str) -> tuple[list[_Linked], bool]:
    """(пути, есть ли include с подстановкой или адресом) из текста файла, который не разобран."""
    return [*map(_Linked, _YAML_PATHS.findall(text))], any("$" in block or "://" in block for block in _INCLUDE_BLOCK.findall(text))


def _read_compose(text: str, folder: str = "", values: dict[str, str] | None = None) -> tuple[tuple[set[str], ...], list[_Linked], bool]:
    """(имена, подключённые файлы, потерян ли из них хоть один) файла compose в каталоге `folder`.

    Не разобран или слишком длинный — по его тексту: там имя файла бывает и не ссылкой, отсутствие ничего не значит."""
    values = values or {}
    try:
        if len(text) > _COMPOSE_MAX_BYTES:
            raise ValueError("файл длиннее предела")
        import yaml_fast
        spec = yaml_fast.load_compose(text) or {}
        linked = _linked_files(spec, values)
        return _names_in_spec(spec), linked, not all(os.path.lexists(os.path.join(folder, link.path)) for link in linked)
    except Exception:      # чужой вид файла не роняет сторожа
        return _names_in_text(_interpolated(text, values)), *_links_in_text(text)


def _deploy_links(home: str, keys: str):
    """Звенья команд выката из harness.conf, чей ключ подходит под образец: deploy.sh исполняет те же строки из PRODUCT_REPO."""
    conf = read_conf(os.environ.get("HARNESS_CONF") or HARNESS_CONF_PATH)
    for key, text in conf.items():
        if re.fullmatch(keys, key) and text:
            # Ключи того же файла подставляет bash, когда читает harness.conf.
            text = re.sub(r"\$(?:\{(\w+)\}|(\w+))", lambda name: conf.get(name[1] or name[2], name[0]), text)
            for argv, env, place in _links_with_substitutions(text, conf.get("PRODUCT_REPO") or home):
                yield argv, env, place or home


def _deploy_files(home: str) -> list[_Linked] | None:
    """Файлы compose, которыми выкат поднимает продукт: их называют команды STACK_*_CMD в harness.conf.
    None — вызова compose в них нет: ключи пусты либо зовут свой сценарий."""
    found, seen = [], False
    # Смоук и скан выкат гоняет мимо живого проекта: их проект и файл — стенд, как бы он ни звался.
    for argv, env, place in _deploy_links(home, r"STACK_(?!SMOKE_|SCAN_)\w+_CMD"):
        options, _ = _compose(argv) or (None, None)
        project = "" if options is None else (options.get("-p") or [env.get("COMPOSE_PROJECT_NAME", "")])[-1]
        # Команда выката бывает и про свой стенд: его файл живого проекта не называет.
        if options is None or _names_a_stand(project):
            continue
        seen = True
        named = options.get("-f") or [name for name in env.get("COMPOSE_FILE", "").split(":") if name]
        first = os.path.dirname(named[0]) if named else ""
        folder = os.path.join(place, (options.get("--project-directory") or [first])[-1])
        env_files = tuple(os.path.join(place, name) for name in options.get("--env-file", [])) or (os.path.join(folder, ".env"),)
        paths = [os.path.join(place, name) for name in named] or _compose_in(folder)
        found += [_Linked(path, folder, env_files, project) for path in paths]
    return found if seen else None


def _deploy_scripts(home: str) -> str:
    """Тексты сценариев, которыми выкат поднимает продукт: названный в них файл compose — живой, как бы ни звался проект."""
    texts = []
    for argv, _, place in _deploy_links(home, "STACK_(?:UP|RELEASE)_CMD"):
        makefile = ["Makefile"] if argv and os.path.basename(argv[0]) == "make" else []
        for path in (os.path.join(place, word) for word in [*argv, *makefile]):
            with contextlib.suppress(OSError, ValueError):
                texts.append(_regular_text(path, errors="replace", limit=_COMPOSE_MAX_BYTES))
    return "\n".join(texts)


def _compose_in(folder: str) -> list[str]:
    return [path for name in _COMPOSE_FILES if os.path.lexists(path := os.path.join(folder, name))]


def _first_files(home: str, listed: str, masks: bool) -> tuple[list[_Linked], set[str], set[str]]:
    """(файлы, с которых читается живой проект; те из них, что взяты по маске; те из взятых, которых не называет и сценарий
    выката). `listed` — COMPOSE_FILE из .env продукта.

    Чем выкат поднимает продукт, не названо — живым может быть любой файл compose его каталога."""
    deployed, dotenv = _deploy_files(home), (os.path.join(home, ".env"),)
    named = [*_compose_in(home), *(os.path.join(home, name) for name in listed.split(":") if name)]
    patterns = ("compose*.y*ml", "docker-compose*.y*ml") if deployed is None and masks else ()
    masked = [path for mask in patterns for path in glob.glob(os.path.join(glob.escape(home), mask))]
    guessed = set(map(os.path.normpath, masked)) - set(map(os.path.normpath, named))
    links = [*(deployed or []), *(_Linked(path, os.path.dirname(path), dotenv) for path in [*named, *sorted(guessed)])]
    scripts = _deploy_scripts(home) if guessed else ""
    return list(dict.fromkeys(links)), guessed, {path for path in guessed if os.path.basename(path) not in scripts}


def _live_project(names: set[str] | None = None, masks: bool = True) -> _Live:
    """Живой проект по harness.conf и файлам compose продукта, вместе с подключёнными; `masks` — и со взятыми по маске."""
    live = _Live(set(_live_names() if names is None else names), set(), set(), set(), set(), set())
    home = путь_продукта()
    if not live.projects or not home:
        return live
    # Живой проект поднял выкат, а не эта сессия: .env продукта важнее её окружения, а имя судится и с ним, и без него.
    home_env = os.path.join(home, ".env")
    dotenv = _with_dotenv({}, home_env)
    project = dotenv.get("COMPOSE_PROJECT_NAME", "")
    live.projects.update({_имя_compose(project)} - {""})
    links, guessed, unproven = _first_files(home, dotenv.get("COMPOSE_FILE", ""), masks)
    main_known = any(os.path.normpath(link.path) not in unproven for link in links)
    live.unread.update(link.path for link in links if not os.path.lexists(link.path))
    live.unread.update(filter(_hidden_dotenv, {home_env, *(path for link in links for path in link.env_files)}))
    # Файл --env-file назван выкатом: без него ни имени проекта, ни имён контейнеров из подстановок не узнать.
    live.unread.update(path for link in links for path in link.env_files
                       if path not in (home_env, os.path.join(link.folder, ".env")) and _dotenv(path) is None)
    waiting, seen = [(link.path, link.folder, _with_dotenv({}, *link.env_files)) for link in reversed(links)], set()
    live.projects.update({_имя_compose(name) for link, (*_, known) in zip(reversed(links), waiting)
                          for name in (link.project, known.get("COMPOSE_PROJECT_NAME", ""))} - {""})
    while waiting:
        path, folder, dotenv = waiting.pop()
        values = {**os.environ, **dotenv}
        path = os.path.normpath(path)
        # Один файл с разными .env называет разное: у выката бывает свой --env-file.
        reading = (path, tuple(sorted(dotenv.items())))
        if reading in seen or not os.path.lexists(path):
            continue
        seen.add(reading)
        try:
            found, linked, lost = _read_compose(_regular_text(path, errors="replace"), folder, values)
        except OSError:
            live.unread.add(path)
            continue
        named = {_имя_compose(_interpolated(name, known)) for name in found[0] for known in (dotenv, values)} - {""}
        # Основной файл известен, а этот назвался иначе — другой проект: стенд или разработка.
        if path in unproven and main_known and named and not named & live.projects:
            continue
        if lost:            # сам адрес не называем: в нём бывает пароль
            live.unread.add(f"подключённый из {path}")
        if path in unproven:
            live.guessed.add(path)
        # Файл взят по маске: стенд среди них узнаётся только по имени.
        named = {name for name in named if not (path in guessed and _names_a_stand(name))}
        # Имя проекта compose подставляет сам: из .env, иначе из name:, иначе по каталогу.
        project = project or min(named, default="")
        own_name = {"COMPOSE_PROJECT_NAME": project or _имя_compose(os.path.basename(home))}
        readings = ({**dotenv, **own_name}, {**values, **own_name})
        for link in linked:
            linked_path = os.path.join(folder, link.path)
            linked_folder = os.path.join(folder, link.folder) if link.folder else os.path.dirname(linked_path)
            env_files = [os.path.join(folder, name) for name in link.env_files] or [os.path.join(linked_folder, ".env")]
            live.unread.update(filter(_hidden_dotenv, env_files))
            unproven.discard(os.path.normpath(linked_path))      # подключён живым файлом
            waiting.append((linked_path, linked_folder, _with_dotenv(dotenv, *env_files)))
        live.projects.update(named)
        for kept, words in zip(live[1:4], found[1:]):
            kept |= {name for word in words for known in readings if (name := _interpolated(word, known)) and "$" not in name
                     and not (path in guessed and _names_a_stand(name))}
    return live


def _names_a_stand(name: str) -> bool:
    return name.startswith(_ONE_OFF) or bool(re.search(r"[-_]stand(?![a-zA-Z0-9])", name))


def _maybe_live(name: str, live: _Live) -> bool:
    """Файл compose не прочитан, а по имени проекта, контейнера или тома не видно, что это стенд."""
    return bool(name and live.unread) and not name.startswith("-") and not _names_a_stand(name)


def _unread_note(live: _Live) -> str:
    if not live.unread:
        return ""
    return (f"Файл compose продукта не прочитан ({', '.join(sorted(live.unread))}): чьё это, не видно.\n"
            f"Чтобы сторож его прочёл: переменные из include и extends запиши в {путь_продукта()}/.env теми значениями,\n"
            "с которыми проект поднят, а файл по адресу положи на диск и подключи путём.\n"
            "Файлу .env и файлу из --env-file верни место и право чтения для пользователя смены (setfacl -m u:<он>:r <файл>). Канал, устройство или каталог на месте файла замени обычным файлом. До того свободны контейнеры и проекты stand-<имя> и <имя>-stand.\n")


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


def _product_folder(source: str, place: str) -> str | None:
    """Каталог продукта или место над ним, отданные контейнеру целиком: данные лежат внутри, рядом с кодом."""
    source = re.sub(r"^\$(?:\(pwd\)|PWD\b|\{PWD\})", lambda _: place, source)
    if not source.startswith(("/", ".", "~")) or not путь_продукта():
        return None
    path, product = _реальный_путь(source, place), os.path.realpath(путь_продукта())
    return path if _внутри(path, product) or _внутри(product, path) else None


class _Mount(str):
    """Куда смонтировано; `host` — каталог машины под ним, если живое в нём не всё, а лишь данные продукта."""
    host: str | None = None


def _sifts_code_only(words: list[str]) -> bool:
    """find с отбором по именам, которые данных не называют: `-name '*.pyc'`, но не '*' и не data."""
    chosen = [word for flag, word in zip(words, words[1:]) if flag in ("-name", "-iname", "-path", "-regex")]
    return os.path.basename(words[0]) == "find" and bool(chosen) and all(re.search(r"\w", word) and not _protected_component(word) for word in chosen)


def _erases_product_data(path: str, mount: _Mount, sifted: bool = False) -> bool:
    """Стирание `path` в контейнере, как его видит машина: сам продукт, место над ним или его каталог данных.
    `sifted` — обход с отбором: из места над данными он их не заденет."""
    product, inside = os.path.realpath(путь_продукта()), os.path.relpath(path, os.path.normpath(mount))
    if inside.startswith(".."):                 # стирают место над точкой монтирования — уходит и она
        return not sifted and _внутри(os.path.normpath(mount), path)
    fixed = re.split(r"[*?\[{$]", inside)[0]
    # Маска или переменная: известен лишь каталог до неё.
    host = os.path.normpath(os.path.join(mount.host, inside if fixed == inside else os.path.dirname(fixed)))
    # Имя из переменной контейнера — не «всё, что в каталоге»: само по себе оно данных не называет.
    return not sifted and "$" not in inside and _внутри(product, host) or _внутри(host, product) and _protected_component(os.path.relpath(host, product))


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
        if name == "--volumes-from" or {"ro", "readonly"} & set(options):
            continue
        if _live_source(source, place, live):
            mounts.append(target)
        elif host := _product_folder(source, place):
            mounts.append(_Mount(target))
            mounts[-1].host = host
    return mounts


def _reread_only(verb: str, args: list[str]) -> bool:
    """kill с сигналом, по которому служба перечитывает настройки: она остаётся работать."""
    return verb == "kill" and bool(re.fullmatch(_REREAD_SIGNAL, _flag_value(args, "-s", "--signal") or ""))


def _live_goal(word: str, live: _Live, scene: "_Scene") -> bool:
    """Боевой ли контейнер, в котором сотрут данные. Не видно, какой это, — боевой: выборка, переменная, номер.

    В прочтении по тексту (подстановки None) судится только имя: подстановку уже рассудило раскрытое прочтение."""
    if scene.substitutions is None:
        return _live_container(word, live)
    dangers = {_container_target(found, scene) for found in _expanded(word, scene)}
    return _live_container(word, live) or _HIDDEN in dangers or "$" in word and _PROTECTED in dangers


def _live_entries(argv: list[str], env: dict[str, str], place: str, live: _Live, scene: "_Scene"):
    """Обращения звена к живому проекту: (действие, команда внутри, тома).

    Команда None — сносится сам контейнер. Тома None — команда идёт в боевом контейнере, и вся его ФС боевая."""
    compose = _compose(argv)
    entry = shlex.split(_flag_value(argv, "--entrypoint") or "")
    if compose:
        options, words = compose
        named = (options.get("-p") or [env.get("COMPOSE_PROJECT_NAME", "")])[-1]
        files = options.get("-f") or [env.get("COMPOSE_FILE", "")]
        unseen = scene.substitutions is not None and "$" in (named or " ".join(files)) and words[:1] in (["exec"], ["run"])
        if not words or not (unseen or _maybe_live(named, live) or _проект_compose_боевой(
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
            if verb in ("rm", "remove", "kill", "rename") and not _reread_only(verb, args) and any(_live_container(word, live) for word in args):
                yield f"docker {verb}", None, None
            elif verb == "exec":
                for target, *inner in _after_options(args):
                    if _live_goal(target, live, scene):
                        yield "docker exec", inner, None
            elif verb in ("run", "create") and (mounts := _live_mounts(args, place, live)):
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
            payload = ""
        for text in filter(None, [payload] if payload else _payloads(name, args)):
            yield from _inner_links(text, here, fed + _fed_texts(text))


def _erased(argv: list[str]) -> list[str | None]:
    """Цели стирания внутри контейнера; None — придут со входа."""
    if os.path.basename(argv[0]) == "truncate":
        return [word for before, word in zip(argv, argv[1:]) if not word.startswith("-") and before not in ("-s", "--size", "-r", "--reference")]
    targets = _цели_удаления(argv)
    # find стирает то, что под корнем обхода: `find /tmp … -delete` остаётся внутри /tmp.
    return [f"{root}/*" for root in targets] if os.path.basename(argv[0]) == "find" else targets


def _hits_live_files(target: str | None, place: str | None, mounts: list[str] | None, sifted: bool = False) -> bool:
    """Задевает ли стирание боевые файлы. Недоказуемая цель — задевает; в боевом контейнере свободен только /tmp."""
    if target is not None and place is None and not target.startswith("/") and mounts and all(isinstance(mount, _Mount) for mount in mounts):
        # Рабочий каталог образа не виден; каталог продукта монтируют обычно в него.
        return any(_erases_product_data(os.path.join(mount, target), mount, sifted) for mount in mounts)
    if target is None or place is None and not target.startswith("/"):
        return mounts is None or bool(mounts)
    path = os.path.normpath(os.path.join(place or "/", target))
    if mounts is None:
        return not any(_строго_внутри(path, root) for root in ("/tmp", "/var/tmp"))
    fixed = re.split(r"[*?\[{]", path)[0]
    folders = [mount for mount in mounts if isinstance(mount, _Mount)]
    whole = [os.path.normpath(mount) for mount in mounts if not isinstance(mount, _Mount)]
    return bool(whole) and "$" in path or any(_erases_product_data(path, mount, sifted) for mount in folders) or any(
        _внутри(path, mount) or _внутри(mount, path) or fixed != path and mount.startswith(fixed) for mount in whole)


def _wipes_rows(sql: str) -> bool:
    """TRUNCATE или DELETE, в чьём операторе нет WHERE. В строке для EXECUTE бывает команда, а при \\' и $$ конец
    строки по одиночным кавычкам не найти: там строки остаются."""
    sql = re.sub(r"^--[\w-]+=", "", sql)
    hidden = _SQL_COMMENT if re.search(r"\bexecute\b|\\'|\$\w*\\?\$", sql, re.IGNORECASE) else _SQL_COMMENT_OR_STRING
    sql = hidden.sub(" ", sql)
    return bool(_TRUNCATE_SQL.search(sql)) or any(
        not re.search(r"\bwhere\b", sql[found.end():].split(";")[0], re.IGNORECASE) for found in _DELETE_SQL.finditer(sql))


def _removed_by_list(cmd: str, compose_listed: bool, live: _Live) -> bool:
    """Снос по списку: все контейнеры машины (`docker ps -q`), `compose ps` боевого проекта или выборка с его именем."""
    # Слово без пробелов в кавычках — то же слово: -f "name=x".
    text = кавычки_погашены(re.sub(r"""(["'])([\w.^$/=-]+)\1""", r"\2", heredoc_вырезан(cmd)))
    chosen = _REMOVE_VERB.search(text) and _stopped_selection(text, "", _NAMED_SELECTION)
    known = live._replace(unread=set())         # слова трубы — не только имена: недоказанное здесь не судится
    if chosen and any(word in live.projects or _live_container(word, known) for word in re.findall(r"[\w.-]+", chosen[0])):
        return True
    # Фильтр docker ищет и часть имени: name=main_p выбирает pay_main_pg.
    names = live.containers | {f"{project}-{service}-1" for project in live.projects for service in live.services}
    if chosen and any(part in name if not start else name.startswith(part)
                      for start, part in re.findall(r"\bname=(\^?)/?([\w.-]+)", chosen[0]) for name in names):
        return True
    return bool(_stopped_selection(text, "", _EVERY_CONTAINER) or compose_listed and _REMOVE_VERB.search(text)
                and _stopped_selection(text, "", _COMPOSE_CONTAINERS))


_ENV_FILE_NAMED = re.compile(r"(?:^|[\s;&|(])(?:\.|source)\s+[\"']?([^\s;&|()\"'<>]+)|(?:\bcat|\b(?:grep|sed|awk)\b[^|;)]{0,300}?|<)\s*[\"']?([^\s;&|()\"'<>]*env[^\s;&|()\"'<>]*)")


def _project_of(path: str, place: str, live: _Live) -> dict[str, str]:
    """Чем файл .env называет проект compose; файл продукта не прочесть — именем живого проекта."""
    path = _реальный_путь(path, place)
    values = _dotenv(path) if "$" not in path else {}
    if values is None:
        hidden = _внутри(path, os.path.realpath(путь_продукта() or "/нет")) and os.path.lexists(path)
        return {"COMPOSE_PROJECT_NAME": min(live.projects)} if hidden else {}
    return {name: values[name] for name in _NAMES_PROJECT if values.get(name)}


def _live_damage(cmd: str, место: str | None, live: _Live) -> tuple[str, str] | None:
    """(действие, что теряется: контейнеры | файлы | строки) первого звена, которое бьёт по живому проекту."""
    exported = [value for value in _значения_в_команде(cmd, _звенья(cmd)).get("COMPOSE_PROJECT_NAME", []) if value]
    compose_listed, (given, values) = False, _compose_given(_plain_text(cmd))
    env_files = [found for pair in _ENV_FILE_NAMED.findall(cmd) for found in pair if found] if "compose" in cmd else []
    env_files += [found for value in values.get("COMPOSE_ENV_FILES", ()) for found in (value or "").split(",") if found]
    env_files = list(dict.fromkeys(_подставить(found, reading) for found in env_files for reading in _readings([found], values)))
    # Относительный файл ищется во всех каталогах команды: где его назвали, по тексту не различить.
    env_files = [os.path.join(where or "", found) for where in dict.fromkeys(here for *_, here, _, _ in _звенья_на_местах(cmd, место)) for found in env_files] if env_files else []
    for _, argv, env, place, substitutions in _both_readings(cmd, место):
        program = os.path.basename(argv[0]) if argv else ""
        # Снос томов уже рассудил volume_wipe_refusal: сюда он доходит только открытым кнопкой.
        if program not in ("docker", "docker-compose") or _wipes_volumes(argv):
            continue
        env = {"COMPOSE_PROJECT_NAME": exported[-1], **env} if exported else env
        place = place or МЕСТО_СЕССИИ or os.getcwd()
        options, words = _compose(argv) or ({}, [])
        files = [*env_files, *options.get("--env-file", []), *filter(None, env.get("COMPOSE_ENV_FILES", "").split(","))] if words else []
        read = [named for path in files if (named := _project_of(path, place, live))]
        envs = [env, *({**named, **env} for named in (*given, *read))] if words else [env]
        compose_listed |= words[:1] == ["ps"] and any(_проект_compose_боевой(
            options, {"env": known, "каталог": place}, live.projects, путь_продукта()) for known in envs)
        scene = _Scene(live.projects, live.containers | live.volumes, [], set(), {}, substitutions, {}, place, False, live, set(), given, values)
        for action, inner, mounts in (entry for known in envs for entry in _live_entries(argv, known, place, live, scene)):
            if inner is None:
                if argv[-1] == "--help" and "--" not in argv:
                    continue
                return action, "имя" if action == "docker rename" else "контейнеры"
            workdir = _flag_value(argv, "-w", "--workdir")
            for words, here, fed in _inner_links(shlex.join(inner), workdir, _fed_texts(cmd)):
                if any(_hits_live_files(target, here, mounts, _sifts_code_only(words)) for target in _erased(words)):
                    return action, "файлы"
                if mounts is None and os.path.basename(words[0]) in _SQL_CLIENTS and any(map(_wipes_rows, [*words[1:], *fed])):
                    return action, "строки"
    return ("снос по списку контейнеров", "контейнеры") if _removed_by_list(cmd, compose_listed, live) else None


_LIVE_REFUSALS = {
    "контейнеры": "сносит контейнеры живого проекта продукта — инвариант И-1: сервис ляжет, и поднять его некому.\n"
                  "Пересобрать и поднять проект — только ./scripts/deploy.sh (ворота, тег, автооткат).\n"
                  "Остановить и запустить без сноса (stop, start) можно свободно. Свой стенд называй\n"
                  "иначе (docker compose -p <имя>-stand …) — он этим правилом не задет. Перечитать настройки:\n"
                  "docker kill -s HUP <контейнер>. Список контейнеров сужай фильтром по своему имени.\n",
    "имя": "переименовывает контейнер живого проекта продукта — инвариант И-1: под новым именем его снос не узнать,\n"
           "а службы и выкат ищут прежнее.\n",
    "файлы": "стирает файлы живого проекта продукта, в его контейнере или томе, — инвариант И-1:\n"
             "там база и загрузки, отката из сессии нет. Свободно: удаление в /tmp контейнера,\n"
             "чтение и том, смонтированный только на чтение (:ro). Контейнер назови именем: по номеру, переменной\n"
             "или выборке не видно, чей он; выборка своего — --filter name=^<приставка своего>.\n",
    "строки": "стирает строки базы живого проекта продукта (TRUNCATE или DELETE без WHERE) — инвариант И-1:\n"
              "вернуть их можно только из копии. Назови строки: DELETE FROM … WHERE …\n"
              "Контейнер назови именем: по номеру, переменной или выборке не видно, чей он; выборка своего —\n"
              "--filter name=^<приставка своего>.\n",
}


def _guessed_note(cmd: str, место: str | None, live: _Live) -> str:
    """Дорога для своего стенда, если отказ держится лишь на файле compose, взятом по маске."""
    if not live.guessed or _live_damage(cmd, место, _live_project(masks=False)):
        return ""
    listed = ", ".join(sorted(live.guessed))
    if _compose_in(путь_продукта()):
        return (f"Живым сочтён и файл compose без своего имени проекта ({listed}): каким файлом выкат поднимает продукт, harness.conf\n"
                "не говорит. Если это файл твоего стенда, впиши в него первой строкой name: <имя стенда>, не имя продукта, —\n"
                "и его проект, контейнеры и база свободны. Файлу, которым поднят продукт, имени не меняй.\n")
    return (f"Живыми сочтены все файлы compose каталога продукта ({listed}): каким из них выкат поднимает продукт, harness.conf\n"
            "не говорит. Назови его в STACK_UP_CMD (docker compose -f <файл> up -d) — остальные станут свободны.\n")


def live_project_refusal(cmd: str, место: str | None = "") -> str | None:
    """Отказ команде docker, которая сносит контейнеры, файлы или строки базы боевого проекта, или None."""
    live = _live_project() if "docker" in cmd else None
    damage = _live_damage(cmd, место, live) if live and live.projects else None
    if not damage:
        return None
    action, loss = damage
    # Этот отказ встаёт раньше правила о выборке, а имя продукта, по которому она взята, называет оно.
    named = гашение_по_выборке(cmd) if action == "снос по списку контейнеров" else None
    return (f"«{action}» {_LIVE_REFUSALS[loss]}{named + chr(10) if named else ''}{_guessed_note(cmd, место, live)}{_unread_note(live)}"
            "Кнопки «Да» на эту команду нет: дверь удаления открывает только пути и тома.\n"
            "Если это правда нужно, команду выполняет сам владелец на сервере.")
