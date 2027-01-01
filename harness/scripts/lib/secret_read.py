"""Сторож чтения секретов: что в SECRETS_DIR не читает ни одна сессия, кроме механизма.

Сессия с сетью, прочитав файл секрета, может вынести значение в запрос; значение
оседает и в транскрипте. Поэтому чтение запрещено ВСЕМ сессиям и помощникам, а
законная дверь одна: механизм — скрипт scripts/, harness/ или каталога продукта из слоя
копии (secret-doors.yaml), которому передан ПУТЬ к файлу, — он читает секрет сам, в свой
довод, и в вывод сессии значение не попадает. Верят только хранилищу этой установки:
проекту, его рабочим деревьям и пакету (own_repository). Механизм — файл (а) закоммиченный и неизменённый или (б)
положенный раскладкой пакета без коммита: его blob есть в теле .layout-manifest и в
дереве коммита из её шапки, а коммит достижим из HEAD отдельного хранилища пакета, или (в)
файл стоящей папки версии (.harness/current), побайтно тот, что в подписанном выпуске её имени.
Без (б) канал и выкат копии стоят всё окно ворот обновления.

Это барьер от случайности и от прямолинейного обхода, а не изоляция: команда,
строящая путь программой, сюда не видна. Изоляция — другой uid (вопрос владельца).
Остаточный риск (б): тот, кто пишет в хранилище пакета, кладёт туда свой коммит,
сдвигает на него HEAD пакета и правит опись (она вне истории проекта). Сдвиг HEAD
пакета виден: update.py замечает чужой коммит на следующем fetch.

Модуль чистый: каталог секретов, рабочий каталог и пакет приходят доводами, чтобы
проба подсовывала свои. Сам секрет и имена его файлов в отказ не попадают (И-3).
"""
import functools
import itertools
import os
import re
import shlex
import subprocess
from pathlib import Path
from typing import Callable

DENIAL = ("Чтение файла секрета (SECRETS_DIR) из сессии запрещено: значение утекает в запросы "
          "и в транскрипт. Дверь — механизм харнеса: закоммиченный неизменённый скрипт scripts/ "
          "или harness/ (или положенный раскладкой: blob в теле .layout-manifest и в коммите "
          "пакета), которому передан ПУТЬ к файлу, а не значение. Скрипт — из этого проекта, его рабочего "
          "дерева (git worktree) или пакета: клону и постороннему хранилищу веры нет. Узнать о файле без "
          "содержимого можно: ls, stat, test -s. Каталог скриптов своего продукта копия объявляет в "
          "secret-doors.local.yaml каталога COPY_LAYER_DIR; пускают оттуда только закоммиченное.")

# Глаголы, которым путь нужен, но содержимое они не читают и не печатают (mv и rm судит
# защита путей И-1: «унести секрет» там называет свою причину).
NO_CONTENT_VERBS = {"ls", "stat", "test", "[", "[[", "echo", "printf", "touch", "mkdir", "chmod", "chown", "mv", "rm", "rmdir"}
INTERPRETERS = re.compile(r"python[\d.]*|bash|sh|zsh|dash|ksh|node|perl|ruby|php")
SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
# Путь предка каталога секретов эти глаголы читают рекурсивно — это то же чтение.
RECURSIVE_VERBS = {"grep", "egrep", "fgrep", "rg", "ag", "ack", "tar", "zip", "7z", "rsync", "cp", "scp"}
GREP_VERBS = {"grep", "egrep", "fgrep", "rg", "ag", "ack"}
WRAPPERS = {"timeout", "nohup", "env", "sudo", "nice", "setsid", "time", "command", "exec", "xargs"}
SEPARATORS = {";", "&&", "||", "|", "&", "|&", "(", ")"}
SKIPPED_REDIRECTS = {">", ">>", ">|", ">&", "&>", "&>>", "<<<", "<<", "<<-"}  # запись или heredoc: не чтение
SECRETS_VAR = re.compile(r"\$\{SECRETS_DIR\}|\$SECRETS_DIR\b")
ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")
# Ключ, с которым обёртка исполняет команду в другом каталоге: env -C /d, sudo -D/d, --chdir=/d.
WRAPPER_PLACE = re.compile(r"-\w*?[CD](?=[/~.$]|$)|--ch\w*(?:=|$)")
PATH_PIECE = re.compile(r"[\w{}$~.\-/*?\[\]]+")
SCRIPT_TEXT_LIMIT = 1 << 20   # скрипт-механизм невелик; бинарник читать целиком незачем
GIT_ENV = ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE", "GIT_COMMON_DIR")


