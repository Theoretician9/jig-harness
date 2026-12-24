#!/usr/bin/env python3
"""Три дыры панели из ревизии безопасности копии sample-27 (01.12.2026).

  1 — бумага задачи не отдаёт секрет: .env, .git/config, *.pem, каталог
      секретов — отказ 403, текста в ответе нет;
  2 — лимит запасного входа не снимается сменой X-Real-IP: общий потолок
      промахов; пустые следы частоты не копятся;
  3 — пропуск сессии не лежит в теле ответа POST /vhod; Origin сверяется с
      Host точно, а не подстрокой.

Служба поднимается на свободном порту во временном каталоге: проверка СОЗДАЁТ
своё условие, а не спрашивает живую панель.

Прогон:
    python3 harness/panel/test_panel_security.py
"""
import http.client
import json
import os
import socket
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

# Дверь PANEL_SECURITY_CODE_DIR — каталог проверяемой службы: живость пробы
# доказывается на КОПИИ кода (прежней или испорченной), а не на живом файле.
sys.path.insert(0, os.environ.get("PANEL_SECURITY_CODE_DIR")
                or str(Path(__file__).resolve().parent))

paths_total = 0
failures = 0


def judge(ok: bool, text: str) -> None:
    global paths_total, failures
    paths_total += 1
    failures += 0 if ok else 1
    print(("ок  · " if ok else "ПЛОХО · ") + text)


def summary_and_exit():
    print(f"БЕЗОПАСНОСТЬ ПАНЕЛИ: путей {paths_total}, неудач {failures}")
    sys.exit(1 if failures else 0)


# Канал выключен до импорта службы: промахи запасного входа иначе написали бы
# владельцу настоящее сообщение.
os.environ["PANEL_TG_SEND"] = ""

try:
    import server
except Exception as error:   # служба не поднимается — это ответ, а не трассировка
    judge(False, f"службы панели нет: {error}")
    summary_and_exit()

# Сторож зависания, а не мера скорости: на занятой машине панель отвечает дольше 10 с.
REQUEST_TIMEOUT_SEC = 60
SECRET = "ПРОБА-СЕКРЕТ-НЕ-НАСТОЯЩИЙ"  # не-секрет: образец текста бумаги
DETAIL_ID = "hr.proba"


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def call(port, method, path, headers=None, form=None, data=None):
    """(код, заголовки, тело). Путь и заголовки уходят как есть."""
    headers = dict(headers or {})
    body = None
    if form is not None:
        body = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif data is not None:
        body = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=REQUEST_TIMEOUT_SEC)
    try:
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        return (response.status, response.getheaders(),
                response.read().decode("utf-8", "replace"))
    finally:
        conn.close()


