"""Что проба кладёт в свой стенд и какие каталоги обходит — для выбора проверок (select-checks.py,
правила «предмет двери», «кладёт в стенд» и «судит обходом»).

Проба, которая копирует файлы ПОИМЁННО, судит их и всё, что они импортируют: новый импорт
положенного файла в таком стенде отсутствует. Каталог целиком (`cp -r lib`, `*.py`) не в счёт:
новый сосед приедет с ним сам. Список имён может прийти импортом из другого модуля (`from проба
import COPIED`, `проба.COPIED`), а копию оболочки может класть функция библиотеки, подключённой через
source. Разбор статический, и не видны: имя, которое стенд получает доводом своей функции оболочки;
копии, которые кладёт чужая функция или класс питона; список, пришедший через `import *`,
относительный импорт (`from . import a`, `from .a import X`) или из пакета (`from lib import a`,
`from lib.a import X`, `import lib.a`); список, присвоенный с аннотацией типа или через `+=`.
"""
import ast
import contextlib
import fnmatch
import functools
import gc
import re
from collections import Counter, defaultdict
from pathlib import Path

FILE_NAME = re.compile(r"[\w.-]+(?:/[\w.-]+)*\.[A-Za-z]\w*")
SHELL_COPY = re.compile(r"(?m)(?:^|[;&|({]|\b(?:do|then|else)\b)\s*(?:cp|ln|install)\s+([^;|&\n]+)")
SHELL_LOOP = re.compile(r"\bfor (\w+) in ([^;\n]+)")
SHELL_VALUE = re.compile(r"""(?m)(?:^|[\s;])(\w+)=("[^"\n]*"|'[^'\n]*'|\S+)""")
SHELL_VARIABLE = re.compile(r"\$\{?(\w+)")
SHELL_FUNCTION = re.compile(r"(?ms)^(\w+)\(\)\s*\{(.*?)^\}")
SHELL_SOURCE = re.compile(r"(?m)^\s*(?:source|\.)\s+(\S+)")
REDIRECT = re.compile(r"\d?>\S*")
PYTHON_IMPORT = re.compile(r"(?m)^\s*(?:from\s+(\w+)\s+import|import\s+([\w, ]+))")
PYTHON_COPIES = {"copy", "copy2", "copyfile", "symlink", "symlink_to"}
PYTHON_WRITES = {"write_text", "write_bytes"}
PYTHON_READS = {"read_text", "read_bytes"}
PYTHON_COPY_CALL = re.compile(r"\b(?:copy2?|copyfile|symlink(?:_to)?)\((?!\))")
PYTHON_WRITE_CALL = re.compile(r"\bwrite_(?:text|bytes)\(")
PYTHON_READ_CALL = re.compile(r"\bread_(?:text|bytes)\(")
PYTHON_SCANS = {"glob", "rglob"}
# Отсев до разбора ast: обход и шаблон с расширением кода есть хотя бы в тексте.
CODE_PATTERN = re.compile(r"""\*[\w.-]*\.(?:py|sh)["']""")
PATH_KEEPERS = {"resolve", "absolute"}
CODE_SUFFIXES = (".py", ".sh")
STRING_LITERAL = re.compile(r'"([^"\n]*)"|\'([^\'\n]*)\'')
NOT_SIMPLE = re.compile(r"[\s{}$*<>%]")
SEGMENT_JOIN = re.compile(r"""["']\s*/\s*["']""")
LINE_INDENT = re.compile(r"\n([ \t]*)(?=\S)")
# Умолчание двери подмены; внутри допустима одна вложенная `${…}`: `${X:-${DEMONS}/имя.sh}`.
DOOR_DEFAULT = re.compile(r"\$\{\w+:-((?:[^{}\n]|\{[^{}\n]*\})+)\}")
# Хвост пути из простых сегментов и переменная перед ним: `$DEMONS/имя.sh`, `$HERE/../lib/имя.py`.
DOOR_PATH = re.compile(r"(?:\$\{?(\w+)\}?/)?(?:[^\s$]*?\.\./)?((?:[\w-][\w.-]*/)*[\w-][\w.-]*\.\w+)$")
# Дверь записи Python: `os.environ.get("X") or HERE / "lib" / "имя.py"` — сегменты пути в кавычках.
PY_DOOR = re.compile(r"""environ\.get\(\s*["']\w+["']\s*(?:,|\)\s*or\b)[^#\n]*?"""
                     r"""((?:["'][\w./-]+["']\s*/\s*)*["'][\w./-]+\.\w+["'])""")