def real_secrets_dir(secrets_dir: str) -> str:
    """Каталог секретов без символических ссылок; пустой или корень — защиты нет."""
    if not secrets_dir:
        return ""
    path = os.path.realpath(secrets_dir)
    return "" if path == "/" else path


def inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root + "/")


def touched(token: str, secrets: str, cwd: str) -> str:
    """'inside' — токен называет путь под каталогом секретов; 'ancestor' — его предка; иначе ''."""
    token = SECRETS_VAR.sub(secrets, token)
    result = ""
    for piece in PATH_PIECE.findall(token):
        if "/" not in piece:
            continue
        path = os.path.realpath(piece if os.path.isabs(piece) else os.path.join(cwd, piece))
        if inside(path, secrets):
            return "inside"
        # Предок — только целый довод или значение ключа: «/» внутри шаблона -e — не каталог.
        whole = piece == token or token.endswith("=" + piece)
        if whole and secrets.startswith(path.rstrip("/") + "/"):
            result = "ancestor"
    return result


def mentions_text(text: str, secrets: str) -> bool:
    return secrets in text or bool(SECRETS_VAR.search(text))


def split_substitutions(text: str) -> tuple[str, list[str]]:
    """(текст с заглушками вместо $(...) и `...`, их содержимое); в одинарных кавычках не ищет."""
    outer, inner, i, quote = [], [], 0, None
    while i < len(text):
        ch = text[i]
        if ch == "\\" and quote != "'":
            outer.append(text[i:i + 2])
            i += 2
            continue
        if quote == "'":
            quote = None if ch == "'" else quote
        elif ch == "'" and quote is None:
            quote = "'"
        elif ch == '"':
            quote = None if quote == '"' else '"'
        elif text.startswith("$(", i):
            depth, j = 1, i + 2
            while j < len(text) and depth:
                depth += (text[j] == "(") - (text[j] == ")")
                j += 1
            inner.append(text[i + 2:j - 1])
            outer.append(" SUBST ")
            i = j
            continue
        elif ch == "`":
            j = text.find("`", i + 1)
            j = len(text) if j < 0 else j
            inner.append(text[i + 1:j])
            outer.append(" SUBST ")
            i = j + 1
            continue
        outer.append(ch)
        i += 1
    return "".join(outer), inner


