#!/usr/bin/env python3
"""Разрез судьи на части: равен ли он прежнему файлу.

Очередь слияния судит ветку, правящую суд, версией master. Разрезанную точку входа к её же частям из
master не приложить: частей там нет, а паспорта частей и вызовы — в ветке. Поэтому разрез доказывается:
склейка частей обязана быть прежним файлом с точностью до загрузчика, и тогда разрезанный судья ветки
и есть судья master — подменять его нечем и незачем.

Python: функции и классы те же побайтно, имя связано один раз, прочие верхние узлы те же и в том же
порядке, загрузчик — слово в слово LOADER. Функция вправе сменить место, пока верхний уровень этого не
видит: не через узел, который до неё дотягивается или читает пространство имён, и не сама с декоратором или
вычисляемым умолчанием. Оболочка: строки те же и в том же порядке, пустые свободны только на швах, а шов
стоит между целыми командами. Не судятся комментарии между узлами Python (кроме двух первых строк точки
входа: запуск и кодировка) и шапка части.

    python3 scripts/lib/split_proof.py <база> <вершина> <точка входа>   — код 0: разрез равен, 1: нет
"""
from __future__ import annotations

import ast
import builtins
import itertools
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Callable, Iterable, Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent))
import demon_parts  # noqa: E402

Read = Callable[[str], "bytes | None"]   # путь от корня → содержимое в судимой версии

# Загрузчик после кортежа PARTS. Один на все разрезы судей: любое отличие от него — чужой код в судье.
LOADER = '''
PART_FILES = tuple(Path(__file__).resolve().parent / "lib" / f"{head}{{part}}.py" for part in PARTS)
for _part in PART_FILES:
    try:
        _text = _part.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ImportError(f"{name}: нет части {{_part}}: раскладка не закончена, повтори позже") from None
    exec(compile(_text, str(_part), "exec"), globals())
del _part, _text
'''
LOADER_NAMES = {"PARTS", "PART_FILES", "_part", "_text"}
DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
# Кто этим пользуется на верхнем уровне, видит, какие функции уже определены.
NAMESPACE_READERS = {"globals", "locals", "vars", "dir", "eval", "exec", "__import__", "*"}
OWN_MODULE = {"modules", "__name__"}   # sys.modules[__name__]; одно modules — загрузка чужого файла модулем
PART_SOURCE = re.compile(r'[ \t]*source "\$(HARNESS_SCRIPTS|SCRIPTS_REAL)/lib/([A-Za-z0-9_.]+)"[ \t]*')


class Unequal(Exception):
    """Разрез не равен прежнему файлу; текст — чем."""


def is_parts(node: ast.stmt) -> bool:
    return isinstance(node, ast.Assign) and [ast.unparse(t) for t in node.targets] == ["PARTS"]


def loaded(entry: str, source: bytes | None) -> list[str]:
    """Части, которые точка входа грузит сама, в порядке загрузки; у неразрезанного файла — пусто."""
    if source is None:
        return []
    if entry.endswith(".sh"):
        text = source.decode("utf-8", errors="replace")
        mask = demon_parts.shell_mask(entry, text)
        found = (PART_SOURCE.fullmatch(line) for line in text.split("\n")) if mask else ()
        paths = [demon_parts.LIB + called.group(2) for called in found if called]
        return [path for path in paths if Path(path).match(mask)]
    if not entry.endswith(".py") or not all(mark in source for mark in demon_parts.PY_MARKS):
        return []
    try:
        tree = ast.parse(source)
        mask = demon_parts.python_mask(tree)
        names = [name for node in tree.body if is_parts(node) for name in ast.literal_eval(node.value)]
    except (SyntaxError, ValueError):   # битый судья красен сам: его собственный суд не запустится
        return []
    return [mask.replace("*", name) for name in names] if mask else []


def text_of(read: Read, path: str) -> str:
    source = read(path)
    if source is None:
        raise Unequal(f"нет файла {path}")
    return source.decode("utf-8")


def pieces(text: str) -> list[tuple[ast.stmt, str]]:
    """[(верхний узел, его строки вместе с декораторами)]."""
    if "\r" in text:   # для python это конец строки: номера строк узлов разошлись бы с текстом
        raise Unequal("в файле есть возврат каретки (CR)")
    lines = text.split("\n")
    return [(node, "\n".join(lines[min([node.lineno, *(d.lineno for d in getattr(node, "decorator_list", []))]) - 1:
                                   node.end_lineno])) for node in ast.parse(text).body]


