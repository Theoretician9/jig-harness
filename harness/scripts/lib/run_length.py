#!/usr/bin/env python3
"""Долгий ли прогон — по прошлым замерам той же команды: пул (heavy-slot.sh) пускает короткие вперёд.

    python3 -I scripts/lib/run_length.py -- <команда> [доводы...]   # код 0 — долгая, 1 — короткая или без замера

Замеры: heavy.slot-done в $LOG_DIR/heavy-slots.jsonl (пишет пул в конце прогона), а у команды ворот,
которую пул ещё не мерил, — gate.check в $LOG_DIR/gates-timing.jsonl. Дерево помощника в пути не
различается: одна и та же проба из двух деревьев — одна команда.
"""
import json
import mmap
import os
import re
import sys
from pathlib import Path

# Три четверти проверок ворот укладываются в этот срок и занимают вместе 6 % времени всех.
SHORT_S = 120
# Самый долгий из последних: упавший сразу прогон не делает часовую пробу короткой.
LAST_RUNS = 3
# Хвост журнала пула: это недели.
TAIL_BYTES = 6_000_000
# Дерево помощника лежит внутри основного, поэтому путь снимается до последнего scripts/ или harness/.
TREE_PATH = re.compile(r"(?<!\S)/\S*/(?=(?:scripts|harness)/)")
GATE = re.compile(r'^\s*проверка "([^"$]+)" (.+)$', re.M)
# Пул пишет в журнал первые 300 знаков команды: у длинных строк общее начало — не одна команда.
WHOLE = 290


def same_name(command: str) -> str:
    return " ".join(TREE_PATH.sub("", command).split())


def row_data(line: bytes, event: str) -> dict:
    try:
        row = json.loads(line)
        return row["data"] if row["event"] == event else {}
    except (ValueError, KeyError, TypeError):
        return {}


def pool_seconds(journal: Path, name: str) -> list[float]:
    try:
        with journal.open("rb") as stream:
            stream.seek(max(0, journal.stat().st_size - TAIL_BYTES))
            lines = [line for line in stream.read().split(b"\n") if b"heavy.slot-done" in line]
    except OSError:
        return []
    rows = [row_data(line, "heavy.slot-done") for line in lines]
    return [float(row["секунд"]) for row in rows if row and same_name(row["команда"]) == name][-LAST_RUNS:]


def gate_seconds(journal: Path, checks: list[str]) -> list[float]:
    """Поиск с конца: отдельную проверку ворота гоняют не каждый раз, а журнал — десятки мегабайт."""
    found: list[float] = []
    try:
        with journal.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as text:
            for check in checks:
                needle, end = f'"name": {json.dumps(check, ensure_ascii=False)}'.encode(), len(text)
                seen = 0
                while seen < LAST_RUNS and (at := text.rfind(needle, 0, end)) >= 0:
                    end = text.rfind(b"\n", 0, at) + 1
                    row = row_data(text[end:text.find(b"\n", at) + 1 or len(text)], "gate.check")
                    if "secs" in row:
                        found.append(float(row["secs"]))
                        seen += 1
    except (OSError, ValueError):  # пустой файл в память не отображается
        return []
    return found


def measured(logs: Path, gates: Path, command: str) -> list[float]:
    """Секунды последних прогонов команды; пусто — замера нет."""
    if len(command) > WHOLE:
        return []
    name = same_name(command)
    checks = [check for check, text in GATE.findall(gates.read_text(encoding="utf-8")) if same_name(text) == name]
    return pool_seconds(logs / "heavy-slots.jsonl", name) or gate_seconds(logs / "gates-timing.jsonl", checks)


def main(argv: list[str]) -> int:
    if argv[:1] != ["--"] or len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    seconds = measured(Path(os.environ["LOG_DIR"]), Path(__file__).resolve().parent.parent / "gates.sh", " ".join(argv[1:]))
    return 0 if seconds and max(seconds) > SHORT_S else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
