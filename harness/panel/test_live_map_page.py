#!/usr/bin/env python3
"""Проверка маршрутов живой карты: /puls, /puls/app.js, /puls/snimok, вход.

Спека: спека живой карты (.tasks/<задача>/спека.md) §5.6 (состояния), §6
(страница, CSP, отметка зрителя), §7 (вход `web_app` и запасной `dalee`),
К-6, К-7(г), К-8. План — Task 5 (и кнопка «Живая карта» на панели — Task 6).

Служба поднимается на свободном порту; каталог состояния панели
(`PANEL_STATE_DIR`), снимок (`PANEL_LIVE_MAP`), журналы (`LOG_DIR`) и секреты
входа — свои, во временном каталоге. Ключ Telegram — пара стенда: открытый
ключ лежит в `TG_WEBAPP_PUBKEY` конфига пробы, данные запуска подписывает
закрытый ключ стенда. Боевой снимок, боевая служба и ключ Telegram не
трогаются: проверка СОЗДАЁТ своё условие.

Дверь пробы: `PANEL_SERVER_DIR` — каталог службы (server.py, state.py, vid.py,
tg_web_app.py, live_map.js), по умолчанию — каталог этой пробы. Мутации
судятся на копии каталога; копия лежит как <корень>/harness/panel рядом с
копией <корень>/scripts/lib — оттуда settings.py берёт загрузчик конфига.

Прогон:
    python3 harness/panel/test_live_map_page.py
"""
import base64
import datetime
import http.client
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

SERVER_DIR = Path(os.environ.get("PANEL_SERVER_DIR") or Path(__file__).resolve().parent)
sys.path.insert(0, str(SERVER_DIR))

путей = 0
неудач = 0


def путь_ок(текст):
    global путей
    путей += 1
    print("ок  · " + текст)


def путь_плохо(текст):
    global путей, неудач
    путей += 1
    неудач += 1
    print("ПЛОХО · " + текст)


def итог_и_выход():
    print(f"ЖИВАЯ-КАРТА-СТРАНИЦА: путей {путей}, неудач {неудач}")
    sys.exit(1 if неудач else 0)


def судить(условие: bool, имя: str, иначе: str) -> None:
    if условие:
        путь_ок(имя)
    else:
        путь_плохо(f"{имя}: {иначе}")


# Отправка в канал выключена до импорта службы: вход пробы иначе написал бы
# владельцу настоящее сообщение.
os.environ["PANEL_TG_SEND"] = ""

try:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
except ImportError as беда:
    путь_плохо(f"нет cryptography у интерпретатора пробы (Н-9): {беда}")
    итог_и_выход()

try:
    import server
except Exception as беда:   # служба не поднимается — это ответ, а не трассировка
    путь_плохо(f"службы панели нет в {SERVER_DIR}: {беда}")
    итог_и_выход()

# Сторож зависания, а не мера скорости: на занятой машине панель отвечает дольше 10 с.
REQUEST_TIMEOUT_SEC = 60
OWNER_ID = "100000001"
BOT_ID = "777000111"
# Порог входа меньше боевых 12 ч НАРОЧНО: путь «возраст 2 ч — 401» краснеет,
# если служба вшила 43200 вместо чтения LIVE_MAP_TG_AUTH_S из конфига.
AUTH_S = 3600
KEY = Ed25519PrivateKey.generate()
PUBKEY_HEX = KEY.public_key().public_bytes(
    serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
LOGIN_TEXT = "Войдите: нажмите «Карта» в чате ещё раз"
TG_FRAME = "frame-ancestors 'self' https://web.telegram.org"
NO_FRAME = "frame-ancestors 'none'"
BROWSER = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)"}

HARNESS_CONF_TEXT = f"""PUSH_NEEDS_OWNER=0
DEPLOY_NEEDS_OWNER=1
PUBLISH_NEEDS_OWNER=1
LIVE_MAP_TG_AUTH_S={AUTH_S}
TG_BOT_ID="{BOT_ID}"
TG_WEBAPP_PUBKEY="{PUBKEY_HEX}"
"""


