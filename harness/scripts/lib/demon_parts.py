"""Части демонов: файл, разрезанный на подключаемые куски, гейты судят как одно целое.

Точка входа остаётся на своём месте, функции лежат в scripts/lib и приходят через source.
Гейт, который спрашивает «есть ли в файле и заведение карточки, и её снятие», на куске ответил
бы неверно: заведение в одной части, снятие в другой. А гейт, который обходит harness/demons,
куски не увидел бы вовсе.

Номер строки в склеенном тексте за концом точки входа — это строка части, а не точки входа.

    python3 scripts/lib/demon_parts.py — у каждой точки входа её части и строк всего
"""
from __future__ import annotations

import ast
import os
import re
from pathlib import Path

from roots import project_root

LIB = "scripts/lib/"
# Прежние точки входа идут в этом порядке, новая встаёт следом по имени: дописывать её сюда не нужно.
ORDER = ("harness/demons/session-warden.sh", "scripts/tg-dispatcher.sh", "scripts/publish.sh",
         "scripts/update.py", "scripts/merge-queue.py", "scripts/hooks/guard_bash.py", "scripts/acceptance.py")
ENTRY_DIRS = ("harness/demons", "scripts", "scripts/hooks", "scripts/lib")   # в lib — библиотеки двери выката
# Раскладчик живёт только в пакете, а его части — в scripts/lib проекта и пакета. Корень для него — каталог
# harness пакета; в проекте файла нет, поэтому гейты, обходящие PARTS, его точку входа не ищут,
# а пробы его частей названы в release-train.yaml, «входы_проб».
PACKAGE_PARTS = {"razlozhit-harnes.sh": "scripts/lib/layout_*.sh"}
PACKAGE_LOADER = "layout_parts.sh"   # точка входа зовёт его одного, а он — все прочие части
# Дешёвые признаки: разбирается только файл, где они есть, — модуль грузят хуки и гейты, а файлов сотни.
SHELL_MARKS = (b"$HARNESS_SCRIPTS/lib/", b"$SCRIPTS_REAL/lib/")
PY_MARKS = (b"\nPARTS = (", b" in PARTS", b"exec(")
# Каталог своих скриптов точка входа зовёт по-своему: publish.sh держит его в SCRIPTS_REAL с давних пор.
PY_LOADER = re.compile(r"^for _part\b[^\n]*:\n.*?^del _part\b[^\n]*\n", re.M | re.S)
SELFTEST_OPENS = re.compile(r'^(?:if \[ "\$\{1:-\}" = "--selftest" \]; then|selftest_\w+\(\) \{(?!.*\}\s*$))')
SOURCE_LINE = re.compile(r'^\s*source "\$(?:HARNESS_SCRIPTS|SCRIPTS_REAL)/lib/([\w.]+)"\s*$')


def shell_mask(entry: str, text: str) -> str | None:
    """Маска частей оболочки: точка входа сама зовёт source файлов, названных её именем или его хвостом.

    session-warden.sh → warden_*.sh. Библиотека (config.sh, release_mark.sh) чужого имени — не часть.
    Файл из scripts/lib узнаётся только полным именем (door_checks.sh → door_checks_*.sh): хвост warden_channel.sh
    совпал с началом имени общей библиотеки, и раскладка из пакета клала эту часть после самого session-warden.sh."""
    words = Path(entry).stem.replace("-", "_").split("_")
    names = [called.group(1) for line in text.splitlines() if (called := SOURCE_LINE.match(line))]
    tails = ("_".join(words[i:]) + "_" for i in range(1 if entry.startswith(LIB) else len(words)))
    return next((f"{LIB}{tail}*.sh" for tail in tails if any(name.startswith(tail) for name in names)), None)