def cookie_value(headers) -> str:
    for name, value in headers:
        if name.lower() == "set-cookie" and value.startswith(server.ИМЯ_ПРОПУСКА + "="):
            return value.split(";", 1)[0].partition("=")[2]
    return ""


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    project = root / "проект"
    product = root / "продукт"
    logs = root / "логи"
    secrets_dir = project / "секреты"
    for directory in (project / "docs", project / ".git", product, secrets_dir,
                      logs / "inbox" / "обработано", root / "панель"):
        directory.mkdir(parents=True, exist_ok=True)
    (root / "harness.conf").write_text(f'PRODUCT_REPO="{product}"\n', encoding="utf-8")
    (root / "install.conf").write_text(
        f'TG_CHAT_ID="100000001"\nPROJECT_DIR="{project}"\nLOG_DIR="{logs}"\n'
        f'SECRETS_DIR="{secrets_dir}"\n', encoding="utf-8")

    papers = [project / "docs" / "spec.md", project / ".env",
              project / ".env.production", project / ".git" / "config",
              project / "server.pem", product / "deploy.key",
              secrets_dir / "token.txt", project / "docs" / "link-to-env.md"]
    papers[0].write_text("обычная спека", encoding="utf-8")
    for paper in papers[1:-1]:
        paper.write_text(SECRET, encoding="utf-8")
    os.symlink(project / ".env", papers[-1])
    steps = [{"шаг": "спека", "путь": str(p), "есть": True, "почему": ""} for p in papers]
    task = {"id": DETAIL_ID, "название": "проба", "статус": "wip", "колонка": "спека",
            "пилюли": [], "шаги": steps, "источники": [], "журнал": None,
            "коммиты": [], "скилы": []}
    board_file = root / "board.json"
    board_file.write_text(json.dumps({"снято": time.strftime("%Y-%m-%dT%H:%M:%S+00:00"),
                                      "колонки": ["спека"], "задачи": [task],
                                      "беда": None}, ensure_ascii=False), encoding="utf-8")

    os.environ.update(
        HARNESS_CONF=str(root / "harness.conf"),
        HARNESS_INSTALL_CONF=str(root / "install.conf"),
        LOG_DIR=str(logs),
        SECRETS_DIR=str(secrets_dir),
        PANEL_STATE_DIR=str(root / "панель"),
        PANEL_BOARD=str(board_file),
        PROJECT_DIR=str(project),
        PRODUCT_REPO=str(product),
        PANEL_DEVMAP=str(root / "нет-карты.yaml"),
    )

    port = free_port()
    service = server.собрать(порт=port)
    threading.Thread(target=service.serve_forever, daemon=True).start()
    time.sleep(0.3)
    host = f"127.0.0.1:{port}"
    own = {"Origin": f"http://{host}", "Sec-Fetch-Site": "same-origin"}

    # ── 3: пропуск не в теле ответа /vhod ───────────────────────────────────
    token = server.вход().выдать_токен("100000001")
    code, headers, body = call(port, "POST", "/vhod", headers=own, data={"t": token})
    pass_value = cookie_value(headers)
    judge(code == 200 and bool(pass_value), f"/vhod из кода: {code}, cookie выдан")
    judge(bool(pass_value) and pass_value not in body,
          "тело ответа /vhod не содержит значения cookie")
    token = server.вход().выдать_токен("100000001")
    code, headers, body = call(port, "POST", "/vhod", headers=own, form={"t": token})
    form_pass = cookie_value(headers)
    judge(code == 303 and bool(form_pass) and form_pass not in body,
          f"/vhod формой: {code}, cookie выдан, в теле его нет")
    server.ЧАСТОТА_ВХОДА.следы.clear()

    # ── 1: бумага-секрет не отдаётся ───────────────────────────────────────
    with_pass = {"Cookie": f"{server.ИМЯ_ПРОПУСКА}={pass_value}"}
    code, _, body = call(port, "GET", f"/karta/{DETAIL_ID}/fajl?n=0", headers=with_pass)
    judge(code == 200 and "обычная спека" in body, f"обычная бумага docs/: {code}")
    for number, paper in enumerate(papers[1:], start=1):
        code, _, body = call(port, "GET", f"/karta/{DETAIL_ID}/fajl?n={number}",
                             headers=with_pass)
        judge(code == 403 and SECRET not in body,
              f"бумага {paper.relative_to(root)}: {code}, секрета в ответе "
              f"{'нет' if SECRET not in body else 'ЕСТЬ'}")

    # ── 3: Origin сверяется точно ───────────────────────────────────────────
    evil = {"Origin": f"http://{host}.evil.example", "Sec-Fetch-Site": "same-origin",
            "Cookie": f"{server.ИМЯ_ПРОПУСКА}={pass_value}"}
    foreign = "не с этой страницы"
    code, _, body = call(port, "POST", "/vyjti", headers=evil, data={})
    judge(code == 403 and foreign in body,
          f"Origin с Host подстрокой (…{host}.evil.example): {code}, ждём отказ «чужой источник»")
    code, _, body = call(port, "POST", "/vyjti", headers=dict(evil, Origin=f"http://{host}"),
                         data={})
    judge(foreign not in body, f"свой Origin не отвергается как чужой: {code}")

    # ── 2: смена X-Real-IP не снимает потолок запасного входа ──────────────
    server.ЧАСТОТА_ВХОДА.следы.clear()
    codes = []
    for attempt in range(20):
        code, _, _ = call(port, "POST", "/zapasnoj",
                          headers={"X-Real-IP": f"10.9.{attempt}.1"},
                          data={"код": "НЕВЕРНЫЙ-КОД"})
        codes.append(code)
    refused = codes.count(429)
    judge(refused >= 20 - server.ПОПЫТОК_ВХОДА_В_МИНУТУ and 429 in codes[:6],
          f"20 промахов с разных X-Real-IP: отказов 429 — {refused}, первые коды {codes[:7]}")

    rate = server.Частота()
    for number in range(50):
        rate.можно(f"10.8.0.{number}", 5)
    for trace in rate.следы.values():
        for _ in range(len(trace)):
            trace[0] -= 120
            trace.rotate(-1)
    rate.можно("10.8.1.1", 5)
    judge(len(rate.следы) <= 1, f"старые следы частоты забыты: осталось {len(rate.следы)} из 51")

    service.shutdown()

summary_and_exit()