TRAILING_COMMENT = re.compile(r"(?m)(?:^|\s)#\s.*$")


def literal_tails(text: str) -> set:
    """Хвост каждого строкового литерала: самый длинный суффикс из простых сегментов пути.

    Обрыв на пустом сегменте, `.`, `..` и сегменте с `{ } $ * < > %` или пробелом: за ним
    путь не буквальный. Путь сегментами `"harness" / "config" / "x.yaml"` даёт голое `x.yaml`.
    """
    tails = set()
    for match in STRING_LITERAL.finditer(text):
        literal = match.group(1) if match.group(1) is not None else match.group(2)
        simple = []
        for segment in reversed(literal.split("/")):
            if segment in ("", ".", "..") or NOT_SIMPLE.search(segment):
                break
            simple.append(segment)
        if simple:
            tails.add("/".join(reversed(simple)))
    return tails


def data_path_tails(text: str, folder: str) -> set:
    """Что текст называет внутри каталога folder (его имя без пути): `folder/a/b.txt`, `"folder" / "a"`."""
    joined = SEGMENT_JOIN.sub("/", text)
    return {found.rstrip("./") for found in re.findall(rf"(?<![\w-]){re.escape(folder)}/([\w.-]+(?:/[\w.-]+)*)", joined)}


def names_file(text: str, name: str) -> bool:
    """Имя файла стоит в тексте целым словом пути."""
    return name in text and re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w-]|\.\w)", text) is not None


def narrowed(found: set, keys: set | None, by_word: dict) -> set:
    """Читатели F, чей текст называет изменённый ключ. Ключ, который по имени не читает ни один
    читатель, — снова все читатели: иначе правку такого ключа не судил бы никто."""
    if keys is None:
        return found
    per_key = [found & by_word.get(key, set()) for key in keys]
    return set().union(*per_key) if all(per_key) else found


def named_data(texts: dict, owns: dict, files: list, keys_of: dict, spec: dict) -> tuple[dict, dict]:
    """(реестры, образцы): имя проверки → файлы из files, которые называет её текст. spec — `данные_по_имени:`.
    Реестр узнаётся по имени файла, если читателей не больше потолка; файл ключей (keys_of) сужается до
    читателей изменённого ключа. Образец — по каталогу или имени, потолка нет; его читает и самотест:
    `<механизм> --selftest` зовёт test_<имя> (owns: имя проверки → её файл и самотесты)."""
    registries, samples = ([f for f in files if spec.get(key) and f.startswith(spec[key] + "/")]
                           for key in ("реестры", "образцы"))
    by_registry, by_sample = defaultdict(set), {}
    for f in registries:
        found = {name for name, paths in owns.items() if names_file(texts.get(paths[0], ""), Path(f).name)}
        keys = keys_of.get(f)
        found = narrowed(found, keys, {key: {name for name in found if re.search(rf"\b{key}\b", texts[owns[name][0]])}
                                       for key in keys or ()})
        for name in found if len(found) <= spec.get("потолок", 0) else ():
            by_registry[name].add(f)
    for name, paths in owns.items() if samples else ():
        text = "\n".join(texts.get(path, "") for path in paths)
        tails = data_path_tails(text, Path(spec["образцы"]).name)
        tails |= {Path(f).name for f in samples if re.search(rf"(?m)^\s*import {re.escape(Path(f).stem)}\b", text)}
        read = {f for f in samples if any(f"{f}/".startswith(f"{spec['образцы']}/{tail}/") for tail in tails)}
        if read:
            by_sample[name] = read
    return dict(by_registry), by_sample


