#!/usr/bin/env python3
"""Пробы скрипта строки состояния `scripts/statusline_limits.py` (Ч9 hr.speed-modes).

Критерий — spec.md 10.3 п. 17; поля — `.tasks/hr.speed-modes/ч9-поля-rate-limits.md`.
Claude Code зовёт скрипт на каждом обновлении интерфейса и кладёт в stdin JSON сессии;
в нём `rate_limits.five_hour` и `rate_limits.seven_day` ({used_percentage 0–100, resets_at
unix-секунды}) — только у подписчиков, только после первого ответа API, окно пропадает
после своего сброса. Скрипт печатает одну короткую строку и атомарно пишет файл лимитов.
Ошибка скрипта — сломанная строка интерфейса либо испорченный снимок.

Формат файла: `{"sessions": {<sid>: {"ts": …, "rate_limits": {"five_hour": {…}, "seven_day": {…}}}}}`:
каждая сессия пишет свою запись и чужих не трогает; пропавшее окно — ключа нет или null.

Каждый случай строит свой стенд во временном каталоге: свой каталог состояния панели
(HARNESS_PANEL_STATE, группа и setgid как у живого), свой файл лимитов. Живой файл лимитов
(лимиты-подписки.json в живом каталоге панели) только сверяется: запись сессии стенда в нём —
красный. Самого изменения мало: живые сессии пишут его раз в минуту.

Дверь: STATUSLINE_LIMITS_BIN — скрипт (копия под мутацией).

Прогон (в фоне, по правилам проекта):
    python3 scripts/test_statusline_limits.py [--случай имя]
Последняя строка: «СТРОКА-ЛИМИТЫ: проб N, проверок K, провалов M»; код 0 — все зелёные.
"""
from __future__ import annotations

import datetime as dt
import grp
import json
import math
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = Path(os.environ.get("STATUSLINE_LIMITS_BIN") or HERE / "statusline_limits.py")
FILE_NAME = "лимиты-подписки.json"
PANEL_GROUP = "harness-panel"
# Предел ловит зависание, а не медлительность (её судит случай «скорость»): под nice 19 при
# полной загрузке машины один запуск занимает до 12 с.
TIMEOUT = 60
WINDOW_KEYS = ("five_hour", "seven_day")
SID = "проба-ч9"

# Строка интерфейса: одна, короткая, без хвоста трассировки.
LINE_MAX = 80
# Скорость меряется против голого запуска интерпретатора в те же минуты: при нагрузке
# медленнее оба, а разница — то, что добавил сам скрипт (правило про нагрузку).
TIMING_RUNS = 100
OWN_MEDIAN_MAX_MS = 150
P95_FACTOR = 3
SINGLE_MAX_MS = 2000
ATOMIC_WRITES = 40

class ProbeError(Exception):
    """Стенд не смог прогнать скрипт — случай красный с этой причиной."""


def session(rate_limits=..., **extra) -> dict:
    """JSON сессии как у claude 2.1.299; rate_limits=... — ключа нет вовсе."""
    body = {"session_id": SID, "version": "2.1.299",
            "model": {"id": "claude-opus", "display_name": "Opus"},
            "workspace": {"current_dir": "/tmp"},
            "context_window": {"used_percentage": 12}}
    if rate_limits is not ...:
        body["rate_limits"] = rate_limits
    body.update(extra)
    return body


def window(percent, reset) -> dict:
    return {"used_percentage": percent, "resets_at": reset}


