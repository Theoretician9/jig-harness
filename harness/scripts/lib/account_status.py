"""Сводка состояния каждого аккаунта смены: окна 5ч/7д, сбросы, статус, кто на нём, дата оплаты.

Зачем. Владелец 22.12.2026 видит аккаунты виджетом на телефоне (его строит Claude
Cowork через MCP-коннектор панели, harness/panel/mcp_connector.py). Панель
работает под своим пользователем и каталог аккаунтов не читает, поэтому сводку
собирает агент (раз в минуту, из live-map.py) и кладёт файлом в каталог панели.

Откуда что — только то, что CLI пишет сам; прямого запроса к API здесь нет
(владелец 16.11.2026 запретил вызовы модели мимо Claude Code):
  - строка состояния сессий (лимиты-подписки.json, statusline_limits.py) — у каждой
    сессии своя запись, и относится она к аккаунту ключа её процесса; сессия без
    живого процесса или с неизвестным аккаунтом не показывается;
  - поток демонов ($LOG_DIR/demon-stream/*.jsonl): метка harness_account перед
    каждым вызовом, затем rate_limit_event и ошибки API этого вызова — окна и
    последняя беда КАЖДОГО ключа, на котором шёл демон;
  - экран /usage самого CLI под ключом профиля (account_usage.py) — окна каждого
    аккаунта и отказ в доступе (не оплачен, вход истёк); выключен, пока ACCOUNT_USAGE_MEASURE не 1;
  - state.json «лимиты» — запись последнего упора; доказательство лишь свежее
    суток и с будущим сбросом (то же правило, что у account-switch.py);
  - оплата.json в каталоге аккаунтов — даты оплаты, которые назвал владелец.

Два состояния окна 5 часов: у плана его нет — поля five_hour в строке нет (владелец
22.12.2026: «чтобы 5 часовые не показывались в виджете там где их нет»); окно есть,
но не измерено — поле есть, used_pct null.

Возраст цифр виден (age_min у окна), сорванный замер тоже (last_try): прежние
цифры он не стирает, и без этой отметки они выглядели бы свежими.

Наружу идут имя и подпись профиля; отпечаток, организация и файл ключа — нет (И-3).
"""
import datetime as dt
import hashlib
import json
import os
import secrets
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import account_usage  # noqa: E402
import accounts  # noqa: E402
import config  # noqa: E402

SNAPSHOT_NAME = "account-status.json"
TOKEN_FILE = "account-connector-token"  # не-секрет: имя файла, значение лежит в каталоге секретов
TOKEN_HASH_NAME = "account-connector.sha256"  # не-секрет: имя файла хэша
PAYMENTS_NAME = "оплата.json"
LIMITS_NAME = "лимиты-подписки.json"
WINDOWS = ("five_hour", "seven_day")
SHIFT_LINE = "строка состояния смены"
# Имена окон в записи упора: сторож лимита пишет «5ч» и «7д», ответ сервера — имя целиком.
RECORD_WINDOWS = {"5ч": "five_hour", "7д": "seven_day"}
RECORD_FRESH_S = 24 * 3600
PAYMENT_ERRORS = {"oauth_org_not_allowed", "billing_error", account_usage.UNPAID}
LOGIN_ERRORS = {"authentication_failed", "oauth_token_revoked", "invalid_api_key",
                account_usage.LOGIN_REFUSED}
STATUS_TEXT = {
    "payment_error": "не оплачен",
    "login_expired": "вход отклонён",
    "limited": "упёрся в лимит",
    "active": "активен",
    "free": "свободен",
    "unmeasured": "нет свежего замера",
}
MEASURE_FAILED_TEXT = "замер не удался"


def iso(ts):
    return dt.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds") if ts else None


def parse_iso(text):
    try:
        return dt.datetime.fromisoformat(str(text)).timestamp()
    except ValueError:
        return None


# ── поток демонов ───────────────────────────────────────────────────────────

