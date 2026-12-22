#!/usr/bin/env python3
"""Проба коннектора состояния аккаунтов: сводка по профилям и MCP-вход панели.

Владелец 22.12.2026: виджет на телефоне (его делает Claude Cowork) показывает
каждый аккаунт — проценты окон, сбросы, даты оплаты и статус. Коннектор —
удалённый MCP-сервер (Streamable HTTP) на маршруте панели /mcp.

Что ловится:
  - сводка судит по полю «лимиты» state.json без свежести (старый упор = «в лимите»);
  - процент окна, чей сброс уже прошёл, выдан за текущий;
  - проценты строки состояния приписаны не аккаунту смены;
  - ошибка оплаты / истёкший вход в последнем вызове не стали статусом;
  - в сводку утёк отпечаток, организация или ключ;
  - дата оплаты не из файла, или отсутствующая дата не null;
  - секрет печатается выпуском или перевыпускается молча;
  - MCP: initialize / tools/list / tools/call не по стандарту, чужой токен пускают,
    устаревший снимок не помечен.

Стенд свой: временный каталог аккаунтов, потоков, панели и секретов; панель
поднимается на свободном порту. Боевые аккаунты не трогаются.

Двери мутаций: ACCOUNT_STATUS_UNDER_TEST (копия scripts/lib/account_status.py),
MCP_CONNECTOR_UNDER_TEST (копия harness/panel/mcp_connector.py).

    python3 scripts/test_account_connector.py
    python3 scripts/test_account_connector.py --живьём   # и настоящая сводка машины через MCP стенда
Код возврата: 0 — все случаи прошли, 1 — есть упавший.
"""
import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
LIB = Path(os.environ.get("ACCOUNT_STATUS_UNDER_TEST") or HERE / "lib" / "account_status.py")
MCP = Path(os.environ.get("MCP_CONNECTOR_UNDER_TEST") or ROOT / "harness" / "panel" / "mcp_connector.py")
CLI = HERE / "account-status.py"

failed = total = 0


def case(name, ok, got=""):
    global failed, total
    total += 1
    failed += not ok
    print(f"  {'ок  ' if ok else 'ПЛОХО'} {name}" + ("" if ok else f": получили {got!r}"))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


NOW = time.time()
PROFILES = [
    {"имя": n, "подпись": f"подпись-{n}", "орг": f"org-secret-{n}", "почта": "", "ключ": f"key-{n}",
     "отпечаток": f"fp00000{i}"}
    for i, n in enumerate(["p1", "p2", "p3", "p4", "p5", "p6"], 1)
]


def iso(ts):
    import datetime
    return datetime.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


STATE = {
    "идёт": "p1", "запуск": "p1",
    "лимиты": {
        "p3": {"сброс": int(NOW + 3 * 3600), "окно": "five_hour", "когда": iso(NOW - 3600)},
        "p4": {"сброс": int(NOW + 86400), "окно": "seven_day", "когда": iso(NOW - 3 * 86400)},
        "p2": {"сброс": int(NOW - 3600), "окно": "seven_day", "когда": iso(NOW - 2 * 86400)},
    },
}
SNAPSHOT = {"ts": NOW - 60, "session_id": "s-1",
            "rate_limits": {"seven_day": {"used_percentage": 93, "resets_at": int(NOW + 4 * 86400)},
                            "five_hour": {"used_percentage": 20, "resets_at": int(NOW - 10)}}}


def mark(fp, ts=None):
    event = {"type": "harness_account", "отпечаток": fp}
    if ts is not None:
        event["ts"] = int(ts)
    return json.dumps(event, ensure_ascii=False)


def limit_event(status, windows, kind="seven_day"):
    info = {"status": status, "rateLimitType": kind,
            "resetsAt": max(w[1] for w in windows.values()),
            "unifiedWindows": {k: {"utilization": u, "resetsAt": r} for k, (u, r) in windows.items()}}
    return json.dumps({"type": "rate_limit_event", "rate_limit_info": info})


def api_error(code):
    return json.dumps({"type": "assistant", "error": code, "isApiErrorMessage": True,
                       "message": {"model": "<synthetic>", "content": [{"type": "text", "text": code}]}})


