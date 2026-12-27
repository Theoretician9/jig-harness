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
import re
from pathlib import Path

PARTS = {"harness/demons/session-warden.sh": "scripts/lib/warden_*.sh",
         "scripts/tg-dispatcher.sh": "scripts/lib/dispatcher_*.sh",
         "scripts/publish.sh": "scripts/lib/publish_*.sh"}
# Части Python исполняются exec в пространстве имён точки входа по её кортежу PARTS. Гейтам оболочки
# (all_parts, fold, inline) они чужие; им нужны выбор проверок и ключ кэша: правка части — правка входа.
PY_PARTS = {"scripts/update.py": "scripts/lib/updater_*.py",
            "scripts/merge-queue.py": "scripts/lib/merge_queue_*.py",
            "scripts/hooks/guard_bash.py": "scripts/lib/guard_*.py"}
# Раскладчик живёт только в пакете, а его части — в scripts/lib проекта и пакета. Корень для него — каталог
# harness пакета; в проекте файла нет, поэтому гейты, обходящие PARTS, его точку входа не ищут,
# а пробы его частей названы в release-train.yaml, «входы_проб».
PACKAGE_PARTS = {"razlozhit-harnes.sh": "scripts/lib/layout_*.sh"}
PACKAGE_LOADER = "layout_parts.sh"   # точка входа зовёт его одного, а он — все прочие части
# Каталог своих скриптов точка входа зовёт по-своему: publish.sh держит его в SCRIPTS_REAL с давних пор.
PY_LOADER = re.compile(r"^for _part\b[^\n]*:\n.*?^del _part\b[^\n]*\n", re.M | re.S)
SOURCE_LINE = re.compile(r'^\s*source "\$(?:HARNESS_SCRIPTS|SCRIPTS_REAL)/lib/([\w.]+)"\s*$')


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
    here = Path(__file__).resolve().parent.parent.parent
    for entry in PARTS:
        found = parts_of(here, entry)
        total = sum(len(p.read_text(encoding="utf-8").splitlines()) for p in [here / entry, *found])
        print(f"{entry}: частей {len(found)}, строк всего {total}: {', '.join(p.name for p in found)}")
