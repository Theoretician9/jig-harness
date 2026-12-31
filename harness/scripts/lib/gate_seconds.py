"""Секунды прошлых ходов ворот для задания второго сервера.

У коробки runner журнал секунд пуст, и пул ворот (gates_check.sh) не знал бы, какая проверка
долгая: клиент remote-run.py шлёт секунды средой задания. В паспорт_sha они не входят: у каждого
задания они свои, а по паспорту считаются пары тени.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

DURATIONS = Path(__file__).resolve().parent.parent / "gates_cache.py"
SHARD = re.compile(r" \d+/\d+$")


def environment(log_dir: Path, stages: list) -> dict:
    """Среда с секундами выбранных проверок «имя=секунды|…» по журналу ходов runner (скорости машин
    не смешиваются). Не прочлось — пусто: ворота пойдут в порядке объявления."""
    names = {name for step in stages if step["имя"] == "выбор" for name in step.get("имена") or []}
    if not names:
        return {}
    journal = log_dir / "runner" / "gates-timing.jsonl"
    done = subprocess.run([sys.executable, "-I", str(DURATIONS), "durations", "--journal", str(journal)],
                          stdin=subprocess.DEVNULL, capture_output=True, text=True)
    rows = (line.split("\t") for line in done.stdout.splitlines())
    known = "|".join(f"{name}={secs}" for name, secs in rows if name in names or SHARD.sub("", name) in names)
    return {"HARNESS_GATES_SECONDS": known} if known else {}
