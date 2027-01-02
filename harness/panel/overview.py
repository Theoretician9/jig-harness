"""Данные обзора нового вида: что идёт, что ждёт владельца, что сломалось, нагрузка.

Своих замеров нет: складываются снимки живой карты и доски. Наружу идут только названные поля, а
не снимок целиком: в снимке карты лежат имена учётных записей. Чего нет — то None или «беда»
словами, а не ноль.
"""
import datetime
import ipaddress
import json
import os
import re
import shutil
import time
from pathlib import Path

import settings  # первым: ставит путь к scripts/lib
import events
import harness_modes
import state

# Образцы маски проходят и чужой текст: каждый начинается только с края слова, иначе время растёт квадратом длины.
MAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+\.[\w.-]+(?:[\w.+@-]*@[\w.-]+)?")
# Адрес IPv4 бывает и через дефис: так он стоит в именах вида 203-0-113-77.sslip.io.
ADDRESS = re.compile(r"(?<!\d)\d{1,3}([.-])\d{1,3}\1\d{1,3}\1\d{1,3}(?!\d)")
MAYBE_IPV6 = re.compile(r"(?<![\w:])[0-9a-f]*:[0-9a-f]*:[0-9a-f:.]*", re.I)
FILE_PATH = re.compile(r"(?<![\w/])/(?:[\w.@+-]+/)+[\w.@+-]+")
IPV6_MAX = 45
TITLE_LIMIT = 200
ASK_LIVES_S = 24 * 3600
WAITS_FOR_WORD = "ждёт твоего слова"      # пилюля доски (scripts/build-board.py): спека у владельца
STATUSES = ("wip", "test", "plan", "беклог")


def _accounts() -> set:
    """Имена учётных записей: в тексте страницы им не место."""
    try:
        data = json.loads((settings.состояние_дир() / "account-status.json").read_text(encoding="utf-8"))
        return {str(row[key]) for row in data["accounts"] for key in ("name", "label") if row.get(key)}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return set()


def usual(kind: str) -> str:
    """Пометка на месте закрытого. Экран, где показывают код, передаёт свою: эту в коде не отличить от самого кода."""
    return {"ключ": "<СКРЫТО>", "аккаунт": "аккаунт"}.get(kind, f"({kind})")


def bracketed(kind: str) -> str:
    return f"[скрыто: {kind}]"


def _ipv6(found: re.Match, sign) -> str:
    """Время «17:24:05» похоже на адрес, поэтому судит разбор, а не образец. Точка и двоеточие в конце — чужие."""
    text = found[0]
    for size in range(min(len(text), IPV6_MAX), len(text.rstrip(".:")) - 1, -1):
        try:
            ipaddress.IPv6Address(text[:size])
        except ValueError:
            continue
        return sign("адрес") + text[size:]
    return text


def hide_addresses(text: str, sign=usual) -> str:
    return ADDRESS.sub(sign("адрес"), MAYBE_IPV6.sub(lambda found: _ipv6(found, sign), text))


def cleaner(sign=usual, path=None):
    """Маска панели на любой текст: секреты, почта, пути, адреса, имена учётных записей. Длина — целиком.
    path — свой суд найденного пути; без него закрыт любой."""
    names = sorted(_accounts(), key=len, reverse=True)
    found = re.compile(r"(?<![\w.-])(?:" + "|".join(map(re.escape, names)) + r")(?![\w-])", re.I) if names else None

    def clean(value) -> str:
        text = MAIL.sub(sign("почта"), events.mask_secrets(str(value), sign("ключ")))
        text = hide_addresses(FILE_PATH.sub(path or sign("файл"), text), sign)
        return found.sub(sign("аккаунт"), text) if found else text
    return clean


def _scrubber():
    clean = cleaner()
    return lambda value: shorten(clean(value))


def shorten(text: str) -> str:
    """Длинное — по целому слову с многоточием."""
    if len(text) <= TITLE_LIMIT:
        return text
    return text[:TITLE_LIMIT].rsplit(" ", 1)[0].rstrip(" ,.;:—-…") + "…"


def _work(row: dict) -> str:
    """Чем занят помощник: описание его запуска, иначе название задачи; ни того ни другого — служебная работа."""
    named = [str(row.get(key) or "").strip() for key in ("описание", "название")]
    text = next((text for text in named if text not in ("", "-")), "служебная работа")
    return text[:1].upper() + text[1:]


def _silent(names, scrub) -> list | None:
    """Молчащие службы словами библиотеки процессов. Выключенная режимом молчит нарочно — это не поломка."""
    if not isinstance(names, list):
        return None
    mode = harness_modes.current_mode()
    try:
        titles = {row["id"]: row["название"] for row in state._process_library_module().registry()["процессы"]}
    except Exception:                                # noqa: BLE001 — без библиотеки остаётся счёт служб
        titles = {}
    return [scrub(titles.get(name) or "служба без описания") for name in names
            if not harness_modes.gated(str(name), mode)]