def to_words(text: str) -> list[str] | None:
    """Слова команды; перевод строки вне кавычек — граница. Не разобрали — None."""
    glued, quote = [], None
    for ch in text:
        if quote is None and ch == "\n":
            glued.append(" ; ")
            continue
        if ch in "\"'" and quote in (None, ch):
            quote = None if quote else ch
        glued.append(ch)
    lexer = shlex.shlex("".join(glued), posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        return list(lexer)
    except ValueError:
        return None


def split_links(words: list[str]) -> list[tuple[list[str], list[str]]]:
    """[(argv без обёрток, цели чтения «<»)] по звеньям; цели вывода «>» отброшены."""
    chunks, current = [], []
    for word in words:
        if word in SEPARATORS:
            chunks.append(current)
            current = []
        else:
            current.append(word)
    chunks.append(current)
    links = []
    for chunk in chunks:
        argv, reads_from, i = [], [], 0
        while i < len(chunk):
            if chunk[i] == "<" and i + 1 < len(chunk):
                reads_from.append(chunk[i + 1])
                i += 2
            elif chunk[i] in SKIPPED_REDIRECTS:
                i += 2
            else:
                argv.append(chunk[i])
                i += 1
        while argv and (ASSIGNMENT.match(argv[0]) or os.path.basename(argv[0]) in WRAPPERS):
            is_wrapper = not ASSIGNMENT.match(argv[0])
            argv = argv[1:]
            while is_wrapper and argv and (argv[0].startswith("-") or re.fullmatch(r"\d+[smhd]?", argv[0])):
                argv = argv[1:]
        links.append((argv, reads_from))
    return links


def interpreter_script(argv: list[str]) -> str | None:
    """Скрипт, который запускает интерпретатор; None — он читает stdin или код из -c/-m."""
    shell = os.path.basename(argv[0]) in SHELLS
    args = iter(argv[1:])
    for arg in args:
        if arg in ("-c", "-m", "-"):
            return None
        if shell and re.fullmatch(r"[-+]\w*[oO]", arg):
            next(args, None)        # имя настройки: -o pipefail, -euo pipefail, +o noexec
        elif not arg.startswith("-") and not (shell and arg.startswith("+")):
            return arg
    return None


def syntax_only(argv: list[str]) -> bool:
    """`bash -n файл`: читается, но не исполняется. Знакомы только простые ключи до файла: -i отменяет -n, +n снимает."""
    if os.path.basename(argv[0]) not in ("bash", "sh"):
        return False
    flags = list(itertools.takewhile(lambda arg: arg.startswith(("-", "+")), argv[1:]))
    return all(re.fullmatch(r"-[nvxeu]+", f) for f in flags) and any("n" in f for f in flags)


def product_dir(name, top: str) -> str:
    """Каталог продукта из слоя копии внутри дерева git; негодный путь — пустая строка.
    Скрытые каталоги не годятся: в .tasks и .claude сессия пишет черновики."""
    if not isinstance(name, str) or not re.fullmatch(r"[\w-][\w.-]*(/[\w-][\w.-]*)*/?", name):
        return ""
    path = os.path.realpath(os.path.join(top, name))
    return path if path.startswith(top + "/") else ""


# Под нагрузкой git отвечает дольше 5 с, и свой закоммиченный сценарий получал отказ «чтение секрета».
# Общий срок держит сам сторож: выйдет он — отказ скажет правду и попросит повторить.
GIT_PATIENCE_SEC = 60


def is_mechanism(script: str, secrets: str, cwd: str, project_dir: str, package_dir: Callable[[], str],
                 own_dirs: Callable[[], tuple] = tuple) -> bool:
    """Файл под scripts/, harness/ или каталогом продукта (own_dirs) хранилища этой установки, не в секретах:
    (а) закоммиченный и неизменённый, (б) положенный раскладкой пакета или (в) из стоящей папки версии."""
    path = os.path.realpath(script if os.path.isabs(script) else os.path.join(cwd, script))
    if inside(path, secrets) or not os.path.isfile(path):
        return False
    env = {k: v for k, v in os.environ.items() if k not in GIT_ENV}

    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", os.path.dirname(path), *args], env=env,
                              capture_output=True, text=True, timeout=GIT_PATIENCE_SEC)

    try:
        answer = git("rev-parse", "--show-toplevel", "--absolute-git-dir").stdout.splitlines()
        if len(answer) != 2:
            return False
        top, git_dir = map(os.path.realpath, answer)
        if not own_repository(top, git_dir, project_dir, package_dir):
            return False
        if path.startswith(os.path.join(top, ".harness", "versions") + "/"):
            return from_standing_version(path, top)
        # Каталоги слоя читаются, только когда своих не хватило: это лишний разбор YAML на команду.
        if (not any(path.startswith(os.path.realpath(os.path.join(top, d)) + "/") for d in ("scripts", "harness"))
                and not any(d and path.startswith(d + "/") for d in (product_dir(n, top) for n in own_dirs()))):
            return False
        # «H» — без флагов: у skip-worktree и assume-unchanged git status правки не видит.
        if git("ls-files", "-v", "--", path).stdout.startswith("H "):
            status = git("status", "--porcelain", "--", path)
            if status.returncode == 0 and not status.stdout.strip():    # упавший git молчит, как и чистый
                return True
        return laid_by_package(path, top, package_dir)
    except (OSError, subprocess.TimeoutExpired):
        return False


def from_standing_version(path: str, top: str) -> bool:
    """(в): git проекта папку .harness не видит, порукой её файлу подпись выпуска."""
    import release_inventory  # здесь: стенды типовой копии кладут этот модуль без соседей
    import release_links
    try:
        version = release_links.current_version(Path(top))
        folder = release_links.version_path(Path(top), version) if version else None
        # Соседняя папка versions не стоит: порукой её файлу стоящий выпуск не будет.
        return bool(folder) and Path(path).is_relative_to(folder) and release_inventory.is_signed_file(folder, path)
    except (release_links.ReleaseRefused, release_inventory.Broken):
        return False


def own_repository(top: str, git_dir: str, project_dir: str, package_dir: Callable[[], str]) -> bool:
    """Хранилище этой установки: проект, его рабочее дерево или пакет.

    Коммит в постороннем хранилище ничего не доказывает: его делает сама сессия одним git init.
    Сверяется и git_dir: вложенное хранилище через core.worktree называет корнем проект.
    """
    if not project_dir:
        return False        # realpath("") — рабочий каталог процесса, а не проект
    project = os.path.realpath(project_dir)
    project_git = git_dir_of(project)
    if top == project:
        return git_dir == project_git
    if is_worktree(top, git_dir, project_git):
        return True
    package = package_dir()
    return top == os.path.realpath(package) and git_dir == package_git_dir(package, project)


