"""Часть scripts/hooks/guard_bash.py: код чужого языка, который команда отдаёт на исполнение, и снос образов выборкой (И-1).

Отдельно не импортируется: точка входа исполняет её в своём пространстве имён по кортежу PARTS.
Копии и секреты: язык не разбирается, в тексте ищутся слово стирания и защищённый путь. PROTECTED_PATHS и живая база:
проходит лишь код, о котором по белому списку видно, что он читает. Код в файле на диске не читается.
"""

_RUNS_CODE = re.compile(r"python[\d.]*|pypy[\d.]*|node|nodejs|deno|bun|perl|ruby|php|lua|Rscript|[gmn]?awk|g?make|n?vim?|ex|ed|emacs|expect|tclsh|osascript"
                        r"|sed|tar|git|npx|npm|pnpm|yarn|uvx?|poetry|pipenv|conda|direnv|nix-shell|crontab|groovy|jshell|swift|irb|ipython[\d.]*"
                        r"|tsx|ts-node|bunx|pipx|luajit|julia|elixir|pwsh|powershell|xonsh|nu|guile|scala|runghc|ghc|go|sqlite3|docker|podman")
_ERASES_IN_CODE = re.compile(
    r"\brmtree\b|\brm(?:dir)?Sync\b|\bRemove-Item\b|\bRemoveAll\b|\bremoveDirectory\w*|\bdelete-file\b|\bfile\s+delete\b|\bFile\.rm\w*|\bdelete\s+from\b|\brm(?:dir)?(?:Sync)?\s*\(|\bunlink(?:Sync)?\b|\brmdir\b|\brimraf\b|\bremove(?:dirs|Sync|_tree)?\s*\(|\bremove_(?:dir|entry|file)\w*|\bos\.remove\b"
    r"|\brename(?:s|Sync)?\s*\(|\bos\.replace\b|\bmove\s*\(|\btruncate(?:Sync)?\b|\bFile\.delete\b|\bFileUtils\.(?:rm|mv)\w*|\bDir\.(?:delete|rmdir)\b"
    r"|\b(?:DROP\s+(?:TABLE|DATABASE|SCHEMA)|TRUNCATE)\b|\bdelete\s*\(|(?<![\w-])(?:rm|shred|mv)[\"',\s]+(?:-|/|\$|\w+/)|(?<!\w)-delete\b|\bclean\s+-\w*f", re.IGNORECASE)
# У git и sed код несут лишь эти формы: в прочих слово стирания — текст сообщения или замены.
_RUNS_IN_ARGUMENT = {
    "git": re.compile(r"\balias\.|\bbisect\s+run\b|\brebase\b.*\s(?:-x|--exec)|\bsubmodule\b.*\bforeach\b|\bfilter-(?:branch|repo)\b|\bcore\.\w+=|\bexec-path\b", re.DOTALL),
    "sed": re.compile(r"(?:^|[\s\d;{$/])e\s|/[gpiI\d]*e(?:\s|;|$)", re.MULTILINE)}
# Комментарий на всю строку код не исполняет; у прочих языков такая строка остаётся кодом.
_COMMENT_LINE = {"#": re.compile(r"^[ \t]*#.*$", re.MULTILINE), "//": re.compile(r"^[ \t]*//.*$", re.MULTILINE)}
_COMMENTED_BY = ((re.compile(r"python[\d.]*|pypy[\d.]*|ipython[\d.]*|perl|ruby"), "#"), (re.compile(r"node|nodejs|deno|bun|tsx|ts-node"), "//"))
_CODE_AT_SIGHT = re.compile(rf"(?<![\w.-])(?:{_RUNS_CODE.pattern})(?![\w-])")
# Контейнеру код отдают после имени образа, а защищённый путь — томом. Без ключа за словом node это имя образа: rm за ним судят правила томов.
_RUNS_IN_ARGUMENT |= dict.fromkeys(("docker", "podman"), re.compile(rf"\brun\b.*\s(?:\S*/)?(?:{_RUNS_CODE.pattern})\s+-", re.DOTALL))
_CODE_PATH = re.compile(r"(?<![\w.$~-])/[\w.@+-]+(?:/[\w.@+-]+)*")


def _code_given(link: dict, argv: list[str], bodies: list[str], piped: str, cmd: str) -> str:
    """Текст, который программа исполнит: её доводы и вход, если сценария на диске она не названа; иначе пусто.

    `piped` — слова звеньев, чей вывод идёт программе трубой. Код из подстановки берётся всей командой: где он в ней, не разобрать."""
    program = os.path.basename(argv[0]) if argv else ""
    if not _RUNS_CODE.fullmatch(program) or program in _RUNS_IN_ARGUMENT and not _RUNS_IN_ARGUMENT[program].search(" ".join(argv[1:])):
        return ""
    fed = [link["строка_на_вход"] or "", *bodies, piped]
    # `python3 x.py <<E`: вход — данные сценария, а не код.
    script = next((word for word in argv[1:] if not word.startswith("-") or word == "-"), "-")
    takes_input = script == "-" or program.endswith("make") or program in ("docker", "podman") or any(re.fullmatch(r"-|/dev/stdin", word) for word in argv[1:])
    substituted = (argv[1:2] or ["-"])[0].startswith("-") and re.search(r"\$\(|`|<\(", cmd)
    code = "\n".join([*argv[1:], *(fed if takes_input else []), *([cmd] if substituted else [])])
    comment = next((mark for programs, mark in _COMMENTED_BY if programs.fullmatch(program)), None)
    return _COMMENT_LINE[comment].sub("", code) if comment else code


def _data_given(code: str, link: dict, env: dict, values: dict, piped: str) -> str:
    """Откуда код берёт путь, не называя его: приставка к вызову, переменная команды с именем из кода, вход."""
    named = [known or "" for name, all_known in values.items() if re.search(rf"\b{re.escape(name)}\b", code) for known in all_known]
    return "\n".join([*env.values(), *(_подставить(text, reading) for text in named for reading in _readings([text], values)[:20]),
                      link["строка_на_вход"] or "", piped])


def _bodies_of(cmd: str) -> list[tuple[str, str]]:
    """(программа, тело heredoc): тело читает последняя программа строки открытия, что исполняет код."""
    found = []
    for opening, body in _heredoc_разобран(cmd)[1]:
        for link in _звенья(opening):
            if link["argv"] and _RUNS_CODE.fullmatch(os.path.basename(link["argv"][0])):
                found.append((shlex.join(link["argv"]), body))
    return found


def _path_named(root: str, text: str) -> bool:
    """Стоит ли в тексте этот путь целиком: /var/lib/abcdef, /var/lib/abc-volume.img и /srv/x/var/lib/abc — не /var/lib/abc."""
    return root in text and bool(re.search(rf"(?:(?<![\w.@+-])|(?<=\\[nt])|(?<=\s-[A-Za-z])){re.escape(root)}(?![\w@+-]|\.\w)", text))


def _names_guarded(code: str, place: str | None, roots: list[str]) -> bool:
    """Назван ли в коде защищённый корень, место внутри него или над ним; изнутри корня — любое имя, сверху — путь до него."""
    if any(_внутри(place or "/", root) or _path_named(root, code) for root in roots):
        return True
    below = [os.path.relpath(root, place) for root in roots if place and _внутри(root, place)]
    # d["data"] — ключ словаря, а не каталог data.
    if any(re.search(rf"(?<!\[)[\"'/]{re.escape(way)}[\"'/]", code) for way in below):
        return True
    paths = {os.path.normpath(found) for found in _CODE_PATH.findall(code)}
    return any(_внутри(path, root) or path.count("/") > 1 and root.startswith(path + "/") for path in paths for root in roots)