STREAM = "\n".join([
    mark("fp000002", NOW - 7200),
    limit_event("allowed", {"five_hour": (0.9, int(NOW + 3600)), "seven_day": (0.9, int(NOW + 2 * 86400))}),
    mark("fp000002", NOW - 600),
    limit_event("allowed", {"five_hour": (0.4, int(NOW + 2 * 3600)), "seven_day": (0.55, int(NOW + 3 * 86400))}),
    json.dumps({"type": "result", "is_error": False}),
    mark("fp000004", NOW - 300),
    api_error("oauth_org_not_allowed"),
    mark("fp000005"),
    limit_event("rejected", {"seven_day": (1.0, int(NOW + 86400))}),
    api_error("rate_limit"),
    mark("fp000006", NOW - 200),
    api_error("authentication_failed"),
]) + "\n"


def lib_cases(lib):
    print("── сводка ──")
    calls = lib.read_stream_calls_from_text(STREAM, file_mtime=NOW - 100)
    summary = lib.build(PROFILES, STATE, SNAPSHOT, calls,
                        [{"role": "смена", "account": "p1"}, {"role": "демоны", "account": "p1"}],
                        {"p2": "2027-01-10"}, NOW)
    rows = {r["name"]: r for r in summary["accounts"]}
    case("все профили в сводке, по порядку", [r["name"] for r in summary["accounts"]] == [p["имя"] for p in PROFILES],
         list(rows))
    case("подпись профиля — label", rows["p1"]["label"] == "подпись-p1", rows["p1"].get("label"))
    p1 = rows["p1"]
    case("аккаунт смены: 7д из строки состояния — 93 %", p1["seven_day"]["used_pct"] == 93, p1["seven_day"])
    case("аккаунт смены: сброс 7д — ISO-время", p1["seven_day"]["resets_at"] == iso(int(NOW + 4 * 86400)),
         p1["seven_day"])
    case("окно со сбросом в прошлом — процент null, не старое число", p1["five_hour"]["used_pct"] is None,
         p1["five_hour"])
    case("аккаунт смены и демонов — активен", p1["status"] == "active", p1["status"])
    case("на аккаунте видно смену и демонов", {s["role"] for s in p1["sessions"]} == {"смена", "демоны"},
         p1["sessions"])
    p2 = rows["p2"]
    case("поток: последний замер, а не первый (5ч 40 %)", p2["five_hour"]["used_pct"] == 40, p2["five_hour"])
    case("поток: 7д 55 % и время замера", p2["seven_day"]["used_pct"] == 55
         and p2["seven_day"]["measured_at"] == iso(int(NOW - 600)), p2["seven_day"])
    case("старый упор с прошедшим сбросом не держит в лимите — свободен", p2["status"] == "free", p2["status"])
    case("дата оплаты из файла", p2["payment_date"] == "2027-01-10", p2["payment_date"])
    case("нет даты оплаты — null", rows["p3"]["payment_date"] is None, rows["p3"]["payment_date"])
    p3 = rows["p3"]
    case("свежий упор с будущим сбросом — упёрся в лимит", p3["status"] == "limited", p3["status"])
    case("упор: время сброса названо", p3["limit_resets_at"] == iso(int(NOW + 3 * 3600)), p3.get("limit_resets_at"))
    case("ошибка оплаты в последнем вызове — payment_error", rows["p4"]["status"] == "payment_error",
         rows["p4"]["status"])
    p5 = rows["p5"]
    case("отказ лимита в потоке — limited", p5["status"] == "limited", p5["status"])
    case("вызов без времени: процент есть, момент замера null",
         p5["seven_day"]["used_pct"] == 100 and p5["seven_day"]["measured_at"] is None, p5["seven_day"])
    case("истёкший вход — login_expired", rows["p6"]["status"] == "login_expired", rows["p6"]["status"])
    case("у каждого статуса слова владельцу", all(r["status_text"] for r in summary["accounts"]),
         [r["status_text"] for r in summary["accounts"]])
    text = json.dumps(summary, ensure_ascii=False)
    leaks = [w for p in PROFILES for w in (p["отпечаток"], p["орг"], p["ключ"]) if w in text]
    case("в сводке нет отпечатков, организаций и имён файлов ключей", not leaks, leaks)

    alone = lib.build(PROFILES[:1], {"идёт": "p1"}, None, {}, [], {}, NOW)
    case("без данных окна — null, не ноль", alone["accounts"][0]["seven_day"]["used_pct"] is None,
         alone["accounts"][0]["seven_day"])
    case("без замера — unmeasured, а не свободен", alone["accounts"][0]["status"] == "unmeasured",
         alone["accounts"][0]["status"])
    old_hit = {"p1": {"сброс": int(NOW + 86400), "окно": "seven_day", "когда": iso(NOW - 3 * 86400)}}
    stale = lib.build(PROFILES[:1], {"лимиты": old_hit}, None, {}, [], {}, NOW)
    case("упор трёхдневной давности без других улик — не «в лимите»", stale["accounts"][0]["status"] == "unmeasured",
         stale["accounts"][0]["status"])
    other = lib.build(PROFILES[:2], {"идёт": "p2"}, SNAPSHOT, {}, [{"role": "смена", "account": "p2"}], {}, NOW)
    case("строка состояния приписана аккаунту смены, не первому профилю",
         other["accounts"][0]["seven_day"]["used_pct"] is None and other["accounts"][1]["seven_day"]["used_pct"] == 93,
         [a["seven_day"] for a in other["accounts"]])


