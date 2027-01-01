#!/usr/bin/env python3
"""Служба веб-панели харнеса: переключатели владельцу, без прав и без лишнего.

Владелец 11.09.2026: «нам нужно будет сейчас сделать веб панель для управления
харнесом, куда надо будет вывести как раз таки все переключатели»; «Панель
должна быть очень безопасной, что хрен взломаешь».

Почему только стандартная библиотека: панель обязана ставиться на чистой машине
без pip и не тянуть цепочку чужих обновлений — это часть требования
безопасности. Нагрузка — один человек.

Что панель НЕ умеет, и это намеренно:
  • исполнять команды и принимать пути файлов — её вход это пара «ключ из
    реестра, значение из перечня», инъектировать нечего;
  • писать в конфиг сама — пишут отдельные писатели (`scripts/zapisat-*.py`),
    им отданы четыре строки sudoers — по одной на писателя ключа, шага, памяти
    и режима,
    и у каждого свой белый список внутри (находка C5 ревью);
  • применять ОПАСНЫЙ переключатель без подтверждения в канале (C3): такие
    запросы получают отказ 409 и уходят в ожидание.

Слушает только 127.0.0.1: наружу ведёт отдельный server-блок nginx со своим
именем (C6 — общий origin с продуктом отдал бы панель чужому скрипту).

Прогон вручную:
    LOG_DIR=/var/log/harness python3 harness/panel/server.py --порт 8787
"""
import errno
import html
import importlib.machinery
import importlib.util
import json
import os
import secrets
import subprocess
import sys
import threading
import urllib.parse
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import yaml  # noqa: E402  (после sys.path — модуль лежит рядом)

import confirmation  # noqa: E402
import state  # noqa: E402
import vid  # noqa: E402
import settings  # noqa: E402
import login  # noqa: E402
import tg_web_app  # noqa: E402
import harness_modes  # noqa: E402
import new_view  # noqa: E402
import view_data  # noqa: E402
import release_key_copy  # noqa: E402
import release_key_pin  # noqa: E402
import mcp_connector  # noqa: E402

КОРЕНЬ = Path(__file__).resolve().parent.parent.parent
РЕЕСТР = Path(os.environ.get("HARNESS_PERECLUCHATELI")
              or КОРЕНЬ / "harness" / "config" / "switches.yaml")
ПИСАТЕЛЬ = КОРЕНЬ / "scripts" / "write-key.py"
ПЕРЕКЛЮЧАТЕЛЬ_РЕЖИМА = КОРЕНЬ / "scripts" / "harness-mode.py"
# Настройки — через общий модуль: разборов shell-конфига в панели было три, и
# копия расходится с оригиналом молча (ревью 11.09.2026, фаза 2 спеки).
_конфиги = settings.пути
состояние_дир = settings.состояние_дир
SECRETS_DIR = Path(settings.конф.secrets_dir())

# Имя пропуска в cookie — ЛАТИНИЦЕЙ: заголовки HTTP кодируются latin-1, и
# кириллическое имя роняет ответ исключением внутри обработчика (пойман
# проверкой 11.09.2026 — соединение закрывалось без ответа).
ИМЯ_ПРОПУСКА = "panel"

# Маршруты записи — ДАННЫЕ: путь → (имя обработчика, право). Ревью 11.09.2026:
# семь if по путям в do_POST, а список закрытого для запасной сессии жил
# отдельным кортежем — две правды об одном, и новый опасный путь нужно было не
# забыть вписать в обе. Теперь право стоит рядом с маршрутом, а рубеж —
# один раз на входе в таблицу.
#
# Права:
#   открытый — без пропуска и без проверки источника. Таких ровно два, и оба
#              по причине: форму шлёт встроенный браузер Telegram без Origin,
#              а секрет маршрута — одноразовый токен из чата владельца;
#   обычный  — пропуск, свой источник, знак записи;
#   опасный  — то же плюс запрет для сессии, вошедшей запасным кодом: она
#              урезана по замыслу, подтвердить опасное при мёртвом канале
#              некому.
МАРШРУТЫ = {
    "/vhod": ("_обмен", "открытый"),
    "/zapasnoj": ("_запасной", "открытый"),
    "/kljuch": ("_переключить", "обычный"),
    "/rezhim": ("_режим", "опасный"),
    "/vyjti": ("_выйти", "обычный"),
    "/shag": ("_шаг", "опасный"),
    "/pamyat": ("_сохранить_память", "опасный"),
    "/nabor": ("_набор", "опасный"),
    # Опасный: запасным кодом входят при мёртвом канале, и доставить
    # комментарий агенту некому (спека hr.kanban §4).
    "/kommentarij": ("_comment", "опасный"),
    release_key_copy.PAGE: ("_key_copy", "опасный"),
}
# Запасная копия ключа: ни страница, ни файл не остаются в кеше браузера и прокси.
NO_STORE = {"Cache-Control": "no-store"}
KEY_COPY_REFUSALS = {
    release_key_copy.WRONG_STAGE: (409, "Эта кнопка сейчас не подходит: сначала скачай файл, потом ответь, сохранил ли."),
    release_key_copy.WRONG_CODE: (403, "Код не подошёл. После пяти ошибок страница закроется."),
    release_key_copy.NO_CODE: (403, "Живого кода нет. Нажми «Прислать новый код»."),
    release_key_copy.TOO_OFTEN: (429, "Код только что ушёл тебе в чат. Новый можно попросить через минуту."),
    release_key_copy.NOT_SENT: (502, "Не вышло: сообщение тебе в чат не ушло. Попробуй ещё раз через минуту."),
}

# Кто может обрамлять страницу: живая карта открывается и во фрейме Telegram Web,
# остальные страницы — никому.
ОБРАМЛЕНИЕ_ПО_ПУТИ = {"/puls": "'self' https://web.telegram.org"}
ОБРАМЛЕНИЕ_ПО_УМОЛЧАНИЮ = "'none'"
# Куда можно вернуть человека после входа (довод dalee): только живая карта.
КУДА_ПОСЛЕ_ВХОДА = {"/puls"}
LIVE_MAP_SCRIPTS = {"/puls/app.js": "live_map.js", "/puls/vetki.js": "live_map_flow.js"}

# Лимиты частоты: вход — редкое действие, чтение состояния — частое.
ПОПЫТОК_ВХОДА_В_МИНУТУ = 5
ЗАПРОСОВ_В_МИНУТУ = 60


_чит_конфиг = settings.читать


_ВХОД = None


def вход() -> login.Вход:
    """Вход заводится при первом обращении, а не при импорте: пути берутся из
    окружения, и служба (как и проверка) вправе выставить их до первого запроса."""
    global _ВХОД
    if _ВХОД is None:
        _ВХОД = login.Вход(
            каталог=login.каталог_секретов(),
            chat_id=_чит_конфиг(_конфиги()["install.conf"]).get("TG_CHAT_ID", ""))
    return _ВХОД