def foreign_code_refusal(cmd: str, place: str | None = "") -> str | None:
    """Отказ коду чужого языка, который называет защищённый путь и умеет стирать, а о боевых данных — всякому, кроме читающего."""
    if not _CODE_AT_SIGHT.search(cmd):
        return None
    erases, live = _ERASES_IN_CODE.search(cmd), _live_data_roots()
    if not (erases or live or "docker" in cmd):
        return None
    roots, bodies = _защищённые_корни() if erases else [], _bodies_of(cmd)
    folder = путь_продукта().rstrip("/") if erases else ""
    roots += [os.path.join(folder, name) for name in ("data", "backups", "secrets")] if folder else []
    values, piped = _значения_в_команде(cmd, _with_remembered_place(cmd, _звенья(cmd), place)), []
    for link, argv, env, here, *_ in _звенья_на_местах(cmd, place):
        if not link["повтор"]:
            piped = [*piped, before] if _после_трубы(link["переход"]) else []
        before = _текст_печати(argv) if argv[:1] in (["echo"], ["printf"]) else "\n".join(argv)
        if argv and os.path.basename(argv[0]) == "xargs":          # код зовёт xargs, путь — слово со входа
            argv = argv[next((i for i, word in enumerate(argv) if _RUNS_CODE.fullmatch(os.path.basename(word))), 0):]
        own = [body for words, body in bodies if words == shlex.join(link["argv"])]
        read = [_подставить(body, reading) for body in own for reading in _readings([body], values)[:20]]
        code, fed = _code_given(link, argv, read, "\n".join(piped), cmd), "\n".join(piped)
        if erases and code and _ERASES_IN_CODE.search(code) and _names_guarded(f"{code}\n{_data_given(code, link, env, values, fed)}", here, roots):
            return _FOREIGN_REFUSAL.format(program=os.path.basename(argv[0]))
        if argv:
            texts = [link["строка_на_вход"]] if link["строка_на_вход"] else read or ([fed] if fed else [])
            given = _data_given("\n".join([*argv, *texts]), link, env, values, fed)
            if program := _writes_live_data(argv, texts, given, cmd, here, live):
                return _READ_ONLY_REFUSAL.format(program=program)
    return next(filter(None, (foreign_code_refusal(inner, where) for inner, where in _quoted_substitutions(cmd, place))), None)


def _quoted_substitutions(cmd: str, place: str | None) -> list[tuple[str, str | None]]:
    """(текст, каталог) подстановок в двойных кавычках: звеньев из них разбор команды не делает."""
    if not re.search(r"`|\$\(", cmd):
        return []
    code, spans = _без_комментариев(heredoc_вырезан(cmd)), []
    кавычки_погашены(code, spans)
    return [(code[start:end], _место_после(code[:start], place, подстановка=True)) for start, end in spans if end - start < len(cmd) and _CODE_AT_SIGHT.search(code, start, end)]


def _foreign_at_sight(text: str, places: list[str]) -> bool:
    """То же по словам, для суда по сроку: чей это код, не разбирается, годится любое названное место."""
    masks = [word for word in re.split(r"""[\s"'();]+""", text) if re.search(r"[*?\[{]", word)][:50]
    return bool(_CODE_AT_SIGHT.search(text) and _ERASES_IN_CODE.search(text)
                and any(_names_guarded(text, place, _защищённые_корни()) for place in places)
                or _CODE_AT_SIGHT.search(text) and (live := _live_data_roots()) and any(_names_live_data("\n".join([text, *_behind_masks(masks, place)]), place, live) for place in places))


_FOREIGN_REFUSAL = (
    "Код для {program} называет защищённый путь (данные, копии, секреты, PROTECTED_PATHS) и умеет стирать — инвариант И-1.\n"
    "Чужого языка сторож не разбирает: что именно сотрёт код, не видно. Читать эти пути кодом свободно — убери из него\n"
    "удаление и переименование. Своё временное стирай отдельной командой: rm -rf /tmp/<имя>. Данные — дверью удаления, по «Да» владельца.")


# ── Боевые данные: код проходит, только когда видно, что он читает ──────────

_READ_ONLY_REFUSAL = (
    "Код для {program} называет путь из PROTECTED_PATHS или живую базу, а из текста не видно, что он только читает, — инвариант И-1.\n"
    "Перечня записей сторож не ведёт: проходит код из знакомых слов чтения, любое незнакомое — отказ. Свободно в python:\n"
    "open(путь) без режима записи, read_text, listdir, stat, json.load, yaml.safe_load. Итог печатай, а в файл клади\n"
    "перенаправлением: python3 -c '…' > /tmp/<имя>. Сложный разбор — над копией файла: cp <файл> /tmp/<имя>.")


# Каталоги сборки: git их не знает, данные в них — лишь файлы баз.
_BUILT = frozenset("dist build out target coverage vendor tmp logs".split())
_NEVER_DATA = frozenset(".git node_modules venv .venv __pycache__".split())
_DATABASE_FILE = re.compile(r".*\.(?:db\d?|sqlite\d?|s3db|duckdb|rdb|aof|dump|mdb|ibd|img|qcow2)(?:-wal|-shm|-journal)?", re.IGNORECASE)
_DATABASE_MARKS = frozenset("PG_VERSION ibdata1 WiredTiger".split())          # лежат в корне каталога базы
_SOURCE_NAMES = r"pyi?|[mc]?jsx?|tsx?|vue|svelte|rb|erb|go|rs|java|kt|php|c|h|cc|cpp|cs|swift|scala|exs?|lua|p[lm]|sh"
_SOURCE_FILE = re.compile(rf".*\.(?:{_SOURCE_NAMES})")
_BESIDE_SOURCE = r"json|ya?ml|toml|md|html?|s?css|txt|cfg|ini"
_SOURCE_OR_BESIDE = re.compile(rf".*\.(?:{_SOURCE_NAMES}|{_BESIDE_SOURCE})")
_TEST_FILE = re.compile(r"(?:.*/)?(?:tests?|specs?|__tests__|fixtures?)/.*")
_SCAN_LIMIT = 20_000          # записей каталогов; дальше непросмотренный каталог — данные


def _index_names(index: bytes) -> list[bytes]:
    """Имена из оглавления git версий 2–4; чужой вид — ValueError или IndexError."""
    version, count, at, name, names = int.from_bytes(index[4:8], "big"), int.from_bytes(index[8:12], "big"), 12, b"", []
    if index[:4] != b"DIRC" or version not in (2, 3, 4):
        raise ValueError("не оглавление git")
    for _ in range(count):
        first = at + (64 if index[at + 60] & 0x40 else 62)
        if version == 4:          # имя записано отличием от прежнего: сколько знаков снять и что дописать
            cut = index[first] & 127
            while index[first] & 128:
                first += 1
                cut = (cut + 1 << 7) + (index[first] & 127)
            first += 1
        last = index.index(b"\0", first)
        name = name[:len(name) - cut] + index[first:last] if version == 4 else index[first:last]
        at = last + 1 if version == 4 else at + (last - at + 8 & ~7)
        names.append(name)
    return names


@functools.lru_cache(maxsize=None)
def _tracked(root: str) -> list[bytes] | None:
    """Имена, которые знает git, по порядку; None — это не каталог кода либо прочесть нечего."""
    try:
        place = os.path.join(root, ".git")
        if os.path.isfile(place):          # рабочее дерево, submodule: .git — файл со ссылкой
            with open(place, encoding="utf-8") as link:
                place = os.path.join(root, link.read().partition("gitdir:")[2].strip())
        with open(os.path.join(place, "index"), "rb") as index:
            names = sorted(_index_names(index.read()))
    except (OSError, ValueError, IndexError):
        return None
    # git init в каталоге данных кодом его не делает.
    return names if any(_SOURCE_FILE.fullmatch(os.fsdecode(name)) for name in names) else None