def stand(tmp):
    account = tmp / "account"
    panel = tmp / "panel"
    secrets = tmp / "secrets"
    logs = tmp / "logs"
    for d in (account, panel, secrets, logs / "demon-stream", tmp / "proc"):
        d.mkdir(parents=True)
    (account / "profiles.json").write_text(json.dumps({"профили": PROFILES}, ensure_ascii=False))
    (account / "state.json").write_text(json.dumps(STATE, ensure_ascii=False))
    (account / "оплата.json").write_text(json.dumps({"p2": "2027-01-10"}))
    (panel / "лимиты-подписки.json").write_text(json.dumps(SNAPSHOT))
    (logs / "demon-stream" / "demon.jsonl").write_text(STREAM)
    (tmp / "install.conf").write_text(
        f'PROJECT_NAME="Proba"\nLOG_DIR="{logs}"\nSECRETS_DIR="{secrets}"\nPANEL_STATE_DIR="{panel}"\n'
        f'STATE_DIR="{tmp}"\nHEARTBEAT_DIR="{tmp}/hb"\n')
    (tmp / "harness.conf").write_text('PANEL_URL="https://harness.example.test"\n')
    os.environ.update(HARNESS_INSTALL_CONF=str(tmp / "install.conf"), HARNESS_CONF=str(tmp / "harness.conf"),
                      HARNESS_ACCOUNT_DIR=str(account), LOG_DIR=str(logs), SECRETS_DIR=str(secrets),
                      PANEL_STATE_DIR=str(panel), PANEL_SECRETS_DIR=str(panel),
                      AGENT_PROC_ROOT=str(tmp / "proc"), AGENT_MAINPID="0")
    return panel, secrets


def publish_cases(lib, tmp):
    print("── публикация и ключ ──")
    panel, secrets = stand(tmp)
    path = lib.publish()
    data = json.loads(Path(path).read_text())
    case("снимок лёг в каталог панели", Path(path).parent == panel, path)
    case("в снимке все профили", len(data["accounts"]) == len(PROFILES), len(data["accounts"]))
    case("снимок читает дату оплаты из оплата.json",
         next(a for a in data["accounts"] if a["name"] == "p2")["payment_date"] == "2027-01-10", data["accounts"][1])
    case("снимок несёт момент сборки", bool(data.get("generated_at")), data.get("generated_at"))

    env = dict(os.environ)
    out = subprocess.run([sys.executable, str(CLI), "--выпустить-ключ"], capture_output=True, text=True, env=env)
    files = sorted(p.name for p in secrets.iterdir())
    token = (secrets / files[0]).read_text().strip() if files else ""
    case("выпуск: секрет в SECRETS_DIR, один файл", out.returncode == 0 and len(files) == 1, (out.returncode, files,
                                                                                         out.stderr[-300:]))
    case("выпуск: секрет длинный", len(token) >= 32, len(token))
    case("выпуск: права секрета 0600", files and (secrets / files[0]).stat().st_mode & 0o777 == 0o600,
         files and oct((secrets / files[0]).stat().st_mode))
    case("выпуск: секрет не напечатан", token and token not in out.stdout + out.stderr, out.stdout)
    case("выпуск: в каталоге панели только хэш, не секрет",
         token and all(token not in p.read_text(errors="replace") for p in panel.iterdir() if p.is_file()),
         [p.name for p in panel.iterdir()])
    again = subprocess.run([sys.executable, str(CLI), "--выпустить-ключ"], capture_output=True, text=True, env=env)
    case("повторный выпуск не меняет секрет", again.returncode == 0
         and (secrets / files[0]).read_text().strip() == token, again.stdout + again.stderr)
    lib.issue_token()
    case("повторный выпуск библиотекой не меняет секрет", (secrets / files[0]).read_text().strip() == token,
         "секрет сменился")
    address = subprocess.run([sys.executable, str(CLI), "--адрес"], capture_output=True, text=True, env=env)
    case("--адрес: https-адрес панели с секретом в пути",
         address.stdout.strip() == f"https://harness.example.test/mcp/{token}", address.stdout + address.stderr)
    return token, panel