def git_dir_of(root: str) -> str:
    """Каталог git корня root; у рабочего дерева .git — файл со ссылкой на него."""
    dot_git = os.path.join(root, ".git")
    if os.path.isfile(dot_git):
        with open(dot_git, encoding="utf-8") as handle:
            dot_git = os.path.join(root, handle.read().removeprefix("gitdir:").strip())
    return os.path.realpath(dot_git)


def is_worktree(top: str, git_dir: str, project_git: str) -> bool:
    """top записан в git worktree проекта, и запись указывает на него: файл .git можно и подложить."""
    registry = os.path.dirname(project_git)
    if os.path.basename(registry) != "worktrees":       # иначе проект сам — рабочее дерево
        registry = os.path.join(project_git, "worktrees")
    if os.path.dirname(git_dir) != registry:
        return False
    with open(os.path.join(git_dir, "gitdir"), encoding="utf-8") as handle:
        recorded = os.path.join(git_dir, handle.read().strip())
    return os.path.realpath(recorded) == os.path.join(top, ".git")


def laid_by_package(path: str, top: str, package_dir: Callable[[], str]) -> bool:
    """(б): blob файла — в теле описи раскладки и в дереве коммита пакета из её шапки.

    Опись лежит в проекте, и агент её правит, поэтому строка описи — только указатель.
    Якорь — коммит отдельного хранилища пакета, достижимый из его HEAD: одной строки
    описи или недостижимого commit-tree мало, нужен видимый сдвиг HEAD пакета.
    """
    git_dir = package_git_dir(package_dir(), top)
    if not git_dir:
        return False
    import layout_manifest  # здесь: стенды типовой копии кладут этот модуль без соседей
    with open(os.path.join(top, layout_manifest.MANIFEST_NAME), "rb") as handle:
        manifest = layout_manifest.parse_bytes(handle.read())
    if isinstance(manifest, layout_manifest.ManifestBroken) or manifest.package == "-":
        return False    # «-»: пакет не хранилище — два вызова git незачем
    row = manifest.body.get(os.path.relpath(path, top))
    if row is None or layout_manifest.git_blob(path) != row[0]:
        return False
    return package_holds(git_dir, manifest.package, row[0], os.path.basename(path))


def package_git_dir(package: str, top: str) -> str:
    """Каталог .git пакета, если пакет — своё хранилище вне проекта; иначе ''.

    Без своего каталога .git git ищет хранилище вверх по дереву; gitfile (worktree),
    alternates и grafts делают объекты или историю чужого хранилища историей «пакета».
    """
    if not package:
        return ""       # realpath("") — рабочий каталог процесса, а не пакет
    package = os.path.realpath(package)
    git_dir = os.path.join(package, ".git")
    if inside(package, top) or inside(top, package):
        return ""
    if os.path.islink(git_dir) or not os.path.isdir(git_dir):
        return ""
    if os.path.exists(os.path.join(git_dir, "objects", "info", "alternates")):
        return ""
    if os.path.exists(os.path.join(git_dir, "info", "grafts")):
        return ""
    return git_dir


def package_holds(git_dir: str, commit: str, blob: str, name: str) -> bool:
    """Коммит достижим из HEAD пакета, и в его дереве есть blob под тем же базовым именем."""
    # Снято всё GIT_*: GIT_GRAFT_FILE, GIT_OBJECT_DIRECTORY и GIT_CONFIG_* переписывают
    # историю или объекты. --no-replace-objects: refs/replace подменили бы родителя HEAD.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}

    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "--no-replace-objects", f"--git-dir={git_dir}", *args],
                              env=env, capture_output=True, timeout=5)

    if git("merge-base", "--is-ancestor", commit, "HEAD").returncode != 0:
        return False
    wanted = [b"blob", blob.encode()]
    for entry in git("ls-tree", "-r", "-z", commit).stdout.split(b"\0"):
        meta, _, entry_path = entry.partition(b"\t")
        if meta.split()[1:] == wanted and os.path.basename(entry_path) == os.fsencode(name):
            return True
    return False


