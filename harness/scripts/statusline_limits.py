#!/usr/bin/env python3
"""Строка состояния Claude Code: снимает лимиты подписки и печатает короткую строку.

Откуда: проценты и сроки сброса лимита подписки Claude Code отдаёт только скрипту
statusLine в stdin (`rate_limits.five_hour` и `seven_day`: `used_percentage` 0-100 и
`resets_at` в unix-секундах). Скрипт печатает их строкой и кладёт снимком в файл. Судья
скорости файл не читает: скорость по расходу лимита не снижается (владелец 21.11), её
снижают только пауза и факт 429.

Формат файла (лимиты-подписки.json в каталоге панели):
    {"sessions": {<session_id из stdin>: {
        "ts": <когда записано: секунды epoch, часы машины>,
        "measured_ts": <когда получен ответ API с этими процентами; null — неизвестно>,
        "api_ms": <cost.total_api_duration_ms из stdin: растёт с каждым ответом API>,
        "rate_limits": {"five_hour": {"used_percentage": 42.0, "resets_at": 1767600000},
                        "seven_day": {...}}}}}
У каждой сессии своя запись: смена и дорабатывающая идут на разных аккаунтах, и общий
снимок отдавал бы проценты одного за проценты другого. Чья запись — решает читатель по
session_id; без session_id писать некуда.
Молчащая сессия раз в минуту повторяет прежние проценты, поэтому ts — не возраст цифр:
возраст читатель берёт из measured_ts.
Окна, которого нет в stdin или чей срок сброса прошёл, в записи нет: старый процент не
держим. Запись обновляется только когда в stdin есть `rate_limits`: без него (нет подписки,
ещё не было ответа API) прежняя остаётся и стареет сама; молчащая дольше KEEP_S уходит.

Код выхода всегда 0: упавшая строка состояния портит интерфейс сессии.
"""
import fcntl
import json
import math
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))

FILE_NAME = "лимиты-подписки.json"
WINDOWS = (("five_hour", "5ч"), ("seven_day", "7д"))
MODE = 0o640
# Живая сессия обновляет запись раз в минуту (refreshInterval); сутки молчания — её нет.
KEEP_S = 24 * 3600


def number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def live_windows(rates: dict, now: float) -> dict:
    found = {}
    for key, _ in WINDOWS:
        cell = rates.get(key)
        if not isinstance(cell, dict) or not number(cell.get("used_percentage")):
            continue
        reset = cell.get("resets_at")
        if number(reset) and reset <= now:
            continue
        found[key] = {"used_percentage": cell["used_percentage"]}
        if number(reset):
            found[key]["resets_at"] = reset
    return found


def status_line(windows: dict) -> str:
    parts = [f"{label} {round(windows[key]['used_percentage'])}%"
             for key, label in WINDOWS if key in windows]
    return "лимит " + " · ".join(parts) if parts else "лимит: нет данных"


def panel_dir() -> str:
    # Стенд подменяет каталог переменной, как остальные писатели panel-state.
    if os.environ.get("HARNESS_PANEL_STATE"):
        return os.environ["HARNESS_PANEL_STATE"]
    import config
    return config.panel_state_dir()


def recent_sessions(path: str, now: float) -> dict:
    """Записи сессий, обновлявшиеся за KEEP_S; файла нет, он битый или прежнего формата — пусто."""
    try:
        with open(path, encoding="utf-8") as fh:
            found = json.load(fh)["sessions"]
        return {sid: cell for sid, cell in found.items() if now - cell["ts"] < KEEP_S}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def data_time(previous: dict | None, windows: dict, api_ms, now: float) -> float | None:
    """Когда получены проценты: сейчас, если с прежней записи был ответ API, иначе — её время.

    Пропавшее окно ответом не считается: его убирает прошедший сброс, а не сервер."""
    if previous is None:
        return now
    known = previous.get("rate_limits") or {}
    answered = (any(known.get(key) != cell for key, cell in windows.items())
                or ("api_ms" in previous and previous["api_ms"] != api_ms))
    return now if answered else previous.get("measured_ts")


def write_snapshot(windows: dict, now: float, session_id: str, api_ms) -> None:
    folder = panel_dir()
    path = os.path.join(folder, FILE_NAME)
    # Замок — на самом каталоге: файл каждой записью заменяется новым.
    lock = os.open(folder, os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        sessions = recent_sessions(path, now)
        measured = data_time(sessions.get(session_id), windows, api_ms, now)
        sessions[session_id] = {"ts": now, "measured_ts": measured, "api_ms": api_ms, "rate_limits": windows}
        replace_file(path, json.dumps({"sessions": sessions}))
    finally:
        os.close(lock)


def replace_file(path: str, text: str) -> None:
    import events
    # Имя одно на всех: пишут под замком, а остаток убитого писателя займёт следующий.
    tmp = f"{path}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, MODE)
    try:
        try:
            os.fchmod(fd, MODE)
            os.fchown(fd, -1, events.events_gid())
        except OSError:
            pass  # агент не в группе панели: остаются права по режиму
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)
    try:
        os.replace(tmp, path)
    except OSError:
        os.unlink(tmp)
        raise


def main() -> None:
    try:
        raw = json.load(sys.stdin)
    except ValueError:
        raw = None
    rates = raw.get("rate_limits") if isinstance(raw, dict) else None
    if not isinstance(rates, dict):
        print("лимит: нет данных")
        return
    now = time.time()
    windows = live_windows(rates, now)
    try:
        if raw.get("session_id"):
            write_snapshot(windows, now, raw["session_id"], (raw.get("cost") or {}).get("total_api_duration_ms"))
    except Exception:
        pass  # строка важнее снимка: недоступный каталог не должен ломать сессию
    print(status_line(windows))


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        pass
    sys.exit(0)