def python_mask(tree: ast.Module) -> str | None:
    """Маска частей Python: f"<начало>{имя}.py", где имя перебирает кортеж PARTS, и exec рядом.

    Кортеж без такой сборки пути и без exec — просто список слов: частей у файла нет.
    Загрузчик стоит на верхнем уровне: тела функций и классов не смотрим."""
    nodes = [n for top in tree.body if not isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
             for n in ast.walk(top)]
    if not any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "exec" for n in nodes):
        return None
    over_parts = {n.target.id for n in nodes if isinstance(n, (ast.For, ast.comprehension))
                  and isinstance(n.target, ast.Name) and isinstance(n.iter, ast.Name) and n.iter.id == "PARTS"}
    for node in nodes:
        match node:
            case ast.JoinedStr(values=[ast.Constant(value=head), ast.FormattedValue(value=ast.Name(id=name)),
                                       ast.Constant(value=".py")]) if name in over_parts:
                return f"{LIB}{head}*.py"
    return None


def discover(root: Path) -> tuple[dict[str, str], dict[str, str]]:
    """({точка входа оболочки: маска частей}, {точка входа Python: маска}) — из кода самих точек входа.

    Пробы (test_*) не читаются: это две трети кода, а на части они не режутся."""
    shell, python = {}, {}
    names = (f"{folder}/{name}" for folder in ENTRY_DIRS if (root / folder).is_dir() for name in os.listdir(root / folder))
    for entry in names:
        if "/test_" in entry or not entry.endswith((".sh", ".py")) or not os.path.isfile(path := f"{root}/{entry}"):
            continue
        with open(path, "rb") as file:
            source = file.read()
        if entry.endswith(".sh") and any(mark in source for mark in SHELL_MARKS):
            shell[entry] = shell_mask(entry, source.decode("utf-8", errors="replace"))
        elif entry.endswith(".py") and all(mark in source for mark in PY_MARKS):
            try:
                python[entry] = python_mask(ast.parse(source))
            except SyntaxError:   # о битом файле говорит проверка синтаксиса, прочие гейты обязаны дойти
                continue

    def ordered(found: dict) -> dict[str, str]:
        rank = {entry: number for number, entry in enumerate(ORDER)}
        return {entry: found[entry] for entry in sorted(found, key=lambda e: (rank.get(e, len(ORDER)), e)) if found[entry]}

    return ordered(shell), ordered(python)


# Дерево — то, где лежит этот файл: суд версией master узнаёт части, которых в master ещё нет.
# Части Python исполняются exec в пространстве имён точки входа по её кортежу PARTS. Гейтам оболочки
# (all_parts, fold, inline) они чужие; им нужны выбор проверок и ключ кэша: правка части — правка входа.
PARTS, PY_PARTS = discover(project_root(Path(__file__).resolve().parent.parent.parent))


def parts_of(root: Path, entry: str) -> list[Path]:
    """Части точки входа по порядку имён; у неразрезанного файла — пусто."""
    pattern = {**PARTS, **PY_PARTS, **PACKAGE_PARTS}.get(entry)
    return sorted(Path(root).glob(pattern)) if pattern else []


def all_parts(root: Path) -> list[Path]:
    """Части демонов оболочки."""
    return [path for entry in PARTS for path in parts_of(root, entry)]


def entries_of(files: list[str]) -> list[str]:
    """Точки входа, чьи части есть среди файлов."""
    return [entry for entry, pattern in {**PARTS, **PY_PARTS}.items() if any(Path(f).match(pattern) for f in files)]


def py_entry_of(path: str) -> str | None:
    """Точка входа Python, под чью маску частей попал файл; грузит ли она его, говорит loaded_parts."""
    return next((entry for entry, pattern in PY_PARTS.items() if Path(path).match(pattern)), None)