def _knows_folder(names: list[bytes], folder: str) -> bool:
    """Лежит ли в каталоге код. Где git знает одни .keep и .gitignore, — место под данные."""
    import bisect
    start = os.fsencode(folder) + b"/"
    inside = itertools.takewhile(lambda name: name.startswith(start), itertools.islice(names, bisect.bisect_left(names, start), None))
    return any(not name.rpartition(b"/")[2].startswith(b".") for name in inside)


def _new_code(folder: str) -> bool:
    """Каталог, которого git ещё не знает: одни исходники и их соседи — свежий модуль, иное — данные."""
    failed, names = [], []
    for _, folders, files in os.walk(folder, onerror=failed.append):
        folders[:] = [name for name in folders if name not in _NEVER_DATA]
        names += files
        if len(names) > 500:
            return False
    return not failed and all(map(_SOURCE_OR_BESIDE.fullmatch, names)) and any(map(_SOURCE_FILE.fullmatch, names))


def _data_inside(root: str, spoken: str, walked: set[str]) -> list[str]:
    """Корень с кодом под git: боевое в нём — data, базы и каталоги, которых git не знает. Прочий корень — боевой целиком.

    Просматривается лишь то, до чего дотянется код: каталог, чьё имя есть в `spoken`, и всё под обходимыми `walked`."""
    names = _tracked(root)
    if names is None:
        return [root]
    found, waiting, seen = [os.path.join(root, "data")], [root], 0
    for folder in waiting:          # список растёт по ходу: сперва верхние уровни
        try:
            entries = list(os.scandir(folder))
        except OSError:
            entries = None
        seen += len(entries or ())
        if entries is None or seen > _SCAN_LIMIT or any(entry.name in _DATABASE_MARKS for entry in entries):
            found.append(folder)
            continue
        for entry in entries:
            inner = entry.path[len(root) + 1:]
            if entry.name in _NEVER_DATA or entry.name not in spoken and not any(_внутри(entry.path, start) for start in walked):
                continue
            if not entry.is_dir(follow_symlinks=False):
                database = _DATABASE_FILE.fullmatch(entry.name) and not (_TEST_FILE.fullmatch(inner) and os.fsencode(inner) in names)
                if database or entry.is_symlink() and os.path.isdir(entry.path) and not _внутри(os.path.realpath(entry.path), root):
                    found.append(entry.path)
            elif entry.name in _BUILT or entry.name.startswith(".") or _knows_folder(names, inner):
                waiting.append(entry.path)
            elif os.path.exists(os.path.join(entry.path, ".git")):          # вложенный репозиторий, submodule
                found += _data_inside(entry.path, spoken, walked)
            elif not _new_code(entry.path):
                found.append(entry.path)
    return found


_WALKS = re.compile(r"\b(?:walk|rglob|i?glob|listdir|iterdir|scandir|readdir(?:Sync)?|opendir|each_child)\b|\bDir\s*\[|\*\*|(?<![\w.])find\s+[./~\"']")
_WALKS_HERE = re.compile(r"""(?<!split)\(\s*["'`]\./?["'`]|\bglob\.i?glob\(\s*["']\*|\b(?:listdir|scandir|Path|getcwd|cwd)\(\s*\)|(?<![\w.])find\s+\.(?![\w.])""")
_WALKS_SOURCE = re.compile(rf"""(?:\*|["'`\\])\.(?:\{{|(?:{_SOURCE_NAMES}|{_BESIDE_SOURCE})\b)""")


def _walked(text: str, place: str | None) -> set[str]:
    """Каталоги, которые код обходит, не назвав, что берёт лишь исходники."""
    if not _WALKS.search(text) or _WALKS_SOURCE.search(text):
        return set()
    return {*_paths_in_code(text)[2], *([place] if place and _WALKS_HERE.search(text) else [])} - {"/"}


def _live_data_roots() -> list[str]:
    """PROTECTED_PATHS и каталог данных продукта. Копии и секреты, названные и там, судятся прежним правилом: их считают кодом каждый день."""
    install, conf = read_conf(), read_conf(os.environ.get("HARNESS_CONF") or HARNESS_CONF_PATH)
    roots = door_subjects.protected_roots({**install, "SECRETS_DIR": "", "BACKUP_DIR": ""}, {"PROTECTED_PATHS": conf.get("PROTECTED_PATHS") or ""})[0]
    plain = [os.path.realpath(os.path.expanduser(path)) for path in (install.get("SECRETS_DIR"), install.get("BACKUP_DIR"), conf.get("BACKUP_DIR")) if path]
    product = (conf.get("PRODUCT_PATH") or "").strip().rstrip("/")
    roots = [root for root in roots if not any(_внутри(root, path) for path in plain)]
    return roots + ([os.path.join(product, "data")] if product else [])


@functools.lru_cache(maxsize=16)
def _paths_in_code(text: str) -> tuple[str, str, frozenset]:
    """(текст со склеенными строками, текст с путями из окружения вместо имён, пути в нём)."""
    joined = re.sub(r"""(["'])\s*[+.]?\s*["']""", "", text)
    named = [value for name, value in os.environ.items() if value.startswith("/") and name in text and re.search(rf"\b{re.escape(name)}\b", text)]
    text = "\n".join([text, *named, *([text.replace("~/", os.path.expanduser("~/"))] if "~/" in text else [])])
    paths = set(map(os.path.normpath, _CODE_PATH.findall(text)))
    # Корни — настоящие пути, а код мог назвать ссылку на них.
    return joined, text, frozenset(paths | (set(map(os.path.realpath, paths)) if len(paths) < 200 else set()))


def _part_named(part: str, text: str, first: bool) -> bool:
    """Стоит ли имя каталога в пути: `data/…` либо целое слово там, где из слов складывают путь. "data" само по себе — ключ или поле.

    `first` — имя отсчитывается от места запуска, и путь с него начинается: src/data и http://…/api/data лежат не там."""
    part = re.escape(part)
    lead = r"(?:(?:(?<!\[)[\"'`]|(?<!\S))/?|(?:[})]|%s|\$\w+)/)(?:\./)*" if first else r"(?:(?<!\[)[\"'/]|(?<!\S))"
    tail = r"(?:[\"'`}]/|[})]/|%s/)" if first else "/"
    return bool(re.search(rf"{lead}{part}/|\b(?:join|Path|PurePath|chdir|walk|scandir|listdir|glob|resolve|open\w*)\s*\([^()]*[\"']{part}[\"']|/\s*[\"']{part}[\"']|[\"']{part}[\"']\s*/|{tail}{part}[\"']", text))


def _part_inserted(part: str, start: str, text: str) -> bool:
    """Имя вписывают в путь отдельным словом: '/srv/{}/f'.format("base"), '/srv/' + d. Имя data без места под него — ключ."""
    if not start:          # путь от места запуска начинается с самой вставки: f"{r}/f", r + "/f"
        ends = r"""["'`]\$?\{[^{}]*\}/|\+\s*["']/"""
        return part not in door_subjects.PROTECTED_NAMES and bool(re.search(rf"(?<!\[)[\"']{re.escape(part)}[\"']", text) and re.search(ends, text))
    ends = r"/?[{%$]|/[\"']" + ("" if part in door_subjects.PROTECTED_NAMES else r"|[\"']")
    return bool(re.search(rf"(?<!\[)[\"']{re.escape(part)}[\"']", text) and re.search(rf"{re.escape(start)}(?:{ends})", text))