def index_lines(text: str) -> dict:
    """Слово → строки, где оно стоит: форма вызова без имени файла не бывает, поэтому регулярки
    считаются только по строкам с именем, а не по всем парам файлов (минуты на живом дереве)."""
    index = {}
    for line in text.splitlines():
        for word in set(re.findall(r"[\w-]+", line)):
            index.setdefault(word, []).append(line)
    return index


def may_copy(text: str) -> bool:
    """Отсев до разбора ast, главной цены: есть копия с доводом или чтение внутри записи — в той же
    строке либо в её продолжении с большим отступом. Иначе проба ничего поимённо не кладёт."""
    if PYTHON_COPY_CALL.search(text):
        return True
    for written in PYTHON_WRITE_CALL.finditer(text):
        head = text[text.rfind("\n", 0, written.start()) + 1:written.start()]
        indent = len(head) - len(head.lstrip())
        end = next((line.start() for line in LINE_INDENT.finditer(text, written.end())
                    if len(line.group(1)) <= indent), len(text))
        if PYTHON_READ_CALL.search(text, written.end(), end):
            return True
    return False


def library_copies(text: str, library: str) -> set:
    """Что кладут функции библиотеки, которые зовёт text: список в теле функции и имена в доводах вызова."""
    found = set()
    for function, body in SHELL_FUNCTION.findall(library):
        calls = re.findall(rf"(?m)^\s*{function}\b([^;|&\n]*)", text)
        put = shell_copies(body) if calls else set()
        if put:
            found |= put.union(*map(FILE_NAME.findall, calls))
    return found


def shell_copies(text: str, libraries: tuple = ()) -> set:
    """Имена файлов в источниках cp, ln и install: сами слова и значения их переменных; libraries —
    тексты подключённых библиотек, чьи функции кладут файлы за text."""
    text = text.replace("\\\n", " ")
    values = defaultdict(set)
    for variable, value in SHELL_VALUE.findall(text) + SHELL_LOOP.findall(text):
        values[variable].update(FILE_NAME.findall(value))
    found = set()
    for command in SHELL_COPY.findall(text):
        for source in REDIRECT.sub("", command).split()[:-1]:
            found.update(FILE_NAME.findall(SHELL_VARIABLE.sub("", source)))
            for variable in SHELL_VARIABLE.findall(source):
                found |= values[variable]
    return found.union(*(library_copies(text, library) for library in libraries))


def door_paths(text: str) -> set:
    """(переменная каталога, хвост пути) каждого умолчания двери в тексте вне комментариев."""
    defaults = DOOR_DEFAULT.findall(TRAILING_COMMENT.sub("", text))
    defaults += ["/".join(re.findall(r"[\w.-]+", path))
                 for path in PY_DOOR.findall(TRAILING_COMMENT.sub("", text))]
    return {found.groups() for found in (DOOR_PATH.search(d.strip("\"' ")) for d in defaults) if found}


def variable_folder(text: str, variable: str | None, own: str) -> str:
    """Каталог переменной: буквальный хвост её присваивания, без него — каталог самой пробы (HERE)."""
    given = re.search(rf"""(?m)^\s*{variable}=["']?[^"'\s]*?((?:/[\w-]+)+)["']?\s*$""", text) if variable else None
    return given.group(1).strip("/") if given else str(Path(own).parent)


def door_subjects(texts: dict, probes: set, files: list, tree: list) -> dict:
    """Проба → файлы из files, названные умолчанием её двери подмены; тёзок различает путь."""
    twins = defaultdict(set)
    for path in tree:                       # тёзка, удалённый той же правкой, предмет не заслоняет
        twins[Path(path).name].add(path)
    changed = defaultdict(list)
    for f in files:
        changed[Path(f).name].append(f)
    result = {}
    for own in probes & set(texts):
        text = texts[own]
        for variable, tail in door_paths(text):
            for f in changed.get(Path(tail).name, ()):
                same = twins[Path(f).name] | {f}
                fits = {t for t in same if f"/{t}".endswith(f"/{tail}")}
                if len(fits) > 1:            # тёзки и по хвосту: различает каталог переменной
                    folder = variable_folder(text, variable, own)
                    fits = {t for t in fits if f"/{t}".endswith(f"/{folder}/{tail}")} or fits
                if len(same) == 1 or f in fits:
                    result.setdefault(own, set()).add(f)
    return result


