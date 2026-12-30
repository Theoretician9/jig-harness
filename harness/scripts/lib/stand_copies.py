"""Что проба кладёт в свой стенд — для выбора проверок (select-checks.py, правило «кладёт в стенд»).

Проба, которая копирует файлы ПОИМЁННО, судит их и всё, что они импортируют: новый импорт
положенного файла в таком стенде отсутствует. Каталог целиком (`cp -r lib`, `*.py`) не в счёт:
новый сосед приедет с ним сам. Разбор статический: имя, которое стенд получает доводом функции
оболочки или из чужого модуля, не видно.
"""
import ast
import re
from collections import defaultdict
from pathlib import Path

FILE_NAME = re.compile(r"[\w.-]+(?:/[\w.-]+)*\.[A-Za-z]\w*")
SHELL_COPY = re.compile(r"(?m)(?:^|[;&|({]|\b(?:do|then|else)\b)\s*(?:cp|ln|install)\s+([^;|&\n]+)")
SHELL_LOOP = re.compile(r"\bfor (\w+) in ([^;\n]+)")
SHELL_VALUE = re.compile(r"""(?m)(?:^|[\s;])(\w+)=("[^"\n]*"|'[^'\n]*'|\S+)""")
SHELL_VARIABLE = re.compile(r"\$\{?(\w+)")
SHELL_SOURCE = re.compile(r"(?m)^\s*(?:source|\.)\s+(\S+)")
REDIRECT = re.compile(r"\d?>\S*")
PYTHON_IMPORT = re.compile(r"(?m)^\s*(?:from\s+(\w+)\s+import|import\s+([\w, ]+))")
PYTHON_COPIES = {"copy", "copy2", "copyfile", "symlink", "symlink_to"}
PYTHON_WRITES = {"write_text", "write_bytes"}
PYTHON_READS = {"read_text", "read_bytes"}
# Отсев до разбора ast, главной цены: без этих слов проба ничего поимённо не кладёт.
PYTHON_COPY_WORD = re.compile(r"\b(?:copy2?|copyfile|symlink(?:_to)?|read_text|read_bytes)\(")


def shell_copies(text: str) -> set:
    """Имена файлов в источниках cp, ln и install: сами слова и значения их переменных."""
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
    return found


def called_name(call: ast.Call) -> str:
    return getattr(call.func, "attr", getattr(call.func, "id", ""))


class PythonNames:
    """Имя в модуле → выражения, которые ему присвоены: присваивание, цикл, довод функции.
    Области видимости не различаются: лишний источник берёт лишнюю пробу, а не теряет нужную."""

    def __init__(self, text: str):
        nodes = list(ast.walk(ast.parse(text)))
        self.calls = [n for n in nodes if isinstance(n, ast.Call)]
        self.values = defaultdict(list)
        functions = {n.name: [a.arg for a in n.args.args if a.arg != "self"]
                     for n in nodes if isinstance(n, ast.FunctionDef)}
        for node in nodes:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    self.bind(target, node.value)
            elif isinstance(node, (ast.For, ast.comprehension)):
                self.bind(node.target, node.iter)
        for call in self.calls:
            for parameter, value in zip(functions.get(called_name(call), ()), call.args):
                self.values[parameter].append(value)

    def bind(self, target: ast.expr, value: ast.expr) -> None:
        for name in ast.walk(target):
            if isinstance(name, ast.Name):
                self.values[name.id].append(value)

    def paths(self, node: ast.AST, seen: set) -> set:
        """Строки, из которых складывается путь; `A / "lib" / "x.py"` — одной строкой."""
        if isinstance(node, ast.Constant):
            return {node.value} if isinstance(node.value, str) else set()
        if isinstance(node, ast.Name):
            if node.id in seen:
                return set()
            seen.add(node.id)
            return set().union(*(self.paths(value, seen) for value in self.values.get(node.id, ())))
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            folder = node.left.right if isinstance(node.left, ast.BinOp) else None
            prefix = f"{folder.value}/" if isinstance(folder, ast.Constant) else ""
            return {prefix + tail for tail in self.paths(node.right, seen)}
        return set().union(*(self.paths(child, seen) for child in ast.iter_child_nodes(node)))


def python_copies(text: str) -> set:
    """Имена файлов в источниках shutil.copy*, symlink и `write_text(<файл>.read_text())`."""
    names = PythonNames(text)
    sources = []
    for call in names.calls:
        name = called_name(call)
        if name in PYTHON_COPIES:
            sources += call.args[:1]
        elif name in PYTHON_WRITES:
            sources += [inner.func.value for inner in ast.walk(call)
                        if isinstance(inner, ast.Call) and called_name(inner) in PYTHON_READS
                        and isinstance(inner.func, ast.Attribute)]
    return {found for source in sources for path in names.paths(source, set()) for found in FILE_NAME.findall(path)}


def copied_names(text: str, suffix: str) -> set:
    """Хвосты путей, которые файл проверки кладёт поимённо; text — без комментариев."""
    if suffix == ".sh":
        return shell_copies(text)
    if not PYTHON_COPY_WORD.search(text):
        return set()
    try:
        return python_copies(text)
    except SyntaxError:         # битую пробу назовут её собственные ворота
        return set()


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


def stand_subjects(texts: dict, probes: set, files: list, tree: list) -> dict:
    """Проба → файлы из files, которые она кладёт в стенд сами или как импорт положенного.

    texts — путь → текст без комментариев; tree — пути дерева. Пробы, чей текст не называет ни
    одного файла-носителя, не разбираются: разбор всех проб стоил бы выбору десятки секунд."""
    twins = defaultdict(set)
    for path in {*tree, *files}:
        twins[Path(path).name].add(path)
    spelled = defaultdict(list)             # имя файла → (кто импортирует, как назвал)
    for path, text in texts.items():
        for name in imported_names(text, path[path.rfind("."):]):
            spelled[name.rsplit("/", 1)[-1]].append((path, name))
    carried = defaultdict(set)              # файл → правленые файлы, что едут в стенд вместе с ним
    for changed in files:
        queue, seen = [changed], {changed}
        while queue:
            path = queue.pop()
            carried[path].add(changed)
            fresh = {user for user, name in spelled.get(path.rsplit("/", 1)[-1], ())
                     if user not in seen and path in nearest(name, user, twins)}
            seen |= fresh
            queue += fresh
    named = {Path(path).name for path in carried}
    result = {}
    for probe in probes & set(texts):
        if not any(name in texts[probe] for name in named):
            continue
        put = {path for name in copied_names(texts[probe], Path(probe).suffix) for path in nearest(name, probe, twins)}
        subjects = set().union(*(carried[path] for path in put if path in carried))
        if subjects:
            result[probe] = subjects
    return result
