#!/usr/bin/env python3
"""Печатает сессии служебные вести, ушедшие владельцу НЕ от неё.

Вести демонов и поезда идут владельцу через tg_send.sh и ложатся в
$LOG_DIR/tg_out.jsonl с from_session=false; сессия их текста иначе не видит.
Метка $LOG_DIR/system-sends.seen хранит ts последней показанной вести (не
смещение: журнал ротируется). Зов из `claude -p` молчит и метку не трогает.
Fail-open: любой сбой — пусто, код 0.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))

ПРЕДЕЛ_СТРОК = 10
ПРЕДЕЛ_ЗНАКОВ = 300


def зов_из_print(корень: str = "/proc") -> bool:
    """Ближайший предок claude запущен с -p/--print: это демон, не смена."""
    текущий = os.getppid()
    for _ in range(40):
        if текущий <= 1:
            return False
        try:
            argv = Path(корень, str(текущий), "cmdline").read_bytes().split(b"\0")
            статус = Path(корень, str(текущий), "status").read_text()
        except OSError:
            return False
        if argv and os.path.basename(argv[0].decode("utf-8", "replace")) == "claude":
            return any(a in (b"-p", b"--print") for a in argv[1:])
        строка = next((s for s in статус.splitlines() if s.startswith("PPid:")), "")
        текущий = int(строка.split()[1]) if строка else 0
    return False


def непоказанные(журнал: Path, метка: str) -> list[dict]:
    вести = []
    for строка in журнал.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            запись = json.loads(строка)
        except ValueError:
            continue
        # Строки до переименования поля несут iz_sessii; журнал не переписывается.
        if запись.get("from_session", запись.get("iz_sessii")) is False and str(запись.get("ts", "")) > метка:
            вести.append(запись)
    return вести


def строка_вести(запись: dict) -> str:
    текст = " ".join(str(запись.get("text", "")).split())[:ПРЕДЕЛ_ЗНАКОВ]
    return f"{str(запись['ts'])[11:16]} весть владельцу: {текст}"


def записать_метку(путь: Path, ts: str) -> None:
    tmp = путь.with_name(путь.name + f".{os.getpid()}.tmp")
    tmp.write_text(ts + "\n", encoding="utf-8")
    os.replace(tmp, путь)


def main() -> int:
    if зов_из_print():
        return 0
    import config as конф
    логи = Path(конф.конфиг()["LOG_DIR"])
    журнал, метка_файл = логи / "tg_out.jsonl", логи / "system-sends.seen"
    метка = метка_файл.read_text().strip() if метка_файл.exists() else ""
    if not журнал.exists():
        return 0
    вести = непоказанные(журнал, метка)
    if not вести:
        return 0
    показать = вести[-ПРЕДЕЛ_СТРОК:]
    if len(вести) > len(показать):
        print(f"ещё {len(вести) - len(показать)} более ранних служебных вестей владельцу не показаны")
    for запись in показать:
        print(строка_вести(запись))
    записать_метку(метка_файл, max(str(в["ts"]) for в in вести))
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--help"]:
        print(__doc__)
        sys.exit(0)
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