def touched_records(diffs: list) -> list | None:
    """Тексты записей списка верхнего уровня (`- поле: …` с начала строки), которые правят диффы: прежние и новые.
    Сравниваются записи двух версий, а не строки диффа: вставка внутрь записи забирает её хвост, не правя
    в ней ни строки. None — правлено что-то вне записей или записи те же: чьё оно, не сказать."""
    touched = []
    for diff in diffs:
        lines = diff.partition("\n@@")[2].partition("\n")[2].split("\n")
        before, after = (re.split(r"(?m)^(?=- )", "".join(f"{line[1:]}\n" for line in lines if line[:1] in (" ", side)))
                         for side in "-+")
        if before[0] != after[0]:
            return None
        old, new = Counter(before[1:]), Counter(after[1:])
        touched += [*(old - new), *(new - old)]
    return touched or None


def drop_shared_doors(doors: dict, shared: dict, diffs_of) -> None:
    """Общие данные — не предмет двери, пока не правлена запись, которую проба судит (`двери_общих_данных:`).
    diffs_of(файл) — диффы файла с полным текстом; пусто — диапазона нет, и дверь остаётся."""
    for own, files in shared.items():
        for f, marks in files.items():
            if f not in doors.get(own, ()):
                continue
            touched = touched_records(diffs_of(f)) if marks else []
            if touched is not None and not any(mark in text for text in touched for mark in marks):
                doors[own].discard(f)
        if own in doors and not doors[own]:
            del doors[own]


def called_name(call: ast.Call) -> str:
    return getattr(call.func, "attr", getattr(call.func, "id", ""))


@functools.cache
def child_fields(kind: type) -> tuple:
    """Поля узла, в которых бывают выражения и операторы; знаки действий и ctx разбору не нужны."""
    skipped = ("ctx", "op", "ops", "id", "attr", "name", "arg", "kind")
    return () if kind is ast.Constant else tuple(f for f in kind._fields if f not in skipped)


def children(node: ast.AST) -> list:
    found = []
    for field in child_fields(type(node)):
        value = getattr(node, field, None)
        if type(value) is list:
            found += [item for item in value if isinstance(item, ast.AST)]
        elif isinstance(value, ast.AST):
            found.append(value)
    return found


def walk(tree: ast.AST) -> list:
    """Как ast.walk, но втрое дешевле: на больших пробах обход дороже самого разбора."""
    nodes = [tree]
    for node in nodes:                      # список растёт по ходу обхода
        nodes += children(node)
    return nodes


