#!/usr/bin/env python3
"""last_runs.py — чем кончился последний запуск каждой службы: свод для сторожа меток.

Источника два, оба пишет обёртка run-background.sh: журнал process-runs.jsonl и файлы
last-run/<id> («эпоха код»). Журнал коротких служб свежее, а запуск недельной уходит
из него раньше срока — её помнит только файл.

    last_runs.py <журнал> <каталог last-run> <хвост в байтах; 0 — весь журнал с прошлой частью>
Строка вывода: id, вердикт (0 либо код вне законных), код последнего законченного запуска, его эпоха.
"""
import datetime
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import process_library  # noqa: E402


def rows(path: str, tail: int):
    if not os.path.exists(path):
        return
    with open(path, "rb") as handle:
        if tail:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - tail))
        for raw in handle:
            yield raw.decode("utf-8", "replace")


def journal(path: str, tail: int):
    if not tail:
        yield from rows(f"{path}.1", 0)
    yield from rows(path, tail)


def from_journal(lines) -> tuple[dict, dict]:
    """({id: код, у начатого после конца — 0}, {id: (эпоха конца, код)}).

    Начатый после конца запуск отменяет вердикт прошлого: код убитого прогона —
    не о том, что идёт сейчас (его висение ловит возраст метки)."""
    last, ended = {}, {}
    for line in lines:
        if '"process.end"' not in line and '"process.start"' not in line:
            continue
        try:
            row = json.loads(line)
            ident = row["data"]["id"]
            if row["event"] == "process.start":
                last[ident] = 0
                continue
            last[ident] = code = int(row["data"]["rc"])
            ended[ident] = (int(datetime.datetime.fromisoformat(row["ts"]).timestamp()), code)
        except (ValueError, KeyError, TypeError):
            continue
    return last, ended


def add_files(last: dict, ended: dict, folder: str) -> None:
    for ident in os.listdir(folder) if os.path.isdir(folder) else ():
        try:
            with open(os.path.join(folder, ident), encoding="utf-8") as handle:
                at, code = map(int, handle.read().split())
        except (OSError, ValueError):
            continue
        if at > ended.get(ident, (0, 0))[0]:
            ended[ident] = (at, code)
            last.setdefault(ident, code)


def main(path: str, folder: str, tail: str) -> int:
    registry = process_library.registry()
    common = set(registry.get("общие_законные_коды_выхода") or [])
    legal = {rec["id"]: set(rec.get("законные_коды_выхода") or []) for rec in registry.get("процессы") or []}
    last, ended = from_journal(journal(path, int(tail)))
    add_files(last, ended, folder)
    for ident, code in last.items():
        at, ended_code = ended.get(ident, (0, 0))
        print(ident, 0 if code in common or code in legal.get(ident, ()) else code, ended_code, at)
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:4]))
