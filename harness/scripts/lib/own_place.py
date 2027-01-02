#!/usr/bin/env python3
"""Где код ищет данные проекта от своего места.

Код может стоять в папке версии (roots.py), и путь от своего места приведёт туда, где данных
проекта нет. Случай — выражение, которое от __file__, корень_дерева() или BASH_SOURCE доходит до корня
проекта и не идёт дальше в код (scripts, harness, UNIFIED). Чинит project_root(<прежний корень>).

Путь считается без запуска кода: кортеж частей от корня проекта, () — сам корень, None — не от своего места.

    own_place.py [файл…]     случаи файлов; без доводов — всего кода харнеса
"""
import ast
import posixpath
import re
import sys
from fnmatch import fnmatchcase
from functools import lru_cache
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import demon_parts  # noqa: E402
from roots import project_root  # noqa: E402

HARNESS_PATHS = ("scripts/", "harness/")
CODE = {"scripts", "harness", "UNIFIED", "config"}      # config — место настроек в раскладке пакета
SAME = {"Path", "_Path", "str", "resolve", "absolute", "abspath", "realpath", "normpath", "fspath", "expanduser"}
FALLBACK = {"get", "getenv"}
JOIN = {"join", "joinpath"}
ROOT_DOORS = {"project_root", "versions_folder"}
COMPARED = {"relative_to", "is_relative_to"}
UNKNOWN = "*"
# Код, который у копии на папке версии данных проекта не ищет: сборка и установка пакета, проверки самого
# харнеса, стенды проб. Остальной файл со случаем не даёт включить версию (untranslated).
NOT_AT_COPY = {
    "harness/BUILD-SKILLS.py", "scripts/build-live-check-list.py", "scripts/build-public.py", "scripts/capability.sh",
    "scripts/check-docker-calls.py", "scripts/check-install-root.py", "scripts/check-process-library.py",
    "scripts/check-sample-config-keys.py", "scripts/check-secret-in-logs.py", "scripts/check-stack-registry.py",
    "scripts/gates.sh", "scripts/install-new.py", "scripts/install-probe.sh", "scripts/install-user.sh",
    "scripts/lib/layout_selftest_history.sh", "scripts/lib/process_library.py", "scripts/lib/update_stand.py",
    "scripts/lib/warden_selftest.sh", "scripts/mutation-probe.sh", "scripts/panel-unit.sh", "scripts/publish.sh",
    "scripts/select-checks.py"}
ROOTS = {"scripts/lib/roots.py", "scripts/lib/roots.sh"}        # сами и отдают оба корня


def outside(path):
    return path is not None and path[:1] != (UNKNOWN,) and (not path or path[0] not in CODE)


def step(path, more):
    joined = posixpath.normpath(posixpath.join("/", *path, more))
    return tuple(part for part in joined.split("/") if part)


# ── Python ──────────────────────────────────────────────────────────────────