def _names_live_data(text: str, place: str | None, roots: list[str]) -> bool:
    """Назван ли корень целиком, по частям («/srv/ba» + "se") или относительным именем от места запуска и от названного каталога над ним."""
    joined, text, paths = _paths_in_code(text)
    climbing = {os.path.normpath(os.path.join(place or "/", word)) for word in re.findall(r"[\w.@+/-]+", text) if "../" in word} if "../" in text else set()
    if any(_внутри(place or "/", root) or _path_named(root, text) or _path_named(root, joined) or any(_внутри(path, root) for path in (*paths, *climbing)) for root in roots):
        return True
    return any(all(_part_named(part, text, not at) or start in paths and _part_inserted(part, start, text) or not at and start == place and _part_inserted(part, "", text) for at, part in enumerate(os.path.relpath(root, start).split("/")))
               for root in roots for start in {*paths, place or "/"} - {"/"} if _внутри(root, start))


# ── Какой код отдан программе ───────────────────────────────────────────────

_PYTHON = re.compile(r"python[\d.]*|pypy[\d.]*|ipython[\d.]*")
_NODE = re.compile(r"node|nodejs|deno|bun|bunx|tsx|ts-node")
_AWK = re.compile(r"[gmn]?awk")
_CODE_KEY = re.compile(r"-[A-Za-z0-9]*[ceE]|--(?:eval|command|execute)(?:=.*)?", re.DOTALL)
_OWN_CODE_KEY = {"node": re.compile(r"-[ip]*[ep]|--(?:eval|print)(?:=.*)?", re.DOTALL), "php": re.compile(r"-[rBRE]|--(?:run|process-\w+)(?:=.*)?", re.DOTALL)}
_PYTHON_KEYS = re.compile(r"-(?P<plain>[bBdEhiIOPqRsSuvVx]*)(?P<last>[cmWX]?)(?P<rest>.*)", re.DOTALL)
# Запускают другую программу: код — у исполнителя среди их слов.
_CARRIES_RUNNER = frozenset("docker podman nerdctl find fd fdfind xargs parallel uv uvx poetry pipenv conda direnv nix-shell npx pnpm yarn pipx npm watch entr".split())
_RUNS_SHELL = {
    "git": re.compile(r"\s-c\s*alias\.|\sbisect\s+run\s|\srebase\b.*\s(?:-x|--exec)|\ssubmodule\b.*\sforeach\s|\sfilter-(?:branch|repo)\s", re.DOTALL),
    "sed": _RUNS_IN_ARGUMENT["sed"], "tar": re.compile(r"\s--(?:checkpoint-action|to-command)")}


def _python_code(words: list[str], fed: str) -> str | None:
    """Код из -c или со входа; у сценария на диске и у -m кода в команде нет."""
    words = iter(words)
    for word in words:
        if word in ("-", "/dev/stdin"):
            return fed
        keys = _PYTHON_KEYS.fullmatch(word)
        if not keys or word.startswith("--"):
            if word.startswith("--"):
                continue
            return None
        if keys["last"] == "c":
            return keys["rest"] or next(words, "")
        if keys["last"] == "m":
            return None
        if keys["last"] and not keys["rest"]:
            next(words, None)
    return fed


def _given_code(argv: list[str], fed: str) -> tuple[str, str] | None:
    """(программа, код), если команда несёт код сама; None — код лежит в файле на диске либо его нет."""
    program, words = os.path.basename(argv[0]), argv[1:]
    if program in _RUNS_SHELL:
        return (program, "") if _RUNS_SHELL[program].search(" " + " ".join(words) + " ") else None
    if program in _CARRIES_RUNNER:
        inner = (_given_code(argv[at:], fed) for at in range(1, len(argv)) if _RUNS_CODE.fullmatch(os.path.basename(argv[at])) and os.path.basename(argv[at]) not in _CARRIES_RUNNER)
        return next(filter(None, inner), None)
    if not _RUNS_CODE.fullmatch(program):
        return None
    if _PYTHON.fullmatch(program):
        code = _python_code(words, fed)
        return (program, code) if code else None
    if _AWK.fullmatch(program):
        if any(re.match(r"-f|--file", word) for word in words):          # -f - : программа приходит входом
            return (program, shlex.join([*words, fed])) if re.search(r"(?:-f|--file)[= ]?(?:-|/dev/stdin)(?: |$)", " ".join(words)) else None
        return program, shlex.join(words)
    if program == "sqlite3":
        words = [word for before, word in zip(["", *words], words) if before not in ("-separator", "-newline", "-nullvalue")]
        return program, "\n".join([*_не_флаги(words)[1:], fed])
    if program == "deno" and words[:1] == ["eval"]:
        return program, "\n".join(words[1:])
    key = _OWN_CODE_KEY.get("node" if _NODE.fullmatch(program) else program, _CODE_KEY)
    keyed = next((at for at, word in enumerate(words) if key.fullmatch(word)), None)
    script = next((at for at, word in enumerate(words) if not word.startswith("-")), None)
    # node -r x.js -e, ruby -r fileutils -e: первое слово без дефиса — значение ключа, а не сценарий.
    if keyed is not None and (script is None or keyed < script or script and words[script - 1].startswith("-") or program in ("vim", "nvim", "vi", "ex", "emacs")):
        # Ключей с кодом бывает несколько: node исполнит последний, php -R … -E — оба.
        return program, "\n".join(word.partition("=")[2] or "".join(words[at + 1:at + 2]) for at, word in enumerate(words) if at >= keyed and key.fullmatch(word))
    takes_input = script is None or program in ("ed", "ex") or "-" in words or "/dev/stdin" in words
    return (program, fed) if fed and takes_input else None


# ── Белые списки чтения ─────────────────────────────────────────────────────

_PYTHON_MODULES = frozenset(
    "os os.path sys json re pathlib collections datetime time math statistics itertools functools csv hashlib stat glob fnmatch textwrap string struct "
    "base64 binascii yaml gzip bz2 lzma operator typing difflib io codecs decimal random shlex html unicodedata tomllib configparser zoneinfo pprint heapq "
    "bisect argparse shutil contextlib dataclasses enum urllib.parse __future__".split())
# Имена после точки и в `from … import`: чего здесь нет, то не чтение. open, replace, copy и write судятся по доводам.
_PYTHON_WORDS = frozenset(
    "path environ getenv getcwd listdir walk scandir stat lstat fstat statvfs read readlink access close sep linesep O_RDONLY R_OK getpid getuid fspath "
    "exists isfile isdir islink join basename dirname splitext split relpath abspath realpath normpath expanduser expandvars getsize getmtime getctime commonpath "
    "Path PurePath PosixPath home cwd iterdir glob iglob rglob suffix suffixes stem name parent parents parts is_file is_dir is_symlink resolve absolute relative_to "
    "is_relative_to with_suffix with_name as_posix read_text read_bytes readline readlines st_size st_mtime st_ctime st_mode st_uid st_gid st_ino st_nlink "
    "S_ISDIR S_ISREG S_IMODE filemode owner group "
    "argv stdin stdout stderr exit buffer version version_info maxsize flush isatty reconfigure "
    "load loads dump dumps safe_load safe_load_all safe_dump SafeLoader CSafeLoader JSONDecodeError YAMLError "
    "append extend insert get items keys values setdefault update pop popitem popleft appendleft sort reverse index count add discard union intersection difference "
    "issubset issuperset symmetric_difference clear rsplit splitlines strip lstrip rstrip startswith endswith lower upper title capitalize casefold format format_map "
    "encode decode hexdigest digest zfill ljust rjust center find rfind rindex partition rpartition isdigit isalpha isalnum isspace isupper islower isidentifier "
    "removeprefix removesuffix translate maketrans expandtabs hex fromhex to_bytes from_bytes bit_length "
    "compile match search findall finditer fullmatch sub subn escape groups groupdict start end span lastgroup pattern "
    "I IGNORECASE M MULTILINE S DOTALL X VERBOSE A ASCII "
    "Counter defaultdict OrderedDict deque namedtuple ChainMap most_common elements total subtract "
    "datetime date timedelta timezone now utcnow today fromtimestamp utcfromtimestamp timestamp strftime strptime isoformat fromisoformat astimezone total_seconds "
    "days seconds microseconds utc year month day hour minute second weekday isoweekday tzinfo ZoneInfo time sleep monotonic perf_counter localtime gmtime mktime ctime "
    "sqrt ceil floor log log2 log10 exp pow fsum prod isclose isnan inf nan pi mean median mode stdev pstdev quantiles "
    "chain islice groupby product permutations combinations accumulate takewhile dropwhile zip_longest repeat from_iterable starmap tee pairwise batched "
    "partial reduce lru_cache cache wraps cached_property itemgetter reader DictReader writer DictWriter writerow writerows writeheader fieldnames "
    "md5 sha1 sha224 sha256 sha512 blake2b new file_digest fnmatch fnmatchcase filter dedent indent shorten wrap fill unpack unpack_from pack calcsize iter_unpack "
    "b64encode b64decode urlsafe_b64decode hexlify unhexlify decompress StringIO BytesIO TextIOWrapper getvalue seek tell "
    "Any Dict List Optional Tuple Set Union Iterable Iterator NamedTuple unified_diff ndiff SequenceMatcher ratio get_close_matches "
    "Decimal quantize seed choice sample shuffle randint random quote unescape normalize category ascii_letters digits ascii_lowercase punctuation "
    "ConfigParser read_string sections options has_option pprint pformat nlargest nsmallest heappush heappop heapify bisect_left bisect_right "
    "suppress dataclass field asdict Enum annotations urlparse urlsplit parse_qs unquote netloc query parse lineno args msg real imag ArgumentParser add_argument parse_args disk_usage free used f_bavail f_bfree f_blocks f_frsize f_bsize f_files f_ffree __name__".split())