def without_pattern(args: list[str]) -> list[str]:
    """Доводы grep без шаблона: он — текст, а не путь, если -e/-f его не задали."""
    if any(a.startswith(("--regexp", "--file")) or re.fullmatch(r"-[^-]*[ef]\S*", a) for a in args):
        return args
    i = next((i for i, a in enumerate(args) if not a.startswith("-")), None)
    return args if i is None else args[:i] + args[i + 1:]


def launched_script(argv: list[str], verb: str, cwd: str) -> str | None:
    """Скрипт, который звено запускает: интерпретатором или сам по пути; проверка синтаксиса — не запуск."""
    if syntax_only(argv):
        return None
    script = interpreter_script(argv) if INTERPRETERS.fullmatch(verb) else None
    if script is None and "/" in argv[0] and os.path.isfile(os.path.join(cwd, argv[0])):
        script = argv[0]    # сам исполняемый скрипт: ./scripts/x.sh <путь>
    return script


def script_names_secrets(script: str, secrets: str, cwd: str) -> bool:
    """Текст скрипта называет каталог секретов: путь жил в файле, а в команде его нет."""
    path = os.path.join(cwd, script)
    try:
        with open(path, "rb") as handle:
            text = handle.read(SCRIPT_TEXT_LIMIT).decode("utf-8", errors="ignore")
    except OSError:
        return False
    return mentions_text(text, secrets) or "SECRETS_DIR" in text


def shown(word: str, secrets: str, cwd: str) -> str:
    """Имя программы или скрипта для отказа; «…», если оно может быть именем файла секрета (И-3)."""
    name = os.path.basename(word)
    plain = re.fullmatch(r"[\w.+-]{1,60}", name) and not touched(word, secrets, cwd)
    return name if plain and not os.path.lexists(os.path.join(secrets, name)) else "…"


def link_title(argv: list[str], secrets: str, cwd: str) -> str:
    """Звено словами отказа: программа и скрипт, прочие доводы не печатаются."""
    if not argv:
        return "перенаправление ввода"
    script = interpreter_script(argv) if INTERPRETERS.fullmatch(os.path.basename(argv[0])) else None
    return " ".join(shown(word, secrets, cwd) for word in (argv[0], script) if word)


def link_reads(argv: list[str], reads_from: list[str], secrets: str, cwd: str,
               mechanism: Callable[[str], bool]) -> bool:
    """Судит одно звено: True — читает секрет, и дверь его не прикрывает."""
    if any(touched(t, secrets, cwd) for t in reads_from):
        return True
    if not argv:
        return False
    verb = os.path.basename(argv[0])
    script = None if verb in NO_CONTENT_VERBS else launched_script(argv, verb, cwd)
    own_script_reads = (script is not None and not touched(script, secrets, cwd)
                        and script_names_secrets(script, secrets, cwd)
                        and not mechanism(script))
    if own_script_reads:
        return True
    args = without_pattern(argv[1:]) if verb in GREP_VERBS else argv[1:]
    hits = [touched(t, secrets, cwd) for t in args]
    if not any(hits) or verb in NO_CONTENT_VERBS:
        return False
    if "inside" not in hits and verb not in RECURSIVE_VERBS:
        return False        # предок каталога секретов вне рекурсивного чтения — просто путь
    if script is not None and not touched(script, secrets, cwd):
        return not mechanism(script)
    return True


def places_after(words: list[str], links: list[tuple[list[str], list[str]]], cwd: str) -> list[str]:
    """Каталоги, в которых могут пойти звенья, кроме исходного. Порядок и скобки не судятся: лишнее место — лишь лишняя строгость."""
    named = [word for argv, _ in links if argv[:1] in (["cd"], ["pushd"]) for word in argv[1:] if not word.startswith("-")]
    named += [word[found.end():] or following for word, following in zip(words, [*words[1:], ""]) if (found := WRAPPER_PLACE.match(word))]
    places = [cwd]
    for word in named[:20]:
        if not re.search(r"[$`]|SUBST", word):
            path = os.path.expanduser(word)
            places += [new for new in dict.fromkeys(os.path.realpath(os.path.join(place, path)) for place in (places[-1], cwd)) if new not in places]
    return [place for place in places[1:] if os.path.isdir(place)]


def moved_reads(argv: list[str], reads_from: list[str], secrets: str, place: str, cwd: str, mechanism: Callable[[str], bool]) -> bool:
    """Читает ли звено секрет относительным путём от `place`; полные пути уже рассудил link_reads от исходного места."""
    def here(tokens: list[str]) -> list[str]:
        kept = [token for token in tokens if not touched(token, secrets, cwd)]
        # «cat keys» без «/» — тоже путь, если такой есть.
        return [f"./{token}" if "/" not in token and os.path.lexists(os.path.join(place, token)) else token for token in kept]

    return link_reads([*argv[:1], *here(argv[1:])], here(reads_from), secrets, place, judged_from(place, mechanism))