class PythonPlaces(ast.NodeVisitor):
    def __init__(self, path):
        self.path, self.names, self.found = path, {}, []

    def place(self, node):
        if isinstance(node, ast.Name):
            return tuple(self.path.split("/")) if node.id == "__file__" else self.names.get(node.id)
        if isinstance(node, ast.BoolOp):        # окружение or своё место: место стоит последним
            return self.first(reversed(node.values))
        if isinstance(node, ast.IfExp):
            return self.first((node.orelse, node.body))
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            return self.joined(self.place(node.left), [node.right])
        if isinstance(node, ast.Attribute) and node.attr == "parent":
            base = self.place(node.value)
            return None if base is None else base[:-1]
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) and node.value.attr == "parents":
            base = self.place(node.value.value)
            up = node.slice.value if isinstance(node.slice, ast.Constant) else None
            # Выше корня проекта данных проекта нет: так обновлятор узнаёт своё извлечение.
            if base is None or not isinstance(up, int) or up >= len(base):
                return None
            return base[:len(base) - up - 1]
        return self.called(node) if isinstance(node, ast.Call) else None

    def first(self, nodes):
        return next((path for path in map(self.place, nodes) if path is not None), None)

    def joined(self, base, parts):
        for part in parts if base is not None else ():
            base = step(base, part.value) if isinstance(part, ast.Constant) and isinstance(part.value, str) \
                else (*base, UNKNOWN)
        return base

    def called(self, node):
        function = node.func
        name = getattr(function, "attr", getattr(function, "id", ""))
        receiver = self.place(function.value) if isinstance(function, ast.Attribute) else None
        if name == "корень_дерева":
            return ()
        if name in SAME:
            return receiver if receiver is not None else self.first(node.args[:1])
        if name == "dirname" and node.args:
            base = self.place(node.args[0])
            return None if base is None else base[:-1]
        if name in JOIN:
            return self.joined(receiver, node.args) if receiver is not None \
                else self.joined(self.first(node.args[:1]), node.args[1:])
        return self.first(node.args[-1:]) if name in FALLBACK else None

    def bind(self, body):
        """Имена корня и мест кода; имя пути к данным не помним: случай — там, где путь собран."""
        rows = [node for top in body for node in own_nodes(top)
                if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)]
        for node in sorted(rows, key=lambda row: row.lineno):
            path = self.place(node.value)
            if path == () or path and not outside(path):
                self.names[node.targets[0].id] = path
            else:
                self.names.pop(node.targets[0].id, None)

    def visit(self, node):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            self.function(node)
        elif isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) and self.place(node.value) == ():
            return                              # имя корня — ещё не данные, судим его дела
        elif isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) in ROOT_DOORS:
            return
        elif compared := self.compared(node):
            for part in compared:
                if self.place(part) != ():      # сравнить корень — не искать по нему данные
                    self.visit(part)
        elif isinstance(node, ast.expr) and not isinstance(getattr(node, "ctx", None), ast.Store) \
                and (path := self.place(node)) is not None:
            if outside(path):
                self.found.append((node.lineno, ast.unparse(node)))
        else:
            self.generic_visit(node)

    @staticmethod
    def compared(node):
        if isinstance(node, ast.Compare):
            return [node.left, *node.comparators]
        function = getattr(node, "func", None)
        return [function.value, *node.args] if getattr(function, "attr", "") in COMPARED else []

    def function(self, node):
        for default in (*node.args.defaults, *filter(None, node.args.kw_defaults)):
            self.visit(default)
        before = dict(self.names)
        for argument in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
            self.names.pop(argument.arg, None)
        body = [node.body] if isinstance(node, ast.Lambda) else node.body
        self.bind(body)
        for child in body:
            self.visit(child)
        self.names = before


def own_nodes(top):
    """Узлы без тел вложенных функций: у них свои имена."""
    queue = [top]
    while queue:
        node = queue.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            queue.extend(ast.iter_child_nodes(node))


@lru_cache(maxsize=2)       # файл до и после: его функции и места судят по одному разбору
def parsed(text):
    return ast.parse(text)


def python_places(path, text):
    if "__file__" not in text and "корень_дерева" not in text:
        return []
    try:
        tree = parsed(text)
    except (SyntaxError, ValueError):           # синтаксис судит свой гейт
        return []
    places = PythonPlaces(path)
    places.bind(tree.body)
    for node in tree.body:
        places.visit(node)
    return places.found


# ── Bash ────────────────────────────────────────────────────────────────────
# Путь от своего места в строке заменяется на ‹части›, и обёртки вокруг него снимаются по одной.

PLACE = r'"?‹([^›]*)›"?'
OWN_FILE = re.compile(r"\$\{BASH_SOURCE(?:\[0\])?\}|\$BASH_SOURCE|\$0(?!\w)|\$\{0\}")
NOT_OURS = re.compile(r"\$\(project_root\b[^()]*\)")
KEEPS = (re.compile(rf"\$\((?:readlink -f|realpath(?: -\w+)*)(?: --)? {PLACE}\)"),
         re.compile(rf"\$\((?:CDPATH= )?cd (?:-P )?(?:-- )?{PLACE}(?: >/dev/null)?(?: 2>&1)? && pwd(?: -P)?\)"),
         re.compile(rf"\$\{{\w+:-{PLACE}\}}"))
