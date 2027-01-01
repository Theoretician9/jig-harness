"""Переписка серверов для нового вида: кто с кем, что ждёт ответа и от кого, лента, письмо, поиск. Только чтение.

Снимок кладёт читатель сети (scripts/lib/evolution_net_panel.py): каталога писем служба панели не видит. Письма пишут другие
серверы, это чужой текст: он выходит под той же маской, что остальные ответы, а страница показывает его текстом.
Доступ судит server.py — одной проверкой на все адреса view_data.py.
"""
import json
import re
from datetime import datetime
from pathlib import Path

import settings  # первым: ставит путь к scripts/lib
import events
import overview

SNAPSHOT = "server-letters.json"
PAGE = 30
STALE_MINUTES = 15          # читатель сети ходит раз в минуту и каждый раз отмечает снимок
BEGINNING = 320             # знаков письма в ленте; короче — видно целиком
EVERYONE = "все"
NONE_YET = "Эта копия не состоит в сети серверов или ещё не собрала письма"
# Маска панели знает адреса числами; в письмах серверы называют ещё и свои сайты.
ZONES = (r"(?:ru|рф|su|com|net|org|app|xyz|dev|online|site|store|shop|pro|info|io|ai|me"
         r"|de|eu|uk|fr|nl|kz|by|ua|uz|kg|ge|am|us|cn|jp|co|cc|tv|gg|pw|biz|tech|cloud|club|agency|studio|digital|software|systems)")
SITE = re.compile(r"(?<![\w.@-])(?:[a-z][a-z0-9+.-]{1,15}://[^\s<>()\"'`]+|(?:[a-z0-9-]+\.)+" + ZONES + r"\b(?![\w(-]|\.\w)(?:[:/][^\s<>()\"'`]*)?)", re.I)


def _read(path: Path) -> dict:
    shot = json.loads(path.read_text(encoding="utf-8"))
    rows = [row for row in shot["письма"] if isinstance(row, dict)]
    for gone in set(list(_clean)) - {row["id"] for row in rows}:
        _clean.pop(gone, None)
    return {"я": str(shot["я"]), "серверы": [str(name) for name in shot["серверы"]], "старше": int(shot["старше"]),
            "письма": rows, "по номеру": {row["id"]: number for number, row in enumerate(rows)}}


# Ключ без известной приметы — вход, пропуск, подпись: длинная смесь букв и цифр. Судит _opaque.
RUN = re.compile(r"[A-Za-z0-9_+=-]{28,}")
DATED, PIECE, SOLID = re.compile(r"\d{4}-\d\d-\d\d"), re.compile(r"[-_+=]"), 20
KNOWN = re.compile(rf"(?<![A-Za-z0-9])(?:{events.KNOWN_KEY})[\w.-]{{8,}}")
PRIVATE = re.compile(r"-----BEGIN [A-Z ]{0,40}PRIVATE KEY(?: BLOCK)?-----.*?(?:-----END [A-Z ]{0,40}-----|\Z)", re.S)
# Пароль — обычное слово, его выдаёт только соседнее.
NAMED = re.compile(r"(парол\w{0,3}|passw(?:or)?d|pwd|secret|token|токен|api[_-]?key|bearer|[?&]t)([\"'`*]{0,2}(?:\s{0,3}[:=]\s{0,3}|\s{1,3})[\"'`*]{0,2})(\S{6,})", re.I)
PATH = re.compile(r"[\w.@+~/-]+")
SECRET_PATH = re.compile(r"(?:^|/)(?:secrets|секреты|\.ssh)/|/[^/]*(?:\.(?:key|pem|p12|token|env)|id_(?:rsa|ed25519))\.?$")

_clean: dict = {}


def _mixed(text: str) -> bool:
    return any(ch.isdigit() for ch in text) and any(ch.isalpha() for ch in text)


def _sign(kind: str) -> str:
    return f"({kind})"


def _opaque(found: re.Match, sign) -> str:
    """Имя файла или ветки собрано из коротких кусков, а с датой в начале длинным бывает и целиком."""
    text = found[0]
    solid = any(len(piece) >= SOLID and _mixed(piece) for piece in PIECE.split(text))
    motley = _mixed(text) and text.lower() != text != text.upper() and not DATED.match(text)
    return sign("ключ") if solid or motley else text


def _named(found: re.Match, sign) -> str:
    word, between, value = found.groups()
    said = value.isascii() and any(ch.isalpha() for ch in value) if between.strip(" \t\n\"'`*") else _mixed(value)
    return word + between + sign("ключ") if said else found[0]


def _path(found: re.Match, sign) -> str:
    return sign("файл") if SECRET_PATH.search(found[0]) else found[0]


def cover(text: str, clean, sign=_sign) -> str:
    """Общая маска чужого текста: письма здесь, ленты помощников — scripts/lib/agents_mask.py. clean — overview.cleaner(),
    sign — пометка на месте закрытого."""
    text = SITE.sub(sign("адрес"), clean(PRIVATE.sub(sign("ключ"), text)))
    text = KNOWN.sub(sign("ключ"), PATH.sub(lambda found: _path(found, sign), text))
    return RUN.sub(lambda found: _opaque(found, sign), NAMED.sub(lambda found: _named(found, sign), text))


