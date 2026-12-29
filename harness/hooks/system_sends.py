#!/usr/bin/env python3
"""Печатает сессии служебные вести, ушедшие владельцу НЕ от неё.

Вести демонов и поезда идут владельцу через tg_send.sh и ложатся в
$LOG_DIR/tg_out.jsonl с from_session=false; сессия их текста иначе не видит.
Метка — время последней показанной вести и сколько вестей этой секунды показано
(не смещение: журнал ротируется). У каждой сессии своя, system-sends.<session_id>.seen
в $LOG_DIR: при ротации живут две смены, и прочитанное одной не прочитано другой.
Общая system-sends.seen — самое позднее показанное хоть кому-то: с неё начинает
новая сессия. Зов из `claude -p` молчит и метки не трогает. Сбой хода не роняет:
код 0 и строка о сбое.

  system_sends.py                показать новые и сдвинуть метку (хук)
  system_sends.py --без-отметки  показать, метку не трогать (зов руками)
"""
from __future__ import annotations

import json
import os
import re
import select
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))

MAX_LINES = 10
MAX_CHARS = 300
BLOCK_BYTES = 65536
MARK_DAYS = 14   # смена живёт часы; метка старше — от ушедшей сессии


def called_from_print() -> bool:
    """Ближайший предок claude запущен с -p/--print: это демон, не смена."""
    pid = os.getppid()
    while pid > 1:
        try:
            argv = Path("/proc", str(pid), "cmdline").read_bytes().split(b"\0")
            status = Path("/proc", str(pid), "status").read_text()
        except OSError:
            return False
        if os.path.basename(argv[0]) == b"claude":
            return any(arg in (b"-p", b"--print") for arg in argv[1:])
        pid = int(status.split("PPid:")[1].split()[0])
    return False


def lines_from_end(path: Path):
    """Строки файла от последней к первой; читается не больше, чем спрошено."""
    with path.open("rb") as handle:
        position = handle.seek(0, os.SEEK_END)
        rest = b""
        while position > 0:
            size = min(BLOCK_BYTES, position)
            position -= size
            handle.seek(position)
            rest, *lines = (handle.read(size) + rest).split(b"\n")
            yield from reversed(lines)
        yield rest


def hook_session() -> str:
    """session_id из входа хука; негодный для имени файла — пусто."""
    # Открытая труба без данных (зов руками) держала бы чтение вечно; хук подаёт вход сразу.
    if not select.select([sys.stdin], [], [], 2)[0]:
        return ""
    try:
        session = json.load(sys.stdin).get("session_id")
    except (ValueError, AttributeError):
        return ""
    return session if isinstance(session, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", session) else ""


def drop_old_marks(logs: Path) -> None:
    for path in logs.glob("system-sends.*.seen"):
        if path.stat().st_mtime < time.time() - MARK_DAYS * 86400:
            path.unlink(missing_ok=True)


def read_mark(path: Path) -> tuple[str, int | None]:
    """(время, сколько вестей этой секунды показано); счёта нет — показаны все."""
    if not path.exists():
        return "", 0
    ts, _, count = path.read_text().rstrip("\n").partition(" ")
    return ts, int(count) if count else None


def write_mark(path: Path, ts: str, count: int) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(f"{ts} {count}\n", encoding="utf-8")
    os.replace(tmp, path)


def sends_since(journal: Path, ts: str) -> list[dict]:
    """Вести не от сессии со времени ts включительно, старые первыми."""
    found = []
    for line in lines_from_end(journal):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if str(row.get("ts", "")) < ts:
            break
        # Строки до переименования поля несут iz_sessii; журнал не переписывается.
        if row.get("from_session", row.get("iz_sessii")) is False and row.get("ts"):
            found.append(row)
    return found[::-1]


def send_line(row: dict) -> str:
    text = " ".join(str(row.get("text", "")).split())[:MAX_CHARS]
    return f"{row['ts'][11:16]} весть владельцу: {text}"


def main(keep_mark: bool) -> int:
    if called_from_print():
        return 0
    import config
    logs = Path(config.конфиг()["LOG_DIR"])
    journal, common = logs / "tg_out.jsonl", logs / "system-sends.seen"
    session = "" if keep_mark else hook_session()
    own = logs / f"system-sends.{session}.seen" if session else common
    newcomer = not own.exists()
    mark, seen = read_mark(common if newcomer else own)
    sends = sends_since(journal, mark) if journal.exists() else []
    of_mark_second = sum(row["ts"] == mark for row in sends)
    # Ротация могла унести вести секунды метки: их не больше, чем осталось в журнале.
    fresh = sends[of_mark_second if seen is None else min(seen, of_mark_second):]
    shown = fresh[-MAX_LINES:]
    if len(fresh) > len(shown):
        print(f"ещё {len(fresh) - len(shown)} более ранних служебных вестей владельцу не показаны")
    for row in shown:
        print(send_line(row))
    if keep_mark:
        return 0
    last = sends[-1]["ts"] if sends else mark
    count = sum(row["ts"] == last for row in sends)
    # Место новой сессии пишется и без вестей: иначе другая смена сдвинет общую метку и съест следующую.
    if fresh or (session and newcomer):
        write_mark(own, last, count)
    if fresh and last >= read_mark(common)[0]:
        write_mark(common, last, count)
    if session and newcomer:
        drop_old_marks(logs)
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--help"]:
        print(__doc__)
        sys.exit(0)
    try:
        sys.exit(main(keep_mark="--без-отметки" in sys.argv[1:]))
    except Exception as error:  # noqa: BLE001 — сбой хука не запрещает работу
        print(f"служебные вести владельцу не прочитаны: {type(error).__name__}: {error}")
        sys.exit(0)