class Stand:
    def __init__(self, root: Path):
        self.root = root
        self.panel = root / "panel-state"
        self.panel.mkdir()
        self.gid = self._panel_gid()
        os.chown(self.panel, -1, self.gid)
        os.chmod(self.panel, 0o2770)
        self.file = self.panel / FILE_NAME

    @staticmethod
    def _panel_gid() -> int:
        # Группа, отличная от основной: иначе «группа как у каталога» совпала бы сама собой.
        # Группы панели может не быть, или прогон в ней не состоит (второй сервер): годится любая своя.
        others = [g for g in os.getgroups() if g != os.getgid()]
        panel = [g.gr_gid for g in grp.getgrall() if g.gr_name == PANEL_GROUP and g.gr_gid in others]
        return [*panel, *others, os.getgid()][0]

    def env(self, panel: Path | None = None) -> dict:
        env = {k: v for k, v in os.environ.items() if not k.startswith("HARNESS_")}
        env["HARNESS_PANEL_STATE"] = str(panel or self.panel)
        return env

    def run(self, stdin, panel: Path | None = None) -> dict:
        if not SCRIPT.is_file():
            raise ProbeError(f"нет скрипта {SCRIPT}")
        if isinstance(stdin, dict):
            stdin = json.dumps(stdin)
        if isinstance(stdin, str):
            stdin = stdin.encode()
        before = time.time()
        started = time.monotonic()
        done = subprocess.run([sys.executable, str(SCRIPT)], input=stdin, capture_output=True,
                              env=self.env(panel), timeout=TIMEOUT, cwd=self.root,
                              preexec_fn=lambda: os.umask(0o002))
        return {"code": done.returncode, "out": done.stdout.decode(errors="replace"),
                "err": done.stderr.decode(errors="replace"),
                "ms": (time.monotonic() - started) * 1000, "before": before, "after": time.time()}

    def seed(self, content: dict, sid: str = SID) -> bytes:
        """Прежняя запись сессии sid."""
        raw = json.dumps({"sessions": {sid: content}}, ensure_ascii=False).encode()
        self.file.write_bytes(raw)
        os.chmod(self.file, 0o640)
        return raw


class Case:
    def __init__(self, name: str):
        self.name = name
        self.checks = 0
        self.failures: list[str] = []

    def check(self, ok: bool, what: str) -> bool:
        self.checks += 1
        if not ok:
            self.failures.append(what)
        return ok