def реестр() -> dict:
    try:
        return yaml.safe_load(РЕЕСТР.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}


def переключатели() -> list[dict]:
    """Ручки и ТРИ состояния каждой (спека §10.1.4, фаза 4).

    Нечитаемый конфиг раньше выглядел как «значение пустое»: владелец видел
    ручку в умолчании и считал, что так и настроено. Теперь состояние названо:

      значение   — конфиг прочитан, ключ найден;
      умолчание  — конфиг прочитан, ключа в нём нет;
      неизвестно — конфиг не прочитан, и вид рисует ручку серой с причиной.
    """
    готово = []
    for строка in реестр().get("переключатели") or []:
        файл = строка.get("файл", "")
        значение, почему = settings.значение(строка["ключ"], файл)
        if значение is not None:
            состояние = "значение"
        elif "не прочитан" in почему:
            состояние = "неизвестно"
        else:
            состояние = "умолчание"
        готово.append(dict(строка, сейчас=значение,
                           состояние=состояние, почему=почему))
    return готово


class Частота:
    """Сколько запросов пришло с адреса за минуту. Забывает само."""

    def __init__(self):
        self.следы: dict[str, deque] = {}

    def полно(self, адрес: str, потолок: int) -> bool:
        сейчас = time.time()
        # Адрес задаёт заголовок, и каждый запрос может прийти с новым:
        # отжившие следы уходят, иначе словарь растёт без предела.
        for ключ in [к for к, с in self.следы.items() if not с or сейчас - с[-1] > 60]:
            del self.следы[ключ]
        след = self.следы.get(адрес) or deque()
        while след and сейчас - след[0] > 60:
            след.popleft()
        return len(след) >= потолок

    def отметить(self, адрес: str) -> None:
        self.следы.setdefault(адрес, deque()).append(time.time())

    def можно(self, адрес: str, потолок: int) -> bool:
        if self.полно(адрес, потолок):
            return False
        self.отметить(адрес)
        return True


ЧАСТОТА_ВХОДА = Частота()
ЧАСТОТА_ЧТЕНИЯ = Частота()
# Диспетчер задач спрашивает раз в две секунды, экран токенов — на каждую букву поиска: в общем счёте один такой
# экран выел бы половину предела всей панели.
OWN_RATES = {"/task-manager": (Частота(), 120), "/tokens": (Частота(), 120), "/agenty": (Частота(), 120)}
# Каждый принятый комментарий — пинок агенту: панель не должна стать их насосом.
COMMENTS_PER_MINUTE = 5
COMMENT_RATE = Частота()
# Промахи запасного кода — общим счётом, не по адресу: адрес приходит в
# заголовке, и новый X-Real-IP на каждую попытку снимал бы потолок подбора.
ПРОМАХИ_ЗАПАСНОГО = Частота()
# Знак записи на сессию: сам пропуск в тело запроса не кладём.
ЗНАКИ: dict[str, str] = {}


def знак(пропуск: str) -> str:
    return ЗНАКИ.setdefault(пропуск, secrets.token_urlsafe(24))


def _загрузить(имя: str, путь: Path):
    """Модуль по пути. Грузится ПРИ СТАРТЕ службы, а не при первом запросе:
    ленивая загрузка с кэшем давала гонку (второй поток видел полупустой
    модуль) и заклинивала запись навсегда, если файл на миг был битым
    (ревью кода 13.09.2026, F3-sec-01)."""
    спец = importlib.util.spec_from_file_location(имя, путь)
    модуль = importlib.util.module_from_spec(спец)
    спец.loader.exec_module(модуль)
    return модуль


# Единственный судья годности значения — тот же, кто его записывает. Своя
# копия правил жила здесь и была слабее: «60 » с пробелом она пропускала,
# панель заводила ожидание и спрашивала владельца в канале, а отказ приходил
# уже от писателя (ревью 11.09.2026, две копии правил).
ПРАВИЛА_ЗНАЧЕНИЯ = _загрузить("писатель_настроек", ПИСАТЕЛЬ)


def очередь_дир() -> Path:
    """Где лежит недоставленное. Каталог ОБЩИЙ с демонами, а не свой у панели:
    досылает очередь sentinel, и в PANEL_STATE_DIR он не смотрит (живая
    проверка 11.09.2026 — первое сообщение осталось лежать)."""
    return settings.журнал_дир()


# Свод промахов входа: подбирающий код даёт сообщение НА КАЖДУЮ попытку, и
# владелец получает поток вместо тревоги. Первое сообщение уходит сразу — оно
# и есть тревога, — дальше не чаще раза в окно, и число накопленных попыток
# называется. Молчать нельзя: пропущенная серия и есть подбор.
ПРОМАХИ_ОКНО_СЕК = 600