def glued(entry: str, read: Read) -> list[tuple[ast.stmt, str]]:
    """Верхние узлы точки входа, где загрузчик заменён узлами частей."""
    if Path(entry).parent / "lib" != Path(demon_parts.LIB):
        raise Unequal(f"загрузчик возьмёт части из {Path(entry).parent}/lib, а судятся части из {demon_parts.LIB}")
    whole = pieces(text_of(read, entry))
    at = next((i for i, (node, _) in enumerate(whole) if is_parts(node)), len(whole))
    parts = loaded(entry, read(entry))
    head = Path(demon_parts.python_mask(ast.parse(text_of(read, entry))) or "").name.removesuffix("*.py")
    loader = ast.parse(LOADER.format(head=head, name=Path(entry).name)).body
    after = at + 1 + len(loader)
    if [ast.dump(node) for node, _ in whole[at + 1:after]] != [ast.dump(node) for node in loader]:
        raise Unequal("загрузчик частей — не образец LOADER из scripts/lib/split_proof.py")
    return whole[:at] + [piece for part in parts for piece in pieces(text_of(read, part))] + whole[after:]


def bound_names(nodes: list[ast.stmt]) -> Counter:
    """Сколько раз модуль связывает имя: верхний уровень и global внутри функций."""
    names: Counter = Counter()
    for top in nodes:
        for node in ast.walk(top):
            if isinstance(node, ast.Global):
                names.update(node.names)
        for node in [top] if isinstance(top, DEFINITIONS) else ast.walk(top):
            if isinstance(node, (*DEFINITIONS, ast.ExceptHandler)) and node.name:
                names[node.name] += 1
            elif isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
                names[node.id] += 1
            elif isinstance(node, ast.alias):
                names[(node.asname or node.name).split(".")[0]] += 1
    return names


def executed(node: ast.AST) -> Iterator[ast.AST]:
    """Узлы, которые исполняет сам верхний уровень: тело функции ждёт вызова, декоратор и умолчание — нет."""
    yield node
    inner = ast.iter_child_nodes(node)
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        inner = [*getattr(node, "decorator_list", []), *node.args.defaults, *filter(None, node.args.kw_defaults)]
    for child in inner:
        yield from executed(child)


def is_movable(node: ast.stmt, names: Counter) -> bool:
    """Функция, чьё определение ничего не вычисляет: где она стоит, ей самой безразлично. Умолчание —
    константа или имя, у которого за всю жизнь модуля одно значение."""
    def same_anywhere(inner: ast.AST) -> bool:
        if isinstance(inner, ast.Name):
            return names[inner.id] <= (0 if hasattr(builtins, inner.id) else 1)
        return isinstance(inner, (ast.Constant, ast.Tuple, ast.expr_context))
    return (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.decorator_list
            and all(map(same_anywhere, list(executed(node))[1:])))


def mentioned(nodes: Iterable[ast.AST]) -> set[str]:
    return {n.id if isinstance(n, ast.Name) else n.attr if isinstance(n, ast.Attribute) else n.name
            for n in nodes if isinstance(n, (ast.Name, ast.Attribute, ast.alias))}


def reach(names: set[str], behind: dict[str, set[str]]) -> set[str]:
    """Имена, до которых узел дотягивается сам и через функции и значения, которые называет."""
    seen, todo = set(), set(names)
    while todo:
        name = todo.pop()
        seen.add(name)
        todo |= behind.get(name, set()) - seen
    return seen


def order(whole: list[tuple[ast.stmt, str]], names: Counter) -> tuple[list[str], dict[str, str]]:
    """(узлы, чьё место закреплено; {свободная функция: последний узел до неё, который до неё дотягивается})."""
    behind: dict[str, set[str]] = {}
    for node, _ in whole:
        for name in bound_names([node]):
            behind.setdefault(name, set()).update(mentioned(ast.walk(node)))
    functions = {node.name for node, _ in whole if isinstance(node, DEFINITIONS)}
    fixed, places, seen_by = [], {}, {}
    for node, text in whole:
        if is_movable(node, names):
            places[node.name] = seen_by.get(node.name, "")
            continue
        fixed.append(text)
        reached = reach(mentioned(executed(node)), behind)
        label = f"{first_line(text)} (закреплённый узел {len(fixed)})"
        reads_all = reached & NAMESPACE_READERS or OWN_MODULE <= reached
        seen_by |= dict.fromkeys(functions if reads_all else functions & reached, label)
    return fixed, places


def first_line(text: str) -> str:
    return text.split("\n", 1)[0][:100]


def launch_lines(text: str) -> list[str]:
    """Комментарии, которые исполняются: #! и кодировка — их ищут в двух первых строках."""
    return [line for line in text.split("\n")[:2] if line.startswith("#!") or re.match(r"[ \t\f]*#.*coding[:=]", line)]