_parsed: dict = {}


def _by_version(paths: list, build):
    """build() — один раз на версию файлов: доска весит мегабайты, а страница спрашивает каждые десять секунд."""
    key = build.__name__
    mark = [(str(path), info.st_ino, info.st_mtime_ns, info.st_size) for path in paths for info in [path.stat()]]
    if key not in _parsed or _parsed[key][0] != mark:
        _parsed[key] = (mark, build(*paths))
    return _parsed[key][1]


def _tail(path: Path) -> list:
    """Записи хвоста журнала; журнал закрыт — ошибка, а не «записей нет»."""
    rows = []
    for line in state._log_tail(path):
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return _list(rows)


def _moment(row: dict) -> float:
    try:
        return datetime.datetime.fromisoformat(str(row.get("ts"))).timestamp()
    except ValueError:
        return 0.0


def _unanswered(requests: Path, buttons: Path) -> list:
    """Просьбы о согласии, ушедшие кнопкой и без ответа. Спеки называет доска."""
    marks = [(row.get("event"), _dict(row.get("data")).get("nonce")) for row in _tail(buttons)]
    sent = {nonce for event, nonce in marks if event == "consent.sent"}
    waiting = sent - {nonce for event, nonce in marks if event != "consent.sent"}
    return [row for row in _tail(requests) if (data := _dict(row.get("data"))).get("nonce") in waiting
            and data.get("вид") != "спека"]


def _asks(scrub) -> list:
    """Живые просьбы: кнопка действует сутки. Предмет просьбы наружу не идёт: в нём бывает имя файла секрета."""
    logs = settings.журнал_дир()
    found = []
    for row in _by_version([logs / "consent-requests.jsonl", logs / "consent-buttons.jsonl"], _unanswered):
        if _moment(row) > time.time() - ASK_LIVES_S:
            kind = str(row["data"].get("вид") or "удаление").replace("-", " ")
            found.append({"что": f"Согласие: {scrub(kind)}", "почему": scrub(row["data"].get("почему") or ""), "с": row.get("ts")})
    return found


def _last_question(sent: Path) -> dict | None:
    return next((row for row in reversed(_tail(sent)) if row.get("kind") == "вопрос"), None)


def _last_letter(inbox: Path, done: Path) -> float:
    names = [name for place in (inbox, done) for name in os.listdir(place)]
    return max((float(found[0]) for name in names if (found := re.match(r"\d{9,}(?:\.\d+)?", name))), default=0.0)


def _question(scrub) -> dict | None:
    """Вопрос смены, после которого владелец ещё ничего не писал: ответа точно нет. Более ранние не судим —
    какое письмо отвечает на какой вопрос, нигде не записано."""
    logs = settings.журнал_дир()
    asked = _by_version([logs / "tg_out.jsonl"], _last_question)
    letter = _by_version([logs / "inbox", logs / "inbox" / "обработано"], _last_letter)
    if asked is None or _moment(asked) <= letter:
        return None
    return {"что": scrub(asked.get("text") or "Вопрос в чате"), "с": asked.get("ts")}


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value) -> list:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _live(scrub) -> dict:
    try:
        shot = state.live_map()
    except (KeyError, TypeError, ValueError, AttributeError):
        shot = {"нет данных": "Снимок живой карты повреждён"}
    if "нет данных" in shot:
        return {"беда": "Снимок живой карты не прочитан", "снято": None, "устарел": True, "помощники": None,
                "нагрузка": None, "проверки": None, "молчат": None, "лимит": None}
    parts = {row.get("id"): _dict(row.get("внутри")) for row in _list(shot.get("объекты"))}
    rows = {row.get("id"): row.get("строки") for row in _list(shot.get("объекты"))}
    machine, fuel = parts.get("machine", {}), parts.get("fuel", {})
    checks = re.match(r"за час (\d+) зел\S+, (\d+) красн", str((rows.get("checks") or [""])[0]))
    return {
        "беда": None, "снято": shot.get("снято"), "устарел": bool(shot.get("устарел")),
        "помощники": [{"название": scrub(_work(row)), "этап": scrub(row.get("этап") or ""),
                       "с": row.get("с")} for row in _list(shot.get("исполнители"))],
        "нагрузка": {"занято": _number(machine.get("нагрузка")), "ядер": _number(machine.get("ядер")),
                     "места": _dict(machine.get("места"))} if machine else None,
        "проверки": {"зелёных": int(checks[1]), "красных": int(checks[2])} if checks else None,
        "молчат": _silent(_dict(machine.get("сторожа")).get("молчат"), scrub),
        "лимит": {"доля": _number(fuel.get("доля")), "сброс": fuel.get("сброс")} if fuel else None,
    }


