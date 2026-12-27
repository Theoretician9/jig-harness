#!/usr/bin/env python3
"""Подставы команд машины для стендов, которые гонят настоящий установщик или раскладчик.

Подменить HOME мало: crontab, службы и tmux живут по пользователю, а не по HOME. Каждая подстава пишет свой
зов в файл стенда и ничего больше; crontab помнит расписание стенда. Живое расписание стенд читает до и после:
разница — красная.

    python3 scripts/lib/machine_stubs.py <каталог>     # кладёт подставы в <каталог>/bin, печатает этот путь
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

COMMANDS = ("systemctl", "loginctl", "sudo", "tmux", "docker")
CALL = '#!/bin/sh\nprintf \'%s\\n\' "$(basename "$0") $*" >> "{log}"\n'
CRONTAB = CALL + '''case "$1" in
  -l) [ -f "{store}" ] && exec cat "{store}"; echo "no crontab for стенд" >&2; exit 1 ;;
  -) exec cat > "{store}" ;;
  *) exit 2 ;;
esac
'''


def place(home: Path, *more: str) -> Path:
    """Каталог подстав: первым в PATH стенда. Зовы — в <home>/зовы, расписание — в <home>/crontab.
    more — команды сверх обычных: curl у установщика, а чужой пробе со своим сервером он нужен настоящий."""
    folder = home / "bin"
    folder.mkdir(parents=True, exist_ok=True)
    names = {"log": home / "зовы", "store": home / "crontab"}
    for name, body in {"crontab": CRONTAB, **{c: CALL + "exit 1\n" for c in (*COMMANDS, *more)}}.items():
        (folder / name).write_text(body.format(**names), encoding="utf-8")
        (folder / name).chmod(0o755)
    return folder


def live_crontab() -> str:
    """Настоящее расписание пользователя: команда по полному пути, мимо любых подстав. Нет команды — пусто."""
    command = Path("/usr/bin/crontab")
    if not command.is_file():
        return ""
    return subprocess.run([str(command), "-l"], capture_output=True, text=True, timeout=30).stdout


if __name__ == "__main__":
    print(place(Path(sys.argv[1]).resolve()))