def rpc(url, body, headers=None, method="POST"):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Content-Type": "application/json", "Accept": "application/json, text/event-stream", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=10) as answer:
            raw = answer.read().decode()
            return answer.status, (json.loads(raw) if raw else None), dict(answer.headers)
    except urllib.error.HTTPError as err:
        raw = err.read().decode()
        try:
            return err.code, json.loads(raw) if raw else None, dict(err.headers)
        except ValueError:
            return err.code, raw, dict(err.headers)


def mcp_cases(token, panel):
    print("── MCP по порту ──")
    sys.path.insert(0, str(ROOT / "harness" / "panel"))
    if os.environ.get("MCP_CONNECTOR_UNDER_TEST"):
        load("mcp_connector", MCP)
    import server
    port = free_port()
    service = server.собрать(порт=port)
    threading.Thread(target=service.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    url = f"{base}/mcp/{token}"

    code, body, _ = rpc(url, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "proba", "version": "1"}}})
    result = (body or {}).get("result") or {}
    case("initialize: 200 и версия протокола клиента", code == 200 and result.get("protocolVersion") == "2025-06-18",
         (code, body))
    case("initialize: объявлены инструменты и имя сервера",
         "tools" in (result.get("capabilities") or {}) and (result.get("serverInfo") or {}).get("name"), result)
    code, body, _ = rpc(url, {"jsonrpc": "2.0", "id": 9, "method": "initialize", "params": {
        "protocolVersion": "1999-01-01", "capabilities": {}, "clientInfo": {"name": "proba", "version": "1"}}})
    case("initialize: незнакомая версия — сервер называет свою",
         code == 200 and ((body or {}).get("result") or {}).get("protocolVersion") not in (None, "1999-01-01"), body)
    code, body, _ = rpc(url, {"jsonrpc": "2.0", "method": "notifications/initialized"})
    case("уведомление — 202 без тела", code == 202 and body is None, (code, body))
    code, body, _ = rpc(url, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    tools = ((body or {}).get("result") or {}).get("tools") or []
    names = [t.get("name") for t in tools]
    case("tools/list: инструмент accounts_status со схемой входа",
         "accounts_status" in names and all(t.get("inputSchema", {}).get("type") == "object" for t in tools), body)
    about = " ".join(t.get("description", "") for t in tools)
    case("описание велит виджету: нет поля five_hour — строку «5 часов» не рисовать",
         "нет поля five_hour" in about and "не рисовать" in about, about)
    case("описание называет возраст замера и сорванную попытку", "age_min" in about and "last_try" in about, about)
    case("описание велит рисовать все аккаунты одинаково, действующий не выделять", "не выделять" in about, about)
    case("описание называет статус unmeasured", "unmeasured" in about, about)
    code, body, _ = rpc(url, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                              "params": {"name": "accounts_status", "arguments": {}}})
    result = (body or {}).get("result") or {}
    structured = result.get("structuredContent") or {}
    case("tools/call: все аккаунты в structuredContent", len(structured.get("accounts") or []) == len(PROFILES),
         (code, str(body)[:300]))
    text = ((result.get("content") or [{}])[0]).get("text", "")
    case("tools/call: текст — тот же JSON", text and json.loads(text) == structured, text[:200])
    case("tools/call: свежий снимок не помечен устаревшим", structured.get("stale") is False, structured.get("stale"))
    code, body, _ = rpc(url, {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                              "params": {"name": "nope", "arguments": {}}})
    case("tools/call: чужой инструмент — ошибка", code == 200 and ("error" in body or (body.get("result") or {})
                                                                   .get("isError")), body)
    code, body, _ = rpc(url, {"jsonrpc": "2.0", "id": 5, "method": "no/such"})
    case("неизвестный метод — -32601", ((body or {}).get("error") or {}).get("code") == -32601, body)
    code, body, _ = rpc(url, {"jsonrpc": "2.0", "id": 6, "method": "ping"})
    case("ping — пустой результат", code == 200 and (body or {}).get("result") == {}, body)

    code, body, _ = rpc(f"{base}/mcp", {"jsonrpc": "2.0", "id": 7, "method": "tools/list"},
                        {"Authorization": f"Bearer {token}"})
    case("секрет в заголовке Authorization тоже пускает", code == 200 and "result" in (body or {}), (code, body))
    code, body, _ = rpc(f"{base}/mcp/{'x' * len(token)}", {"jsonrpc": "2.0", "id": 8, "method": "tools/list"})
    case("чужой секрет — 404, без данных", code == 404 and "accounts" not in json.dumps(body), (code, body))
    code, body, _ = rpc(f"{base}/mcp", {"jsonrpc": "2.0", "id": 8, "method": "tools/list"})
    case("без секрета — 404", code == 404, (code, body))
    code, _, _ = rpc(url, None, method="GET")
    case("GET на вход — 405 (потока SSE нет)", code == 405, code)

    snapshot = panel / "account-status.json"
    data = json.loads(snapshot.read_text())
    data["generated_at"] = iso(NOW - 3600)
    snapshot.write_text(json.dumps(data, ensure_ascii=False))
    code, body, _ = rpc(url, {"jsonrpc": "2.0", "id": 10, "method": "tools/call",
                              "params": {"name": "accounts_status", "arguments": {}}})
    structured = ((body or {}).get("result") or {}).get("structuredContent") or {}
    case("снимок часовой давности помечен stale", structured.get("stale") is True, structured.get("stale"))
    snapshot.unlink()
    code, body, _ = rpc(url, {"jsonrpc": "2.0", "id": 11, "method": "tools/call",
                              "params": {"name": "accounts_status", "arguments": {}}})
    case("снимка нет — ошибка инструмента словами, не падение",
         code == 200 and ((body or {}).get("result") or {}).get("isError") is True, (code, body))
    service.shutdown()