def _read_board(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    tasks = _list(data["задачи"])
    return {"снято": data.get("снято"), "беда": data.get("беда"),
            "задачи": {name: sum(task.get("статус") == name for task in tasks) for name in STATUSES},
            "ждут_слова": [str(task.get("название") or task.get("id")) for task in tasks
                           if any(WAITS_FOR_WORD in str(pill) for pill in task.get("пилюли") or [])]}


def _source(read) -> tuple:
    """(значение, беда). Сбой одного источника назван и остальных не роняет."""
    try:
        return read(), None
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        return None, f"не читается ({type(error).__name__})"


def _board(scrub) -> tuple:
    """(поля обзора, состояние источника). Возраст считается на каждый ответ, разбор — на версию доски."""
    path = Path(os.environ.get("PANEL_BOARD") or settings.состояние_дир() / "board.json")
    board, trouble = _source(lambda: _by_version([path], _read_board))
    if trouble:
        return {"задачи": None, "ждут_слова": None}, {"снято": None, "устарел": True, "беда": trouble}
    age = state._minutes_since(board["снято"])
    return ({"задачи": board["задачи"], "ждут_слова": [scrub(title) for title in board["ждут_слова"]]},
            {"снято": board["снято"], "устарел": age is None or age > state.BOARD_STALE_MINUTES,
             "беда": scrub(board["беда"]) if board["беда"] else None})


def _snapshot(name: str) -> tuple:
    """(снимок вкладки, состояние источника). Файла нет — таких данных у копии не заводили, это не беда;
    файл есть, а не прочитан — беда."""
    shot, trouble = _source(lambda: state.live_map(name))
    if trouble is None and "нет данных" in shot:
        shot, trouble = None, "снимок не читается" if state.live_map_path(name).exists() else None
    shot = shot or {}
    return shot, {"снято": shot.get("снято"), "устарел": bool(trouble or shot.get("устарел")), "беда": trouble}


def sections(live: dict, flow: dict, plan: dict, broken: dict, scene: bool = False) -> list:
    """Разделы, за которыми у этой копии есть данные: страница показывает только их и про саму копию не знает.
    Раздел с непрочитанным снимком остаётся: пропав из меню, он выглядел бы как «поломок нет»."""
    release, deploys = _dict(flow.get("выпуск")), _dict(flow.get("выкаты"))
    moved = [flow.get(key) for key in ("пачка", "очередь", "готовы", "держатся", "вернулись", "раньше")]
    found = {"overview": True, "scene": scene, "plan": broken["план"] or bool(plan.get("план")),
             "branches": broken["ветки"] or any(moved) or bool(_dict(flow.get("сейчас")).get("слияние")),
             "releases": broken["ветки"] or any(release.get(key) for key in ("идёт", "последний", "отказ"))
             or any(deploys.get(key) for key in ("идёт", "последний", "метка")),
             "map": live["беда"] is None}
    return [name for name, has in found.items() if has]


def controls() -> list:
    """Разделы управления: их данные и кнопки открывает вход в панель, а не пропуск зрителя."""
    found = {"board": state._board_path().exists(), "letters": True, "memory": True, "processes": True, "tokens": (settings.журнал_дир() / "tokens-totals.json").exists(), "agents": (settings.состояние_дир() / "agents" / "index.json").exists(), "manager": True, "harness": True, "settings": True}
    return [name for name, has in found.items() if has]


def collect(entered: bool = False) -> dict:
    """Снимок обзора. `источники` — откуда что взято: у каждого своё время, признак «устарел» и беда словами.
    entered — человек вошёл в панель: только ему названы разделы управления."""
    scrub = _scrubber()
    total, used, _ = shutil.disk_usage("/")
    live = _live(scrub)
    board, board_source = _board(scrub)
    flow, flow_source = _snapshot("vetki")
    plan, plan_source = _snapshot("vetki/plan")
    broken = {"ветки": bool(flow_source["беда"]), "план": bool(plan_source["беда"])}
    asks, asks_trouble = _source(lambda: _asks(scrub))
    question, question_trouble = _source(lambda: _question(scrub))
    now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    # Журналы читаются в момент ответа, поэтому их время — сейчас.
    sources = {"карта": {key: live[key] for key in ("снято", "устарел", "беда")}, "доска": board_source,
               "ветки": flow_source, "план": plan_source,
               "просьбы": {"снято": now, "устарел": False, "беда": asks_trouble},
               "вопрос": {"снято": now, "устарел": False, "беда": question_trouble}}
    # Имя копии, версия формата и время снимка — в каждом ответе: по ним ответы разных копий различимы.
    return {"v": 1, "копия": state.copy_name(), "разделы": sections(live, flow, plan, broken, state.live_map_path("scena").exists()),
            **({"управление": controls()} if entered else {}),
            **live, **board, "просьбы": asks, "вопрос": question, "источники": sources, "диск": round(used / total * 100)}
