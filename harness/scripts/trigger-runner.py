#!/usr/bin/env python3
"""Исполнитель поводов запуска — тень: судит, но ничего не запускает.

    trigger-runner.py                  # один тик: решение по каждой строке таблицы `поводы:`
    trigger-runner.py --на <ISO>       # те же решения по подменным часам (проба, разбор)
    trigger-runner.py --проверить      # инвариант сроков: потолок + предел + тик ≤ период × запас

Таблица `поводы:` лежит в библиотеке процессов. Каждый тик на строку — одно решение
(пошёл_бы | отложен | ошибка) с причиной в журнале trigger-runner; отказ одной строки не
останавливает остальные. Ветки запуска нет вовсе: пока у строки владелец «расписание»,
запускает живая строка cron/timer, а у «поводы» решение «отложен: запуск не включён».

Двери (пробы и разбор): HARNESS_PROCESS_LIBRARY, HARNESS_CONF, LOG_DIR, HEARTBEAT_DIR,
TRIGGER_GIT_DIR (умолчание PROJECT_DIR), TRIGGER_UPTIME_FILE (умолчание /proc/uptime),
TRIGGER_STATE_DIR (умолчание $LOG_DIR/trigger-runner), TRIGGER_MEASURE_TIMEOUT_S (умолчание 20).
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import NamedTuple

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import config  # noqa: E402
import events  # noqa: E402
import process_library  # noqa: E402
import process_load  # noqa: E402
import process_state  # noqa: E402

SRC = "scripts/trigger-runner.py"
GO, HOLD, FAIL = "пошёл_бы", "отложен", "ошибка"
OUTCOME = {GO: "ok", HOLD: "skipped", FAIL: "error"}
OWNERS = ("расписание", "поводы")
LAUNCHES = ("фон", "юнит")
# Сторож не знает про тик исполнителя: минута между проверками входит в срок как есть.
TICK_MIN = 1
DEFAULT_MARGIN = 2
# Журнал прогонов читается с конца кусками, пока не встретится строка старше окна.
RUNS_CHUNK_BYTES = 1 << 20
# Час сверх окна: строки пишут разные процессы, и порядок их в файле не строго по времени.
RUNS_WINDOW_SLACK_H = 1
MEASURE_TIMEOUT_DEFAULT_S = 20
# Чужие юниты ОС, которых нет в журнале прогонов, спрашиваем у systemd.
SYSTEM_UNITS = {"apt-daily-upgrade": "apt-daily-upgrade.service"}


class Verdict(NamedTuple):
    decision: str
    why: str
    measure: str


class MeasureTimeout(Exception):
    pass


class Tick(NamedTuple):
    now: float
    last: dict
    marks_dir: str
    git_dir: str
    uptime_file: str
    timeout_s: float


def run_id(ident: str) -> str:
    """Id так, как его пишет run-background.sh в process-runs.jsonl: не-ASCII и лишние знаки → «_»."""
    return re.sub(r"[^A-Za-z0-9._-]", "_", ident)


def hours(seconds: float) -> str:
    return f"{seconds / 3600:.1f}"


def number(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


# ───────────────────────── состояние ─────────────────────────

def row_window_h(row: dict, conf: dict) -> float:
    """Сколько часов журнала прогонов нужно строке: прогон длиной в предел ещё виден идущим
    (и несовместимому соседу), конец прогона виден, пока его судит пол или повод по прогону."""
    hours_needed = [limit_minutes(row, conf) / 60, float(row.get("пол_ч") or 0)]
    if set(row.get("повод") or {}) & RUN_TRIGGERS:
        hours_needed.append(float(row["потолок_ч"]))
    return max(hours_needed)


def runs_window_h(table: dict, conf: dict) -> float:
    widths = [0.0]
    for row in table.values():
        try:
            widths.append(row_window_h(row or {}, conf))
        except (KeyError, ValueError, TypeError, AttributeError):
            continue  # кривую строку судит её решение «ошибка»; окно — по остальным
    return max(widths) + RUNS_WINDOW_SLACK_H


def older_than(chunk: bytes, since: float, starts_file: bool) -> bool:
    """Первая целая строка куска старше since? Первая строка куска из середины файла оборвана."""
    lines = chunk.split(b"\n")[:-1]
    rows = process_load.jsonl_rows(line.decode("utf-8", "replace") for line in (lines if starts_file else lines[1:]))
    stamp = next((ts for ts in (process_load.parse_ts(row.get("ts")) for row in rows) if ts is not None), None)
    return stamp is not None and stamp < since


def tail_since(path: str, since: float) -> tuple:
    """(строки файла с конца до первой строки старше since, дошли ли до неё)."""
    try:
        handle = open(path, "rb")
    except FileNotFoundError:
        return [], False
    with handle:
        pos, chunks, reached = handle.seek(0, os.SEEK_END), [], False
        while pos > 0 and not reached:
            step = min(RUNS_CHUNK_BYTES, pos)
            pos -= step
            handle.seek(pos)
            chunks.append(handle.read(step))
            reached = older_than(chunks[-1], since, pos == 0)
    lines = b"".join(reversed(chunks)).decode("utf-8", "replace").splitlines()
    return (lines[1:] if pos > 0 else lines), reached


def read_run_lines(path: str, since: float) -> list:
    """Журнал прогонов не моложе since; начало окна до ротации — в архиве .1 (process-dispatcher)."""
    lines, reached = tail_since(path, since)
    if reached:
        return lines
    return tail_since(path + ".1", since)[0] + lines


def build_tick(now: float, table: dict) -> Tick:
    values = config.конфиг()
    runs = os.path.join(events.log_dir(), "process-runs.jsonl")
    since = now - runs_window_h(table, config.из_файла(config.путь_harness_conf())) * 3600
    return Tick(
        now=now,
        # Жив ли pid, судит настоящее время машины, а не подменные часы.
        last=process_state.last_runs(read_run_lines(runs, since), "/proc"),
        marks_dir=config.heartbeat_dir(),
        git_dir=os.environ.get("TRIGGER_GIT_DIR") or values.get("PROJECT_DIR") or str(HERE.parent),
        uptime_file=os.environ.get("TRIGGER_UPTIME_FILE") or "/proc/uptime",
        timeout_s=float(os.environ.get("TRIGGER_MEASURE_TIMEOUT_S") or MEASURE_TIMEOUT_DEFAULT_S),
    )


def finished_run(tick: Tick, ident: str):
    """(начало, конец) последнего законченного прогона любого итога или None."""
    entry = tick.last.get(run_id(ident))
    if not entry or entry.get("outcome") in ("running", "torn"):
        return None
    end = process_load.parse_ts(entry["at"])
    return (end - (entry.get("seconds") or 0), end) if end is not None else None


def is_running(tick: Tick, ident: str):
    entry = tick.last.get(run_id(ident))
    return process_load.parse_ts(entry["at"]) if entry and entry.get("outcome") == "running" else None


def mark_age(tick: Tick, row: dict, ident: str):
    """Возраст метки в секундах; метки нет — None."""
    try:
        return tick.now - os.stat(os.path.join(tick.marks_dir, row.get("метка") or ident)).st_mtime
    except FileNotFoundError:
        return None


def run_measure(tick: Tick, args: list) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=tick.timeout_s)
    except subprocess.TimeoutExpired:
        raise MeasureTimeout(f"мерило не уложилось за {number(tick.timeout_s)} с: {' '.join(args[:3])}") from None


# ───────────────────────── мерила поводов ─────────────────────────

def measure_merges(tick: Tick, ident: str, row: dict, wanted) -> tuple:
    wanted = int(wanted)
    run = finished_run(tick, ident)
    if run is None:
        return False, "слияний: нет прогона"
    done = run_measure(tick, ["git", "-C", tick.git_dir, "rev-list", "--count", "--first-parent",
                              f"--since=@{int(run[0])}", "master"])
    if done.returncode != 0:
        raise RuntimeError(f"git rev-list: {done.stderr.strip() or done.returncode}")
    count = int(done.stdout.strip())
    return count >= wanted, f"слияний {count} {'≥' if count >= wanted else '<'} {wanted} с начала прогона"


def measure_changed(tick: Tick, ident: str, row: dict, relative) -> tuple:
    run = finished_run(tick, ident)
    if run is None:
        return False, "изменён: нет прогона"
    try:
        moved = os.stat(os.path.join(tick.git_dir, str(relative))).st_mtime
    except FileNotFoundError:
        return False, f"изменён: файла {relative} нет"
    return moved > run[1], f"изменён {relative}: {'после' if moved > run[1] else 'до'} конца прогона"


def measure_reboot(tick: Tick, ident: str, row: dict, enabled) -> tuple:
    if not isinstance(enabled, bool):
        raise ValueError(f"перезагрузка: {enabled!r} — не true/false")
    age = mark_age(tick, row, ident)
    if not enabled or age is None:
        return False, "перезагрузка: нечего сравнивать"
    uptime = float(Path(tick.uptime_file).read_text(encoding="utf-8").split()[0])
    return uptime < age, f"перезагрузка: машина поднята {hours(uptime)} ч назад, метке {hours(age)} ч"


MEASURES = {
    "слияний_с_прогона": measure_merges,
    "изменён": measure_changed,
    "перезагрузка": measure_reboot,
}
# Мерила, которые судят последний прогон: их потолок входит в окно журнала прогонов.
RUN_TRIGGERS = {"слияний_с_прогона", "изменён"}


def evaluate_triggers(tick: Tick, ident: str, row: dict) -> list:
    results = []
    for kind, argument in (row.get("повод") or {}).items():
        if kind not in MEASURES:
            raise ValueError(f"неизвестный вид повода «{kind}»")
        results.append(MEASURES[kind](tick, ident, row, argument))
    return results


# ───────────────────────── решение по строке ─────────────────────────

def system_unit_active(tick: Tick, unit: str) -> bool:
    return run_measure(tick, ["systemctl", "is-active", unit]).returncode == 0


def conflict_with(tick: Tick, other: str) -> bool:
    if other in SYSTEM_UNITS:
        return system_unit_active(tick, SYSTEM_UNITS[other])
    return is_running(tick, other) is not None


def busy_verdict(tick: Tick, ident: str, row: dict):
    started = is_running(tick, ident)
    if started is not None:
        return Verdict(HOLD, f"идёт: прогон начат {hours(tick.now - started)} ч назад", "прогон идёт")
    for other in row.get("несовместимо_с") or []:
        if conflict_with(tick, other):
            return Verdict(HOLD, f"несовместимо {other}: он идёт", f"{other} идёт")
    return None


def floor_verdict(tick: Tick, ident: str, row: dict):
    floor_h, run = row.get("пол_ч"), finished_run(tick, ident)
    if not floor_h or run is None or tick.now - run[1] >= floor_h * 3600:
        return None
    since = tick.now - run[1]
    return Verdict(HOLD, f"пол: с конца прогона {hours(since)} ч < {number(floor_h)} ч",
                   f"с конца прогона {hours(since)} ч")


def ceiling_verdict(tick: Tick, ident: str, row: dict, measures: list) -> Verdict:
    ceiling_s = float(row["потолок_ч"]) * 3600
    age = mark_age(tick, row, ident)
    measure = "; ".join(text for _, text in measures) or "повода нет"
    if age is None:
        return Verdict(GO, "потолок: метки нет", measure)
    if age >= ceiling_s:
        return Verdict(GO, f"потолок: метке {hours(age)} ч ≥ {number(row['потолок_ч'])} ч", measure)
    return Verdict(HOLD, f"повода нет, потолок не наступил: метке {hours(age)} ч < {number(row['потолок_ч'])} ч",
                   measure)


def trigger_verdict(tick: Tick, ident: str, row: dict) -> Verdict:
    measures = evaluate_triggers(tick, ident, row)
    fired = next((text for hit, text in measures if hit), None)
    if fired:
        return Verdict(GO, fired, "; ".join(text for _, text in measures))
    return ceiling_verdict(tick, ident, row, measures)


def judge_row(tick: Tick, ident: str, row: dict) -> Verdict:
    if row.get("владелец") not in OWNERS:
        raise ValueError(f"владелец «{row.get('владелец')}» вне {list(OWNERS)}")
    if row.get("запуск") not in LAUNCHES:
        raise ValueError(f"запуск «{row.get('запуск')}» вне {list(LAUNCHES)}")
    if not isinstance(row.get("дубль", False), bool):
        raise ValueError(f"дубль: {row['дубль']!r} — не true/false")
    verdict = busy_verdict(tick, ident, row) or floor_verdict(tick, ident, row) or trigger_verdict(tick, ident, row)
    if verdict.decision == GO and row["владелец"] == "поводы":
        return Verdict(HOLD, f"запуск не включён (был бы: {verdict.why})", verdict.measure)
    return verdict


# ───────────────────────── тик ─────────────────────────

def judge_safely(tick: Tick, ident: str, row) -> Verdict:
    try:
        return judge_row(tick, ident, row or {})
    except Exception as exc:  # noqa: BLE001 — отказ одной строки не роняет тик: он пишется её решением
        return Verdict(FAIL, f"{type(exc).__name__}: {exc}", "мерило не сняло")


def describe_triggers(row) -> str:
    triggers = (row or {}).get("повод") or {}
    return ", ".join(f"{kind}: {argument}" for kind, argument in triggers.items()) or "—"


def record(ident: str, row, verdict: Verdict) -> None:
    owner = (row or {}).get("владелец")
    events.emit(SRC, "trigger.decision", OUTCOME[verdict.decision], journal="trigger-runner",
                data={"механизм": ident, "повод": describe_triggers(row), "мерило": verdict.measure,
                      "решение": verdict.decision, "почему": verdict.why, "владелец": owner})
    print(f"{ident}: {verdict.decision}: {verdict.why}", flush=True)


def write_owned(table: dict) -> None:
    """Файл owned читает run-background.sh: кого по расписанию не запускать. Пишем целиком и атомарно."""
    directory = os.environ.get("TRIGGER_STATE_DIR") or os.path.join(events.log_dir(), "trigger-runner")
    os.makedirs(directory, exist_ok=True)
    # «дубль: нет» — строка, не false: такая строка в owned не идёт, живым путём остаётся cron.
    owned = [ident for ident, row in table.items()
             if (row or {}).get("владелец") == "поводы" and (row or {}).get("дубль", False) is False]
    target = os.path.join(directory, "owned")
    temporary = f"{target}.tmp.{os.getpid()}"
    Path(temporary).write_text("".join(f"{ident}\n" for ident in owned), encoding="utf-8")
    os.replace(temporary, target)


def tick_once(now: float) -> int:
    table = process_library.load().get("поводы") or {}
    tick = build_tick(now, table)
    for ident, row in table.items():
        record(ident, row, judge_safely(tick, ident, row))
    write_owned(table)
    return 0


# ───────────────────────── инвариант сроков ─────────────────────────

def limit_minutes(row: dict, conf: dict) -> float:
    """Предел прогона: число минут или имя ключа harness.conf."""
    limit = row["предел_мин"]
    if isinstance(limit, (int, float)):
        return float(limit)
    if limit not in conf:
        raise ValueError(f"ключа {limit} нет в harness.conf")
    return float(conf[limit])


def invariant_problem(ident: str, row: dict, library: dict, conf: dict):
    mark = row.get("метка") or ident
    period = (library.get("метки") or {}).get(mark)
    if period is None:
        return f"{ident}: нет периода метки «{mark}» в разделе метки"
    margin = (library.get("запас-порога") or {}).get(mark, DEFAULT_MARGIN)
    ceiling, limit = float(row["потолок_ч"]) * 60, limit_minutes(row, conf)
    if ceiling + limit + TICK_MIN <= period * margin:
        return None
    return (f"{ident}: потолок {number(ceiling)} + предел {number(limit)} + тик {TICK_MIN} "
            f"> период {number(period)} × запас {number(margin)}")


def check_invariant() -> int:
    library = process_library.load()
    table = library.get("поводы") or {}
    conf = config.из_файла(config.путь_harness_conf())
    problems = []
    for ident, row in table.items():
        try:
            problem = invariant_problem(ident, row or {}, library, conf)
        except Exception as exc:  # noqa: BLE001 — кривая строка — нарушение, остальные судятся
            problem = f"{ident}: {type(exc).__name__}: {exc}"
        if problem:
            problems.append(problem)
    for problem in problems:
        print(problem)
    print(f"поводы: инвариант сроков — строк {len(table)}, нарушений {len(problems)}")
    return 1 if problems else 0


# ───────────────────────── вход ─────────────────────────

def parse_args(argv: list):
    parser = argparse.ArgumentParser(description="Исполнитель поводов запуска (тень)")
    parser.add_argument("--на", dest="at", help="подменные часы, ISO-время")
    parser.add_argument("--проверить", dest="check", action="store_true", help="инвариант сроков")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.check:
        return check_invariant()
    now = dt.datetime.fromisoformat(args.at).timestamp() if args.at else time.time()
    return events.run(SRC, lambda: tick_once(now), journal="trigger-runner", name="trigger-runner",
                      heartbeat="trigger-runner")


if __name__ == "__main__":
    sys.exit(main())
