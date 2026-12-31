"""Часть scripts/hooks/guard_bash.py: код чужого языка, который команда отдаёт на исполнение, и снос образов выборкой (И-1).

Отдельно не импортируется: точка входа исполняет её в своём пространстве имён по кортежу PARTS.
Язык не разбирается: в тексте ищутся слово стирания и защищённый путь. Код в файле на диске не читается.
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


def _names_guarded(code: str, place: str | None, roots: list[str]) -> bool:
    """Назван ли в коде защищённый корень, место внутри него или над ним; изнутри корня — любое имя, сверху — путь до него."""
    if any(_внутри(place or "/", root) or root in code for root in roots):
        return True
    below = [os.path.relpath(root, place) for root in roots if place and _внутри(root, place)]
    # d["data"] — ключ словаря, а не каталог data.
    if any(re.search(rf"(?<!\[)[\"'/]{re.escape(way)}[\"'/]", code) for way in below):
        return True
    paths = {os.path.normpath(found) for found in _CODE_PATH.findall(code)}
    return any(_внутри(path, root) or path.count("/") > 1 and root.startswith(path + "/") for path in paths for root in roots)


def foreign_code_refusal(cmd: str, place: str | None = "") -> str | None:
    """Отказ коду чужого языка, который и называет защищённый путь, и умеет стирать; читать его кодом свободно."""
    if not (_CODE_AT_SIGHT.search(cmd) and _ERASES_IN_CODE.search(cmd)):
        return None
    roots, bodies = _защищённые_корни(), _bodies_of(cmd)
    folder = путь_продукта().rstrip("/")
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
        if code and _ERASES_IN_CODE.search(code) and _names_guarded(f"{code}\n{_data_given(code, link, env, values, fed)}", here, roots):
            return _FOREIGN_REFUSAL.format(program=os.path.basename(argv[0]))
    return None


def _foreign_at_sight(text: str, places: list[str]) -> bool:
    """То же по словам, для суда по сроку: чей это код, не разбирается, годится любое названное место."""
    return bool(_CODE_AT_SIGHT.search(text) and _ERASES_IN_CODE.search(text)
                and any(_names_guarded(text, place, _защищённые_корни()) for place in places))


_FOREIGN_REFUSAL = (
    "Код для {program} называет защищённый путь (данные, копии, секреты, PROTECTED_PATHS) и умеет стирать — инвариант И-1.\n"
    "Чужого языка сторож не разбирает: что именно сотрёт код, не видно. Читать эти пути кодом свободно — убери из него\n"
    "удаление и переименование. Своё временное стирай отдельной командой: rm -rf /tmp/<имя>. Данные — дверью удаления, по «Да» владельца.")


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
