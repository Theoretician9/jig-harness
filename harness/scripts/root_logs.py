#!/usr/bin/env python3
"""Чтение журналов root:adm root-дверью установщика (read-root-logs), без группы adm.

    root_logs.py <имя> [строк]       журнал или строка «видно меньше: …»; код 0 всегда

Без двери или права работа не падает: вызывающий (панель, отчёт) показывает «видно
меньше», а причина уходит писателю тревог одним из трёх ключей — у каждой своя починка:
  root-logs:no-door        двери нет на машине — нужен root-акт установщика (--resume);
  root-logs:no-right       дверь есть, sudo -n -l её не пускает — правило sudoers не стоит;
  root-logs:door-refused   дверь запущена и отказала — хвост stderr в тексте тревоги.
Удачное чтение снимает все три.

Двери стенда: HARNESS_ROOT_LOGS_DOOR (путь двери), HARNESS_ALERT_TASK (писатель тревог).
"""
from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

DOOR = "/usr/local/lib/harness/read-root-logs"
NO_DOOR, NO_RIGHT, REFUSED = "root-logs:no-door", "root-logs:no-right", "root-logs:door-refused"
KEYS = (NO_DOOR, NO_RIGHT, REFUSED)
DOOR_MISSING_LOG = 3  # код двери «журнала нет на машине» — это не отказ двери
TAIL_CHARS = 300


@dataclass
class Seen:
    text: str
    alarm: str | None = None
    reason: str = ""


def door() -> str:
    return os.environ.get("HARNESS_ROOT_LOGS_DOOR") or DOOR


def read(name: str, lines: str = "200") -> Seen:
    path = door()
    if not os.access(path, os.X_OK):
        return Seen("", NO_DOOR, f"двери {path} нет на машине")
    command = [path, name, lines]
    try:
        allowed = subprocess.run(["sudo", "-n", "-l", *command], capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as error:
        return Seen("", NO_RIGHT, f"sudo -n -l не запущен: {error}")
    if allowed.returncode:
        return Seen("", NO_RIGHT, f"sudo -n -l не пускает {path} (код {allowed.returncode})")
    try:
        done = subprocess.run(["sudo", "-n", *command], capture_output=True, timeout=120,
                              encoding="utf-8", errors="replace")  # журнал — не UTF-8 по договору
    except (OSError, subprocess.SubprocessError) as error:
        return Seen("", REFUSED, f"дверь не запущена: {error}")
    if done.returncode == DOOR_MISSING_LOG:
        return Seen("", None, done.stderr.strip()[-TAIL_CHARS:])
    if done.returncode:
        return Seen("", REFUSED, f"код {done.returncode}: {done.stderr.strip()[-TAIL_CHARS:]}")
    return Seen(done.stdout)


def _alert(args: list) -> None:
    writer = os.environ.get("HARNESS_ALERT_TASK") or str(Path(__file__).resolve().parent / "alert-task.py")
    command = [writer] if os.environ.get("HARNESS_ALERT_TASK") else [sys.executable, writer]
    try:
        subprocess.run(command + args, capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        pass  # тревога — побочный сигнал; чтение журнала от неё не зависит


def report(seen: Seen, name: str) -> None:
    """Исход — писателю тревог: поднять свой ключ, снять прочие (причина сменилась или ушла)."""
    if seen.alarm:
        _alert(["--key", seen.alarm, "--watcher", "root-logs",
                "--title", f"Журнал {name} не прочитан root-дверью ({seen.alarm.split(':')[1]})",
                "--text", f"{seen.reason}. Агент видит меньше: журналы root:adm закрыты без двери {door()}."])
    for key in KEYS:
        if key != seen.alarm:
            _alert(["--resolve", key])


def main(argv: list) -> int:
    if not 1 <= len(argv) <= 2:
        print(__doc__, file=sys.stderr)
        return 2
    name = argv[0]
    seen = read(name, *argv[1:])
    report(seen, name)
    if seen.text:
        sys.stdout.write(seen.text)
    else:
        print(f"видно меньше: {name} — {seen.reason}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