def judged_from(place: str, mechanism: Callable[[str], bool]) -> Callable[[str], bool]:
    """Дверь для скрипта, названного от `place`: сама она считает относительный путь от исходного каталога."""
    return lambda script: mechanism(os.path.join(place, script))


def reads(text: str, secrets: str, cwd: str, mechanism: Callable[[str], bool]) -> str:
    """Звено, которое читает секрет, — словами для отказа; пусто — такого нет."""
    outer, inner = split_substitutions(text)
    words = to_words(outer)
    links = [link for link in split_links(words or []) if any(link)]
    places = places_after(words or [], links, cwd)
    for sub in inner:
        if found := next(filter(None, (reads(sub, secrets, place, judged_from(place, mechanism)) for place in (cwd, *places))), ""):
            return f"{found} внутри подстановки"
    if words is None:       # не разобрали — судим строго, по тексту
        return "команда целиком: на звенья она не разобрана" if mentions_text(text, secrets) else ""
    if any(touched(word[found.end():] or following, secrets, cwd) == "inside" for word, following in zip(words, [*words[1:], ""])
           if (found := WRAPPER_PLACE.match(word))):
        return "с каталогом секретов в ключе обёртки"
    for place in places:
        if any(moved_reads(argv, r, secrets, place, cwd, mechanism) for argv, r in links):
            return "с путём от каталога, куда ведёт cd или обёртка"
    return next((f"звено {number} ({link_title(argv, secrets, cwd)})" for number, (argv, r) in enumerate(links, 1)
                 if link_reads(argv, r, secrets, cwd, mechanism)), "")


def body_to_interpreter(bare: str, bodies: list[str], secrets: str) -> bool:
    """Тело heredoc, которое исполнит интерпретатор со stdin, называет секрет — это чтение."""
    if not any(mentions_text(b, secrets) for b in bodies):
        return False
    # Тело достаётся только своему конвейеру: «cat > f <<EOF» и следом «python3 -m x» — не код.
    pipeline = []
    for word in (to_words(bare) or []) + [";"]:
        if word not in SEPARATORS or word in ("|", "|&"):
            pipeline.append(word)
            continue
        if ({"<<", "<<-"} & set(pipeline)) and any(
                INTERPRETERS.fullmatch(os.path.basename(argv[0])) and interpreter_script(argv) is None
                for argv, _ in split_links(pipeline) if argv):
            return True
        pipeline = []
    return False


def bash_denial(bare: str, bodies: list[str], secrets_dir: str, cwd: str, project_dir: str,
                package_dir: Callable[[], str] = lambda: "",
                own_dirs: Callable[[], tuple] = tuple) -> str | None:
    """Причина отказа команде Bash или None. bare — команда без тел heredoc, bodies — их тексты.

    package_dir и own_dirs — вызываемые: каталог пакета нужен только ветке (б), каталоги
    продукта — только скрипту вне scripts/ и harness/, а не каждой команде.
    """
    secrets = real_secrets_dir(secrets_dir)
    # Звено «скрипт называет секреты и получает путь в них» судит один файл дважды: без
    # запоминания на команду окно раскладки стоит вдвое больше вызовов git.
    mechanism = functools.cache(lambda script: is_mechanism(script, secrets, cwd, project_dir, package_dir,
                                                              own_dirs))
    if not secrets:
        return None
    found = reads(bare, secrets, cwd, mechanism)
    if not found and body_to_interpreter(bare, bodies, secrets):
        found = "тело heredoc, отданное интерпретатору"
    return f"{DENIAL}\nОтменило команду {found}." if found else None


def tool_denial(tool: str, tool_input: dict, secrets_dir: str, cwd: str) -> str | None:
    """Read по пути под SECRETS_DIR; Grep — и по предку каталога: его поиск рекурсивен."""
    secrets = real_secrets_dir(secrets_dir)
    path = str(tool_input.get("file_path" if tool == "Read" else "path") or "")
    if not secrets or not path:
        return None
    hit = touched(path if "/" in path else "./" + path, secrets, cwd)
    return DENIAL if hit == "inside" or (hit == "ancestor" and tool == "Grep") else None