def read_stream_calls_from_text(text, file_mtime):
    """{отпечаток: вызов} — последний вызов каждого ключа в файле потока.

    Вызов = {"ts", "windows", "status", "reset", "error"}. Время вызова — из метки;
    у меток старого вида его нет, и знать его можно лишь для последнего вызова
    файла (mtime), остальным — None."""
    calls, order, current = {}, [], None
    for line in text.splitlines():
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        kind = event.get("type")
        if kind == "harness_account":
            current = {"fp": event.get("отпечаток"), "ts": event.get("ts"), "windows": {},
                       "status": "", "reset": None, "limit": "", "error": None}
            order.append(current)
        elif current is None:
            continue
        elif kind == "rate_limit_event":
            info = event.get("rate_limit_info") or {}
            current["status"] = str(info.get("status") or "")
            current["reset"] = info.get("resetsAt")
            current["limit"] = str(info.get("rateLimitType") or "")
            for key, cell in (info.get("unifiedWindows") or {}).items():
                if key in WINDOWS and isinstance(cell.get("utilization"), (int, float)):
                    current["windows"][key] = (round(cell["utilization"] * 100), cell.get("resetsAt"))
        elif kind == "assistant" and event.get("error"):
            current["error"] = str(event["error"])
    if order and order[-1]["ts"] is None:
        order[-1]["ts"] = file_mtime
    for call in order:
        calls[call.pop("fp")] = call
    return calls


def read_stream_calls(folder):
    """Последний вызов каждого ключа по всем файлам потока; новее — по времени вызова."""
    found = {}
    for path in Path(folder).glob("*.jsonl"):
        try:
            calls = read_stream_calls_from_text(path.read_text(encoding="utf-8", errors="replace"),
                                                path.stat().st_mtime)
        except OSError:
            continue
        for fp, call in calls.items():
            if fp not in found or (call["ts"] or 0) >= (found[fp]["ts"] or 0):
                found[fp] = call
    return found


# ── сводка ──────────────────────────────────────────────────────────────────