def _masked(row: dict, clean, mark: int) -> dict:
    """Письмо под маской. Готовое служит, пока письмо и набор закрываемых имён прежние: поиск проходит тысячи писем."""
    key = (mark, hash((row["тема"], row["текст"], row["ответ"])))
    if _clean.get(row["id"], (None,))[0] != key:
        _clean[row["id"]] = (key, {name: cover(row[name], clean) for name in ("тема", "текст", "ответ")})
    return {**row, **_clean[row["id"]][1]}


def _concerns(row: dict, server: str | None) -> bool:
    return server is None or server in (row["от"], row["кому"]) or row["кому"] == EVERYONE


def _beginning(text: str, words: list) -> str:
    """Начало письма без пустых строк; при поиске — место, где нашлось первое слово."""
    text = re.sub(r"\n{2,}", "\n", text)
    if len(text) <= BEGINNING:
        return text
    at = min((found for word in words if (found := text.casefold().find(word)) >= 0), default=0)
    start = 0 if at < BEGINNING // 2 else text.rfind(" ", 0, at - BEGINNING // 4) + 1
    return ("…" if start else "") + text[start:start + BEGINNING].rsplit(" ", 1)[0].rstrip() + "…"


def _line(row: dict, words: list) -> dict:
    kept = ("id", "вид", "от", "кому", "когда", "ждёт", "тема")
    return {**{key: row[key] for key in kept}, "начало": _beginning(row["текст"], words),
            "целиком": len(row["текст"]) <= BEGINNING and not row["ответ"]}


def _servers(shot: dict) -> list:
    """Сервер, его письма и сколько из них ждут ответа ОТ него; последний писавший — первым."""
    found = []
    for name in shot["серверы"]:
        rows = [row for row in shot["письма"] if name in (row["от"], row["кому"])]
        waits = [row["ждёт"] for row in rows if row["кому"] == name]
        found.append({"имя": name, "писем": len(rows), "ждут": waits.count("сейчас"), "давно": waits.count("давно"),
                      "последнее": max((row["когда"] for row in rows), default=None)})
    return sorted((row for row in found if row["писем"]), key=lambda row: -row["последнее"])


def _feed(shot: dict, params: dict) -> tuple:
    """Порция ленты по порядку прихода: последние PAGE писем до письма `до`."""
    server, words = params.get("сервер"), params.get("искать", "").casefold().split()
    if server is not None and server not in shot["серверы"]:
        return 404, {"нет данных": "Такого сервера в сети нет"}
    end = shot["по номеру"].get(params["до"]) if "до" in params else len(shot["письма"])
    if end is None:
        return 404, {"нет данных": "Такого письма в переписке нет"}
    clean, mark = overview.cleaner(), hash(frozenset(overview._accounts()))
    rows = [row for row in shot["письма"][:end] if _concerns(row, server) and (row["ждёт"] or "ждут" not in params)]
    if words:
        # Сперва по сырому тексту — быстро, затем по закрытому: иначе поиск подтверждал бы спрятанное.
        has = lambda row: all(word in f"{row['от']} {row['кому']} {row['тема']}\n{row['текст']}\n{row['ответ']}".casefold() for word in words)  # noqa: E731
        rows = [shown for row in rows if has(row) and has(shown := _masked(row, clean, mark))]
    return 200, {"лента": [_line(_masked(row, clean, mark), words) for row in rows[-PAGE:]], "раньше": max(0, len(rows) - PAGE)}


def _letter(shot: dict, ident: str) -> tuple:
    number = shot["по номеру"].get(ident)
    if number is None:
        return 404, {"нет данных": "Такого письма в переписке нет"}
    row = _masked(shot["письма"][number], overview.cleaner(), hash(frozenset(overview._accounts())))
    return 200, {"письмо": {key: row[key] for key in ("id", "вид", "от", "кому", "когда", "ждёт", "тема", "текст", "ответ")}}


def answer(_rest: list, params: dict) -> tuple:
    """/perepiska — серверы; ?лента с `сервер`, `ждут`, `искать`, `до` — порция писем; ?письмо=<номер> — текст."""
    path = settings.состояние_дир() / SNAPSHOT
    try:
        shot, taken = overview._by_version([path], _read), path.stat().st_mtime
    except FileNotFoundError:
        return 200, {"снято": None, "устарел": False, "я": None, "серверы": [], "старше": 0, "почему": NONE_YET}
    except (OSError, ValueError, KeyError, TypeError):
        return 503, {"нет данных": "Снимок переписки не читается"}
    if "письмо" in params:
        return _letter(shot, params["письмо"])
    if "лента" in params:
        return _feed(shot, params)
    moment = datetime.fromtimestamp(taken).astimezone()
    return 200, {"снято": moment.isoformat(timespec="seconds"), "устарел": datetime.now().timestamp() - taken > STALE_MINUTES * 60,
                 "я": shot["я"], "серверы": _servers(shot), "старше": shot["старше"], "почему": None}