_PYTHON_UNSAFE = frozenset("eval exec compile __import__ getattr setattr delattr globals locals vars breakpoint open".split())
_READ_MODE = re.compile(r"r[bt]?|[bt]?r")


def _python_opens_to_read(call, module: str | None, bare: bool) -> bool:
    """open(путь), open(путь, "r"), Path(…).open(), os.open(путь, os.O_RDONLY): режим — литерал чтения либо не назван."""
    import ast
    if any(isinstance(arg, ast.Starred) for arg in call.args) or any(key.arg not in ("file", "mode", "encoding", "errors", "newline", "buffering") for key in call.keywords):
        return False
    modes = [*call.args[1 if bare or module else 0:][:1], *(key.value for key in call.keywords if key.arg == "mode")]
    if module == "os":
        return len(modes) == 1 and isinstance(modes[0], ast.Attribute) and modes[0].attr == "O_RDONLY" and not call.keywords
    return all(isinstance(mode, ast.Constant) and _READ_MODE.fullmatch(str(mode.value)) for mode in modes)


def _replaces_in_value(call, loose: bool) -> bool:
    """Замена в строке или дате, а не перенос файла: у Path довод один, у строки два или три, у даты — свои ключи."""
    import ast
    fields = {"year", "month", "day", "hour", "minute", "second", "microsecond", "tzinfo", "fold"}
    return not loose and not any(isinstance(arg, ast.Starred) for arg in call.args) and (
        len(call.args) in (2, 3) and not call.keywords or not call.args and all(key.arg in fields for key in call.keywords))


def _own_fields(nodes: list) -> set[str]:
    """Поля и методы классов самого кода: self.a = …, def a(self). Имя, которое есть у файла, пути или модуля, своим не считается."""
    import ast
    import io
    import types
    named = {node.attr for node in nodes if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store) and getattr(node.value, "id", "") == "self"}
    named |= {part.name for node in nodes if isinstance(node, ast.ClassDef) for part in node.body if isinstance(part, ast.FunctionDef)}
    known = (pathlib.Path, io.TextIOWrapper, io.BufferedRandom, io.FileIO, types.FunctionType, types.ModuleType, type, os, sys)
    return {name for name in named if not name.startswith("__") and name not in sys.modules and not any(hasattr(owner, name) for owner in known)}