def _свод_промахов(адрес: str) -> str | None:
    """→ текст сообщения владельцу, либо None — в этом окне уже сказано.

    Счёт живёт файлом: служба отвечает на каждый запрос заново, и переменная
    в памяти не пережила бы ни одной попытки (тот же приём, что у промахов
    подтверждения в confirmation.py).
    """
    файл = очередь_дир() / "панель-промахи-входа.json"
    сейчас = time.time()
    try:
        было = json.loads(файл.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        было = {}
    накоплено = int(было.get("накоплено", 0)) + 1
    сказано = float(было.get("сказано", 0))
    молчать = сказано and сейчас - сказано < ПРОМАХИ_ОКНО_СЕК
    состояние = {"накоплено": 0 if not молчать else накоплено,
                 "сказано": сказано if молчать else сейчас}
    try:
        файл.write_text(json.dumps(состояние, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    if молчать:
        return None
    if накоплено == 1:
        return f"Панель: попытка запасного входа с {адрес} — код не подошёл."
    минут = int(ПРОМАХИ_ОКНО_СЕК // 60)
    return (f"Панель: {накоплено} неудачных попыток входа за последние "
            f"{минут} мин, последняя с {адрес}. Похоже на подбор кода — "
            f"если это не ты, смени запасной код.")


def сказать_владельцу(текст: str) -> None:
    """Сообщение в канал; не ушло — в очередь, её досылает sentinel.

    Запасным кодом входят именно тогда, когда канал лежит. Сообщение о таком
    входе обязано дойти позже, а не пропасть вместе с попыткой.
    """
    отправка = КОРЕНЬ / "scripts" / "tg_send.sh"
    if os.environ.get("PANEL_TG_SEND") == "":
        return
    ушло = False
    if отправка.exists():
        try:
            # «--несмотря-на-лимит»: панель говорит о ДЕЙСТВИИ владельца —
            # вход запасным кодом, промахи входа. Такое сообщение обязано дойти
            # сразу: придержанное до обновления лимита, оно опоздает на часы.
            ушло = subprocess.run(["bash", str(отправка), "--несмотря-на-лимит", текст, "--вид", "ответ"],
                                  env={**os.environ, "HARNESS_SENDER": "harness/panel/server.py"},
                                  timeout=30, capture_output=True).returncode == 0
        except (OSError, subprocess.SubprocessError):
            ушло = False
    if ушло:
        return
    try:
        каталог = очередь_дир()
        каталог.mkdir(parents=True, exist_ok=True)
        with open(каталог / "панель-недоставленное.jsonl", "a",
                  encoding="utf-8") as файл:
            файл.write(json.dumps({"ts": time.time(), "текст": текст},
                                  ensure_ascii=False) + "\n")
    except OSError:
        pass


def записать_в_журнал(событие: dict) -> None:
    событие = dict(событие, ts=time.strftime("%Y-%m-%dT%H:%M:%S"))
    try:
        каталог = состояние_дир()
        каталог.mkdir(parents=True, exist_ok=True)
        with open(каталог / "панель.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(событие, ensure_ascii=False) + "\n")
    except OSError:
        pass


# Карта опрашивает снимок каждые секунды: причина, совпавшая с прошлой записанной,
# в журнал не пишется, иначе отказавшая копия забивает его за минуты.
_последний_отказ_карты = ""


def _записать_отказ_карты(причина: str, адрес: str) -> None:
    global _последний_отказ_карты
    if причина == _последний_отказ_карты:
        return
    _последний_отказ_карты = причина
    записать_в_журнал({"событие": "вход карты отклонён", "причина": причина, "адрес": адрес})


class Панель(BaseHTTPRequestHandler):
    server_version = "harness-panel"

    # ── служебное ───────────────────────────────────────────────────────────
    def log_message(self, формат, *аргументы):   # тише: свой журнал есть
        pass

    @property
    def адрес(self) -> str:
        """Адрес гостя: его ставит НАШ nginx, слушаем только 127.0.0.1 (I12)."""
        return self.headers.get("X-Real-IP") or self.client_address[0]

    @property
    def пропуск(self) -> str | None:
        return self.cookie(ИМЯ_ПРОПУСКА)

    def cookie(self, wanted: str) -> str | None:
        печенье = self.headers.get("Cookie") or ""
        for кусок in печенье.split(";"):
            имя, _, значение = кусок.strip().partition("=")
            if имя == wanted:
                return значение
        return None

    def ответить(self, код: int, тело, тип="application/json", extra: dict | None = None):
        данные = (json.dumps(тело, ensure_ascii=False).encode()
                  if тип == "application/json" else тело.encode())
        self.send_response(код)
        self.send_header("Content-Type", f"{тип}; charset=utf-8")
        self.send_header("Content-Length", str(len(данные)))
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        # frame-ancestors — второй носитель запрета обрамления: первый
        # (X-Frame-Options) стоит только в nginx, и правка его конфига
        # снимала бы защиту молча (ревью кода 13.09.2026, F3-sec-04).
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "frame-ancestors " + self._frame_ancestors())
        self.send_header("Referrer-Policy", "no-referrer")
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(данные)

    def _frame_ancestors(self) -> str:
        путь = self.path.partition("?")[0]
        for начало, кто in ОБРАМЛЕНИЕ_ПО_ПУТИ.items():
            if путь == начало or путь.startswith(начало + "/"):
                return кто
        return ОБРАМЛЕНИЕ_ПО_УМОЛЧАНИЮ

    def тело(self) -> dict:
        """Тело запроса: и JSON (наши вызовы), и обычная форма браузера.

        Форма нужна потому, что страница входа обходится БЕЗ скриптов: CSP
        панели запрещает inline-скрипт, и кнопка на fetch просто не работала бы
        (поймано живой попыткой владельца 11.09.2026)."""
        длина = int(self.headers.get("Content-Length") or 0)
        if not длина:
            return {}
        сырое = self.rfile.read(длина).decode("utf-8", "replace")
        if "application/x-www-form-urlencoded" in (self.headers.get("Content-Type") or ""):
            return {к: з[0] for к, з in urllib.parse.parse_qs(сырое).items()}
        try:
            return json.loads(сырое)
        except ValueError:
            return {}

    def свой_источник(self) -> bool:
        """Запрос пришёл с нашей же страницы, а не с чужого сайта (C6).

        Главный рубеж против чужого запроса — знак записи в теле формы: его
        нет ни у кого, кроме нашей страницы. Заголовки источника — ДОПОЛНЕНИЕ,
        и отсутствие их не повод отказывать: браузер в Telegram шлёт «Origin:
        null», и на этом владелец дважды упёрся в «запрос не с этой страницы»
        (11.09.2026 — сперва на входе, потом на шагах пайплайна).
        """
        источник = (self.headers.get("Origin") or "").strip().lower()
        if источник and источник != "null":
            if urllib.parse.urlsplit(источник).netloc != self.headers.get("Host", "").lower():
                записать_в_журнал({"событие": "чужой Origin", "origin": источник,
                                   "адрес": self.адрес})
                return False
        откуда = self.headers.get("Sec-Fetch-Site")
        if откуда == "cross-site" and источник and источник != "null":
            записать_в_журнал({"событие": "запрос с чужого сайта",
                               "origin": источник, "адрес": self.адрес})
            return False
        return True

    # ── маршруты ────────────────────────────────────────────────────────────
    def do_GET(self):
        путь = self.path.split("?")[0].rstrip("/") or "/"
        частота, потолок = OWN_RATES.get(путь) or (ЧАСТОТА_ЧТЕНИЯ, ЗАПРОСОВ_В_МИНУТУ)
        if not частота.можно(self.адрес, потолок):
            return self.ответить(429, {"беда": "слишком часто"})
        if путь == "/mcp" or путь.startswith("/mcp/"):
            return self._mcp(путь)
        if new_view.serve(self, путь, lambda: вход().проверить(self.пропуск)):
            return None
        if view_data.asked(self.headers.get("Accept")) and (нашлось := view_data.find(путь)):
            if not вход().проверить(self.пропуск):
                return self.ответить(401, {"беда": "нужен пропуск"})
            код, данные = view_data.answer(нашлось, self.path.partition("?")[2])
            return self.ответить(код, данные, extra=view_data.HEADERS)
        if путь == "/vhod":
            токен = self.path.partition("t=")[2].split("&")[0]
            # Предпросмотру — страница, человеку — сама панель. Владелец
            # 27.09.2026: «я бы убрал кнопку "войти", она не нужна, по ссылке
            # надо сразу попадать в панель». Токен по-прежнему не тратит тот,
            # кто открывает ссылку за владельца (C4): Telegram ходит по ней
            # сам, чтобы показать предпросмотр.
            if not login.браузер_человека(self.headers.get("User-Agent")):
                return self.ответить(200, vid.вход_по_ссылке(вход().жив(токен)),
                                     "text/html")
            пропуск = вход().обменять(токен, self.адрес)
            if not пропуск:
                записать_в_журнал({"событие": "негодная ссылка", "адрес": self.адрес})
                return self.ответить(200, vid.вход_по_ссылке(False), "text/html")
            записать_в_журнал({"событие": "вход", "адрес": self.адрес})
            self.send_response(303)
            запрос = urllib.parse.parse_qs(self.path.partition("?")[2])
            куда = (запрос.get("dalee") or [""])[0]
            self._send_after_login(куда)
            # Lax, а не Strict: переход приходит СО СТОРОНЫ — из клиента
            # Telegram, — и строгая кука на нём не отправится. Тот же довод,
            # что у запасного входа.
            self._выдать_пропуск(пропуск, "Lax")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        if путь == "/zapasnoj":
            return self.ответить(200, vid.запасной_вход(), "text/html")
        if путь == "/sostoyanie":
            if not вход().проверить(self.пропуск):
                return self.ответить(401, {"беда": "нужен пропуск"})
            return self.ответить(200, view_data.live(state.снять()), extra=view_data.HEADERS)
        if путь == "/pamyat":
            if not вход().проверить(self.пропуск):
                return self.ответить(401, {"беда": "нужен пропуск"})
            запрос = urllib.parse.parse_qs(self.path.partition("?")[2])
            имя = (запрос.get("имя") or [""])[0]
            искать = (запрос.get("искать") or [""])[0]
            if имя:
                return self.ответить(200, vid.правка_записи(
                    state.запись(имя), знак(self.пропуск)), "text/html")
            return self.ответить(200, vid.память(
                state.память(искать), знак(self.пропуск), искать), "text/html")
        if путь == "/puls" or путь.startswith("/puls/"):
            return self._puls_route(путь)
        if путь == "/karta" or путь.startswith("/karta/"):
            if not вход().проверить(self.пропуск):
                return self.ответить(401, {"беда": "нужен пропуск"})
            return self._board_route(путь)
        if путь == "/ustrojstvo":
            if not вход().проверить(self.пропуск):
                return self.ответить(401, {"беда": "нужен пропуск"})
            запрос = urllib.parse.parse_qs(self.path.partition("?")[2])
            искать = (запрос.get("искать") or [""])[0]
            return self.ответить(200, vid.устройство(
                state.устройство(искать), искать), "text/html")
        if путь == "/processy":
            if not вход().проверить(self.пропуск):
                return self.ответить(401, {"беда": "нужен пропуск"})
            params = {key: values[0] for key, values in urllib.parse.parse_qs(self.path.partition("?")[2]).items()}
            return self.ответить(200, vid.processes_page(
                state.processes(), params.get("okno", ""), params.get("klass", ""), params.get("vkl", ""),
                params.get("sort", ""), params.get("q", "")), "text/html")
        if путь == "/nastrojki":
            if not вход().проверить(self.пропуск):
                return self.ответить(401, {"беда": "нужен пропуск"})
            вход().продлить(self.пропуск)
            return self.ответить(200, view_data.live({"переключатели": переключатели(), "csrf": знак(self.пропуск)}),
                                 extra=view_data.HEADERS)
        if путь == release_key_copy.PAGE:
            stage = self._key_copy_stage()
            return self._key_copy_page(stage) if stage else self._not_found()
        if путь == "/":
            if вход().проверить(self.пропуск):
                return self.ответить(200, self._панель(), "text/html")
            return self.ответить(200, vid.гость(), "text/html")
        return self._not_found()

    def _not_found(self):
        return self.ответить(404, {"беда": "нет такой страницы"})

    def _key_copy_stranger(self) -> bool:
        """Чужой не отличит открытую выдачу от закрытой. Сессии запасного кода, как всё опасное, закрыто."""
        return not вход().проверить(self.пропуск) or вход().запасная(self.пропуск)

    def _key_copy_closed(self):
        """Нажатие после закрытия: владелец мог уже скачать файл, ему нужны слова, что делать дальше."""
        return self._not_found() if self._key_copy_stranger() else self._key_copy_page("closed", code=410)

    def _key_copy_stage(self) -> str:
        """Ступень открытой выдачи; пусто — для этого гостя страницы нет. Вход судится первым."""
        if self._key_copy_stranger():
            return ""
        code, stage = release_key_copy.ask("state")
        if code not in (release_key_copy.OK, release_key_copy.CLOSED):
            записать_в_журнал({"событие": "запасная копия: состояние не прочитано", "код": code})
        return stage.decode() if code == release_key_copy.OK else ""

    def _key_copy_page(self, stage: str, message: str = "", code: int = 200):
        return self.ответить(code, vid.key_copy(stage, знак(self.пропуск), message), "text/html", NO_STORE)

    def _puls_route(self, путь: str):
        """/puls — страница живой карты; /puls/app.js и /puls/vetki.js — рисунки вкладок;
        остальное — данные вкладок (state.LIVE_MAP_FILES)."""
        if путь in LIVE_MAP_SCRIPTS:
            рисунок = (Path(__file__).parent / LIVE_MAP_SCRIPTS[путь]).read_text(encoding="utf-8")
            return self.ответить(200, рисунок, "text/javascript")
        if путь == "/puls":
            if вход().проверить(self.пропуск):
                return self.ответить(200, vid.live_map_page(), "text/html")
            return self.ответить(401, vid.live_map_login(), "text/html")
        данные = путь.removeprefix("/puls/")
        if данные in state.LIVE_MAP_FILES:
            if not вход().проверить(self.пропуск):
                отказ = self._telegram_refusal()
                if отказ is None:
                    return self.ответить(401, {"беда": "нужен пропуск"})
                if отказ:
                    _записать_отказ_карты(отказ, self.адрес)
                    return self.ответить(401, {"беда": "нужен пропуск", "причина": отказ})
            state.mark_viewer()  # только после входа: чужой не будит сборщик
            снимок = state.live_map(данные)
            return self.ответить(503 if "нет данных" in снимок else 200, снимок)
        return self.ответить(404, {"беда": "нет такой страницы"})

    def _telegram_refusal(self) -> str | None:
        """Право смотреть без входа в панель: пропуск зрителя (new_view.py) или сама подпись."""
        return "" if new_view.is_viewer(self) else self.signature_refusal()

    def note(self, event: str, **data) -> None:
        """Запись модулей панели в её журнал: событие и откуда пришли."""
        записать_в_журнал({"событие": event, **data, "адрес": self.адрес})

    def signature_refusal(self) -> str | None:
        """Вход мини-приложения по «Authorization: tma <initData>»: None — заголовка нет,
        "" — принят, иначе причина отказа."""
        схема, _, данные = (self.headers.get("Authorization") or "").partition(" ")
        if схема != "tma":
            return None
        харнес = _чит_конфиг(_конфиги()["harness.conf"])
        установка = _чит_конфиг(_конфиги()["install.conf"])
        return tg_web_app.refusal(
            данные, bot_id=харнес.get("TG_BOT_ID", ""),
            pubkey_hex=харнес.get("TG_WEBAPP_PUBKEY", ""),
            owner_id=установка.get("TG_CHAT_ID", ""),
            max_age_s=int(харнес.get("LIVE_MAP_TG_AUTH_S", "43200")), now=time.time())

    def _board_route(self, path: str):
        """/karta — доска; /karta/<id> — задача; /karta/<id>/fajl?n= — бумага.

        id сверяется с МНОЖЕСТВОМ id снимка после unquote: префиксный разбор
        пути отдал бы чужое под видом задачи (`..`, `%2F`)."""
        snapshot = state.board()
        parts = path.split("/")[2:]
        if not parts:
            return self.ответить(200, vid.board(snapshot), "text/html")
        if snapshot.get("нет данных"):
            return self.ответить(503, vid.board(snapshot), "text/html")
        task = state.find_task(snapshot, urllib.parse.unquote(parts[0]))
        if task is None or parts[1:] not in ([], ["fajl"]):
            return self.ответить(404, vid.notice("Карта работы",
                                                 "Такой задачи на доске нет."), "text/html")
        if len(parts) == 1:
            return self.ответить(200, vid.task_page(task, state.comments(task["id"]),
                                                    знак(self.пропуск)), "text/html")
        number = (urllib.parse.parse_qs(self.path.partition("?")[2]).get("n") or [""])[0]
        code, text = state.read_paper(task, number)
        return self.ответить(code, vid.paper(task, number, code, text), "text/html")

    def внутренний(self) -> bool:
        """Запрос пришёл с самой машины, минуя nginx.

        Наш nginx всегда ставит X-Real-IP; снаружи эти маршруты вдобавок
        закрыты в его конфиге. Внутренние вызовы нужны, чтобы состояние панели
        (токены, сессии, ожидания) писала ОДНА сторона — служба: иначе файлы
        пишут два разных пользователя и права молча расходятся (поймано живой
        попыткой входа 11.09.2026).
        """
        if self.headers.get("X-Real-IP") or \
                self.client_address[0] not in ("127.0.0.1", "::1"):
            return False
        # Доказательство — ключ, а не адрес: на петле сидят и чужие учётки
        # машины (ревью безопасности 11.09.2026, F-sec-01).
        пришёл = self.headers.get("X-Panel-Key") or ""
        return bool(пришёл) and secrets.compare_digest(пришёл,
                                                       вход().внутренний_ключ())

    def do_POST(self):
        путь = self.path.split("?")[0].rstrip("/") or "/"
        if путь == "/mcp" or путь.startswith("/mcp/"):
            if not ЧАСТОТА_ЧТЕНИЯ.можно(self.адрес, ЗАПРОСОВ_В_МИНУТУ):
                return self.ответить(429, {"беда": "слишком часто"})
            return self._mcp(путь)
        if путь.startswith("/vnutr/"):
            if not self.внутренний():
                return self.ответить(404, {"беда": "нет такой страницы"})
            return self._внутренний_вызов(путь, self.тело())

        маршрут = МАРШРУТЫ.get(путь)
        if маршрут is None:
            return self._not_found()
        if путь == release_key_copy.PAGE and not self._key_copy_stage():
            return self._key_copy_closed()
        имя_обработчика, право = маршрут

        # Открытые маршруты проверку источника НЕ проходят: единственный их
        # секрет — одноразовый токен из чата владельца, а встроенный браузер
        # Telegram шлёт форму без Origin, и владелец упирался в «запрос не с
        # этой страницы» (живая попытка 11.09.2026).
        if право == "открытый":
            обработчик = getattr(self, имя_обработчика)
            return обработчик() if имя_обработчика == "_обмен" else обработчик(self.тело())

        if not self.свой_источник():
            записать_в_журнал({"событие": "чужой источник", "адрес": self.адрес})
            return self.ответить(403, {"беда": "запрос не с этой страницы"})
        if not вход().проверить(self.пропуск):
            return self.ответить(401, {"беда": "нужен пропуск"})
        тело = self.тело()
        if тело.get("csrf") != знак(self.пропуск):
            записать_в_журнал({"событие": "запись без знака", "адрес": self.адрес})
            return self.ответить(403, {"беда": "нет знака записи"})
        if право == "опасный" and вход().запасная(self.пропуск):
            беда = ("вход сделан запасным кодом: опасные действия закрыты, "
                    "пока канал не отвечает")
            if self._из_браузера():
                return self._вернуть_на_панель(f"Не вышло: {беда}", 403)
            return self.ответить(403, {"беда": беда})
        return getattr(self, имя_обработчика)(тело)

    def _mcp(self, путь: str):
        """Коннектор виджета (mcp_connector.py): свой секрет вместо пропуска и знака записи —
        клиент MCP не браузер, cookie и формы у него нет."""
        тело = mcp_connector.read_body(self.headers, self.rfile)
        код, ответ = mcp_connector.handle(self.command, путь, self.headers, тело, состояние_дир(), time.time())
        if код == 404:
            записать_в_журнал({"событие": "mcp: чужой секрет", "адрес": self.адрес})
        if ответ is not None:
            return self.ответить(код, ответ, extra={"Allow": "POST"} if код == 405 else None)
        self.send_response(код)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _выйти(self, тело: dict):
        """Закрыть все сессии панели. Тело не нужно — принимает его ради
        единой формы обработчика: таблица зовёт всех одинаково."""
        вход().отозвать_всё()
        ЗНАКИ.clear()
        new_view.forget()
        записать_в_журнал({"событие": "выход", "адрес": self.адрес})
        if self._из_браузера():
            return self.ответить(200, vid.гость(), "text/html")
        return self.ответить(200, {"готово": True})

    def _шаг(self, тело: dict):
        """Включить или выключить шаг работы на уровне задачи."""
        доводы = [str(тело.get("уровень", "")), str(тело.get("шаг", "")),
                  str(тело.get("действие", ""))]
        готово = subprocess.run(
            [sys.executable, str(КОРЕНЬ / "scripts" / "write-step.py"), *доводы],
            capture_output=True, text=True, timeout=60)
        записать_в_журнал({"событие": "шаг пайплайна", "доводы": доводы,
                           "код": готово.returncode, "адрес": self.адрес})
        if готово.returncode != 0:
            return self._отказ((готово.stderr or готово.stdout).strip(), 422)
        if self._из_браузера():
            слово = "включён" if доводы[2] == "включить" else "выключен"
            return self._вернуть_на_панель(
                f"Шаг «{доводы[1].replace('_', ' ')}» {слово} для уровня "
                f"«{доводы[0]}».")
        return self.ответить(200, {"готово": True})

    def _key_copy(self, body: dict):
        """Кнопки страницы запасной копии ключа выпуска. В журнал идут действие и код возврата, а не
        ответ и не код владельца."""
        action = {"download": "take", "code": "code", "again": "again", "confirm": "confirm"}.get(body.get("action"))
        code, answer = (release_key_copy.ask(action, str(body.get("code", "")))
                        if action else (release_key_copy.WRONG_STAGE, b""))
        записать_в_журнал({"событие": "запасная копия ключа выпуска", "действие": action, "код": code,
                           "адрес": self.адрес})
        if code != release_key_copy.OK:
            stage = self._key_copy_stage()   # срок мог выйти между показом страницы и нажатием
            if not stage:
                return self._key_copy_closed()
            status, words = KEY_COPY_REFUSALS.get(code, (500, "Не вышло: сервер не справился. Напиши мне в чат."))
            return self._key_copy_page(stage, words, status)
        if action == "take":
            return self.ответить(200, answer.decode(), "application/octet-stream", {
                **NO_STORE, "Content-Disposition": 'attachment; filename="harness-backup.txt"'})
        if action == "again":
            return self._key_copy_page("ready", "Можно скачать ещё раз. Нужен новый код.")
        if action == "code":
            return self._key_copy_page("ready", "Код ушёл тебе в чат.")
        return self._key_copy_page("confirmed")

    def _сохранить_память(self, тело: dict):
        имя, текст = str(тело.get("имя", "")), str(тело.get("текст", ""))
        готово = subprocess.run(
            [sys.executable, str(КОРЕНЬ / "scripts" / "write-memory.py"), имя],
            input=текст, capture_output=True, text=True, timeout=60)
        записать_в_журнал({"событие": "правка памяти", "имя": имя,
                           "код": готово.returncode, "адрес": self.адрес})
        if not self._из_браузера():
            return self._writer_answer(готово)
        if готово.returncode != 0:
            беда = (готово.stderr or готово.stdout).strip()
            return self.ответить(422, vid.правка_записи(
                {"нет данных": f"Не вышло: {беда}"}, знак(self.пропуск)), "text/html")
        return self.ответить(200, vid.память(
            state.память(), знак(self.пропуск), "",
            f"Запись «{имя}» сохранена. В хранилище кода она уедет сама."),
            "text/html")

    def _набор(self, тело: dict):
        имя, действие = str(тело.get("имя", "")), str(тело.get("действие", ""))
        готово = subprocess.run(
            [sys.executable, str(КОРЕНЬ / "scripts" / "memory-to-package.py"),
             имя, действие], capture_output=True, text=True, timeout=60)
        записать_в_журнал({"событие": "набор памяти", "имя": имя,
                           "действие": действие, "код": готово.returncode,
                           "адрес": self.адрес})
        сообщение = ((готово.stderr or готово.stdout).strip()
                     if готово.returncode else
                     f"«{имя}»: {действие} в набор новой установки.")
        if not self._из_браузера():
            return self._writer_answer(готово)
        return self.ответить(200 if not готово.returncode else 422,
                             vid.память(state.память(), знак(self.пропуск),
                                        "", сообщение), "text/html")

    def _writer_answer(self, done: subprocess.CompletedProcess):
        """Итог писателя для нового вида. Отказ судится по коду возврата: писатель мог упасть и молча."""
        if done.returncode == 0:
            return self.ответить(200, {"готово": True})
        words = (done.stderr or done.stdout).strip()
        return self.ответить(422, {"беда": words or f"запись не удалась, код {done.returncode}"})

    def _comment(self, body: dict):
        """Комментарий владельца к задаче доски: запись в каталог панели.

        Во входящие харнеса он не попадает — это разговор о задаче, а не
        команда (спека §4); агенту его доставляет диспетчер."""
        task_id, text = str(body.get("id", "")), str(body.get("текст", ""))
        snapshot = state.board()
        if snapshot.get("нет данных"):
            return self._comment_refusal(503, snapshot["нет данных"], None)
        task = state.find_task(snapshot, task_id)
        if task is None:
            return self._comment_refusal(404, f"задачи «{task_id}» на доске нет", None)
        limit = state.comment_limit()
        if limit is None:
            return self._comment_refusal(503, "потолок длины комментария не прочитан "
                                              "из harness/config/pipeline.yaml", task)
        if not text.strip():
            return self._comment_refusal(422, "комментарий пустой", task)
        if len(text) > limit:
            return self._comment_refusal(422, f"комментарий длиннее {limit} знаков", task)
        if not COMMENT_RATE.можно(self.адрес, COMMENTS_PER_MINUTE):
            return self._comment_refusal(429, f"чаще {COMMENTS_PER_MINUTE} комментариев "
                                              f"в минуту не принимаю", task)
        try:
            record = state.add_comment(task["id"], text)
        except ValueError as error:
            return self._comment_refusal(422, f"комментарий не принят: {error}", task)
        except OSError as error:
            return self._comment_refusal(500, f"комментарий не записан: {error}", task)
        записать_в_журнал({"событие": "комментарий", "id": task["id"],
                           "ts": record["ts"], "адрес": self.адрес})
        if self._из_браузера():
            self.send_response(303)
            self.send_header("Location", vid.task_href(task["id"]))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        return self.ответить(200, {"готово": True, "ts": record["ts"]})

    def _comment_refusal(self, code: int, reason: str, task: dict | None):
        """Браузеру — страница с причиной (форма шлётся без скриптов), коду — JSON."""
        if not self._из_браузера():
            return self.ответить(code, {"беда": reason})
        if task is None:
            return self.ответить(code, vid.notice("Комментарий", f"Не принят: {reason}"),
                                 "text/html")
        return self.ответить(code, vid.task_page(task, state.comments(task["id"]),
                                                 знак(self.пропуск), f"Не принят: {reason}"),
                             "text/html")

    def _send_after_login(self, asked: str = "") -> None:
        """Куда ведёт удачный вход: названное в ссылке, иначе страница, на которую человек шёл, иначе главная."""
        self.send_header("Location", asked if asked in КУДА_ПОСЛЕ_ВХОДА else new_view.after_login(self) or "/")
        if self.cookie(new_view.RETURN_COOKIE):
            self.send_header("Set-Cookie", f"{new_view.RETURN_COOKIE}=; Path=/; Max-Age=0")

    def _выдать_пропуск(self, пропуск: str, соседство: str = "Strict"):
        """Единственное место, где собирается cookie пропуска.

        Копия этой строки жила в запасном входе, и имя пропуска там было
        вписано буквой: переименование ИМЯ_ПРОПУСКА сломало бы только его и
        молча (ревью 11.09.2026). Соседство разное по делу — обычный вход
        приходит формой с самой панели (Strict), запасной переживает переход
        со стороны (Lax)."""
        self.send_header("Set-Cookie",
                         f"{ИМЯ_ПРОПУСКА}={пропуск}; HttpOnly; Secure; "
                         f"SameSite={соседство}; Path=/; "
                         f"Max-Age={login.СЕССИЯ_ЖИВЁТ_СЕК}")

    def _из_браузера(self) -> bool:
        """Запрос пришёл обычной формой, а не нашим вызовом из кода."""
        return "application/x-www-form-urlencoded" in (
            self.headers.get("Content-Type") or "")

    def _вернуть_на_панель(self, сообщение: str, код: int = 200):
        """Браузеру — снова панель с человеческой строкой о том, что вышло.

        Код ответа честный даже когда страница красивая: 200 на неудачном
        действии прячет отказ от всякой проверки, и однажды уже спрятал
        (включение шага падало кодом 1, а наружу уходило 200)."""
        return self.ответить(код, self._панель(сообщение), "text/html")

    # ── внутренние вызовы (с самой машины) ──────────────────────────────────
    def _внутренний_вызов(self, путь: str, тело: dict):
        chat_id = str(тело.get("chat_id", ""))
        if путь == "/vnutr/token":
            токен = вход().выдать_токен(chat_id)
            if not токен:
                return self.ответить(403, {"беда": "ссылка входа выдаётся "
                                                   "только владельцу"})
            адрес = (_чит_конфиг(_конфиги()["harness.conf"]).get("PANEL_URL")
                     or "").rstrip("/")
            if not адрес:
                return self.ответить(409, {"беда": "панель ещё не выведена "
                                                   "наружу: в harness.conf пуст PANEL_URL"})
            return self.ответить(200, {"ссылка": f"{адрес}/vhod?t={токен}"})
        if путь == "/vnutr/vyjti":
            if chat_id != вход().chat_id:
                return self.ответить(403, {"беда": "выйти может только владелец"})
            вход().отозвать_всё()
            ЗНАКИ.clear()
            new_view.forget()
            return self.ответить(200, {"готово": True})
        if путь == "/vnutr/otvet":
            итог = confirmation.ответ(str(тело.get("текст", "")))
            return self.ответить(200, {"итог": {True: "применено", False: "отказ",
                                                None: "не ответ панели"}[итог]})
        if путь == "/vnutr/pin-release-key":
            return self._pin_release_key(str(тело.get("step", "")), str(тело.get("finger", "")))
        return self.ответить(404, {"беда": "нет такой страницы"})

    def _pin_release_key(self, step: str, finger: str):
        """Ключ выпуска кладёт писатель под root; служба проверяет только вид доводов. Root назван
        прямо: от агента, как прочие писатели после смены прав, в /etc/harness не записать."""
        if step not in ("key", "passport") or not release_key_pin.FINGERPRINT.fullmatch(finger):
            return self.ответить(422, {"беда": "нужно: key или passport и отпечаток SHA256:…"})
        try:
            готово = subprocess.run(["sudo", "-n", "/usr/bin/python3", str(ПИСАТЕЛЬ), "--pin-release-key", step, finger],
                                    capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
            код, слова = готово.returncode, (готово.stdout.strip() or готово.stderr.strip())[-300:]
        except (OSError, subprocess.SubprocessError) as беда:
            код, слова = 1, str(беда)
        записать_в_журнал({"событие": "ключ выпуска", "шаг": step, "отпечаток": finger, "код": код, "итог": слова,
                           "адрес": self.адрес})
        return self.ответить(200 if код == 0 else 422, {"итог" if код == 0 else "беда": слова})

    # ── действия ────────────────────────────────────────────────────────────
    def _обмен(self):
        if not ЧАСТОТА_ВХОДА.можно(self.адрес, ПОПЫТОК_ВХОДА_В_МИНУТУ):
            записать_в_журнал({"событие": "частые попытки входа", "адрес": self.адрес})
            return self.ответить(429, {"беда": "слишком часто"})
        пропуск = вход().обменять((self.тело() or {}).get("t", ""), self.адрес)
        if not пропуск:
            записать_в_журнал({"событие": "негодная ссылка", "адрес": self.адрес})
            return self.ответить(403, {"беда": "ссылка не годится"})
        записать_в_журнал({"событие": "вход", "адрес": self.адрес})
        браузер = "application/x-www-form-urlencoded" in (
            self.headers.get("Content-Type") or "")
        self.send_response(303 if браузер else 200)
        if браузер:
            self._send_after_login()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self._выдать_пропуск(пропуск)
        # Пропуск живёт только в cookie HttpOnly: в теле его прочёл бы любой
        # скрипт своего источника и журнал прокси.
        данные = json.dumps({"вошёл": True}, ensure_ascii=False).encode()
        self.send_header("Content-Length", str(len(данные)))
        self.end_headers()
        self.wfile.write(данные)

    def _запасной(self, тело: dict):
        """Вход долгим кодом, когда канал молчит: с выдержкой и оглаской."""
        if ПРОМАХИ_ЗАПАСНОГО.полно("все", ПОПЫТОК_ВХОДА_В_МИНУТУ) or \
                not ЧАСТОТА_ВХОДА.можно(self.адрес, ПОПЫТОК_ВХОДА_В_МИНУТУ):
            return self.ответить(429, {"беда": "слишком часто"})
        ответ = вход().войти_запасным(str(тело.get("код", "")), self.адрес)
        записать_в_журнал({"событие": "запасной вход", "адрес": self.адрес,
                           "исход": next(iter(ответ))})
        if ответ.get("беда"):
            ПРОМАХИ_ЗАПАСНОГО.отметить("все")
            свод = _свод_промахов(self.адрес)
            if свод:
                сказать_владельцу(свод)
            return self.ответить(403 if not self._из_браузера() else 200,
                                 vid.запасной_вход("Код не подошёл.")
                                 if self._из_браузера() else ответ,
                                 "text/html" if self._из_браузера() else "application/json")
        if ответ.get("ждать"):
            сказать_владельцу(
                f"Панель: кто-то входит запасным кодом с {self.адрес}. "
                f"Вход откроется через {ответ['ждать']} с. Если это не вы — "
                f"напишите боту «панель выйти» и смените код.")
            if self._из_браузера():
                return self.ответить(200, vid.запасной_вход(
                    f"Код принят. Вход откроется через {ответ['ждать']} секунд — "
                    f"введите код ещё раз. Владельцу ушло сообщение о попытке."),
                    "text/html")
            return self.ответить(202, ответ)
        сказать_владельцу(f"Панель: выполнен вход запасным кодом с {self.адрес}. "
                          f"Опасные переключатели этой сессии недоступны.")
        self.send_response(303)
        self._send_after_login()
        self._выдать_пропуск(ответ["пропуск"], соседство="Lax")
        self.end_headers()

    def _переключить(self, тело: dict):
        """Ручка: ключ из реестра, годное значение — и дальше по опасности.

        Право маршрута опасность НЕ решает: она свойство ключа, а не пути,
        поэтому рубеж таблицы сюда не годится."""
        ключ, значение = str(тело.get("ключ", "")), str(тело.get("значение", ""))
        строка = next((с for с in переключатели() if с["ключ"] == ключ), None)
        if строка is None:
            записать_в_журнал({"событие": "ключ вне реестра", "ключ": ключ,
                               "адрес": self.адрес})
            return self.ответить(403, {"беда": "этого ключа нет в списке ручек"})
        if строка.get("опасный") and вход().запасная(self.пропуск):
            # Запасным кодом входят, когда канал мёртв, — а подтверждать
            # опасное тогда некому. Право судится ДО правил значения: чужой
            # модуль не исполняется ради того, кому и так отказано.
            return self._отказ("это опасный переключатель, а вход сделан "
                               "запасным кодом: подтвердить его в боте "
                               "сейчас некому", 403)
        беда = ПРАВИЛА_ЗНАЧЕНИЯ.значение_годится(строка, значение)
        if беда:
            return self._отказ(беда, 422)
        if строка.get("опасный"):
            return self._спросить_владельца(строка, значение)
        return self._записать_ключ(строка, значение)

    def _режим(self, тело: dict):
        """Кнопка режима: имя проверяет ядро режимов, смену делает harness-mode.py (свой замок,
        слепок, журнал, весть и подъём прав у него), панель ключей не пишет и отвечает по его коду."""
        имя = str(тело.get("режим", ""))
        if harness_modes.check_name(имя) != 0:
            return self._отказ(f"режим «{имя}» не ставится: нет такого или это черновик", 422)
        данные = harness_modes.load()
        if тело.get("да") != "1" and harness_modes.heavier(имя, harness_modes.current_mode(), данные):
            return self._спросить_о_режиме(имя, harness_modes.entry_of(данные, имя).get("доля_недели_pro", ""))
        # 90 с — больше 60 с, которые harness-mode.py ждёт поднятую через sudo копию себя.
        готово = subprocess.run([sys.executable, str(ПЕРЕКЛЮЧАТЕЛЬ_РЕЖИМА), имя],
                                capture_output=True, text=True, timeout=90)
        записать_в_журнал({"событие": "режим", "значение": имя, "код": готово.returncode,
                           "адрес": self.адрес})
        if готово.returncode != 0:
            return self._отказ((готово.stderr or готово.stdout).strip(), 422)
        if self._из_браузера():
            return self._вернуть_на_панель(f"Режим «{имя}» включён.")
        return self.ответить(200, {"готово": True, "режим": имя})

    def _спросить_о_режиме(self, имя: str, доля: str):
        """Более тяжёлый режим тратит больше недельного лимита: сперва вопрос с оценкой (§6.3),
        смена — вторым нажатием «да»."""
        if self._из_браузера():
            return self.ответить(409, vid.подтвердить_режим(имя, доля, знак(self.пропуск)), "text/html")
        return self.ответить(409, {"нужно_да": True, "режим": имя, "доля_недели_pro": доля})

    def _отказ(self, беда: str, код: int):
        """Отказ той же дорогой, какой пришёл запрос: браузеру — страница с
        причиной, коду — JSON. Иначе владелец получал в форме сырой JSON
        (ревью кода 13.09.2026, F3-gen-03)."""
        if self._из_браузера():
            return self._вернуть_на_панель(f"Не вышло: {беда}", код)
        return self.ответить(код, {"беда": беда})

    def _спросить_владельца(self, строка: dict, значение: str):
        """Второй рубеж (C3): опасное меняется только с ответом в канале.
        Украденный пропуск сам по себе поведение сервера не меняет."""
        confirmation.завести(строка["ключ"], значение, строка.get("имя", ""))
        записать_в_журнал({"событие": "спрошено подтверждение", "ключ": строка["ключ"],
                           "значение": значение, "адрес": self.адрес})
        if self._из_браузера():
            return self._вернуть_на_панель(
                f"Спросил подтверждение в боте: ответьте «да» с кодом, "
                f"который пришёл в чат. Пока «{строка['имя']}» не изменён.")
        return self.ответить(409, {"беда": "опасный переключатель требует "
                                           "подтверждения в боте",
                                   "ждём": "ответь в боте: да <код>"})

    def _записать_ключ(self, строка: dict, значение: str):
        """Запись — только чужими руками: писателю, своей строкой sudoers."""
        готово = subprocess.run(
            [sys.executable, str(ПИСАТЕЛЬ), строка["ключ"], значение],
            capture_output=True, text=True, timeout=30)
        if готово.returncode != 0:
            return self._отказ((готово.stderr or готово.stdout).strip(), 422)
        записать_в_журнал({"событие": "переключено", "ключ": строка["ключ"],
                           "значение": значение, "адрес": self.адрес})
        if self._из_браузера():
            return self._вернуть_на_панель(
                f"Готово: «{строка['имя']}» — применяется {строка['применяется']}.")
        return self.ответить(200, {"готово": True,
                                   "применяется": строка.get("применяется")})

    # ── страницы ────────────────────────────────────────────────────────────
    def _панель(self, сообщение: str = "") -> str:
        return vid.панель(state.снять(), переключатели(),
                          знак(self.пропуск), сообщение)


def собрать(порт: int) -> ThreadingHTTPServer:
    """Порт называет вызывающий: умолчания у него нет намеренно.

    Проверка, забывшая назвать порт, села бы на боевой — а если он занят
    живой службой, молча говорила бы с ЧУЖИМ экземпляром. Так 11.09.2026
    изолят ревьюера снял шаг работы на боевой панели. Поэтому занятый порт —
    отказ, и порт в нём назван."""
    # Ключ внутренних вызовов заводится ПРИ СТАРТЕ: если ждать первого вызова,
    # диспетчер получит отказ (ключа ещё нет), а служба его так и не создаст —
    # проверка права выполняется до создания (живая улика 11.09.2026).
    вход().внутренний_ключ()
    try:
        return ThreadingHTTPServer(("127.0.0.1", порт), Панель)
    except OSError as беда:
        if беда.errno != errno.EADDRINUSE:
            raise
        raise OSError(f"порт {порт} занят ({беда}) — панель не поднята; "
                      f"проверке нужен свой свободный порт") from беда


ТИК_ОБНОВЛЕНИЯ_RUNNER_СЕК = 60


def обновление_runner_тик() -> None:
    """Один тик обновления runner по кнопке; упавший тик — в журнал, службу не роняет."""
    try:
        загрузчик = importlib.machinery.SourceFileLoader(
            "runner_update", str(КОРЕНЬ / "scripts" / "runner-update.py"))
        модуль = importlib.util.module_from_spec(importlib.util.spec_from_loader("runner_update", загрузчик))
        загрузчик.exec_module(модуль)
        итог = модуль.run_once()
        if итог.get("сообщение"):
            сказать_владельцу(итог["сообщение"])
    except Exception as беда:  # noqa: BLE001 — нить не умирает: следующий тик через минуту
        записать_в_журнал({"событие": "обновление-runner-тик-упал",
                           "ошибка": f"{type(беда).__name__}: {беда}"[:300]})


def нить_обновления_runner() -> None:
    while True:
        обновление_runner_тик()
        time.sleep(ТИК_ОБНОВЛЕНИЯ_RUNNER_СЕК)


def main() -> int:
    порт = 8787
    if "--порт" in sys.argv:
        порт = int(sys.argv[sys.argv.index("--порт") + 1])
    служба = собрать(порт)
    print(f"[панель] слушаю 127.0.0.1:{порт}")
    threading.Thread(target=нить_обновления_runner, daemon=True, name="обновление-runner").start()
    служба.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