def свободный_порт() -> int:
    с = socket.socket()
    с.bind(("127.0.0.1", 0))
    порт = с.getsockname()[1]
    с.close()
    return порт


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def init_data(*, user_id=OWNER_ID, age_s=60, bot_id=BOT_ID, spoil=False) -> str:
    """Данные запуска мини-приложения, подписанные ключом стенда (§7, Н-1)."""
    pairs = {
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": json.dumps({"id": int(user_id), "first_name": "Владелец"},
                           ensure_ascii=False, separators=(",", ":")),
        "auth_date": str(int(time.time() - age_s)),
    }
    check = f"{bot_id}:WebAppData\n" + "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    signature = bytearray(KEY.sign(check.encode("utf-8")))
    if spoil:
        signature[1] ^= 0x01
    pairs["signature"] = b64url(bytes(signature))
    pairs["hash"] = "0" * 64
    return urllib.parse.urlencode(pairs)


def iso_ago(seconds: float) -> str:
    moment = datetime.datetime.now().astimezone() - datetime.timedelta(seconds=seconds)
    return moment.isoformat(timespec="seconds")


def snapshot(period_s: int, age_s: float, **поля) -> dict:
    """Снимок по §5.5: форма та же, что у образца scripts/fixtures/live-map."""
    data = {
        "v": 1, "снято": iso_ago(age_s), "период_с": period_s, "окно_с": 60,
        "сборка_мс": 42,
        "машина": {"load1": 1.5, "ядер": 8, "места": {"занято": 1, "всего": 4}},
        "токены": None,
        "объекты": [{"id": "owner", "имя": "Владелец", "знак": "фигурка", "место": [1, 1],
                     "состояние": "owner", "число": 1, "подпись": "писем и ответов за час",
                     "строки": [], "плашка": None, "за_час": 1, "последнее": None, "внутри": {}}],
        "связи": [{"id": "word", "имя": "Слово", "отрезки": [["owner", "shift"]],
                   "за_час": 1, "последнее": None}],
        "события": [], "исполнители": [],
        "источники": [{"имя": "tokens-2026-11", "возраст_с": None,
                       "беда": "файла журнала нет"}],
    }
    data.update(поля)
    return data


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    panel_state = root / "панель"
    logs = root / "логи"
    for каталог in (panel_state, logs / "inbox" / "обработано", root / "секреты"):
        каталог.mkdir(parents=True, exist_ok=True)
    (root / "harness.conf").write_text(HARNESS_CONF_TEXT, encoding="utf-8")
    (root / "install.conf").write_text(f'TG_CHAT_ID="{OWNER_ID}"\nLOG_DIR="{logs}"\n',
                                       encoding="utf-8")
    live_map = panel_state / "live-map.json"
    viewer = panel_state / "live-map.viewer"
    os.environ.update(
        HARNESS_CONF=str(root / "harness.conf"),
        HARNESS_INSTALL_CONF=str(root / "install.conf"),
        LOG_DIR=str(logs),
        SECRETS_DIR=str(root / "секреты"),
        PANEL_STATE_DIR=str(panel_state),
        PANEL_LIVE_MAP=str(live_map),
        PANEL_BOARD=str(root / "нет-доски.json"),
        PANEL_DEVMAP=str(root / "нет-карты.yaml"),
    )

    port = свободный_порт()
    server.Панель.log_message = lambda self, f, *a: sys.stderr.write((f % a) + "\n")
    service = server.собрать(порт=port)
    threading.Thread(target=service.serve_forever, daemon=True).start()
    time.sleep(0.3)

    def get(path: str, headers: dict | None = None) -> tuple:
        """(код, заголовки, тело) без перехода по 303: Location и Set-Cookie
        судятся сами. Лимит частоты сбрасывается: проба быстрее человека."""
        server.ЧАСТОТА_ЧТЕНИЯ.следы.clear()
        server.ЧАСТОТА_ВХОДА.следы.clear()
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=REQUEST_TIMEOUT_SEC)
        try:
            conn.request("GET", path, headers=headers or {})
            response = conn.getresponse()
            return (response.status, {k.lower(): v for k, v in response.getheaders()},
                    response.read().decode("utf-8", "replace"))
        except (OSError, http.client.HTTPException) as error:
            return 0, {}, f"нет ответа: {error}"
        finally:
            conn.close()

    def as_json(body: str):
        try:
            return json.loads(body)
        except ValueError:
            return None

    def write_snapshot(data) -> None:
        live_map.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    OLD_MTIME = time.time() - 1000

    def reset_viewer() -> None:
        """Отметка зрителя старая: любое её касание видно по mtime."""
        viewer.touch()
        os.utime(viewer, (OLD_MTIME, OLD_MTIME))

    def viewer_untouched() -> bool:
        return abs(viewer.stat().st_mtime - OLD_MTIME) < 1

    def viewer_fresh() -> bool:
        return time.time() - viewer.stat().st_mtime <= 5

    def enter(dalee: str | None) -> tuple:
        """Вход по ссылке из чата так, как его делает браузер владельца."""
        token = server.вход().выдать_токен(OWNER_ID)
        query = f"t={token}" + ("" if dalee is None else "&dalee=" + dalee)
        code, headers, _ = get(f"/vhod?{query}", BROWSER)
        return code, headers.get("location"), headers.get("set-cookie", "")

    write_snapshot(snapshot(60, 59))

    # ── К-6: без пропуска ───────────────────────────────────────────────────
    code, headers, body = get("/puls")
    судить(code == 401, "БОЛЬНОЙ: без пропуска /puls → 401", f"вышло {code} {body[:80]!r}")
    судить(headers.get("content-type", "").startswith("text/html"),
           "без пропуска /puls — HTML, а не JSON (§5.6 п. 7)",
           f"Content-Type {headers.get('content-type')!r}")
    судить(LOGIN_TEXT in body, f"без пропуска /puls — в теле «{LOGIN_TEXT}»",
           f"тело {body[:120]!r}")
    судить('<script src="/puls/app.js"></script>' in body,
           "страница входа несёт тот же скрипт /puls/app.js (Н-4)",
           "тега <script src=\"/puls/app.js\"></script> нет")
    # Скрипт карты снимает «Войдите», очищая корень #karta: текст вне корня
    # остался бы на экране после входа заголовком (Н-4, проба node).
    судить(re.search(r'<div id="karta"[^>]*>.*?Войдите', body, re.S) is not None,
           "текст «Войдите» стоит внутри <div id=\"karta\"> — скрипт его снимет",
           "внутри <div id=\"karta\"> текста «Войдите» нет")
    csp = headers.get("content-security-policy", "")
    судить(TG_FRAME in csp, "у /puls (и на 401) frame-ancestors для Telegram Web",
           f"CSP {csp!r}")
    судить("default-src 'self'" in csp and "unsafe-inline" not in csp.split("style-src")[0],
           "у /puls CSP по-прежнему default-src 'self', скриптам inline не открыт",
           f"CSP {csp!r}")

    reset_viewer()
    code, headers, body = get("/puls/snimok")
    судить(code == 401, "БОЛЬНОЙ: без пропуска /puls/snimok → 401", f"вышло {code}")
    судить(as_json(body) == {"беда": "нужен пропуск"},
           "без пропуска /puls/snimok — JSON {\"беда\": \"нужен пропуск\"}", f"тело {body[:120]!r}")
    судить(viewer_untouched(), "БОЛЬНОЙ: без пропуска отметка зрителя не тронута (М-5)",
           "mtime live-map.viewer изменился — гость будит частый режим")
    судить(TG_FRAME in headers.get("content-security-policy", ""),
           "у /puls/snimok frame-ancestors для Telegram Web",
           f"CSP {headers.get('content-security-policy')!r}")

    reset_viewer()
    code, _, _ = get("/puls/snimok", {"Cookie": f"{server.ИМЯ_ПРОПУСКА}=poddelka-0000"})
    судить(code == 401 and viewer_untouched(),
           "БОЛЬНОЙ: поддельный пропуск — 401, отметка не тронута",
           f"вышло {code}, отметка тронута: {not viewer_untouched()}")

    code, headers, body = get("/puls/app.js")
    js_file = SERVER_DIR / "live_map.js"
    судить(code == 200, "/puls/app.js без пропуска → 200 (в нём нет данных, §6)",
           f"вышло {code} {body[:80]!r}")
    судить(headers.get("content-type") == "text/javascript; charset=utf-8",
           "/puls/app.js — text/javascript; charset=utf-8",
           f"Content-Type {headers.get('content-type')!r}")
    судить(js_file.is_file() and body == js_file.read_text(encoding="utf-8"),
           "/puls/app.js отдаёт файл live_map.js рядом со службой",
           f"тело не равно {js_file} (файл есть: {js_file.is_file()})")
    судить(TG_FRAME in headers.get("content-security-policy", ""),
           "у /puls/app.js frame-ancestors для Telegram Web",
           f"CSP {headers.get('content-security-policy')!r}")

    # ── К-6: прочие пути остаются под запретом обрамления ───────────────────
    for path in ("/", "/karta", "/vhod?t=net"):
        code, headers, _ = get(path)
        csp = headers.get("content-security-policy", "")
        судить(NO_FRAME in csp and "web.telegram.org" not in csp,
               f"у {path} frame-ancestors 'none' (ослабление только для /puls*)",
               f"CSP {csp!r}")

    # ── К-6: вход Telegram заголовком ───────────────────────────────────────
    def tma(path: str, data: str) -> tuple:
        return get(path, {"Authorization": f"tma {data}"})

    больные = [
        ("чужой user.id", init_data(user_id="100000002")),
        ("испорчена подпись", init_data(spoil=True)),
        ("auth_date старше 12 ч", init_data(age_s=43200 + 120)),
        (f"auth_date старше LIVE_MAP_TG_AUTH_S={AUTH_S} (2 ч) — ключ из конфига",
         init_data(age_s=7200)),
        ("подпись для другого бота — TG_BOT_ID из конфига", init_data(bot_id="999000222")),
        ("пустые данные tma", ""),
    ]
    for имя, data in больные:
        reset_viewer()
        code, _, body = tma("/puls/snimok", data)
        судить(code == 401 and viewer_untouched(),
               f"БОЛЬНОЙ: tma, {имя} — 401, отметка не тронута",
               f"вышло {code}, отметка тронута: {not viewer_untouched()}, тело {body[:80]!r}")
    # Карта «просит вход» на копии, а почему — не видно ни владельцу, ни агенту копии:
    # отказ tma обязан назвать причину в ответе и в журнале панели.
    code, _, body = tma("/puls/snimok", init_data(user_id="100000002"))
    got = as_json(body) or {}
    судить(code == 401 and "не владелец" in str(got.get("причина", "")),
           "БОЛЬНОЙ: tma чужого user.id — в теле 401 причина «не владелец»", f"вышло {code} {body[:160]!r}")
    conf = root / "harness.conf"
    conf.write_text(HARNESS_CONF_TEXT.replace(f'TG_BOT_ID="{BOT_ID}"', 'TG_BOT_ID=""'), encoding="utf-8")
    reset_viewer()
    code, _, body = tma("/puls/snimok", init_data())
    conf.write_text(HARNESS_CONF_TEXT, encoding="utf-8")
    got = as_json(body) or {}
    судить(code == 401 and "TG_BOT_ID" in str(got.get("причина", "")) and viewer_untouched(),
           "БОЛЬНОЙ: верная подпись, TG_BOT_ID пуст — 401 с причиной «TG_BOT_ID», отметка не тронута",
           f"вышло {code} {body[:160]!r}")
    журнал = panel_state / "панель.jsonl"
    записи = [json.loads(с) for с in журнал.read_text(encoding="utf-8").splitlines()] if журнал.is_file() else []
    отказы = [з for з in записи if з.get("событие") == "вход карты отклонён"]
    судить(any("TG_BOT_ID" in str(з.get("причина", "")) for з in отказы),
           "отказ tma записан в журнал панели с причиной (агент копии видит её без владельца)",
           f"записей «вход карты отклонён»: {len(отказы)}")
    код_до = len(отказы)
    for _ in range(3):
        tma("/puls/snimok", init_data(user_id="100000002"))
    записи = [json.loads(с) for с in журнал.read_text(encoding="utf-8").splitlines()] if журнал.is_file() else []
    отказы = [з for з in записи if з.get("событие") == "вход карты отклонён"]
    судить(len(отказы) - код_до <= 1,
           "опрос карты каждые секунды не забивает журнал: та же причина подряд — одна запись",
           f"прибавилось {len(отказы) - код_до} записей за 3 одинаковых отказа")

    reset_viewer()
    code, _, _ = get("/puls/snimok", {"Authorization": f"Bearer {init_data()}"})
    судить(code == 401 and viewer_untouched(),
           "БОЛЬНОЙ: верные данные, но схема не tma — 401, отметка не тронута",
           f"вышло {code}, отметка тронута: {not viewer_untouched()}")

    reset_viewer()
    code, _, body = tma("/puls/snimok", init_data())
    судить(code == 200, "tma с подписью стенда — 200 без куки (§7)",
           f"вышло {code} {body[:120]!r}")
    судить(viewer_fresh(), "вход tma — отметка зрителя свежая (≤ 5 с)",
           "mtime live-map.viewer не обновлён")

    # ── вход по ссылке и белый список dalee ─────────────────────────────────
    code, location, cookie = enter("/puls")
    судить(code == 303 and location == "/puls",
           "вход /vhod?t=…&dalee=/puls ведёт на /puls", f"вышло {code} {location!r}")
    pass_value = ""
    match = re.match(rf"{re.escape(server.ИМЯ_ПРОПУСКА)}=([^;]+)", cookie)
    if match:
        pass_value = match.group(1)
        путь_ок("вход с dalee выдал пропуск")
    else:
        путь_плохо(f"вход с dalee не выдал пропуска: Set-Cookie {cookie[:80]!r}")
    for dalee in ("//evil.example", "https://evil.example/puls", "%2F%2Fevil.example",
                  "/pulsar", "/puls/../nastrojki", "/karta"):
        code, location, _ = enter(dalee)
        судить(code == 303 and location == "/",
               f"БОЛЬНОЙ: dalee={dalee} — Location: / (белый список из одного /puls)",
               f"вышло {code} {location!r}")
    code, location, _ = enter(None)
    судить(code == 303 and location == "/", "без dalee вход по-прежнему ведёт на /",
           f"вышло {code} {location!r}")

    if not pass_value:
        путь_плохо("пропуска нет — пути с пропуском не судятся")
        service.shutdown()
        итог_и_выход()
    with_pass = {"Cookie": f"{server.ИМЯ_ПРОПУСКА}={pass_value}"}

    # ── К-6: с пропуском ────────────────────────────────────────────────────
    # ── вкладка «Ветки и выпуски»: те же вход, отметка зрителя и порог, что у карты ──
    for имя, файл in (("vetki", "live-map-flow.json"), ("vetki/istoria", "live-map-flow-history.json"),
                      ("vetki/ranshe", "live-map-flow-older.json"), ("scena", "live-map-scene.json")):
        reset_viewer()
        code, _, body = get(f"/puls/{имя}")
        судить(code == 401 and viewer_untouched(), f"БОЛЬНОЙ: без пропуска /puls/{имя} → 401, сборщик не разбужен", f"вышло {code} {body[:80]!r}")
        code, _, _ = get(f"/puls/{имя}", with_pass)
        судить(code == 503, f"/puls/{имя}: файла нет → 503", f"вышло {code}")
        (panel_state / файл).write_text(json.dumps({"снято": iso_ago(16), "период_с": 5, "метка": имя}), encoding="utf-8")
        code, _, body = get(f"/puls/{имя}", with_pass)
        got = as_json(body) or {}
        судить(code == 200 and got.get("метка") == имя and got.get("устарел") is True and 15 <= got.get("возраст_с", 0) <= 60 and viewer_fresh(),
               f"/puls/{имя} отдаёт свой файл с возрастом и «устарел»", f"вышло {code} {body[:160]!r}")
    code, headers, body = get("/puls/vetki.js")
    судить(code == 200 and "javascript" in headers.get("content-type", "") and "План, ветки, выпуски" in body, "/puls/vetki.js — рисунок вкладки", f"вышло {code}")
    code, _, _ = get("/puls/vetki/../../harness.conf", with_pass)
    судить(code == 404, "чужое имя под /puls/ → 404", f"вышло {code}")

    code, headers, body = get("/puls", with_pass)
    судить(code == 200 and headers.get("content-type", "").startswith("text/html"),
           "с пропуском /puls → 200 text/html", f"вышло {code} {headers.get('content-type')!r}")
    судить('<div id="karta"' in body and '<script src="/puls/app.js"></script>' in body,
           "страница карты — корень <div id=\"karta\"> и скрипт /puls/app.js",
           f"тело {body[:160]!r}")
    inline = [t for t in re.findall(r"<script\b[^>]*>(.*?)</script>", body, re.S) if t.strip()]
    no_src = re.findall(r"<script\b(?![^>]*\bsrc=)[^>]*>", body)
    судить(not inline and not no_src, "на странице нет встроенного скрипта (CSP 'self')",
           f"встроенных: {len(inline) + len(no_src)}")
    внешние = re.findall(r'(?:src|href)="(?:https?:)?//', body)
    судить(not внешние, "страница не грузит ничего извне (нет CDN)",
           f"внешних ссылок: {len(внешние)}")
    # §5.6 п. 3: устаревшая карта серая, а плашка над ней не сдвигает её на треть экрана.
    серая = re.search(r"#karta svg\.stale\{[^}]*filter:grayscale\(1\)", body)
    плашка = re.search(r"#karta p\.banner\{[^}]*margin:8px 0", body)
    судить(bool(серая and плашка), "стиль: svg.stale — серый (grayscale), p.banner — margin 8px 0",
           f"svg.stale {bool(серая)}, p.banner {bool(плашка)}")
    судить(TG_FRAME in headers.get("content-security-policy", ""),
           "у /puls с пропуском frame-ancestors для Telegram Web",
           f"CSP {headers.get('content-security-policy')!r}")

    code, _, body = get("/", with_pass)
    судить(code == 200 and '<a href="/puls"><button>Живая карта</button></a>' in body,
           "на панели кнопка «Живая карта» ведёт на /puls (Task 6)",
           "кнопки <a href=\"/puls\"><button>Живая карта</button></a> нет")

    reset_viewer()
    sent = snapshot(60, 59)
    write_snapshot(sent)
    code, headers, body = get("/puls/snimok", with_pass)
    got = as_json(body) or {}
    судить(code == 200 and headers.get("content-type", "").startswith("application/json"),
           "с пропуском /puls/snimok → 200 JSON", f"вышло {code} {body[:120]!r}")
    судить(viewer_fresh(), "с пропуском отметка зрителя свежая (≤ 5 с)",
           "mtime live-map.viewer не обновлён — сборщик не перейдёт в частый режим")
    судить(set(got) == set(sent) | {"копия", "устарел", "возраст_с"},
           "сервер добавляет к снимку ровно три поля — копия, устарел и возраст_с",
           f"лишние {sorted(set(got) - set(sent) - {'копия', 'устарел', 'возраст_с'})}, "
           f"пропавшие {sorted(set(sent) - set(got))}")
    судить(got.get("v") == 1 and got.get("объекты") == sent["объекты"]
           and got.get("связи") == sent["связи"],
           "снимок отдан как есть: v, объекты, связи", f"вышло {str(got)[:160]}")

    # ── К-7(г): порог «устарел» = 3 × период_с САМОГО снимка ───────────────
    def stale(period_s: int, age_s: float):
        write_snapshot(snapshot(period_s, age_s))
        _, _, body = get("/puls/snimok", with_pass)
        return (as_json(body) or {}).get("устарел", "нет поля")

    for period_s, age_s, ждём in ((60, 59, False), (60, 181, True),
                                  (5, 12, False), (5, 20, True)):
        вышло = stale(period_s, age_s)
        судить(вышло is ждём,
               f"период_с {period_s}, возраст {age_s} с — устарел: {str(ждём).lower()}",
               f"вышло {вышло!r} (порог — 3 × период_с самого снимка, К-7(г))")

    # ── срез 7: снимок без частей и рёбер — сервер их не дописывает ─────────
    write_snapshot(snapshot(60, 10))
    code, _, body = get("/puls/snimok", with_pass)
    got = as_json(body) or {}
    old = sorted(k for k in ("части", "рёбра", "внешние", "без_места", "беда") if k in got)
    судить(code == 200 and not old and got.get("объекты") == snapshot(60, 10)["объекты"],
           "снимок без частей — 200, ключей части/рёбра/внешние/без_места/беда сервер не дописал",
           f"вышло {code}, старые ключи {old}, тело {body[:120]!r}")

    # ── К-8: снимка нет — 503 и «ещё не собрана» ────────────────────────────
    live_map.unlink()
    code, headers, body = get("/puls/snimok", with_pass)
    судить(code == 503, "снимка нет — 503 (§5.6 п. 1)", f"вышло {code} {body[:80]!r}")
    судить("ещё не собрана" in body, "снимка нет — в теле «ещё не собрана»",
           f"тело {body[:120]!r}")
    судить(headers.get("content-type", "").startswith("application/json"),
           "снимка нет — ответ JSON (его читает скрипт)", f"{headers.get('content-type')!r}")

    service.shutdown()