PARENT = re.compile(rf"\$\(dirname (?:-- )?{PLACE}\)")
TAIL = re.compile(r"‹([^›]*)›/([\w.*А-Яа-яЁё-]+)")
ASSIGN = re.compile(rf"^\s*(?:local |export |readonly )*([A-Za-z_]\w*)={PLACE}(?:\s*(?:;|\|\||&&|#).*)?$")
ANY_ASSIGN = re.compile(r"^\s*(?:local |export |readonly )*([A-Za-z_]\w*)=")
NAME = re.compile(r"\$(?:\{(\w+)\}|(\w+))")


def shown(path):
    return "‹" + "/".join(path) + "›"


def parts(text):
    return tuple(part for part in text.split("/") if part)


def reduced(line, own, names):
    line = OWN_FILE.sub(lambda _: shown(own), line)
    line = NAME.sub(lambda m: shown(names[m[1] or m[2]]) if (m[1] or m[2]) in names else m[0], line)
    before = None
    while line != before:
        before = line
        line = NOT_OURS.sub("", line)
        for wrapper in KEEPS:
            line = wrapper.sub(lambda m: f"‹{m[1]}›", line)
        line = PARENT.sub(lambda m: shown(parts(m[1])[:-1]), line)
        line = TAIL.sub(lambda m: shown(step(parts(m[1]), m[2])), line)
    return line


def shell_places(path, text):
    found, names, own = [], {}, tuple(path.split("/"))
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        short = reduced(line, own, names)
        bound, assigned = ASSIGN.match(short), ANY_ASSIGN.match(line)
        if bound and (not parts(bound[2]) or not outside(parts(bound[2]))):
            names[bound[1]] = parts(bound[2])
            continue
        if assigned:
            names.pop(assigned[1], None)
        found += [(number, line.strip()) for place in re.findall(r"‹([^›]*)›", short) if outside(parts(place))]
    return found


def own_places(path, text):
    """[(строка, выражение)] случаев в файле кода харнеса. Пробы не судим: у копии они не идут."""
    if not path.startswith(HARNESS_PATHS) or posixpath.basename(path).startswith("test_") or path in ROOTS:
        return []
    if path.endswith(".py"):
        return python_places(path, text)
    return shell_places(path, text) if path.endswith(".sh") else []


def code_paths(root):
    return sorted(str(path.relative_to(root)) for top in HARNESS_PATHS for suffix in ("py", "sh")
                  for path in (root / top).rglob(f"*.{suffix}"))


def tree_places(tree, paths=(), skip=()):
    """[(файл, строка, выражение)] дерева. Часть разрезанного файла исполняется в его пространстве имён: место и
    имя корня у неё от точки входа, поэтому судится она в одном тексте с нею, а не сама по себе."""
    texts = {path: (tree / path).read_text(encoding="utf-8", errors="replace") for path in code_paths(tree)}
    masks, owners = [mask for found in demon_parts.discover(tree) for mask in found.items()], {}
    for entry, mask in masks:
        owners.update({path: entry for path in texts if fnmatchcase(path, mask)})
    for path, text in texts.items():
        if path in owners or path in skip or paths and path not in paths:
            continue
        pieces = [(path, text), *((part, texts[part]) for part, entry in owners.items() if entry == path and part not in skip)]
        lines = [(name, number) for name, piece in pieces for number, _ in enumerate(piece.splitlines(), 1)]
        whole = "\n".join("\n".join(piece.splitlines()) for _, piece in pieces)
        yield from ((*lines[at - 1], words) for at, words in own_places(path, whole))


def untranslated(tree):
    """Файлы папки версии, которые у копии искали бы данные проекта внутри неё."""
    return sorted({path for path, _, _ in tree_places(tree, skip=NOT_AT_COPY)})


def main():
    found = list(tree_places(project_root(), sys.argv[1:]))
    for path, line, text in found:
        print(f"{path}:{line}: {text[:110]}")
    print(f"данные проекта от своего места: случаев {len(found)}, файлов {len({path for path, _, _ in found})}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