class PythonNames:
    """Имя в модуле → выражения, которые ему присвоены: присваивание, цикл, довод функции.
    Области видимости не различаются: лишний источник берёт лишнюю пробу, а не теряет нужную.
    modules — имя модуля → PythonNames всех подходящих файлов дерева; им читаются импортированные имена."""

    def __init__(self, path: str, text: str, modules):
        kinds = defaultdict(list)
        for node in walk(ast.parse(text)):
            kinds[type(node)].append(node)
        self.path = path
        self.calls = kinds[ast.Call]
        self.values = defaultdict(list)
        self.modules = modules
        self.imported = defaultdict(list)   # имя здесь → [(модуль, имя в нём; None — сам модуль)]
        functions = {n.name: [a.arg for a in n.args.args if a.arg != "self"]
                     for n in kinds[ast.FunctionDef]}
        for node in kinds[ast.Assign]:
            for target in node.targets:
                self.bind(target, node.value)
        for node in kinds[ast.For] + kinds[ast.comprehension]:
            self.bind(node.target, node.iter)
        for node in kinds[ast.ImportFrom]:
            for a in node.names if node.module else ():
                self.imported[a.asname or a.name].append((node.module, a.name))
        for node in kinds[ast.Import]:
            for a in node.names:
                self.imported[a.asname or a.name].append((a.name, None))
        for call in self.calls:
            for parameter, value in zip(functions.get(called_name(call), ()), call.args):
                self.values[parameter].append(value)

    def bind(self, target: ast.expr, value: ast.expr) -> None:
        for name in walk(target):
            if isinstance(name, ast.Name):
                self.values[name.id].append(value)

    def foreign(self, module: str, name: str) -> list:
        """Имя name в каждом подходящем файле импортированного модуля; модуль вне дерева — пусто."""
        return [(names, ast.Name(name)) for names in self.modules(module)]

    def origins(self, node: ast.AST) -> list:
        """(чьи имена, выражение) — из чего складывается значение node, на один шаг."""
        if isinstance(node, ast.Name):
            return [(self, value) for value in self.values.get(node.id, ())] + [
                origin for module, name in self.imported.get(node.id, ()) if name
                for origin in self.foreign(module, name)]
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            return [(self, node.value)] + [
                origin for module, name in self.imported.get(node.value.id, ()) if name is None
                for origin in self.foreign(module, node.attr)]
        return [(self, child) for child in children(node)]

    def paths(self, sources: list) -> set:
        """Строки, из которых складываются пути sources; `A / "lib" / "x.py"` — одной строкой."""
        found, seen = set(), set()
        waiting = [(self, node, "") for node in sources]      # чьи имена, выражение, каталог перед ним
        while waiting:
            names, node, folder = waiting.pop()
            if isinstance(node, ast.Constant):
                if isinstance(node.value, str):
                    found.add(folder + node.value)
            elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
                near = node.left.right if isinstance(node.left, ast.BinOp) else None
                waiting.append((names, node.right, f"{near.value}/" if isinstance(near, ast.Constant) else folder))
            elif not isinstance(node, ast.Name) or (names.path, node.id, folder) not in seen:
                if isinstance(node, ast.Name):
                    seen.add((names.path, node.id, folder))
                waiting += [(owner, value, folder) for owner, value in names.origins(node)]
        return found


def python_copies(names: PythonNames) -> set:
    """Имена файлов в источниках shutil.copy*, symlink и `write_text(<файл>.read_text())`."""
    sources = []
    for call in names.calls:
        name = called_name(call)
        if name in PYTHON_COPIES:
            sources += call.args[:1]
        elif name in PYTHON_WRITES:
            sources += [inner.func.value for inner in walk(call)
                        if isinstance(inner, ast.Call) and called_name(inner) in PYTHON_READS
                        and isinstance(inner.func, ast.Attribute)]
    return {found for path in names.paths(sources) for found in FILE_NAME.findall(path)}


def scan_calls(names: PythonNames, sources: list) -> list:
    """Вызовы glob и rglob, из которых складываются выражения sources своего модуля."""
    found, seen, waiting = [], set(), list(sources)
    while waiting:
        node = waiting.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        if isinstance(node, ast.Call) and called_name(node) in PYTHON_SCANS:
            found.append(node)
        elif isinstance(node, ast.Name):
            waiting += names.values.get(node.id, ())
        else:
            waiting += children(node)
    return found