# ── Круг 5, срез 6: страница в настоящем браузере, ширина 390 и 1280 ────────
# Подставной DOM пробы рисунка меряет текст оценкой 6,5 px на знак; вылезет ли
# строка за блок и появится ли горизонтальная прокрутка, знает только движок
# браузера. Страница — vid.live_map_page() с live_map.js из каталога службы и
# подменённым fetch, отдающим образец снимка со строками живого вида (длинная
# строка сторожей и отказа runner — та, что на телефоне обязана переноситься).
CHROME_CANDIDATES = [os.environ.get("LIVE_MAP_CHROME") or "",
                     *sorted(str(p) for p in Path.home().glob(
                         ".cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell"))]
FIXTURE_CANDIDATES = [Path(__file__).resolve().parent.parent.parent / "scripts" / "fixtures" / "live-map" / "snapshot-v1.json",
                      Path(__file__).resolve().parent.parent / "scripts" / "fixtures" / "live-map" / "snapshot-v1.json"]
R5_PAGE_LINES = {
    "owner": ["последнее письмо 4 мин назад", "последний ответ 6 мин назад"],
    "shift": ["смена add93d7b с 05:12", "режим: medium, задач 3", "последний толчок 2 мин назад"],
    "tasks": ["в работе 4 · ждут проверки 7 · план 12", "беклог 30"],
    "helpers": ["Живая карта, круг 5 — пробы, sonnet ×2"],
    "checks": ["за час 7 зелёных, 2 красных", "сторож отказал 3 раза"],
    "merge": ["в очереди 5, держится 1", "последний отказ: пакет разошёлся, 10 мин назад"],
    "release": ["выпуск v0.15.1 — 15 ч назад", "копии: sample-35 — письмо 26.11, sample-29 — 20.11"],
    "machine": ["места 4/4", "сторожа: 36 живы, 1 молчит (sentinel)",
                # Адрес длиннее строки подробностей на 390 (~53 знака): без резки по знакам он вылезает и там.
                "runner: отказ — https://runner.example.invalid:8443/api/v1/jobs/submit/nightly-mutations-queue: 502"],
    "fuel": ["сброс 02.12 18:00 · окно 7 дн", "аккаунт sample-35", "токенов 3,3 млн за час"],
}
# Скрипт меры: через 1,5 с после старта кладёт итог в заголовок страницы (его печатает --dump-dom).
MEASURE_JS = """setTimeout(() => {
  const d = document.documentElement;
  const out = [];
  // Телефон: строки Машины (длинный адрес runner) видны только в подробностях — нажать её и судить их тоже.
  const machine = document.querySelector('g[data-object="machine"]');
  if (machine) machine.dispatchEvent(new MouseEvent('click', { bubbles: true }));
  const blocks = [...document.querySelectorAll('g[data-object]')];
  for (const g of blocks.concat([...document.querySelectorAll('g[data-detail]')])) {
    const frame = g.querySelector('rect');
    const r = frame && frame.getBoundingClientRect();
    for (const t of g.querySelectorAll('text')) {
      const b = t.getBoundingClientRect();
      if (!r || b.left < r.left - 1 || b.right > r.right + 1 || b.top < r.top - 1 || b.bottom > r.bottom + 1)
        out.push((g.getAttribute('data-object') || g.getAttribute('data-detail')) + ': ' + t.textContent.slice(0, 40));
    }
  }
  // Крупное число — по вычисленному шрифту: правило #karta text{font:12px} перебивает атрибут font-size.
  const small = blocks.filter((g) => ![...g.querySelectorAll('text')].some((t) => parseFloat(getComputedStyle(t).fontSize) >= 20))
    .map((g) => g.getAttribute('data-object'));
  // Срез 8: высота крупной фигуры объекта и вычисленный цвет живой связи — их знает только движок.
  const figures = blocks.map((g) => {
    const f = g.querySelector('svg[data-figure]');
    return [g.getAttribute('data-object'), f ? Math.round(f.getBoundingClientRect().height) : 0];
  });
  const strokes = [...document.querySelectorAll('path[data-link][data-kind="live"]')]
    .map((p) => [p.getAttribute('data-link'), getComputedStyle(p).stroke]);
  document.title = 'MEASURE' + JSON.stringify({ scroll: d.scrollWidth, width: d.clientWidth, objects: blocks.length,
    links: document.querySelectorAll('path[data-link]').length, outside: out, small, figures, strokes });
}, 1500);"""


