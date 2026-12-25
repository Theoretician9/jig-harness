"""Части демонов: файл, разрезанный на подключаемые куски, гейты судят как одно целое.

Точка входа остаётся на своём месте, функции лежат в scripts/lib и приходят через source.
Гейт, который спрашивает «есть ли в файле и заведение карточки, и её снятие», на куске ответил
бы неверно: заведение в одной части, снятие в другой. А гейт, который обходит harness/demons,
куски не увидел бы вовсе.

Номер строки в склеенном тексте за концом точки входа — это строка части, а не точки входа.

    python3 scripts/lib/demon_parts.py — у каждой точки входа её части и строк всего
"""
from __future__ import annotations

import re
from pathlib import Path

PARTS = {"harness/demons/session-warden.sh": "scripts/lib/warden_*.sh",
         "scripts/tg-dispatcher.sh": "scripts/lib/dispatcher_*.sh",
         "scripts/publish.sh": "scripts/lib/publish_*.sh"}
# Каталог своих скриптов точка входа зовёт по-своему: publish.sh держит его в SCRIPTS_REAL с давних пор.
SOURCE_LINE = re.compile(r'^\s*source "\$(?:HARNESS_SCRIPTS|SCRIPTS_REAL)/lib/([\w.]+)"\s*$')


def parts_of(root: Path, entry: str) -> list[Path]:
    """Части точки входа по порядку имён; у неразрезанного файла — пусто."""
    return sorted(Path(root).glob(PARTS[entry])) if entry in PARTS else []


def all_parts(root: Path) -> list[Path]:
    return [path for entry in PARTS for path in parts_of(root, entry)]


def entries_of(files: list[str]) -> list[str]:
    """Точки входа, чьи части есть среди файлов."""
    return [entry for entry, pattern in PARTS.items() if any(Path(f).match(pattern) for f in files)]


def entry_of(path: str) -> str | None:
    """Точка входа, частью которой служит файл; у обычного файла — None."""
    return next((entry for entry, pattern in PARTS.items() if Path(path).match(pattern)), None)


def whole_of(path: str) -> str:
    """Файл, который гейт судит как целое: у части — её точка входа, у прочих — он сам."""
    return entry_of(path) or path


def inline(root: Path, entry: str) -> str:
    """Текст точки входа, где каждая часть раскрыта на месте своего source: порядок исполнения."""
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
    entry = next((e for e in PARTS if posix.endswith("/" + e)), None)
    if entry is None:
        return Path(path).read_text(encoding="utf-8", errors="replace")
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
