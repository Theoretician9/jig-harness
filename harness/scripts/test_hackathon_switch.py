#!/usr/bin/env python3
"""Проба выключателя хакатона на панели (задача hr.hackathon-switch;
спека docs/specs/2026-12-18-one-mode-switch.md).

Слово владельца 29.10.2026: «надо простой способ включения выключения [режима хакатона]
в панель и в меню в телеграме». Решение владельца 18.12: «оставить один переключатель:
хакатон / обычный / экономный(Pro)». Хакатон — запись режима, а не срок: ручки
HACKATHON_UNTIL нет, хакатон включает кнопка «хакатон» блока режима (POST /rezhim →
scripts/harness-mode.py), вход в него — вторым нажатием «да» (он тяжелее обычного).

Контракт, который проба держит:
  • в switches.yaml нет ручки HACKATHON_UNTIL и нет ни одной ручки вида «срок» (вид панели
    «срок» снят вместе с последней такой ручкой);
  • образец harness.conf проекта не несёт строки HACKATHON_UNTIL — install-new не допишет её на копии;
  • write-key.py HACKATHON_UNTIL отказывает по настоящему реестру, конфиг цел;
  • живая служба панели: /nastrojki ручки HACKATHON_UNTIL не отдаёт, /kljuch её не пишет (403,
    конфиг цел); главная страница рисует кнопку «хакатон» на /rezhim; нажатие без «да» —
    409 с вопросом, конфиг цел.

Всё пишется во временный каталог (свои harness.conf, install.conf, журнал, PANEL_NO_SUDO=1):
боевой /etc/harness проба не трогает.

    python3 scripts/test_hackathon_switch.py     # 0 — всё прошло, 1 — есть упавший
"""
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

ROOT = Path(__file__).resolve().parent.parent
PANEL = ROOT / "harness" / "panel"
sys.path.insert(0, str(PANEL))
sys.path.insert(0, str(ROOT / "scripts" / "lib"))

import yaml  # noqa: E402

KEY = "HACKATHON_UNTIL"
MODE = "хакатон"
WRITER = ROOT / "scripts" / "write-key.py"
CHAT = "100000001"
cases = 0
failed = 0


def verdict(ok: bool, text: str) -> None:
    global cases, failed
    cases += 1
    if not ok:
        failed += 1
    print(("ок  · " if ok else "ПЛОХО · ") + text)


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def request(url, data=None, headers=None):
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers=headers or {})
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=60) as answer:
            return answer.status, answer.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8", "replace")


def has_key(path: Path) -> bool:
    return any(line.startswith(f"{KEY}=") for line in path.read_text(encoding="utf-8").splitlines())


# ── 1. реестр: ни ручки срока хакатона, ни вида «срок» ─────────────────────
rows = (yaml.safe_load((ROOT / "harness/config/switches.yaml").read_text(encoding="utf-8")) or {}).get("переключатели") or []
verdict(len(rows) > 10, f"условие: строки switches.yaml разобраны ({len(rows)})")
verdict(not any(r.get("ключ") == KEY for r in rows), f"ручки {KEY} в switches.yaml нет")
verdict(not any(r.get("вид") == "срок" for r in rows),
        f"ручек вида «срок» нет: {[r.get('ключ') for r in rows if r.get('вид') == 'срок']}")

# ── 2. образец harness.conf проекта без срока ──────────────────────────────
sample = ROOT / "harness/config/harness.conf"
verdict(not has_key(sample), f"образец harness.conf проекта не несёт {KEY}")

# ── 3–4. писатель и живая служба на своём конфиге ─────────────────────────
with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    conf = tmp / "harness.conf"
    conf.write_text('CTX_ROTATE_PCT=75\nHARNESS_MODE=""\n', encoding="utf-8")
    (tmp / "install.conf").write_text(f'TG_CHAT_ID="{CHAT}"\n', encoding="utf-8")
    for name in ("log", "secrets", "state"):
        (tmp / name).mkdir()
    os.environ.pop("HARNESS_PERECLUCHATELI", None)
    os.environ.update(HARNESS_CONF=str(conf), HARNESS_INSTALL_CONF=str(tmp / "install.conf"),
                      LOG_DIR=str(tmp / "log"), SECRETS_DIR=str(tmp / "secrets"),
                      PANEL_STATE_DIR=str(tmp / "state"), PANEL_NO_SUDO="1")
    kept = conf.read_text(encoding="utf-8")

    done = subprocess.run([sys.executable, str(WRITER), KEY, "72"], env=dict(os.environ),
                          capture_output=True, text=True, timeout=60)
    verdict(done.returncode != 0 and conf.read_text(encoding="utf-8") == kept,
            f"write-key {KEY} 72 по настоящему реестру — отказ, конфиг цел: код {done.returncode}")

    import server  # noqa: E402 — служба читает окружение стенда при разборе
    server.Панель.log_message = lambda self, f, *a: None
    port = free_port()
    service = server.собрать(порт=port)
    threading.Thread(target=service.serve_forever, daemon=True).start()
    time.sleep(0.3)
    try:
        base = f"http://127.0.0.1:{port}"
        own = {"Origin": base, "Sec-Fetch-Site": "same-origin"}
        code, body = request(f"{base}/vhod", data={"t": server.вход().выдать_токен(CHAT)}, headers=own)
        session_pass = json.loads(body).get("пропуск") if code == 200 else None
        verdict(bool(session_pass), f"условие: вход дал пропуск ({code})")
        with_pass = dict(own, Cookie=f"panel={session_pass}")

        code, body = request(f"{base}/nastrojki", headers=with_pass)
        settings = json.loads(body) if code == 200 else {}
        keys = [s.get("ключ") for s in settings.get("переключатели", [])]
        verdict(len(keys) > 10 and KEY not in keys, f"/nastrojki отдаёт ручки ({len(keys)}), {KEY} среди них нет")
        csrf = settings.get("csrf")

        code, body = request(f"{base}/kljuch", headers=with_pass, data={"ключ": KEY, "значение": "72", "csrf": csrf})
        verdict(code == 403 and conf.read_text(encoding="utf-8") == kept,
                f"/kljuch {KEY} 72 — отказ 403 «вне реестра», конфиг цел: ответ {code}")

        code, page = request(f"{base}/", headers=with_pass)
        verdict(code == 200 and 'action="/rezhim"' in page and f'name="режим" value="{MODE}"' in page
                and f'value="{KEY}"' not in page,
                f"главная страница: кнопка «{MODE}» на /rezhim есть, ручки {KEY} нет ({code})")

        code, body = request(f"{base}/rezhim", headers=with_pass, data={"режим": MODE, "csrf": csrf})
        answer = json.loads(body) if body.startswith("{") else {}
        verdict(code == 409 and answer.get("нужно_да") is True and conf.read_text(encoding="utf-8") == kept,
                f"кнопка «{MODE}» без «да» — 409 с вопросом, конфиг цел: ответ {code} {body[:120]!r}")
    finally:
        service.shutdown()

print(f"ВЫКЛЮЧАТЕЛЬ-ХАКАТОН: случаев {cases}, неудач {failed}")
sys.exit(1 if failed else 0)
