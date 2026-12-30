"""MCP-коннектор панели: удалённый MCP-сервер (Streamable HTTP) со сводкой аккаунтов.

Владелец 22.12.2026: виджет на телефоне строит Claude Cowork, ему нужен
коннектор с актуальным состоянием каждого аккаунта. Cowork подключает
удалённый MCP-сервер по URL, поэтому вход — маршрут панели, уже выведенной
наружу по HTTPS: `/mcp/<секрет>` или `/mcp` с `Authorization: Bearer <секрет>`.

Сервер без состояния: каждый POST — один JSON-RPC запрос, ответ — JSON
(стандарт разрешает JSON вместо потока SSE); GET-потока нет — 405.
Секрет панель не хранит: сверяется его sha256 (scripts/account-status.py
--выпустить-ключ). Сводку собирает агент (scripts/lib/account_status.py),
панель её только отдаёт.
"""
import datetime as dt
import hashlib
import hmac
import json
from pathlib import Path

SNAPSHOT_NAME = "account-status.json"
TOKEN_HASH_NAME = "account-connector.sha256"  # не-секрет: имя файла хэша
STALE_S = 300
MAX_BODY = 64 * 1024  # запросы клиента MCP — сотни байт
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "harness-accounts", "title": "Аккаунты харнеса", "version": "1.0.0"}
TOOL = {
    "name": "accounts_status",
    "title": "Состояние аккаунтов",
    "description": ("Состояние каждого аккаунта Claude, на которых работает харнес, в одной форме: рисовать "
                    "все одинаково, действующий не выделять, ни один не прятать. Окна "
                    "five_hour (5 часов) и seven_day (7 дней): used_pct — процент, null — окно есть, но замера "
                    "нет; resets_at — сброс, measured_at — момент замера (ISO), age_min — его возраст "
                    "в минутах, показывать рядом с процентом. last_try — последняя попытка замера: at — когда, "
                    "error — почему сорвалась (null — удалась); цифры при этом остаются от прошлого замера. У части аккаунтов 5-часового "
                    "окна нет вовсе: нет поля five_hour — строку «5 часов» не рисовать. Статус "
                    "(active — на нём работают, limited — упёрся в лимит, payment_error — не оплачен, "
                    "login_expired — вход отклонён: при этих двух вместо окон показать status_text и status_checked_at — "
                    "когда проверено; free — свободен по свежему замеру, "
                    "unmeasured — свежего замера нет, свободен ли — неизвестно: показать status_text, "
                    "«нет свежего замера» или «замер не удался», причина — в last_try.error), кто на нём сейчас (sessions), дата оплаты "
                    "(payment_date, null — не задана). generated_at — момент сводки, stale — сводка старше 5 минут."),
    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    "annotations": {"readOnlyHint": True, "openWorldHint": False},
}


def token_of(path: str, headers) -> str:
    """Секрет из пути /mcp/<секрет> или из заголовка Authorization: Bearer."""
    tail = path[len("/mcp"):].strip("/")
    if tail:
        return tail
    scheme, _, value = (headers.get("Authorization") or "").partition(" ")
    return value.strip() if scheme.lower() == "bearer" else ""


def allowed(token: str, state_dir: Path) -> bool:
    try:
        expected = (state_dir / TOKEN_HASH_NAME).read_text().strip()
    except OSError:
        return False
    return bool(token and expected) and hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), expected)


def summary(state_dir: Path, now: float) -> dict:
    data = json.loads((state_dir / SNAPSHOT_NAME).read_text(encoding="utf-8"))
    made = dt.datetime.fromisoformat(data["generated_at"]).timestamp()
    return {**data, "stale": now - made > STALE_S}


def call_tool(params: dict, state_dir: Path, now: float) -> dict:
    if params.get("name") != TOOL["name"]:
        raise LookupError(f"нет инструмента {params.get('name')!r}")
    try:
        data = summary(state_dir, now)
    except (OSError, ValueError, KeyError) as err:
        return {"isError": True, "content": [{"type": "text", "text": f"сводки аккаунтов нет: {type(err).__name__}"}]}
    return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}], "structuredContent": data}


def answer(request: dict, state_dir: Path, now: float):
    """JSON-RPC ответ на один запрос; None — это уведомление, ответа нет."""
    method, params, rid = request.get("method"), request.get("params") or {}, request.get("id")
    if "id" not in request:
        return None
    if not isinstance(params, dict):
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "params — ждём объект"}}
    try:
        if method == "initialize":
            asked = params.get("protocolVersion")
            result = {"protocolVersion": asked if asked in VERSIONS else VERSIONS[0],
                      "capabilities": {"tools": {"listChanged": False}}, "serverInfo": SERVER_INFO}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": [TOOL]}
        elif method == "tools/call":
            result = call_tool(params, state_dir, now)
        else:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"нет метода {method}"}}
    except LookupError as err:
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": str(err)}}
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def read_body(headers, stream) -> bytes | None:
    """Тело запроса; None — названная длина больше MAX_BODY, тело не читано."""
    declared = headers.get("Content-Length") or ""
    length = int(declared) if declared.isdecimal() else 0
    return stream.read(length) if length <= MAX_BODY else None


def handle(method: str, path: str, headers, body: bytes | None, state_dir: Path, now: float) -> tuple:
    """(код HTTP, тело-словарь или None). Чужой секрет — 404: маршрута для него нет."""
    if not allowed(token_of(path, headers), state_dir):
        return 404, {"беда": "нет такой страницы"}
    if method != "POST":
        return 405, {"беда": "поток SSE не поддерживается — только POST"}
    if body is None:
        return 413, {"беда": f"тело больше {MAX_BODY} байт"}
    try:
        request = json.loads(body)
    except (ValueError, RecursionError):  # RecursionError — глубина вложенности
        return 400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "тело не JSON"}}
    if not isinstance(request, dict):
        return 400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "ждём один объект JSON-RPC"}}
    reply = answer(request, state_dir, now)
    return (202, None) if reply is None else (200, reply)