def live_show(token, panel, real):
    """--живьём: сводка с НАСТОЯЩИХ источников этой машины, отданная панелью стенда
    живому MCP-клиенту. Секрет — стендовый; боевая панель и её секрет не трогаются."""
    print("── живьём: настоящая сводка через MCP по порту ──")
    (panel / "account-status.json").write_text(json.dumps(real, ensure_ascii=False))
    import server
    port = free_port()
    service = server.собрать(порт=port)
    threading.Thread(target=service.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{port}/mcp/{token}"
    code, body, _ = rpc(url, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "live", "version": "1"}}})
    print("initialize", code, json.dumps(body["result"], ensure_ascii=False))
    print("tools/list", [t["name"] for t in rpc(url, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})[1]
                         ["result"]["tools"]])
    code, body, _ = rpc(url, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                              "params": {"name": "accounts_status", "arguments": {}}})
    data = body["result"]["structuredContent"]
    print("tools/call", code, "stale", data["stale"], "generated_at", data["generated_at"])
    for row in data["accounts"]:
        five = row.get("five_hour")
        print(f"  {row['label']}: 5ч {f'{five['used_pct']} до {five['resets_at']}' if five else 'окна нет'}, "
              f"7д {row['seven_day']['used_pct']} до {row['seven_day']['resets_at']}, {row['status_text']}, "
              f"на нём {[s['role'] for s in row['sessions']]}, оплата {row['payment_date']}")
    print("пример:", json.dumps(data["accounts"][0], ensure_ascii=False))
    service.shutdown()


def main():
    for path in (LIB, MCP, CLI):
        if not path.is_file():
            print(f"ПРОБА СЛОМАНА: нет {path}")
            return 1
    sys.path.insert(0, str(HERE / "lib"))   # копия-мутант лежит вне scripts/lib, соседи — отсюда
    lib = load("account_status", LIB)
    real = lib.collect() if "--живьём" in sys.argv else None
    lib_cases(lib)
    with tempfile.TemporaryDirectory(prefix="acc-conn-") as tmp:
        token, panel = publish_cases(lib, Path(tmp))
        mcp_cases(token, panel)
        if real:
            live_show(token, panel, real)
    print(f"КОННЕКТОР-АККАУНТОВ: случаев {total}, упало {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
