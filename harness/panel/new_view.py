"""Новый вид панели: собранные файлы из каталога, заданного ключом PANEL_UI_DIR.

Сам вид в этом репозитории не лежит и в пакет не едет: его лицензия запрещает раздачу. Здесь
только дверь — отдать собранные файлы и данные тому, кто вошёл. Ключ пуст или каталог не читается —
ни одного нового адреса нет, панель прежняя.

Право смотреть — то же, что у живой карты: вход в панель или подпись Telegram. Браузер не шлёт
подпись вместе с файлами страницы, поэтому она меняется на пропуск зрителя: он открывает только
чтение под /puls, живёт час и действий панели не даёт.
"""
import os
import re
import secrets
import time
from pathlib import Path

import login
import overview
import settings
import vid
import view_install

KEY = "PANEL_UI_DIR"
FILES = "/puls/vid/"            # под /puls: у остальных адресов nginx запрещает фрейм, а Telegram Web — это фрейм
PREVIOUS = "/prezhnyaya"        # прежняя главная страница: переключатели, шаги, выход
LIVE_MAP = "/puls/karta"
PASS_ADDRESS = "/puls/propusk"
PASS_SCRIPT = "/puls/propusk.js"
OVERVIEW = "/puls/obzor"
PASS_COOKIE = "panel_vid"
FROM_TELEGRAM = "iz=telegram"
# Куда вернуть после входа: в cookie лежит имя из этого списка, а не адрес, — увести человека на чужую страницу нечем.
RETURN_COOKIE = "panel_return"
RETURNS = {"main": PREVIOUS, "telegram": f"{PREVIOUS}?{FROM_TELEGRAM}"}
LOGOUT_FORM = re.compile(r'<form method="post" action="/vyjti">.*?</form>', re.S)
PASS_LIVES_S = 3600

TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".woff2": "font/woff2", ".svg": "image/svg+xml",
         ".webp": "image/webp", ".png": "image/png"}
POLICY = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; "
          "connect-src 'self'; frame-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors ")
# Имя собранного файла несёт отпечаток содержимого; index.html имени не меняет.
KEEP = "private, max-age=31536000, immutable"

SCRIPT = """'use strict';
// Подпись Telegram из адреса меняется на пропуск зрителя, и страница открывается заново.
(async () => {
  const signed = new URLSearchParams(location.hash.slice(1)).get('tgWebAppData');
  if (!signed) return;
  // Вторая попытка подряд значит, что браузер не хранит пропуск: без этой отметки — вечная перезагрузка.
  if (sessionStorage.getItem('propusk')) return sessionStorage.removeItem('propusk');
  const answer = await fetch('/puls/propusk', { headers: { Authorization: 'tma ' + signed } });
  if (!answer.ok) return;
  sessionStorage.setItem('propusk', '1');
  location.reload();
})();
"""

_passes: dict[str, float] = {}


_loaded: tuple = (None, None)
_noted: dict[str, str] = {}


def _note_once(page, event: str, reason: str) -> None:
    """Страница спрашивает каждые секунды: причина, совпавшая с прошлой, журнал не забивает."""
    if _noted.get(event) != reason:
        _noted[event] = reason
        page.note(event, причина=reason)


def view(page) -> dict[str, bytes] | None:
    """{имя: содержимое} сверенного с описью вида; None — вида нет, панель прежняя. Что бы с каталогом ни
    случилось, вход в панель обязан работать, поэтому любая ошибка чтения — тоже «вида нет», но со следом в журнале.
    Имя из адреса ищется в этом словаре, а не склеивается с каталогом: выйти из каталога нечем."""
    global _loaded
    value = settings.значение(KEY)[0]
    if not value:
        return None
    try:
        os.lstat(value)
    except FileNotFoundError:
        return None                     # вид не ставили: так живёт любая копия до первой постановки
    except (OSError, ValueError) as error:
        return _note_once(page, "вид панели не принят", str(error))
    try:
        if not os.path.isabs(value):
            raise view_install.Refusal("путь в настройке не полный")
        root = Path(value).resolve(strict=True)
        listing = (root / view_install.LIST).stat()
        mark = (root, listing.st_ino, listing.st_mtime_ns)
        if _loaded[0] != mark:
            _loaded = (mark, view_install.checked(root))
    except (view_install.Refusal, OSError, ValueError, RuntimeError) as error:
        return _note_once(page, "вид панели не принят", str(error))
    _noted.pop("вид панели не принят", None)
    return _loaded[1]


# ── пропуск зрителя ──────────────────────────────────────────────────────────

def issue_pass() -> str:
    now = time.time()
    for old in [key for key, until in list(_passes.items()) if until < now]:
        _passes.pop(old, None)
    key = secrets.token_urlsafe(32)
    _passes[key] = now + PASS_LIVES_S
    return key