def tree_folders(names: PythonNames, node: ast.AST, known: dict) -> set:
    """Каталоги дерева, которые называет выражение: путь считается от __file__ его модуля. Временный
    каталог, довод запуска и переменная окружения от __file__ не идут — для них пусто.
    known — ответы по именам: без них общие имена пробы разбирались бы заново на каждом пути."""
    def inner(value: ast.AST, owner: PythonNames = names) -> set:
        return tree_folders(owner, value, known)

    if isinstance(node, ast.Name):
        if node.id == "__file__":
            return {names.path}
        key = (names.path, node.id)
        if key not in known:
            known[key] = set()              # имя через само себя: круг обрывается здесь
            known[key] = set().union(*(inner(value, owner) for owner, value in names.origins(node)))
        return known[key]
    if isinstance(node, ast.Attribute):
        if node.attr == "parent":
            return {str(Path(path).parent) for path in inner(node.value)}
        return set().union(*(inner(value, owner) for owner, value in names.origins(node) if value is not node.value))
    if isinstance(node, ast.Subscript) and getattr(node.value, "attr", "") == "parents":
        level = node.slice.value if isinstance(node.slice, ast.Constant) else 0
        return {str(Path(path).parents[level]) for path in inner(node.value.value)
                if level < len(Path(path).parents)}
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        tails = names.paths([node.right])
        return {str(Path(path, tail)) for path in inner(node.left) for tail in tails}
    if isinstance(node, ast.Call):
        if called_name(node) in PATH_KEEPERS and isinstance(node.func, ast.Attribute):
            return inner(node.func.value)
        return set().union(*map(inner, node.args)) if called_name(node) == "Path" else set()
    if isinstance(node, (ast.BoolOp, ast.IfExp, ast.Tuple, ast.List, ast.Starred)):
        return set().union(*map(inner, children(node)))
    return set()


def python_scans(names: PythonNames) -> set:
    """(каталог дерева, шаблон имени, вглубь ли) каждого обхода кода, который проба судит сама.

    Обход, чьи файлы уходят в копию, — раскладка стенда, а не предмет. Шаблон без расширения
    (`*`, `**/*`) — перепись всего дерева: веток она не различает, её судит полный прогон."""
    copied = set(map(id, scan_calls(names, [source for copy in names.calls if called_name(copy) in PYTHON_COPIES
                                            for source in copy.args[:1]])))
    found, known = set(), {}
    for call in names.calls:
        if called_name(call) not in PYTHON_SCANS or id(call) in copied or not isinstance(call.func, ast.Attribute):
            continue
        for pattern in names.paths(call.args[:1]):
            folder, _, name = pattern.rpartition("/")
            if name.endswith(CODE_SUFFIXES):
                deep = called_name(call) == "rglob" or "**" in folder
                near = folder.replace("**", "").strip("/")
                found |= {(str(Path(base, near)), name, deep) for base in tree_folders(names, call.func.value, known)}
    return found


def imported_names(text: str, suffix: str) -> set:
    """Имена файлов, которые подключает код: import питона, source оболочки."""
    if suffix == ".sh":
        return {name for word in SHELL_SOURCE.findall(text)
                for name in FILE_NAME.findall(SHELL_VARIABLE.sub("", word))}
    return {f"{word}.py" for one, many in PYTHON_IMPORT.findall(text)
            for word in (one or many).replace(",", " ").split()}


def nearest(name: str, own: str, twins: dict) -> set:
    """Файлы дерева, которые own называет именем name: больше общих сегментов с конца, затем каталог own."""
    parts = [part for part in name.split("/") if part not in ("", ".", "..")]
    same = twins.get(parts[-1], ()) if parts else ()

    def common(path: str) -> int:
        count = 0
        for mine, theirs in zip(reversed(parts), reversed(path.split("/"))):
            if mine != theirs:
                break
            count += 1
        return count

    best = max(map(common, same), default=0)
    fits = {path for path in same if common(path) == best}
    beside = str(Path(own).parent / "/".join(parts[-best:])) if best else ""
    return {beside} if beside in fits else fits


def python_reader(twins: dict, source, useful):
    """Файл дерева → его PythonNames: импорт ищется в дереве среди файлов, о которых useful(путь)
    говорит «да». Деревья ast всех проб разом — сотни мегабайт, поэтому помнятся только последние."""
    @functools.lru_cache(maxsize=16)
    def parsed(path: str) -> PythonNames | None:
        try:
            return PythonNames(path, source(path), functools.partial(find, path))
        except SyntaxError:     # не разбирается сам исходник: выбор из-за чужого файла не падает
            return None

    def find(own: str, module: str) -> list:
        paths = sorted(filter(useful, nearest(module.replace(".", "/") + ".py", own, twins)))
        return [names for names in map(parsed, paths) if names]

    return parsed