def _python_only_reads(code: str) -> bool:
    """Все модули, имена после точки и встроенные функции — из белого списка; не разобрался — нет."""
    import ast
    import warnings
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            nodes = list(ast.walk(ast.parse(code)))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    modules, called, owners, classes = {}, {}, set(), {"Path", "PurePath", "PosixPath"}
    for node in nodes:
        if isinstance(node, ast.Import):
            if any(alias.name not in _PYTHON_MODULES for alias in node.names):
                return False
            modules |= {alias.asname or alias.name.split(".")[0]: alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            if node.level or node.module not in _PYTHON_MODULES or any(alias.name not in _PYTHON_WORDS for alias in node.names):
                return False
            classes |= {alias.asname for alias in node.names if alias.asname and alias.name in classes}
        elif isinstance(node, ast.Call):
            called[id(node.func)] = node
        elif isinstance(node, ast.Attribute):
            owners.add(id(node.value))
        elif isinstance(node, ast.MatchClass) and not _PYTHON_WORDS.issuperset(node.kwd_attrs):          # case Path(unlink=u): u()
            return False
    # Имя модуля занято своим либо в модуль что-то вписано: os.O_RDONLY = 577.
    if any(isinstance(node, ast.Attribute) and node.attr == "O_RDONLY" and modules.get(getattr(node.value, "id", None)) != "os" or getattr(node, "name", None) in modules and not isinstance(node, ast.alias) or isinstance(node, ast.arg) and node.arg in modules
           or isinstance(getattr(node, "ctx", None), ast.Store) and getattr(node.value if isinstance(node, ast.Attribute) else node, "id", None) in modules for node in nodes):
        return False
    # Path.replace(откуда, куда) — перенос, а не замена в строке: класс вне вызова рядом с replace не проходит.
    spoken = {id(node.annotation) for node in nodes if isinstance(node, (ast.arg, ast.AnnAssign)) and node.annotation} | {id(node.returns) for node in nodes if isinstance(node, ast.FunctionDef) and node.returns}
    loose = any((isinstance(node, ast.Name) and node.id in classes | {"type"} or isinstance(node, ast.Attribute) and node.attr in classes) and id(node) not in spoken
                and (id(node) not in called or getattr(node, "id", "") == "type") for node in nodes)
    own = _own_fields(nodes)
    for node in nodes:
        if isinstance(node, ast.Name):
            if node.id in modules and id(node) not in owners or node.id.startswith("__") and node.id not in ("__name__", "__file__"):
                return False
            if node.id in _PYTHON_UNSAFE and not (node.id == "open" and id(node) in called and _python_opens_to_read(called[id(node)], None, True)):
                return False
        elif isinstance(node, ast.Attribute) and node.attr not in _PYTHON_WORDS and (node.attr not in own or getattr(node.value, "id", None) in modules):
            call, module = called.get(id(node)), modules.get(node.value.id) if isinstance(node.value, ast.Name) else None
            if not (call and (
                    node.attr == "open" and _python_opens_to_read(call, module, False)
                    or node.attr == "replace" and not module and _replaces_in_value(call, loose)
                    or node.attr == "copy" and not module and not call.args
                    or node.attr == "write" and isinstance(node.value, ast.Attribute) and node.value.attr in ("stdout", "stderr", "buffer"))):
                return False
    return True


def _shell_unescaped(code: str) -> str:
    """Код из двойных кавычек оболочки: \\$x и \\` в нём — это $x и `. Есть они и без черты — кавычки были одинарные."""
    code = code if re.search(r"(?<!\\)`", code) else code.replace("\\`", "`")
    return code if re.search(r"(?<!\\)\$[\w{]", code) else code.replace("\\$", "$")


def _unpaired(bare: str) -> bool:
    """Осталась ли кавычка без пары: границы строк угаданы неверно, и в «строке» мог спрятаться код."""
    return bool(re.search(r"[\"'`]", bare.replace('""', "")))


# Строка, комментарий и регулярка — одним проходом: кавычка в /"/ строки не открывает, а 4 / 2 — деление.
_AWK_TOKENS = re.compile(r'''"(?:\\.|[^"\\\n])*"|(?:(?<=[\s;{}])|^)\#[^\n]*|(?:(?<=[(,!~&|{};=?:\n])|(?<=\bprint)|(?<=\breturn)|^)[ \t]*/(?:\\.|\[\]?[^\]\n]*\]|[^/\\\n])+/''')


def _awk_only_reads(code: str) -> bool:
    """Язык закрытый: пишут в нём перенаправление печати, труба, system и ключи самой программы."""
    words = shlex.split(code)
    if any(re.match(r"-[iodplDE]|--(?!field-separator|assign|posix|re-interval|version|help)", word) for word in words):
        return False
    # Значения -F и -v — данные, а не код: в них бывает и одна кавычка.
    words = [word for before, word in zip(["", *words], words) if before not in ("-F", "-v") and not re.match("-[Fv]", word)]
    code = _AWK_TOKENS.sub(' "" ', re.sub(r'>>?\s*"/dev/std(?:out|err)"', "", "\n".join(words)))
    if _unpaired(code) or re.search(r"(?<!\|)\|(?!\|)|\b(?:system|close|getline|fflush)\b|@", code):
        return False
    code, before = re.sub(r"(,|&&|\|\||\\)[ \t]*\n", r"\1 ", code), None
    while code != before:          # в скобках «больше» — сравнение
        code, before = re.sub(r"\([^()]*\)", " ", code), code
    return not re.search(r"\bprintf?\b[^;}\n]*>", code)


# Со значением pragma пишет; скобки со значением у этих имён — таблица или предел вывода.
_SQL_READS_PRAGMA = re.compile(r"\s*pragma\s+(?:(?:table_x?info|index_(?:x?info|list)|foreign_key_(?:list|check)|integrity_check|quick_check)\s*(?:\([^()=]*\))?"
                               r"|(?:page_count|page_size|freelist_count|user_version|schema_version|journal_mode|encoding|database_list|table_list))\s*", re.IGNORECASE)


_SQL_COPIES_OUT = re.compile(r"""^\s*\.(?:backup|save)\s+(?:main\s+)?(["']?)(/[\w.@+/-]+)\1\s*$""", re.MULTILINE)


def _sql_only_reads(code: str) -> bool:
    # Копия базы в сторону — чтение; копия поверх боевых данных — нет.
    code = _SQL_COPIES_OUT.sub(lambda found: found[0] if _names_live_data(found[2], "/", _live_data_roots()) else "select 1", code)
    lines = [line for line in re.split(r";|\n", re.sub(r"'(?:[^']|'')*'", "''", code)) if line.strip()]
    calls = re.search(r"\b(?:writefile|edit|load_extension|into|insert|update|delete|replace\s+into)\b", code, re.IGNORECASE)
    asked, lines = bool(lines), [line for line in lines if not _SQL_READS_PRAGMA.fullmatch(line)]
    return not calls and asked and (not lines or bool(re.match(r"\s*(?:select|explain|with|\.(?:tables|schema|headers?|mode|indexes|dbinfo|databases|dump))\b", lines[0], re.IGNORECASE))) and all(
        not re.match(r"\s*\.(?!tables|schema|header|mode|indexes|dbinfo|databases|dump)", line) and not re.match(r"\s*(?:pragma|attach|vacuum|drop|create|alter|reindex)\b", line, re.IGNORECASE)
        for line in lines)


_NODE_WORDS = frozenset(
    "const let var function return if else for of in while do break continue new typeof instanceof try catch finally throw async await true false null undefined switch "
    "case default void fs path os process require promises console log error table readFileSync readdirSync statSync lstatSync existsSync readFile readdir stat lstat "
    "createReadStream then JSON parse stringify Object keys values entries fromEntries Array isArray from map filter forEach reduce some every find findIndex includes "
    "indexOf slice splice concat join split sort reverse push pop shift unshift length size has get add set toString trim replace replaceAll match matchAll test startsWith "
    "endsWith padStart padEnd toFixed toLowerCase toUpperCase Number String Boolean parseInt parseFloat Math max min round floor ceil abs Date now toISOString getTime "
    "isFile isDirectory isSymbolicLink mtime mtimeMs name Map Set Error message resolve dirname basename extname Infinity NaN argv env stdin stdout exit cwd version on setEncoding".split())
_NODE_TOKENS = re.compile(
    r"(?P<gone>//[^\n]*|/\*.*?\*/)|(?P<text>'(?:\\.|[^'\\\n])*'|\"(?:\\.|[^\"\\\n])*\")|`(?P<template>(?:\\.|[^`\\])*)`"
    r"|(?:(?<=[(,=:\[!&|?{;>])|(?<=\breturn))\s*(?P<regex>/(?![/*])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+/[a-z]*)", re.DOTALL)
_NODE_MODULE = re.compile(r"\brequire\s*\(\s*([\"'])(?:node:)?(?:fs|fs/promises|path|os)\1\s*\)")


# const fs = require("fs"), path = require("path"): модуль получает имя, и дальше следят за именем.
_NODE_NAMED = r'(?:\w+|\{[^{}]*\})\s*=\s*require\s*\(\s*""\s*\)\s*'
_NODE_NAMES_MODULES = re.compile(rf"\b(?:const|let|var)\s+{_NODE_NAMED}(?:,\s*{_NODE_NAMED})*(?=[;\n]|$)")
_NODE_LOADS = re.compile(r"-r(?:[./].*)?|--(?:require|import|loader|experimental-loader)(?:=.*)?", re.DOTALL)
_NODE_OPENS = frozenset({"readFileSync", "readFile", "createReadStream"})


def _node_opens_to_read(bare: str, names: set[str]) -> bool:
    """Открывающий вызов назван прямо, а его второй довод — кодировка или обработчик: в ином бывает flag."""
    for call in re.finditer(rf"(?<![\w$])(?:{'|'.join(names)})\b\s*(\(?)", bare):
        if not call[1]:
            if bare[:call.start()].rstrip().endswith(".") or not re.match(r"[,:}]", bare[call.end():]):
                return False
            continue
        depth, args = 0, [""]
        for sign in bare[call.end():]:
            if sign in ")]}" and not depth:
                break
            depth += (sign in "([{") - (sign in ")]}")
            args = [*args, ""] if sign == "," and not depth else [*args[:-1], args[-1] + sign]
        if args[0].strip().startswith("...") or any(arg.strip() and not re.match(r'\s*(?:""\s*$|null\s*$|\{\s*encoding\s*:\s*""\s*\}\s*$|(?:async\s+)?(?:\([^()]*\)|\w+)\s*=>|(?:async\s+)?function\b)', arg) for arg in args[1:]):
            return False
    return True


def _node_words_known(bare: str, modules: set[str], bound: set[str]) -> bool:
    """Каждое слово — из списка чтения либо своё имя; поле данных (d.items) вправе зваться как угодно, пока его не зовут."""
    bare = re.sub(r'\brequire\s*\(\s*""\s*\)', "fs", bare)
    for found in re.finditer(r"(\.\s*)?(?<![\w$])([A-Za-z_$][\w$]*)(\s*(?:\?\.\s*)?[(`])?", bare):
        dot, word, call = found.groups()
        owner = re.search(r"([\w$]*)[\s?]*$", bare[max(0, found.start() - 60):found.start()])[1]
        field = dot and not call and owner not in modules | {"promises"} and word not in ("constructor", "prototype", "__proto__")
        if word not in _NODE_WORDS and not field and (dot or word not in bound):
            return False
    return True


# Шаблон после имени или скобки — вызов: F`код`.
_NODE_TAGGED = re.compile(r"(?:(?<![\w$])(?!(?:return|case|typeof|of|in|await|throw|else|default)\b)[\w$]+|[)\]`])\s*``")


def _node_blanked(code: str) -> str:
    """Код без комментариев; строка и регулярка — "", шаблон — `` и код его вставок."""
    def one(found: re.Match) -> str:
        if found["gone"]:
            return " "
        if found["template"] is None:
            return '"" '
        return "``" + " ".join(map(_node_blanked, re.findall(r"\$\{([^}]*)\}", found["template"]))) + " "

    return _NODE_TOKENS.sub(one, code)


def _node_only_reads(code: str) -> bool:
    code = _shell_unescaped(code)
    code = re.sub(r"\brequire\s*\(\s*([\"'])[^\"'\n]*\.json\1\s*\)", "JSON.parse(0)", code)          # данные, а не модуль
    if re.search(r"\bflags?\b", code) or len(re.findall(r"\brequire\b", code)) != len(_NODE_MODULE.findall(code)):
        return False
    bare = _node_blanked(code)
    if _NODE_TAGGED.search(bare) or _unpaired(bare := bare.replace("``", '""')):
        return False
    modules = {"fs", "path", "os", "process", *re.findall(r"(\w+)\s*=\s*require\b(?!\s*\([^)]*\)\s*\.)", bare)}
    # Модуль целиком не передают и по вычисленному имени не зовут: g = fs, fs[k].
    if re.search(rf"(?<![.\w])(?:{'|'.join(modules)})\b(?!\s*(?:\?\.|\.)\s*\w|\s*=\s*require\b)|require\s*\([^)]*\)\s*\[|\]\s*\(", bare):
        return False
    # Модуль без имени отдают целиком: Object.values(require("fs")), Object.values(fs.promises).
    if re.search(r'\brequire\s*\(\s*""\s*\)(?!\s*\.\s*\w)', _NODE_NAMES_MODULES.sub(" ", bare)) or re.search(r"\bpromises\b(?!\s*\.\s*\w)", bare):
        return False
    pulled = re.findall(r"\{([^{}]*)\}\s*=(?![=>])", bare)
    renamed = {new: old for part in pulled for old, new in re.findall(r"(\w+)\s*:\s*(\w+)", part)}
    if any("[" in part for part in pulled) or not _node_opens_to_read(bare, _NODE_OPENS | {new for new, old in renamed.items() if old in _NODE_OPENS}):
        return False
    bound = set(re.findall(r"\b(?:const|let|var|function)\s+(\w+)|(\w+)\s*=>|\bcatch\s*\((\w+)\)|(?<![.\w])(\w+)\s*=(?![=>])", bare))
    bound = {name for names in bound for name in names} | {name for part in re.findall(r"\(([\w\s,\[\]{}]*)\)\s*(?:=>|\{)|\b(?:const|let|var)\s*\[([^\]]*)\]", bare) for name in re.findall(r"\w+", " ".join(part))}
    if any(name not in _NODE_WORDS for part in pulled for name in re.findall(r"(?:^|,)\s*(\w+)", part)):
        return False
    # Значение, взятое по вычисленному имени, — чужая функция: зовут лишь свои и взятые из модуля по имени.
    known = {*renamed, *(name for part in pulled for name in re.findall(r"\w+", part)), *re.findall(r"\bfunction\s+(\w+)", bare)}
    known |= set(re.findall(r"(\w+)\s*=\s*(?:async\s*)?(?:function\b|\([^()]*\)\s*=>|\w+\s*=>)", bare))
    if any(name in bound - known for name in re.findall(r"(?<![.\w$])(\w+)\s*\(", bare)):
        return False
    bound |= set(renamed)
    bare = re.sub(r"\bstdout\s*\.\s*write\b", "stdout", re.sub(r"([{,]\s*)[A-Za-z_]\w*\s*:(?!:)", r"\1", bare))
    return _node_words_known(bare, modules, bound)


_PERL_WORDS = frozenset(
    "my our local use strict warnings utf8 print printf say if elsif else unless while until for foreach next last return and or not eq ne lt gt le ge cmp x undef defined "
    "length substr index rindex split join map grep sort reverse keys values each exists push pop shift unshift scalar sprintf lc uc lcfirst ucfirst chomp chop int abs hex oct "
    "ord chr close eof readline opendir readdir closedir stat lstat localtime gmtime time exit die warn STDIN STDOUT STDERR ARGV ENV BEGIN END F FH e f d s z r l".split())
_PHP_WORDS = frozenset(
    "php echo print print_r var_dump json_decode json_encode file_get_contents file is_file is_dir file_exists filesize filemtime scandir glob count strlen foreach as if else "
    "elseif while for return array true false null isset empty exit die fgets fgetcsv feof fclose fread explode implode substr str_replace strpos trim preg_match preg_match_all "
    "preg_split array_keys array_values array_sum array_slice array_unique in_array sort ksort basename dirname date time number_format PHP_EOL".split())
_QUOTED = r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\""
_SIGIL_TOKENS = {
    "php": re.compile(rf"{_QUOTED}|(?:(?<=[\s(;{{])|^)#[^\n]*|//[^\n]*|/\*.*?\*/", re.DOTALL),
    "perl": re.compile(rf"{_QUOTED}|(?:(?<=[\s(;{{])|^)#[^\n]*|(?<![\w$])(?:s|tr|y)/(?:\\.|[^/\\\n])*/(?:\\.|[^/\\\n])*/[gimsxr]*(?!\w)"
                       r"|(?:(?<=[(;~&|{!])|(?<=\bif)|(?<=\bunless)|(?<=\bsplit)|(?<=\bgrep)|(?<=\band)|(?<=\bor)|^)\s*m?/(?:\\.|[^/\\\n])*/[gimsx]*", re.DOTALL)}
_PERL_RUNS_REPLACEMENT = re.compile(r"(?<![\w$@%/])s/(?:\\.|[^/\\\n])*/(?:\\.|[^/\\\n])*/[a-z]*e")          # с ключом e замена — код
_READS_BY_OPEN = {"perl": re.compile(r"\bopen\s*\(?\s*(?:my\s+)?\$?\w+\s*,\s*([\"'])<(?::[\w():-]*)?\1\s*,"), "php": re.compile(r"\bfopen\s*\([^,()]*,\s*([\"'])rb?\1\s*\)")}


def _sigils_only_read(program: str, code: str) -> bool:
    """perl и php: переменные помечены знаком, поэтому всякое иное слово обязано быть из белого списка."""
    words, opener = (_PERL_WORDS, "open") if program == "perl" else (_PHP_WORDS, "fopen")
    code = _shell_unescaped(code)
    # Вызов из строки, по имени в переменной и оболочка в обратных кавычках.
    if re.search(r"`|@\{|\$\{|&\s*[\$\w{]|->\s*\$|\$\w+\s*\(|\{\\?\$[^}]*\(", code.replace("&&", "")) or (
            len(re.findall(rf"\b{opener}\b", code)) != len(_READS_BY_OPEN[program].findall(code))):
        return False
    bare = _SIGIL_TOKENS[program].sub(' "" ', code)
    if _unpaired(bare) or program == "perl" and _PERL_RUNS_REPLACEMENT.search(code):
        return False
    bare = re.sub(rf"\b{opener}\b", " ", bare)
    bare = re.sub(r"(\$\w+(?:->)?(?:[\[{][^\[\]{}()]*[\]}])*)", " ", bare)
    return all(word in words for word in re.findall(r"(?<![\w$@%])[A-Za-z_]\w*", bare))


def _perl_code(words: list[str]) -> str | None:
    """Код из -e; ключ правки на месте, модуль и включение файла — не чтение: None."""
    words, code = iter(words), []
    for word in words:
        if not re.match(r"-\w", word):
            break
        keys = re.fullmatch(r"-(?:[nplaswWtT]|0[0-7xXa-fA-F]*|C\d*)*(?:([eE])|F(.*))?", word, re.DOTALL)
        if not keys:
            return None
        if keys[1]:
            code.append(next(words, ""))
    return "\n".join(code)


def _only_reads(program: str, code: str, argv: list[str]) -> bool:
    """Видно ли из кода, что он лишь читает; языка без белого списка — не видно."""
    if _PYTHON.fullmatch(program):
        return _python_only_reads(code)
    if _AWK.fullmatch(program):
        return _awk_only_reads(code)
    if _NODE.fullmatch(program):
        return not any(_NODE_LOADS.fullmatch(word) for word in argv[1:]) and _node_only_reads(code)
    if program == "perl":
        at = next(at for at, word in enumerate(argv) if os.path.basename(word) == "perl")
        code = _perl_code(argv[at + 1:]) if any(word.startswith("-") for word in argv[at + 1:]) else code
        # Имя файла со знаком perl открывает на запись или как команду: perl -ne print ">файл".
        opened = re.search(r"@ARGV\s*=|\b(?:push|unshift|splice)\b[^;]*@ARGV", code or "") or any(re.match(r"\s*\+?[>|]|.*\|\s*$", word, re.DOTALL) for word in argv[at + 1:] if word not in (code or ""))
        return bool(code) and not opened and _sigils_only_read(program, code)
    return program == "php" and _sigils_only_read(program, code) or program == "sqlite3" and _sql_only_reads(code)


_BOUND = re.compile(r"(?P<host>(?<![\w./-])(?:/|\.|\$\{?PWD\}?|\$\(pwd\))[^:\s]*):(?P<there>/[^:\s]+)"
                    r"|\b(?:source|src)=(?P<source>[^,\s]+),(?:\S*,)?(?:target|dst|destination)=(?P<target>[^,\s]+)")


def _seen_from_host(text: str, place: str | None) -> str:
    """Код в контейнере зовёт том по-своему: /a/pg при -v /srv/app:/a — это /srv/app/pg."""
    told = [text]
    for mount in _BOUND.finditer(text):
        host = re.sub(r"\$\{?PWD\}?|\$\(pwd\)", lambda _: place or "/", mount["host"] or mount["source"])
        inside = (mount["there"] or mount["target"]).rstrip("/")
        if inside:
            told.append(re.sub(rf"(?<![\w.:=/-]){re.escape(inside)}(?![\w.-])", lambda _: os.path.normpath(os.path.join(place or "/", host)), text))
    return "\n".join(told)


_GLOBS_IN_CODE = re.compile(r"""(?:\bglob\.i?glob|\bDir(?:\.glob)?)\s*[(\[]\s*[rf]?["']([^"']+)["']""")

# Цикл for вписывает маску прямо в код: open('/srv/*/f'). Одиночная '*' и '**/…' — довод rglob от названного каталога.
_MASKS_IN_CODE = re.compile(r"""["'](?!\*\*)(?=[^"'\s()]*/)([^"'\s()*?\[]*[*?\[][^"'\s()]*)["']""")


def _behind_masks(words: list[str], place: str | None) -> list[str]:
    """Что найдут на диске маски и скобки {a,b}: */base/1 каталога базы не называет."""
    found, words = [], list(words)
    for word in words:          # список растёт: каждая скобка даёт свои слова
        if len(word) > 500 or len(words) > 1000 or not re.search(r"[*?\[{]", word) or re.search(r"""[\s()'"$;]""", word):
            continue
        if braces := re.search(r"\{([^{}]*,[^{}]*)\}", word):
            words += [word[:braces.start()] + part + word[braces.end():] for part in braces[1].split(",")]
            found += words[-1 - braces[1].count(","):]
        else:
            found += _реальные_пути(word, place or "/")
    return found


_LEFT_OUT = re.compile(r"(?:-not|!)\s+-(?:path|name)\s+\S+")          # find обходит это место стороной


def _writes_live_data(argv: list[str], fed: list[str], given: str, cmd: str, place: str | None, roots: list[str]) -> str | None:
    """Программа, чей код называет боевые данные и не доказан чтением. `fed` — прочтения входа, `given` — откуда код берёт путь, не называя его."""
    found = [code for text in fed or [""] if (code := _given_code(argv, text))]
    substituted = not found and (_PYTHON if len(argv) == 1 else re.compile(r"(?!)")).fullmatch(os.path.basename(argv[0])) and "<(" in cmd
    if not found and not substituted:
        return None
    # Код или имя из подстановки либо read: пути в самом коде нет, он где-то в команде.
    read_names = {name for line in re.findall(r"\b(?:read|mapfile|readarray)\b([^;|&\n]*)", cmd) for name in re.findall(r"\w+", line)}
    hidden = substituted or any(re.search(r"\$\(|`", code) or read_names & set(re.findall(r"\$\{?(\w+)", code)) for _, code in found)
    named = "\n".join([*argv, *(code for _, code in found), given, *([cmd] if hidden else [])])
    mounts = _live_mounts(argv, place or "/", _live_project()) if os.path.basename(argv[0]) in ("docker", "podman", "nerdctl") and "docker" in cmd else []
    named = _LEFT_OUT.sub(" ", named)
    named = "\n".join([named, *_behind_masks([*named.split("\n"), *_GLOBS_IN_CODE.findall(named), *_MASKS_IN_CODE.findall(named)], place)])
    named = _seen_from_host(named, place) if re.search(r"\b(?:docker|podman|nerdctl)\b", argv[0]) else named

    def reached(places: list[str]) -> bool:
        # Каталог кода продукта, смонтированный без каталога данных, — не боевые данные.
        return any(not (host := getattr(mount, "host", "")) or _внутри(host, root) or _внутри(root, host) for mount in mounts for root in places or [host]) or _names_live_data(named, place, places)

    if not reached(roots) or found and all(_only_reads(program, code, argv) for program, code in found):
        return None
    # Диск читается только здесь: код пишет и назвал корень. В корне с кодом под git строго судятся лишь данные.
    joined, text, paths = _paths_in_code(named)
    walked = _walked(named, place)
    data = {root: _data_inside(root, "\n".join([joined, text, place or "", *paths]), walked) for root in roots}
    over = any(_внутри(inner, start) for root, places in data.items() if places != [root] for inner in places for start in walked)
    return os.path.basename(argv[0]) if over or reached([inner for places in data.values() for inner in places]) else None


# ── Снос образов выборкой ───────────────────────────────────────────────────

_IMAGE_LIST = re.compile(r"\bdocker\s+(?:-[^\s|;]+\s+(?:[^\s|;-]\S*\s+)??)*(?:images|image\s+(?:ls|list))\b([^|;)`\n]*)")


def images_by_selection(cmd: str) -> bool:
    """Сносит ли docker rmi образы, взятые из `docker images`. Висячие (dangling=true) никому не нужны и свободны."""
    listed = _IMAGE_LIST.findall(cmd)
    if not listed or all(re.search(r"dangling=(?:true|1)\b", keys) for keys in listed):
        return False
    return any(_UNSEEN.search(goal) for _, argv, *_ in _unfolded(cmd) for goal in _цели_rmi(argv))


_IMAGES_REFUSAL = (
    "Снос образов выборкой из docker images — инвариант И-1: среди них и образ живой службы, и прежний, на который\n"
    "вернётся откат. Свой образ называй именем: docker rmi <имя>:<метка>. Висячие: docker image prune -f\n"
    "или docker rmi $(docker images -qf dangling=true).")
