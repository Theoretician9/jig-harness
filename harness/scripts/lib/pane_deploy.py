#!/usr/bin/env python3
"""Ведёт ли окно tmux живой выкат: потомок окна держит открытым замок выката.

Выход Claude Code гасит фоновые задачи сессии, и выкат среди них обрывается посреди работы.
Отвязанный выкат (setsid) потомком окна не бывает, и выход ему не вредит.

    pane_deploy.py <tmux-сессия> <файл замка>
Код: 0 — выкат идёт, 1 — нет, 2 — узнать не вышло (звонящий читает это как «идёт»).
"""
import os
import subprocess
import sys
from pathlib import Path

TMUX_TIMEOUT_SEC = 10


def parents() -> dict[int, int]:
    found = {}
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                found[int(entry.name)] = int((entry / "stat").read_text().rsplit(")", 1)[1].split()[1])
            except (OSError, IndexError, ValueError):
                continue  # процесс кончился, пока его читали
    return found


def family(roots: set[int]) -> set[int]:
    parent_of, members, grown = parents(), set(roots), True
    while grown:
        children = {pid for pid, parent in parent_of.items() if parent in members} - members
        members |= children
        grown = bool(children)
    return members


def holds(pid: int, lock: str) -> bool:
    try:
        return any(os.path.realpath(fd) == lock for fd in Path(f"/proc/{pid}/fd").iterdir())
    except OSError:
        return False


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    window, lock = argv[1], os.path.realpath(argv[2])
    try:
        panes = subprocess.run(["tmux", "list-panes", "-s", "-t", f"={window}", "-F", "#{pane_pid}"],
                               capture_output=True, text=True, timeout=TMUX_TIMEOUT_SEC, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return 2
    if panes.returncode:
        return 1  # окна нет — и выката в нём нет
    return 0 if any(holds(pid, lock) for pid in family({int(p) for p in panes.stdout.split()})) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