def compare_python(entry: str, before: Read, after: Read) -> None:
    if launch_lines(text_of(before, entry)) != launch_lines(text_of(after, entry)):
        raise Unequal("другая строка запуска (#!) или кодировка в начале точки входа")
    old, new = (glued(entry, read) if loaded(entry, read(entry)) else pieces(text_of(read, entry))
                for read in (before, after))
    count_old, count_new = Counter(text for _, text in old), Counter(text for _, text in new)
    if gone := list(count_old - count_new):
        raise Unequal(f"пропало или изменено: {first_line(gone[0])}")
    if extra := list(count_new - count_old):
        raise Unequal(f"появилось: {first_line(extra[0])}")
    names = bound_names([node for node, _ in old])
    if twice := [n.name for n, _ in old if isinstance(n, DEFINITIONS) and names[n.name] > 1]:
        raise Unequal(f"имя {twice[0]} связано дважды: какая версия победит, решает порядок частей")
    if taken := sorted(LOADER_NAMES & set(names)):
        raise Unequal(f"имя {taken[0]} занято самим файлом, а загрузчик его перезапишет")
    (fixed_old, places_old), (fixed_new, places_new) = order(old, names), order(new, names)
    if fixed_old != fixed_new:
        was = next(was for was, now in zip(fixed_old, fixed_new) if was != now)
        raise Unequal(f"узлы, чей порядок виден, идут в другом порядке, первым сдвинут: {first_line(was)}")
    if moved := [name for name, place in places_old.items() if places_new[name] != place]:
        raise Unequal(f"функция {moved[0]} перенесена через узел, который до неё дотягивается: "
                      f"{places_old[moved[0]] or places_new[moved[0]]}")


def whole_commands(name: str, text: str) -> None:
    """Кусок, оборванный посреди команды, heredoc или функции, склеивается верно, а исполняется иначе."""
    checked = subprocess.run(["bash", "-n"], input=text, capture_output=True, text=True)
    if checked.returncode or checked.stderr or text.rstrip("\n").endswith("\\"):
        raise Unequal(f"{name} сам по себе не разбирается: {first_line(checked.stderr) or 'обрыв на обратной черте'}")


def trimmed(lines: list[str]) -> list[str]:
    """Строки без пустых по краям."""
    full = [number for number, line in enumerate(lines) if line.strip(" \t")]
    return lines[full[0]:full[-1] + 1] if full else []


def segments(entry: str, read: Read) -> list[list[str]]:
    """Куски по порядку исполнения: строки точки входа между source частей и сами части без шапки."""
    text = text_of(read, entry)
    parts, found, own = loaded(entry, read(entry)), [], []
    # Строки режет только \n, как bash: splitlines() видит конец строки и в U+2028, а bash там — тот же комментарий.
    for line in text.split("\n"):
        called = PART_SOURCE.fullmatch(line)
        part = demon_parts.LIB + called.group(2) if called else None
        if part not in parts:
            own.append(line)
            continue
        body = text_of(read, part)
        if "BASH_SOURCE" in body:
            raise Unequal(f"{part} читает BASH_SOURCE: в части это другой путь")
        whole_commands(part, body)
        found += [own, re.sub(r"\A(?:#[^\n]*\n|[ \t]*\n)+", "", body).split("\n")]
        if not any(before.startswith(called.group(1) + "=") for piece in found[::2] for before in piece):
            raise Unequal(f"до source {part} точка входа не присваивает {called.group(1)}: часть не загрузится")
        own = []
    found.append(own)
    for piece in found[::2] if parts else ():
        whole_commands(f"кусок {entry} у source", "\n".join(piece))
    return [lines for piece in found if (lines := trimmed(piece))]


def compare_shell(entry: str, before: Read, after: Read) -> None:
    old = [line for piece in segments(entry, before) for line in piece]
    for piece in segments(entry, after):
        old = old[next((number for number, line in enumerate(old) if line.strip(" \t")), len(old)):]
        rest, old = old[:len(piece)], old[len(piece):]
        if rest != piece:
            was, now = next(pair for pair in itertools.zip_longest(rest, piece, fillvalue="конец файла")
                            if pair[0] != pair[1])
            raise Unequal(f"строки расходятся: было «{first_line(was)}», стало «{first_line(now)}»")
    if left := trimmed(old):
        raise Unequal(f"строки расходятся: было «{first_line(left[0])}», стало «конец файла»")


def difference(entry: str, before: Read, after: Read) -> str:
    """Чем файл со своими частями отличается от прежнего; пусто — равен."""
    try:
        (compare_shell if entry.endswith(".sh") else compare_python)(entry, before, after)
    except Unequal as unequal:
        return str(unequal)
    except (SyntaxError, UnicodeDecodeError) as broken:
        return f"не разобран: {broken}"
    return ""


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("нужно: split_proof.py <база> <вершина> <точка входа>", file=sys.stderr)
        return 2
    base, tip, entry = argv

    def reader(ref: str) -> Read:
        def read(path: str) -> bytes | None:
            shown = subprocess.run(["git", "cat-file", "blob", f"{ref}:{path}"], capture_output=True)
            return shown.stdout if shown.returncode == 0 else None
        return read

    parts = loaded(entry, reader(tip)(entry))
    why = difference(entry, reader(base), reader(tip))
    print(f"{entry}: частей {len(parts)}, " + (f"НЕ равен {base}: {why}" if why else f"равен {base}"))
    return 1 if why else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