@contextlib.contextmanager
def without_collector():
    """Узлов ast сотни тысяч, циклов в них нет: обход мусора удваивал цену разбора."""
    collecting = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if collecting:
            gc.enable()


@without_collector()
def scan_subjects(texts: dict, probes: set, files: list, tree: list, source) -> dict:
    """Проба → файлы из files, которые она судит обходом каталога: по имени она их не называет."""
    twins = defaultdict(set)
    for path in {*tree, *files}:
        twins[Path(path).name].add(path)
    parsed = python_reader(twins, source, lambda path: path in texts)
    result = {}
    for probe in sorted(probes & set(texts)):
        names = parsed(probe) if probe.endswith(".py") and CODE_PATTERN.search(texts[probe]) else None
        scans = python_scans(names) if names else ()
        subjects = {path for path in files for folder, name, deep in scans
                    if fnmatch.fnmatchcase(Path(path).name, name)
                    and (str(Path(path).parent) == folder or deep and Path(folder) in Path(path).parents)}
        if subjects:
            result[probe] = subjects
    return result


@without_collector()
def stand_subjects(texts: dict, probes: set, files: list, tree: list, source, imports_too: bool = True) -> dict:
    """Проба → файлы из files, которые она кладёт в стенд сами или (imports_too) как импорт положенного.

    texts — путь → текст без комментариев, для отсева и регулярок; source(путь) — исходник для ast:
    вырезанная строка в тройных кавычках оставляет `X = `, и разбор падает; tree — пути дерева.
    Пробы, чей текст не называет ни одного файла-носителя сам или текстом своих импортов, не
    разбираются: разбор всех проб стоил бы выбору десятки секунд."""
    twins = defaultdict(set)
    for path in {*tree, *files}:
        twins[Path(path).name].add(path)
    spelled = defaultdict(list)             # имя файла → (кто импортирует, как назвал)
    imports = {path: imported_names(text, path[path.rfind("."):]) for path, text in texts.items()}
    for path, names in imports.items():
        for name in names:
            spelled[name.rsplit("/", 1)[-1]].append((path, name))
    carried = defaultdict(set)              # файл → правленые файлы, что едут в стенд вместе с ним
    for changed in files:
        queue, seen = [changed], {changed}
        while queue:
            path = queue.pop()
            carried[path].add(changed)
            if not imports_too:
                break
            fresh = {user for user, name in spelled.get(path.rsplit("/", 1)[-1], ())
                     if user not in seen and path in nearest(name, user, twins)}
            seen |= fresh
            queue += fresh
    named = {Path(path).name for path in carried}

    @functools.cache
    def names_carrier(path: str) -> bool:
        return any(name in texts[path] for name in named)

    @functools.cache
    def reaches_carrier(start: str) -> bool:
        waiting, seen = {start} & texts.keys(), set()
        while waiting:
            path = waiting.pop()
            if names_carrier(path):
                return True
            seen.add(path)
            waiting |= {near for name in imports[path] for near in nearest(name, path, twins) if near in texts} - seen
        return False

    parsed = python_reader(twins, source, reaches_carrier)

    def copied_names(probe: str) -> set:
        if probe.endswith(".sh"):
            return shell_copies(texts[probe], tuple(texts[near] for name in imports[probe]
                                                    for near in nearest(name, probe, twins) if near in texts))
        names = parsed(probe) if may_copy(texts[probe]) else None
        return python_copies(names) if names else set()

    result = {}
    for probe in probes & set(texts):
        if not reaches_carrier(probe):
            continue
        put = {path for name in copied_names(probe) for path in nearest(name, probe, twins)}
        subjects = set().union(*(carried[path] for path in put if path in carried))
        if subjects:
            result[probe] = subjects
    return result