# Цвет связи — данные таблицы live-map.yaml (спека-круг5 §1.3); страница его не выдумывает.
R8_LINK_COLOURS = {"word": "#3b82f6", "order": "#7c5cff", "change": "#22c55e", "version": "#ff5a1f", "alarm": "#ef4444"}
FIGURE_MIN_PX = 40


def rgb(hex_colour: str) -> str:
    return "rgb({}, {}, {})".format(*(int(hex_colour[i:i + 2], 16) for i in (1, 3, 5)))


def page_snapshot(fixture: dict) -> dict:
    snap = json.loads(json.dumps(fixture))
    for link in snap.get("связи") or []:
        link["цвет"] = R8_LINK_COLOURS.get(link.get("id"))
        link["пунктир"] = link.get("id") == "alarm"
    snap["снято"] = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    for obj in snap.get("объекты") or []:
        obj["строки"] = R5_PAGE_LINES.get(obj["id"], [])
    snap["объекты"] = [dict(o, число="13,8 из 8") if o["id"] == "machine" else o for o in snap.get("объекты") or []]
    return snap


def measure_page(chrome: str, page: Path, width: int) -> dict | None:
    try:
        proc = subprocess.run([chrome, "--no-sandbox", "--hide-scrollbars", "--virtual-time-budget=3000",
                               f"--window-size={width},1600", "--dump-dom", page.as_uri()],
                              capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as error:
        return {"беда": str(error)}
    found = re.search(r"<title>MEASURE(.*?)</title>", proc.stdout, re.S)
    if not found:
        return {"беда": f"код {proc.returncode}, заголовка меры нет: {proc.stderr[-200:]!r}"}
    return json.loads(found.group(1).replace("&quot;", '"').replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">"))


