"""Сводка состояния каждого аккаунта смены: окна 5ч/7д, сбросы, статус, кто на нём, дата оплаты.

Зачем. Владелец 22.12.2026 видит аккаунты виджетом на телефоне (его строит Claude
Cowork через MCP-коннектор панели, harness/panel/mcp_connector.py). Панель
работает под своим пользователем и каталог аккаунтов не читает, поэтому сводку
собирает агент (раз в минуту, из live-map.py) и кладёт файлом в каталог панели.

Откуда что — только то, что CLI пишет сам; прямого запроса к API здесь нет
(владелец 16.11.2026 запретил вызовы модели мимо Claude Code):
  - строка состояния смены (лимиты-подписки.json, statusline_limits.py) — окна
    аккаунта, на котором идёт смена;
  - поток демонов ($LOG_DIR/demon-stream/*.jsonl): метка harness_account перед
    каждым вызовом, затем rate_limit_event и ошибки API этого вызова — окна и
    последняя беда КАЖДОГО ключа, на котором шёл демон;
  - state.json «лимиты» — запись последнего упора; доказательство лишь свежее
    суток и с будущим сбросом (то же правило, что у account-switch.py);
  - оплата.json в каталоге аккаунтов — даты оплаты, которые назвал владелец.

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
import accounts  # noqa: E402
import config  # noqa: E402

SNAPSHOT_NAME = "account-status.json"
TOKEN_FILE = "account-connector-token"  # не-секрет: имя файла, значение лежит в каталоге секретов
TOKEN_HASH_NAME = "account-connector.sha256"  # не-секрет: имя файла хэша
PAYMENTS_NAME = "оплата.json"
LIMITS_NAME = "лимиты-подписки.json"
WINDOWS = ("five_hour", "seven_day")
RECORD_FRESH_S = 24 * 3600
PAYMENT_ERRORS = {"oauth_org_not_allowed", "billing_error"}
LOGIN_ERRORS = {"authentication_failed", "oauth_token_revoked", "invalid_api_key"}
STATUS_TEXT = {
    "payment_error": "ошибка оплаты",
    "login_expired": "вход истёк",
    "limited": "упёрся в лимит",
    "active": "активен",
    "free": "свободен",
}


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
                       "status": "", "reset": None, "error": None}
            order.append(current)
        elif current is None:
            continue
        elif kind == "rate_limit_event":
            info = event.get("rate_limit_info") or {}
            current["status"] = str(info.get("status") or "")
            current["reset"] = info.get("resetsAt")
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
        return {"used_pct": None, "resets_at": None, "measured_at": None, "source": None}
    used, reset = best["windows"][key]
    if reset and reset <= now:
        used, reset = None, None
    return {"used_pct": used, "resets_at": iso(reset), "measured_at": iso(best["ts"]), "source": best["source"]}


def snapshot_measure(snapshot):
    rates = (snapshot or {}).get("rate_limits") or {}
    windows = {k: (v["used_percentage"], v.get("resets_at")) for k, v in rates.items()
               if k in WINDOWS and isinstance(v, dict) and isinstance(v.get("used_percentage"), (int, float))}
    return {"ts": snapshot.get("ts"), "windows": windows, "source": "строка состояния смены"} if windows else None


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


def account_status(call, reset, sessions):
    error = (call or {}).get("error")
    if error in PAYMENT_ERRORS:
        return "payment_error"
    if error in LOGIN_ERRORS:
        return "login_expired"
    if reset:
        return "limited"
    return "active" if sessions else "free"


def build(profiles, state, snapshot, calls, sessions, payments, now):
    """Сводка по профилям в их порядке. Строку состояния пишет смена — она и её аккаунт."""
    shift = next((s["account"] for s in sessions if s["role"] == "смена"), None) or state.get("идёт")
    from_snapshot = snapshot_measure(snapshot)
    rows = []
    for profile in profiles:
        name = profile.get("имя")
        call = calls.get(profile.get("отпечаток"))
        measures = [dict(call, source="поток демонов")] if call else []
        if from_snapshot and name == shift:
            measures.append(from_snapshot)
        cells = {key: window_cell(measures, key, now) for key in WINDOWS}
        on_it = [{"role": s["role"]} for s in sessions if s["account"] == name]
        reset = limit_reset((state.get("лимиты") or {}).get(name), call, cells, now)
        status = account_status(call, reset, on_it)
        rows.append({"name": name, "label": profile.get("подпись") or name, **cells,
                     "status": status, "status_text": STATUS_TEXT[status],
                     "limit_resets_at": iso(reset) if status == "limited" else None,
                     "last_error": (call or {}).get("error") if status in ("payment_error", "login_expired") else None,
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
    """[{role, account}] — основные claude машины (смена, дорабатывающая) и демоны (профиль запуска).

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
        found.append({"role": "дорабатывающая смена" if pid in finishing else "смена", "account": name})
    if state.get("запуск"):
        found.append({"role": "демоны", "account": state["запуск"]})
    return found


def collect(now=None):
    now = now or time.time()
    profiles = accounts.профили()
    state = accounts.состояние() or {}
    snapshot = read_json(os.path.join(config.panel_state_dir(), LIMITS_NAME))
    calls = read_stream_calls(os.path.join(config.log_dir(), "demon-stream"))
    payments = read_json(os.path.join(accounts.каталог(), PAYMENTS_NAME)) or {}
    return build(profiles, state, snapshot, calls, live_sessions(state, profiles), payments, now)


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