def window_cell(measures, key, now):
    """Окно из самого свежего замера, где оно есть; сброс в прошлом — процента нет."""
    best = max((m for m in measures if key in m["windows"]), key=lambda m: m["ts"] or 0, default=None)
    if best is None:
        return {"used_pct": None, "resets_at": None, "measured_at": None, "age_min": None, "source": None}
    used, reset = best["windows"][key]
    if reset and reset <= now:
        used, reset = None, None
    age = max(0, int((now - best["ts"]) // 60)) if best["ts"] else None
    return {"used_pct": used, "resets_at": iso(reset), "measured_at": iso(best["ts"]), "age_min": age,
            "source": best["source"]}


def without_five_hour(measures):
    """У аккаунта нет 5-часового окна: последний ответ сервера назвал неделю, а 5 часов — нет.

    Строка состояния не судит: окно с прошедшим сбросом она выбрасывает, и его
    отсутствие там ничего не значит."""
    answers = [m for m in measures if m["windows"] and m["source"] != SHIFT_LINE]
    newest = max(answers, key=lambda m: m["ts"] or 0, default=None)
    if newest is None or "five_hour" in newest["windows"] or "seven_day" not in newest["windows"]:
        return False
    return not any("five_hour" in m["windows"] and (m["ts"] or 0) > (newest["ts"] or 0) for m in measures)


def session_snapshots(panel_dir):
    """{session_id: {"ts", "rate_limits"}} из файла строки состояния; файла нет или он битый — пусто."""
    data = read_json(os.path.join(panel_dir, LIMITS_NAME))
    found = data.get("sessions") if isinstance(data, dict) else None
    return found if isinstance(found, dict) else {}


def snapshot_measure(account, sessions, snapshots):
    """Замер аккаунта по записям его живых сессий; записей нет — None.

    Запись старше процесса сделана до продолжения сессии, возможно, на другом аккаунте.
    Молчащая сессия повторяет старый процент со свежим временем, поэтому из двух сессий
    одного аккаунта верна не последняя, а окно с поздним сбросом, в том же окне — больший
    процент: расход внутри окна только растёт."""
    windows, stamps = {}, []
    for session in sessions:
        snapshot = snapshots.get(session.get("session_id"))
        if session["account"] != account or not snapshot or snapshot["ts"] < (session.get("started") or 0):
            continue
        for key, cell in snapshot["rate_limits"].items():
            if key in WINDOWS and isinstance(cell, dict) and isinstance(cell.get("used_percentage"), (int, float)):
                value = (cell["used_percentage"], cell.get("resets_at"))
                windows[key] = max(windows.get(key, value), value, key=lambda v: (v[1] or 0, v[0]))
                stamps.append(snapshot["ts"])
    return {"ts": max(stamps), "windows": windows, "source": SHIFT_LINE} if windows else None


def limit_reset(record, call, cells, now):
    """Момент сброса, пока аккаунт упёрся; None — не упёрся."""
    if call and (call["status"] == "rejected" or call["error"] == "rate_limit") and (call["reset"] or 0) > now:
        return call["reset"]
    record = record or {}
    made = parse_iso(record.get("когда"))
    if made and now - made < RECORD_FRESH_S and int(record.get("сброс") or 0) > now:
        return int(record["сброс"])
    full = [parse_iso(c["resets_at"]) for c in cells.values() if (c["used_pct"] or 0) >= 100 and c["resets_at"]]
    return max(full, default=None)


def is_fresh(cells, now, fresh_s):
    return fresh_s is None or any(c["used_pct"] is not None and now - (parse_iso(c["measured_at"]) or 0) <= fresh_s
               for c in cells.values())


def outdated(ts, limit, measured):
    """Снимает ли удачный /usage прежнюю беду: он новее и сам показывает окно того лимита.

    limit — имя окна; None — беда не о лимите (оплата, вход)."""
    return (ts or 0) <= measured["ts"] and (limit is None or RECORD_WINDOWS.get(limit, limit) in measured["windows"])


def account_status(call, reset, sessions, fresh):
    error = (call or {}).get("error")
    if error in PAYMENT_ERRORS:
        return "payment_error"
    if error in LOGIN_ERRORS:
        return "login_expired"
    if reset:
        return "limited"
    if not fresh:
        return "unmeasured"
    return "active" if sessions else "free"


def build(profiles, state, snapshots, calls, sessions, payments, now, usage=None,
          fresh_s=2 * account_usage.DEFAULT_PERIOD_MIN * 60):
    """Сводка по профилям в их порядке. snapshots — записи строки состояния по session_id.

    Удачный замер /usage (usage) отменяет более старые беды: отказ вызова и запись упора, если
    окно того лимита есть на экране. fresh_s None — замер выключен."""
    rows = []
    for profile in profiles:
        name = profile.get("имя")
        call = calls.get(profile.get("отпечаток"))
        record = (state.get("лимиты") or {}).get(name)
        measured = (usage or {}).get(name) or {}
        refused = measured.get("refused") and measured["ts"] >= ((call or {}).get("ts") or 0)
        if refused:
            call = {"ts": measured["ts"], "windows": {}, "status": "", "reset": None, "error": measured["refused"]}
        measures = [dict(call, source="поток демонов")] if call else []
        if measured.get("windows"):
            measures.append(dict(measured, source="экран /usage"))
            limited = call and (call["status"] == "rejected" or call["error"] == "rate_limit")
            if call and outdated(call["ts"], call.get("limit", "") if limited else None, measured):
                call = None
            if record and outdated(parse_iso(record.get("когда")), record.get("окно") or "", measured):
                record = None
        from_snapshot = snapshot_measure(name, sessions, snapshots)
        if from_snapshot and not refused:
            measures.append(from_snapshot)
        keys = WINDOWS[1:] if without_five_hour(measures) else WINDOWS
        cells = {key: window_cell(measures, key, now) for key in keys}
        on_it = [{"role": s["role"]} for s in sessions if s["account"] == name]
        reset = limit_reset(record, call, cells, now)
        status = account_status(call, reset, on_it, is_fresh(cells, now, fresh_s))
        denied = status in ("payment_error", "login_expired")
        failed = status == "unmeasured" and measured.get("error")
        rows.append({"name": name, "label": profile.get("подпись") or name, **cells,
                     "status": status, "status_text": MEASURE_FAILED_TEXT if failed else STATUS_TEXT[status],
                     "limit_resets_at": iso(reset) if status == "limited" else None,
                     "status_checked_at": iso(call["ts"]) if denied else None,
                     "last_error": call["error"] if denied else None,
                     "last_try": {"at": iso(measured.get("tried_at")), "error": measured.get("error") or None},
                     "sessions": on_it, "payment_date": payments.get(name)})
    return {"v": 1, "generated_at": iso(now), "accounts": rows}


# ── живые источники ─────────────────────────────────────────────────────────

def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def key_owner():
    """check-login-expiry.py: ключ из окружения процесса — тот же код, не копия."""
    import importlib.util  # noqa: PLC0415
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "check-login-expiry.py")
    spec = importlib.util.spec_from_file_location("check_login_expiry", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def live_sessions(state, profiles):
    """[{role, account, session_id, started}] — основные claude машины (смена, дорабатывающая) и демоны (профиль запуска).

    Помощники идут внутри процесса смены и её ключом — отдельно их не считаем."""
    import agent_processes  # noqa: PLC0415
    by_fp = {p.get("отпечаток"): p.get("имя") for p in profiles}
    login_name = (state.get("вердикт_смены") or {}).get("имя")
    procs = agent_processes.snapshot()
    mains = agent_processes.main_agents(procs)
    finishing = set(agent_processes.finishing_agents(procs, mains)) if mains else set()
    warden = key_owner() if mains else None
    found = []
    for pid in mains:
        key = warden.ключ_процесса(pid)
        name = login_name if key == "" else by_fp.get(hashlib.sha256(key.encode()).hexdigest()[:8]) if key else None
        found.append({"role": "дорабатывающая смена" if pid in finishing else "смена", "account": name,
                      "session_id": agent_processes.session_of_pid(pid), "started": warden.старт_процесса(pid)})
    if state.get("запуск"):
        found.append({"role": "демоны", "account": state["запуск"]})
    return found


def collect(now=None):
    now = now or time.time()
    profiles = accounts.профили()
    state = accounts.состояние() or {}
    snapshots = session_snapshots(config.panel_state_dir())
    fresh_s = account_usage.fresh_seconds()
    measures = account_usage.load_measures() if fresh_s else {}
    calls = read_stream_calls(os.path.join(config.log_dir(), "demon-stream"))
    payments = read_json(os.path.join(accounts.каталог(), PAYMENTS_NAME)) or {}
    return build(profiles, state, snapshots, calls, live_sessions(state, profiles), payments, now,
                 measures, fresh_s)


def write_atomic(path, text, mode=0o640):
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.fchmod(fd, mode)
        os.write(fd, text.encode())
    finally:
        os.close(fd)
    os.replace(tmp, path)


def publish():
    """Сводка — файлом в каталог панели (группа панели наследуется от каталога)."""
    path = os.path.join(config.panel_state_dir(), SNAPSHOT_NAME)
    write_atomic(path, json.dumps(collect(), ensure_ascii=False))
    return path


# ── секрет коннектора ───────────────────────────────────────────────────────

def token_path():
    return os.path.join(config.secrets_dir(), TOKEN_FILE)


def issue_token():
    """Секрет — в SECRETS_DIR (0600), панели — только его sha256. Есть — не перевыпускается."""
    path = token_path()
    if not os.path.exists(path):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(secrets.token_urlsafe(32))
    token = Path(path).read_text().strip()
    write_atomic(os.path.join(config.panel_state_dir(), TOKEN_HASH_NAME),
                 hashlib.sha256(token.encode()).hexdigest() + "\n")
    return path


def connector_url():
    base = config.из_файла(config.путь_harness_conf()).get("PANEL_URL") or ""
    return f"{base.rstrip('/')}/mcp/{Path(token_path()).read_text().strip()}" if base else ""
