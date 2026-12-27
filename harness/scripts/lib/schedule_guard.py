#!/usr/bin/env python3
"""Судья перед записью в живое: расписание, службы и tmux пользователя. Забывший подмену стенд получает отказ.

Они хранятся по ПОЛЬЗОВАТЕЛЮ, а не по HOME: установка в подставном домашнем каталоге пишет расписание
настоящей машины, и рядом с её демонами встают демоны стенда, backup и @reboot среди них.

Живой считается команда из системных каталогов. Отказ — когда HARNESS_SELFTEST=1 или HOME чужой. Свой дом —
из passwd или /home/<имя>: его задают юниты установщика, и у готового пользователя он с passwd расходится.
Подстава стенда, первой в PATH, пишет куда ей сказано.

    python3 -I scripts/lib/schedule_guard.py [--установка]    # 0 — можно, 1 — нельзя, причина в stdout; без довода — crontab
"""
from __future__ import annotations

import os
import pwd
import shutil
import sys

SYSTEM_DIRS = ("/usr/", "/bin/", "/sbin/")
INSTALL_COMMANDS = ("crontab", "systemctl", "loginctl", "tmux")   # что установка без root меняет у пользователя


def refusal(commands: tuple = ("crontab",)) -> str:
    """Почему звать эти команды нельзя; пусто — можно. Команды нет — судить нечего: откажет сам вызов."""
    found = {name: shutil.which(name) for name in commands}
    live = [name for name, path in found.items() if path and os.path.realpath(path).startswith(SYSTEM_DIRS)]
    if not live:
        return ""
    untouched = f"живое не тронуто ({', '.join(live)}): "
    if os.environ.get("HARNESS_SELFTEST") == "1":
        return untouched + "идёт самотест (HARNESS_SELFTEST=1)"
    home, me = os.environ.get("HOME"), pwd.getpwuid(os.getuid())
    own = {os.path.realpath(me.pw_dir), os.path.realpath(f"/home/{me.pw_name}")}
    if home and os.path.realpath(home) not in own:
        return untouched + f"HOME={home} — не дом пользователя ({me.pw_dir}), это стенд"
    return ""


if __name__ == "__main__":
    said = refusal(INSTALL_COMMANDS) if sys.argv[1:] == ["--установка"] else refusal()
    if said:
        print(said)
    sys.exit(1 if said else 0)