def loaded_parts(entry: str, text: str) -> list[str]:
    """Части Python, которые точка входа грузит сама: имена из её кортежа PARTS по маске PY_PARTS.

    Файл под маской, которого в кортеже нет, не исполняется никогда. Кортеж без сборки пути
    f"<начало маски>{имя}…" и без exec — просто список слов: частей у такого входа нет."""
    head, tail = PY_PARTS[entry].split("*")
    nodes = list(ast.walk(ast.parse(text)))
    builds_path = any(isinstance(n, ast.JoinedStr) and n.values and isinstance(n.values[0], ast.Constant)
                      and n.values[0].value == Path(head).name for n in nodes)
    executes = any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "exec" for n in nodes)
    if not (builds_path and executes):
        return []
    return [f"{head}{name}{tail}" for n in nodes if isinstance(n, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "PARTS" for t in n.targets)
            for name in ast.literal_eval(n.value)]


def entry_of(path: str) -> str | None:
    """Точка входа, частью которой служит файл; у обычного файла — None."""
    return next((entry for entry, pattern in PARTS.items() if Path(path).match(pattern)), None)


def whole_of(path: str) -> str:
    """Файл, который гейт судит как целое: у части — её точка входа, у прочих — он сам."""
    return entry_of(path) or path


def inline(root: Path, entry: str) -> str:
    """Текст точки входа, где каждая часть раскрыта на месте своего source (у Python — загрузчика): порядок исполнения."""
    if entry in PY_PARTS:
        text = (Path(root) / entry).read_text(encoding="utf-8")
        parts = "\n\n".join((Path(root) / part).read_text(encoding="utf-8") for part in loaded_parts(entry, text))
        whole, found = PY_LOADER.subn(lambda _: parts, text)
        if parts and found != 1:
            raise ValueError(f"{entry}: загрузчик частей не узнан, без них судить точку входа нельзя")
        return whole
    lines = []
    parts = {p.name: p for p in parts_of(root, entry)}
    for line in (Path(root) / entry).read_text(encoding="utf-8", errors="replace").splitlines(keepends=True):
        called = SOURCE_LINE.match(line)
        part = parts.get(called.group(1)) if called else None
        lines.append(part.read_text(encoding="utf-8", errors="replace") if part else line)
    return "".join(lines)


def text_at(path: Path) -> str:
    """Текст файла по пути; у точки входа — с частями из её же дерева: копия дерева судит свои части."""
    posix = Path(path).as_posix()
    entry = next((e for e in {**PARTS, **PY_PARTS, **PACKAGE_PARTS} if posix.endswith("/" + e)), None)
    if entry is None or entry in PACKAGE_PARTS:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
        called = entry and PACKAGE_LOADER in text
        parts = parts_of(Path(path).parent, entry) if called else []
        return "".join([*(p.read_text(encoding="utf-8", errors="replace") for p in parts), text])
    return inline(Path(posix[:-len(entry)]), entry)


def product_lines(text: str) -> list[tuple[int, str]]:
    """(номер, строка) без самотеста: ни блока --selftest точки входа, ни функций selftest_* её частей.

    Самотест держит свои подставные замки, срезы и зовы дверей; суд над кодом двери их не считает."""
    lines, closes = [], None
    for number, line in enumerate(text.splitlines(), 1):
        if closes is None and SELFTEST_OPENS.match(line):
            closes = "fi" if line.startswith("if ") else "}"
        if closes is None:
            lines.append((number, line))
        elif line == closes:
            closes = None
    return lines


def fold(texts: dict[str, str]) -> dict[str, str]:
    """Тексты по путям, где части приклеены к своей точке входа и сами по себе не стоят."""
    folded = dict(texts)
    for entry, pattern in PARTS.items():
        if entry not in folded:
            continue
        for name in sorted(n for n in texts if Path(n).match(pattern)):
            folded[entry] += folded.pop(name)
    return folded


if __name__ == "__main__":
    here = project_root(Path(__file__).resolve().parent.parent.parent)
    for entry in PARTS:
        found = parts_of(here, entry)
        total = sum(len(p.read_text(encoding="utf-8").splitlines()) for p in [here / entry, *found])
        print(f"{entry}: частей {len(found)}, строк всего {total}: {', '.join(p.name for p in found)}")