def finite(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def parse_ts(value):
    # Адаптер принимает ts числом или ISO-строкой — проба тоже.
    if finite(value):
        return float(value)
    if isinstance(value, str):
        try:
            return dt.datetime.fromisoformat(value).timestamp()
        except ValueError:
            return None
    return None


def ui_safe(case: Case, run: dict, label: str) -> str:
    """Общее для каждого вызова: код 0, одна короткая строка, stderr пуст."""
    case.check(run["code"] == 0, f"{label}: код {run['code']}, stderr {run['err'][-200:]!r}")
    lines = run["out"].strip().splitlines()
    case.check(len(lines) == 1 and lines[0].strip() != "",
               f"{label}: ждём одну непустую строку, stdout {run['out'][:200]!r}")
    case.check(len(run["out"].strip()) <= LINE_MAX, f"{label}: строка длиннее {LINE_MAX}: {run['out'][:200]!r}")
    case.check(run["err"] == "", f"{label}: мусор в stderr {run['err'][-200:]!r}")
    return lines[0] if lines else ""


def own(content, sid: str = SID):
    """Запись сессии sid в содержимом файла."""
    return content["sessions"][sid]


def read_file(case: Case, stand: Stand, label: str, sid: str = SID) -> dict | None:
    try:
        data = own(json.loads(stand.file.read_bytes()), sid)
    except (OSError, ValueError, KeyError, TypeError) as error:
        case.check(False, f"{label}: файл лимитов не читается: {error}")
        return None
    case.check(isinstance(data, dict) and isinstance(data.get("rate_limits"), dict),
               f"{label}: в файле нет объекта rate_limits: {data!r}"[:300])
    return data if isinstance(data, dict) else None


def file_window(data, key: str):
    rates = data.get("rate_limits") if isinstance(data, dict) else None
    return rates.get(key) if isinstance(rates, dict) else None


def check_window(case: Case, data, key: str, expected: dict, label: str) -> None:
    got = file_window(data, key)
    case.check(isinstance(got, dict) and finite(got.get("used_percentage"))
               and got.get("used_percentage") == expected["used_percentage"]
               and finite(got.get("resets_at")) and got.get("resets_at") == expected["resets_at"],
               f"{label}: окно {key} в файле {got!r}, ждём {expected!r}")


def check_gone(case: Case, data, key: str, label: str) -> None:
    got = file_window(data, key)
    case.check(got is None, f"{label}: окна {key} в файле быть не должно, а там {got!r}")


def check_fresh(case: Case, data, run: dict, label: str) -> None:
    stamp = parse_ts((data or {}).get("ts"))
    case.check(stamp is not None and run["before"] - 1 <= stamp <= run["after"] + 1,
               f"{label}: ts {(data or {}).get('ts')!r} не из времени прогона")


def check_mode(case: Case, stand: Stand, label: str) -> None:
    st = stand.file.stat()
    case.check(st.st_mode & 0o777 == 0o640, f"{label}: права {oct(st.st_mode & 0o777)}, ждём 0o640")
    case.check(st.st_gid == stand.gid, f"{label}: группа {st.st_gid}, у каталога {stand.gid}")


def check_no_litter(case: Case, stand: Stand, label: str) -> None:
    extra = sorted(p.name for p in stand.panel.iterdir() if p.name != FILE_NAME)
    case.check(not extra, f"{label}: мусор в каталоге панели {extra}")


def mentions(line: str, percent) -> bool:
    return any(shown in line for shown in (f"{percent:g}", str(round(percent))))


# ───────────────────────── случаи ─────────────────────────

def case_both_windows(case: Case, stand: Stand) -> None:
    now = int(time.time())
    five, seven = window(42, now + 3600), window(18, now + 5 * 86400)
    run = stand.run(session({"five_hour": five, "seven_day": seven}))
    line = ui_safe(case, run, "оба окна")
    data = read_file(case, stand, "оба окна")
    check_window(case, data, "five_hour", five, "оба окна")
    check_window(case, data, "seven_day", seven, "оба окна")
    check_fresh(case, data, run, "оба окна")
    check_mode(case, stand, "оба окна")
    check_no_litter(case, stand, "оба окна")
    case.check(mentions(line, 42) and mentions(line, 18), f"оба окна: в строке нет 42 и 18: {line!r}")


def case_five_hour_only(case: Case, stand: Stand) -> None:
    now = int(time.time())
    five = window(7, now + 1800)
    run = stand.run(session({"five_hour": five}))
    line = ui_safe(case, run, "только 5ч")
    data = read_file(case, stand, "только 5ч")
    check_window(case, data, "five_hour", five, "только 5ч")
    check_gone(case, data, "seven_day", "только 5ч")
    check_fresh(case, data, run, "только 5ч")
    case.check(mentions(line, 7), f"только 5ч: в строке нет 7: {line!r}")


NO_LIMITS = (("ключа нет", session()), ("rate_limits null", session(None)))


def case_no_rate_limits(case: Case, stand: Stand) -> None:
    # Без прежнего файла писать нечего — файла нет и после.
    for label, body in NO_LIMITS:
        line = ui_safe(case, stand.run(body), f"{label}, файла не было")
        case.check("нет данных" in line, f"{label}: ждём «нет данных», строка {line!r}")
        case.check(not stand.file.exists(), f"{label}: файл создан без данных")
        check_no_litter(case, stand, label)
    # С прежним файлом: не затёрт ни байтом.
    now = int(time.time())
    before = stand.seed({"ts": now - 60, "rate_limits": {"five_hour": window(55, now + 600),
                                                         "seven_day": window(30, now + 86400)}})
    for label, body in NO_LIMITS:
        ui_safe(case, stand.run(body), f"{label}, файл был")
        case.check(stand.file.read_bytes() == before, f"{label}: прежний файл затёрт")


def case_window_gone_after_reset(case: Case, stand: Stand) -> None:
    now = int(time.time())
    stand.seed({"ts": now - 30, "rate_limits": {"five_hour": window(90, now - 5),
                                                "seven_day": window(60, now + 86400)}})
    seven = window(61.5, now + 86400)
    run = stand.run(session({"seven_day": seven}))
    ui_safe(case, run, "5ч сброшено")
    data = read_file(case, stand, "5ч сброшено")
    check_gone(case, data, "five_hour", "5ч сброшено")
    check_window(case, data, "seven_day", seven, "5ч сброшено")
    check_fresh(case, data, run, "5ч сброшено")
    # Снимок интерфейса может отстать от сброса: окно ещё пришло, а его resets_at уже прошёл.
    ui_safe(case, stand.run(session({"five_hour": window(90, now - 5), "seven_day": seven})), "сброс прошёл")
    check_gone(case, read_file(case, stand, "сброс прошёл"), "five_hour", "сброс прошёл")


BROKEN_STDIN = (
    ("пустой stdin", b""),
    ("пробелы", b"  \n"),
    ("не JSON", b"{\"rate_limits\": {\"five_hour\""),
    ("двоичный мусор", b"\xff\xfe\x00\x81"),
    ("массив", b"[1, 2]"),
    ("строка", b"\"rate_limits\""),
    ("rate_limits строкой", json.dumps(session("42%")).encode()),
)


def bad_windows(now: int) -> tuple:
    return (
        ("процент строкой", {"five_hour": window("abc", now + 600)}),
        ("процент null", {"five_hour": window(None, now + 600)}),
        ("процент true", {"five_hour": window(True, now + 600)}),
        ("процент NaN", {"five_hour": window(float("nan"), now + 600)}),
        ("окно строкой", {"five_hour": "42"}),
        ("сброс строкой", {"five_hour": window(42, "скоро")}),
    )


def file_sane(case: Case, stand: Stand, label: str) -> None:
    """Файл после плохого входа: читается, каждое окно — конечный процент, сброс число или null."""
    try:
        data = own(json.loads(stand.file.read_bytes()))
    except (OSError, ValueError, KeyError, TypeError) as error:
        case.check(False, f"{label}: файл испорчен: {error}")
        return
    rates = data.get("rate_limits") if isinstance(data, dict) else None
    if not case.check(isinstance(rates, dict), f"{label}: в файле нет rate_limits: {data!r}"[:300]):
        return
    for key in WINDOW_KEYS:
        cell = rates.get(key)
        if cell is not None:
            case.check(isinstance(cell, dict) and finite(cell.get("used_percentage"))
                       and (cell.get("resets_at") is None or finite(cell.get("resets_at"))),
                       f"{label}: окно {key} в файле испорчено: {cell!r}")


def case_broken_input(case: Case, stand: Stand) -> None:
    now = int(time.time())
    seed = {"ts": now - 60, "rate_limits": {"five_hour": window(55, now + 600),
                                            "seven_day": window(30, now + 86400)}}
    for label, raw in BROKEN_STDIN:
        before = stand.seed(seed)
        line = ui_safe(case, stand.run(raw), label)
        case.check("нет данных" in line, f"{label}: ждём «нет данных», строка {line!r}")
        case.check(stand.file.read_bytes() == before, f"{label}: прежний файл затёрт")
        check_no_litter(case, stand, label)
    for label, rates in bad_windows(now):
        stand.seed(seed)
        line = ui_safe(case, stand.run(json.dumps(session(rates), allow_nan=True)), label)
        file_sane(case, stand, label)
        check_no_litter(case, stand, label)
        case.check("nan" not in line.lower() and "abc" not in line and "скоро" not in line,
                   f"{label}: мусор входа в строке {line!r}")


def case_dir_unwritable(case: Case, stand: Stand) -> None:
    now = int(time.time())
    body = session({"five_hour": window(42, now + 3600), "seven_day": window(18, now + 86400)})
    if not case.check(os.geteuid() != 0, "каталог без записи: прогон от root, chmod не запрещает запись"):
        return
    os.chmod(stand.panel, 0o2550)
    try:
        line = ui_safe(case, stand.run(body), "каталог только на чтение")
        case.check(mentions(line, 42), f"каталог только на чтение: в строке нет процента: {line!r}")
        case.check(not stand.file.exists(), "каталог только на чтение: файл всё же появился")
    finally:
        os.chmod(stand.panel, 0o2770)
    blocker = stand.root / "не-каталог"
    blocker.write_text("файл на месте каталога")
    line = ui_safe(case, stand.run(body, panel=blocker), "путь каталога — файл")
    case.check(mentions(line, 42), f"путь каталога — файл: в строке нет процента: {line!r}")
    # Замена падает уже после временного файла (цель — каталог): временный обязан уйти.
    stand.file.mkdir()
    ui_safe(case, stand.run(body), "цель — каталог")
    check_no_litter(case, stand, "цель — каталог")


def case_planted_link(case: Case, stand: Stand) -> None:
    """Учётка панели пишет в тот же каталог: её ссылка не должна вести запись агента в его файл."""
    now = int(time.time())
    victim = stand.root / "файл-агента"
    victim.write_text("данные агента")
    victim.chmod(0o600)
    (stand.panel / f"{FILE_NAME}.tmp").symlink_to(victim)
    seven = window(18, now + 86400)
    ui_safe(case, stand.run(session({"seven_day": seven})), "ссылка")
    case.check(victim.read_text() == "данные агента", f"ссылка: файл агента переписан: {victim.read_text()[:80]!r}")
    case.check(victim.stat().st_mode & 0o777 == 0o600, f"ссылка: права файла агента {oct(victim.stat().st_mode)}")
    case.check(not stand.file.is_symlink(), "ссылка: файл лимитов стал ссылкой")
    check_window(case, read_file(case, stand, "ссылка"), "seven_day", seven, "ссылка")
    check_mode(case, stand, "ссылка")
    check_no_litter(case, stand, "ссылка")


def case_atomic(case: Case, stand: Stand) -> None:
    now = int(time.time())
    stand.seed({"ts": now, "rate_limits": {"five_hour": window(1, now + 600),
                                           "seven_day": window(1, now + 86400)}})
    seen = {"reads": 0, "bad": []}
    stop = threading.Event()

    def reader():
        while not stop.is_set():
            try:
                data = own(json.loads(stand.file.read_bytes()))
                ok = all(isinstance(file_window(data, k), dict) for k in WINDOW_KEYS)
            except (OSError, ValueError, KeyError, TypeError) as error:
                ok, data = False, repr(error)
            seen["reads"] += 1
            if not ok and len(seen["bad"]) < 3:
                seen["bad"].append(str(data)[:120])

    thread = threading.Thread(target=reader)
    thread.start()
    replaced = 0
    try:
        for i in range(ATOMIC_WRITES):
            inode = stand.file.stat().st_ino
            run = stand.run(session({"five_hour": window(i, now + 600), "seven_day": window(i, now + 86400)}))
            replaced += run["code"] == 0 and stand.file.stat().st_ino != inode
    finally:
        stop.set()
        thread.join()
    case.check(seen["reads"] > 0, "атомарность: читатель не прочёл ни разу — проба мёртвая")
    case.check(not seen["bad"], f"атомарность: читатель видел половину: {seen['bad']}")
    # Запись поверх того же файла (open «w») держит inode; temp + replace даёт новый каждый раз.
    case.check(replaced == ATOMIC_WRITES, f"атомарность: новый inode лишь в {replaced} из {ATOMIC_WRITES} записей")
    check_mode(case, stand, "атомарность")
    check_no_litter(case, stand, "атомарность")


def case_two_sessions(case: Case, stand: Stand) -> None:
    """Смена и дорабатывающая на разных аккаунтах пишут по очереди: запись каждой цела."""
    now = int(time.time())
    seven = {"новая": window(26, now + 86400), "прежняя": window(3, now + 3 * 86400)}
    for order in (("новая", "прежняя"), ("прежняя", "новая")):
        label = " → ".join(order)
        stand.file.unlink(missing_ok=True)
        for sid in order:
            ui_safe(case, stand.run(session({"seven_day": seven[sid]}, session_id=sid)), label)
        for sid in order:
            check_window(case, read_file(case, stand, label, sid), "seven_day", seven[sid], f"{label}: {sid}")
    # Запись сессии, молчащей больше суток, уходит: файл не растёт без конца.
    stand.seed({"ts": now - 2 * 86400, "rate_limits": {"seven_day": window(9, now + 86400)}}, "умершая")
    stand.run(session({"seven_day": seven["новая"]}, session_id="новая"))
    left = list(json.loads(stand.file.read_bytes()).get("sessions") or {})
    case.check(left == ["новая"], f"молчащая двое суток сессия: в файле {left}, ждём только «новая»")
    # Чей снимок — неизвестно: писать его некуда.
    before = stand.file.read_bytes()
    for sid in (None, ""):
        ui_safe(case, stand.run(session({"seven_day": seven["новая"]}, session_id=sid)), "без session_id")
        case.check(stand.file.read_bytes() == before, f"session_id {sid!r}: файл изменён")
    # Одновременные записи: ни одна не теряется.
    sids = [f"s{i}" for i in range(6)]
    writers = [subprocess.Popen([sys.executable, str(SCRIPT)], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                env=stand.env(), cwd=stand.root) for _ in sids]
    # Все уже запущены и ждут stdin: ввод отпускает их разом.
    for sid, writer in zip(sids, writers):
        writer.stdin.write(json.dumps(session({"seven_day": seven["новая"]}, session_id=sid)).encode())
        writer.stdin.close()
    for writer in writers:
        writer.wait(timeout=60)
    lost = set(sids) - set(json.loads(stand.file.read_bytes()).get("sessions") or {})
    case.check(not lost, f"одновременная запись: потеряны {sorted(lost)}")
    check_no_litter(case, stand, "две сессии")


def case_data_time(case: Case, stand: Stand) -> None:
    """measured_ts — момент данных: перезапись того же ответа его не двигает, новый ответ двигает."""
    now = int(time.time())
    week, five = window(40, now + 86400), window(12, now + 3600)

    def written(label: str, rates: dict, api_ms=None) -> tuple:
        extra = {} if api_ms is None else {"cost": {"total_api_duration_ms": api_ms}}
        run = stand.run(session(rates, **extra))
        ui_safe(case, run, label)
        data = read_file(case, stand, label) or {}
        check_fresh(case, data, run, label)
        return data.get("measured_ts", "поля нет"), run

    def is_now(label: str, stamp, run: dict) -> None:
        case.check(finite(stamp) and run["before"] - 1 <= stamp <= run["after"] + 1,
                   f"{label}: measured_ts {stamp!r}, ждём время прогона")

    def past(**fields) -> None:
        stand.seed({"ts": now - 60, "rate_limits": {"five_hour": five, "seven_day": week}, **fields})

    is_now("первая запись", *written("первая запись", {"seven_day": week}, 100))
    old = now - 7200
    both = {"five_hour": five, "seven_day": week}
    past(measured_ts=old, api_ms=100)
    stamp, _ = written("молчит", both, 100)
    case.check(stamp == old, f"молчит: measured_ts {stamp!r}, ждём прежний {old}")
    past(measured_ts=old, api_ms=100)
    stamp, _ = written("5ч сбросилось", {"five_hour": window(12, now - 5), "seven_day": week}, 100)
    case.check(stamp == old, f"молчит, 5ч сбросилось: measured_ts {stamp!r}, ждём прежний {old}")
    past(measured_ts=old, api_ms=100)
    is_now("новый ответ, процент тот же", *written("новый ответ, процент тот же", both, 250))
    past(measured_ts=old, api_ms=100)
    is_now("процент вырос", *written("процент вырос", {**both, "seven_day": window(41, now + 86400)}, 100))
    # Запись прежнего формата: когда получен её процент, неизвестно.
    past()
    stamp, _ = written("прежний формат", both, 100)
    case.check(stamp is None, f"прежний формат: measured_ts {stamp!r}, ждём null")


def case_timing(case: Case, stand: Stand) -> None:
    now = int(time.time())
    body = json.dumps(session({"five_hour": window(42, now + 3600), "seven_day": window(18, now + 86400)}))
    bare, own = [], []
    for _ in range(TIMING_RUNS):
        started = time.monotonic()
        subprocess.run([sys.executable, "-c", "pass"], capture_output=True, timeout=TIMEOUT)
        bare.append((time.monotonic() - started) * 1000)
        run = stand.run(body)
        if not case.check(run["code"] == 0, f"скорость: код {run['code']}"):
            return
        own.append(run["ms"])
    base, median = statistics.median(bare), statistics.median(own)
    p95 = sorted(own)[int(len(own) * 0.95) - 1]
    load = Path("/proc/loadavg").read_text().split()[0]
    print(f"  скорость: голый запуск {base:.0f} мс, скрипт медиана {median:.0f} мс, p95 {p95:.0f} мс, "
          f"худший {max(own):.0f} мс, load {load}")
    case.check(median - base < OWN_MEDIAN_MAX_MS,
               f"скорость: медиана {median:.0f} мс при голом {base:.0f} мс, своих ≥ {OWN_MEDIAN_MAX_MS}")
    case.check(p95 < P95_FACTOR * (base + OWN_MEDIAN_MAX_MS),
               f"скорость: p95 {p95:.0f} мс ≥ {P95_FACTOR}×({base:.0f}+{OWN_MEDIAN_MAX_MS})")
    case.check(max(own) < SINGLE_MAX_MS, f"скорость: худший вызов {max(own):.0f} мс ≥ {SINGLE_MAX_MS}")


def case_int_and_float(case: Case, stand: Stand) -> None:
    now = int(time.time())
    for label, five, seven in (("целые", 42, 18), ("дробные", 41.6, 0.25), ("края", 0, 100)):
        w5, w7 = window(five, now + 3600), window(seven, now + 86400)
        line = ui_safe(case, stand.run(session({"five_hour": w5, "seven_day": w7})), label)
        data = read_file(case, stand, label)
        check_window(case, data, "five_hour", w5, label)
        check_window(case, data, "seven_day", w7, label)
        case.check(mentions(line, five) and mentions(line, seven), f"{label}: в строке нет {five} и {seven}: {line!r}")


# Сторож лимита (limit-watch.sh, prepare_ahead) верит снимку не старше 600 с. Строка состояния
# без refreshInterval зовётся только по событиям интерфейса: пока главная молча ждёт помощников,
# снимок стареет, и переход заранее молчит (улика 02.12: «снимка лимитов нет или он старый»
# с 16:23 до лимита в 19:19). Настройки проекта — дверь STATUSLINE_SETTINGS.
SNAPSHOT_FRESH_SEC = 600


def settings_file() -> Path:
    if os.environ.get("STATUSLINE_SETTINGS"):
        return Path(os.environ["STATUSLINE_SETTINGS"])
    for candidate in (HERE.parent / ".claude" / "settings.json", HERE.parent / "hooks" / "project-settings.json"):
        if candidate.exists():
            return candidate
    raise ProbeError("настроек проекта нет ни в .claude/settings.json, ни в hooks/project-settings.json")


def case_timer_refresh(case: Case, _stand: Stand) -> None:
    line = json.loads(settings_file().read_text(encoding="utf-8")).get("statusLine") or {}
    every = line.get("refreshInterval")
    case.check("statusline_limits.py" in str(line.get("command")), f"строка состояния — не наш скрипт: {line!r}")
    case.check(isinstance(every, int) and 0 < every <= SNAPSHOT_FRESH_SEC // 2,
               f"statusLine.refreshInterval = {every!r}: снимок обязан обновляться чаще {SNAPSHOT_FRESH_SEC // 2} с")


CASES = {
    "обновление_по_таймеру": case_timer_refresh,
    "оба_окна": case_both_windows,
    "только_5ч": case_five_hour_only,
    "две_сессии": case_two_sessions,
    "время_данных": case_data_time,
    "нет_rate_limits": case_no_rate_limits,
    "окно_пропало": case_window_gone_after_reset,
    "битый_вход": case_broken_input,
    "каталог_без_записи": case_dir_unwritable,
    "подложенная_ссылка": case_planted_link,
    "атомарность": case_atomic,
    "скорость": case_timing,
    "целое_и_дробное": case_int_and_float,
}


def live_file() -> Path | None:
    sys.path.insert(0, str(HERE / "lib"))
    import config
    folder = config.panel_state_dir()
    return Path(folder) / FILE_NAME if folder else None


def live_leak(path: Path | None) -> list:
    """Сессии стенда, попавшие в живой файл."""
    try:
        return sorted({SID, "новая", "прежняя"} & set(json.loads(path.read_bytes()).get("sessions") or {}))
    except (OSError, ValueError, AttributeError):
        return []


def run_case(name: str) -> Case:
    case = Case(name)
    with tempfile.TemporaryDirectory(prefix="statusline-limits-") as tmp:
        try:
            CASES[name](case, Stand(Path(tmp)))
        except ProbeError as error:
            case.check(False, str(error))
        except subprocess.TimeoutExpired as error:
            case.check(False, f"вызов дольше {error.timeout} с")
        finally:
            # Случай мог оставить каталог без записи — уборка временного каталога не должна упасть.
            for sub in [Path(tmp), *Path(tmp).rglob("*")]:
                if sub.is_dir() and not sub.is_symlink():
                    os.chmod(sub, 0o700)
    return case


def main(argv: list[str]) -> int:
    only = argv[argv.index("--случай") + 1] if "--случай" in argv else None
    if only and only not in CASES:
        print(f"нет случая {only}; есть: {', '.join(CASES)}")
        return 1
    live = live_file()
    cases = [run_case(name) for name in CASES if not only or name == only]
    guard = Case("живой_файл")
    guard.check(live is not None, "не найден живой каталог панели (config.panel_state_dir)")
    guard.check(not live_leak(live), f"в живом файле лимитов {live} сессии стенда {live_leak(live)} — стенд протёк")
    for case in [*cases, guard]:
        print(f"{'ок' if not case.failures else 'КРАСНЫЙ'} {case.name} ({case.checks} проверок)")
        for reason in case.failures:
            print(f"  - {reason}")
    checks = sum(c.checks for c in [*cases, guard])
    failures = sum(len(c.failures) for c in [*cases, guard])
    print(f"СТРОКА-ЛИМИТЫ: проб {len(cases)}, проверок {checks}, провалов {failures}")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
