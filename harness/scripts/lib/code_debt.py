"""Долг кода: длина файлов и функций, их отметки и правило, по которому отметка опускается.

Общее для гейта коммита (check-code-debt.py) и сборщика отметок (build-code-debt.py): правило
опускания обязано быть одним, иначе очередь слияния и коммит поправляли бы друг друга.
"""
import ast
import importlib.util
import re
import sys
from pathlib import Path

LIB = Path(__file__).resolve().parent
sys.path.insert(0, str(LIB))
from config import из_файла, путь_harness_conf  # noqa: E402
from own_place import parsed  # noqa: E402

MARKS = "docs/code-debt.yaml"
HARNESS_PATHS = ("scripts/", "harness/")
RESERVE_MIN = 30
NAME = r"[^\s()=$\"'`;|&<>#{}]+"
SHELL_FUNCTION = re.compile(
    rf"^([ \t]*)(?:function[ \t]+({NAME})(?:[ \t]*\([ \t]*\))?|({NAME})[ \t]*\([ \t]*\))[ \t]*(\{{.*)?$")
MARK_LINE = re.compile(r"^(.+): (\d+)$")


def code_extensions():
    spec = importlib.util.spec_from_file_location("check_file_names", LIB.parent / "check-file-names.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.расширения_кода()


class Limits:
    def __init__(self):
        conf = из_файла(путь_harness_conf())
        self.file = int(conf.get("CODE_FILE_LINES_MAX") or 1200)
        self.function = int(conf.get("CODE_FUNCTION_LINES_MAX") or 150)
        self.reserve_pct = int(conf.get("CODE_DEBT_RESERVE_PCT") or 5)
        self.extensions = code_extensions()

    def of(self, key):
        return self.function if "::" in key else self.file

    def reserve(self, mark):
        return max(RESERVE_MIN, mark * self.reserve_pct // 100)

    def is_code(self, path):
        return path.endswith(self.extensions) and not path.startswith(".tasks/")


# ── Разбор кода ─────────────────────────────────────────────────────────────

def shell_functions(text):
    """(имя, строк, верхний ли уровень); тело кончается скобкой на отступе определения."""
    lines = text.splitlines()
    for number, line in enumerate(lines):
        found = SHELL_FUNCTION.match(line)
        if not found:
            continue
        indent, name, body = found[1], found[2] or found[3], found[4]
        if body is None and not (number + 1 < len(lines) and lines[number + 1].lstrip().startswith("{")):
            continue
        end = number
        if not (body or "").rstrip().endswith("}"):
            end = next((i for i in range(number + 1, len(lines)) if lines[i].startswith(indent + "}")), number)
        yield name, end - number + 1, not indent


def python_functions(text):
    try:
        queue = [(parsed(text), True)]
    except (SyntaxError, ValueError):       # синтаксис судит свой гейт
        return
    while queue:                            # только операторы: обход выражений втрое дороже
        parent, top = queue.pop()
        for field in ("body", "orelse", "finalbody", "handlers", "cases"):
            for node in getattr(parent, field, ()):
                is_function = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                if is_function:
                    yield node.name, node.end_lineno - node.lineno + 1, top
                queue.append((node, top and not is_function and not isinstance(node, ast.ClassDef)))


def functions(path, text):
    if path.endswith(".py"):
        return list(python_functions(text))
    return list(shell_functions(text)) if path.endswith(".sh") else []


def sizes(path, text, found):
    """{путь: строк, путь::функция: строк}; у одноимённых функций файла — длиннейшая."""
    result = {path: len(text.splitlines())}
    for name, lines, _ in found:
        key = f"{path}::{name}"
        result[key] = max(lines, result.get(key, 0))
    return result


# ── Отметки ─────────────────────────────────────────────────────────────────

def parse_marks(text):
    return {found[1]: int(found[2]) for found in map(MARK_LINE.match, text.splitlines()) if found}


def dump_marks(marks):
    head = "# Отметки долга кода: ведёт scripts/build-code-debt.py, руками не править.\n"
    return head + "".join(f"{key}: {marks[key]}\n" for key in sorted(marks))


def lowered(mark, now, key, limits):
    """Отметка после изменения: в пределе — снята, короче запаса — опущена, иначе прежняя."""
    if now <= limits.of(key):
        return 0
    return now if mark - now > limits.reserve(mark) else mark


def measured(files, limits):
    """Отметки с нуля: всё, что сейчас длиннее предела. files — пары (путь, текст)."""
    return {key: now for path, text in files
            for key, now in sizes(path, text, functions(path, text)).items() if now > limits.of(key)}