def case_r5_browser() -> None:
    chrome = next((c for c in CHROME_CANDIDATES if c and os.access(c, os.X_OK)), None)
    fixture_path = next((p for p in FIXTURE_CANDIDATES if p.is_file()), None)
    if chrome is None:
        print("пропущено · круг 5 в браузере: нет chrome-headless-shell (дверь LIVE_MAP_CHROME) — ширина 390/1280 не мерена")
        return
    судить(fixture_path is not None, "образец снимка для браузера найден", f"нет ни одного из {FIXTURE_CANDIDATES}")
    if fixture_path is None:
        return
    import vid
    snap = page_snapshot(json.loads(fixture_path.read_text(encoding="utf-8")))
    script = (SERVER_DIR / "live_map.js").read_text(encoding="utf-8")
    # «</» внутри строки данных (образец несёт <script>alert(1)</script>) закрыл бы встроенный скрипт.
    body = json.dumps(snap, ensure_ascii=False).replace("</", "<\\/")
    stub = ("<script>window.fetch=()=>Promise.resolve({status:200,ok:true,headers:{get:()=>'application/json'},"
            "json:async()=>(" + body + ")});</script>")
    html = vid.live_map_page().replace('<script src="/puls/app.js"></script>',
                                       stub + "<script>" + script + "</script><script>" + MEASURE_JS + "</script>")
    links = sum(len(link.get("отрезки") or []) for link in snap.get("связи") or [])
    with tempfile.TemporaryDirectory(prefix="test-live-map-browser-") as tmp:
        page = Path(tmp) / "puls.html"
        page.write_text(html, encoding="utf-8")
        measured = {width: measure_page(chrome, page, width) or {} for width in (390, 1280)}
    for width, got in measured.items():
        судить(not got.get("беда") and got.get("objects") == 9,
               f"браузер, ширина {width}: девять блоков g[data-object]", f"вышло {str(got)[:200]}")
        судить(got.get("links") == links, f"браузер, ширина {width}: {links} путей path[data-link] — по пути на отрезок связи",
               f"путей {got.get('links')!r}")
        судить(got.get("objects") == 9 and got.get("scroll", 1e9) <= got.get("width", 0),
               f"браузер, ширина {width}: без горизонтальной прокрутки (scrollWidth ≤ clientWidth)",
               f"scrollWidth {got.get('scroll')!r}, clientWidth {got.get('width')!r}, блоков {got.get('objects')!r}")
        судить(got.get("objects") == 9 and got.get("outside") == [],
               f"браузер, ширина {width}: ни один текст блока не вылезает за его рамку",
               f"за рамкой: {(got.get('outside') or [])[:4]!r}, блоков {got.get('objects')!r}")
        судить(got.get("objects") == 9 and got.get("small") == [],
               f"браузер, ширина {width}: число каждого блока крупное — вычисленный шрифт ≥ 20 px",
               f"блоки без крупного текста: {got.get('small')!r}")
        wrong = [(name, stroke) for name, stroke in got.get("strokes") or []
                 if stroke != rgb(R8_LINK_COLOURS.get(name, "#000000"))]
        live = {x["id"] for x in snap.get("связи") or [] if x.get("за_час")}
        судить(bool(got.get("strokes")) and not wrong and {k for k, _ in got.get("strokes") or []} == live,
               f"браузер, ширина {width}: вычисленный цвет живой связи — свой цвет из данных ({len(live)} живых)",
               f"не свой: {wrong[:4]!r}, живых путей {len(got.get('strokes') or [])}")
    figures = (measured.get(1280) or {}).get("figures") or []
    small = [(name, h) for name, h in figures if h < FIGURE_MIN_PX]
    судить(len(figures) == 9 and not small,
           f"браузер, ширина 1280: у каждого объекта фигура svg[data-figure] высотой ≥ {FIGURE_MIN_PX} px",
           f"фигур {len(figures)}, мелкие или нет: {small[:5]!r}")


case_r5_browser()

итог_и_выход()