def is_viewer(page) -> bool:
    return _passes.get(page.cookie(PASS_COOKIE) or "", 0) > time.time() and view(page) is not None


def forget() -> None:
    _passes.clear()


# ── ответы ───────────────────────────────────────────────────────────────────

def send(page, code: int, body: bytes, kind: str, extra: dict) -> None:
    page.send_response(code)
    headers = {"Content-Type": kind, "Content-Length": str(len(body)), "X-Robots-Tag": "noindex, nofollow",
               "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
               "Content-Security-Policy": POLICY + page._frame_ancestors(), **extra}
    for name, value in headers.items():
        page.send_header(name, value)
    page.end_headers()
    page.wfile.write(body)


def _refuse(page) -> None:
    page.ответить(401, {"беда": "нужен пропуск"})


def _file(page, files: dict[str, bytes], name: str) -> None:
    kind = TYPES.get(Path(name).suffix)
    if kind is None or name not in files:
        return page._not_found()
    fresh = {"Cache-Control": KEEP if name.startswith("assets/") else "no-store"}
    return send(page, 200, files[name], kind, fresh)


def _give_pass(page) -> None:
    # Только сама подпись: пропуск, продлевающий сам себя, пережил бы её срок.
    refusal = page.signature_refusal()
    if refusal != "":
        _note_once(page, "пропуск зрителя не выдан", "подписи нет" if refusal is None else refusal)
        return _refuse(page)
    page.note("пропуск зрителя выдан")
    # None и Partitioned: Telegram Web держит страницу во фрейме чужого сайта. Пропуск только читает.
    cookie = (f"{PASS_COOKIE}={issue_pass()}; HttpOnly; Secure; SameSite=None; Partitioned; "
              f"Path=/puls; Max-Age={PASS_LIVES_S}")
    return page.ответить(200, {"готово": True}, extra={"Set-Cookie": cookie, "Cache-Control": "no-store"})


def _previous(page) -> str:
    """Прежняя главная. Открытая из Telegram — без «Выйти»: его подпись действует до 12 часов и сразу даёт новый
    пропуск, и кнопка обещала бы то, чего не делает."""
    html = page._панель()
    return LOGOUT_FORM.sub("", html) if page.path.partition("?")[2] == FROM_TELEGRAM else html


def _ask_login(page) -> None:
    """Прежняя главная без входа: страница гостя и отметка, куда человек шёл. Живёт она столько же, сколько ссылка входа."""
    name = "telegram" if page.path.partition("?")[2] == FROM_TELEGRAM else "main"
    # Lax: ссылку входа открывают из чата, со Strict отметка на таком переходе не пришла бы.
    cookie = f"{RETURN_COOKIE}={name}; HttpOnly; Secure; SameSite=Lax; Path=/; Max-Age={login.ТОКЕН_ЖИВЁТ_СЕК}"
    page.ответить(401, vid.гость(), "text/html", {"Set-Cookie": cookie})


def after_login(page) -> str | None:
    """Страница, на которую человек шёл до входа; вид сняли — её больше нет."""
    wanted = RETURNS.get(page.cookie(RETURN_COOKIE) or "")
    return wanted if wanted and view(page) is not None else None


def serve(page, path: str, login_check) -> bool:
    """True — ответ отдан; False — адрес не наш, дальше решает прежняя панель. login_check() — есть ли вход в панель."""
    files = view(page)
    if files is None:
        return False
    entered = login_check()
    if path == PASS_SCRIPT:
        page.ответить(200, SCRIPT, "text/javascript")
    elif path == PASS_ADDRESS:
        _give_pass(page)
    elif path == "/" and entered:
        _file(page, files, "index.html")
    elif path == PREVIOUS and entered:
        page.ответить(200, _previous(page), "text/html")
    elif path == PREVIOUS:
        _ask_login(page)
    elif path == "/puls":
        if entered or is_viewer(page):
            _file(page, files, "index.html")
        else:
            page.ответить(401, vid.telegram_entry(PASS_SCRIPT), "text/html")
    elif path in (LIVE_MAP, OVERVIEW) or path.startswith(FILES):
        if not entered and page._telegram_refusal() != "":
            _refuse(page)
        elif path == LIVE_MAP:
            page.ответить(200, vid.map_only_page(), "text/html")
        elif path == OVERVIEW:
            page.ответить(200, overview.collect(entered), extra={"Cache-Control": "no-store"})
        else:
            # Сырой адрес, без раскодирования: имени с «%» в списке собранного нет.
            _file(page, files, path[len(FILES):])
    else:
        return False
    return True
