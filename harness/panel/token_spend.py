"""Экран «Токены» нового вида: сколько ушло за отрезок, на что, когда и сколько осталось. Только чтение.

Числа — из почасового свода (scripts/lib/token_totals.py), его пополняет сборщик расхода. Журнал целиком здесь не читается.
«Всего» — ввод, вывод и записанное в память; повторно прочитанное всегда отдельно: его в десятки раз больше, а стоит оно
дёшево, и в общей сумме остальное потерялось бы.
"""
import datetime as dt
import hashlib
import json
import re
import time

import settings  # первым: ставит путь к scripts/lib
import overview
import state
import token_totals

HOUR, DAY = 3600, 86400
ROWS = 100
STALE_S = 20 * 60               # сборщик ходит раз в пять минут: три пропуска подряд
WINDOWS = {"hour": "час", "day": "сутки", "week": "7 дней", "month": "30 дней"}
DAYS = {"week": 7, "month": 30}
STEPS = {"hour": 300, "day": HOUR}
LAYERS = {"shift": "смена", "agent": "помощники", "service": "службы", "head": "службы"}
KINDS = {"shift": "смена", "agent": "помощник", "service": "служба", "head": "служба"}
NO_CARD = {"смена": "Смена, без карточки", "помощник": "Помощники, без карточки", "служба": "Службы, без карточки"}
UNKNOWN_CARD = "Карточки нет на карте"
SORTS = {"new": "всего", "reread": "перечитано", "time": "идёт_с", "rate": "в_минуту", "answers": "ответов", "name": "имя"}
MODEL = re.compile(r"claude-([a-z]+)-(\d+)-(\d{1,2})(?:-\d{8})?")
# Прогноз лимита: ход — по последним часам, проценты приходят целыми, поэтому малый прирост — ещё не ход.
PACE_S, PACE_MIN_S, PACE_RISE, MEASURE_OLD_S, SAME_RESET_S = 6 * HOUR, HOUR, 2, HOUR, 600
LIMIT_WINDOWS = {"5 ч": "five_hour", "7 дн": "seven_day"}


# ── отрезки ─────────────────────────────────────────────────────────────────

def _midnight(at: float, days_ago: int = 0) -> int:
    day = dt.datetime.fromtimestamp(at).replace(hour=0, minute=0, second=0, microsecond=0)
    return int((day - dt.timedelta(days=days_ago)).timestamp())


def _span(window: str, taken: float) -> tuple:
    """(начало, конец, длина для сравнения). Конец — минута прохода сборщика: позже неё данных нет."""
    end = int(taken // 60 * 60 + 60)
    if window == "hour":
        return end - HOUR, end, HOUR
    if window == "day":
        return token_totals.hour_start(taken) - 23 * HOUR, end, DAY
    return _midnight(taken, DAYS[window] - 1), end, DAYS[window] * DAY


def _cells(totals: dict, since: float, until: float) -> list:
    """[(момент, кто, модель, числа)] отрезка: целые часы — по часам, разрезанные границей — по минутам. Минуты живут
    сутки; у более старой границы час идёт в ту сторону, где его больше."""
    minutes, found = totals["minutes"], []
    fine_from = totals["taken"] - token_totals.MINUTES_KEEP_S + HOUR
    for start, people in totals["hours"].items():
        start = int(start)
        if start + HOUR <= since or start >= until:
            continue
        whole = since <= start and start + HOUR <= until
        if whole or start < fine_from:
            pieces = [(start, people)] if whole or since <= start + HOUR // 2 < until else []
        else:
            pieces = [(at, minutes[str(at)]) for at in range(start, start + HOUR, 60) if since <= at < until and str(at) in minutes]
        found += [(at, who, model, cell) for at, some in pieces for who, models in some.items() for model, cell in models.items()]
    return found


def _sum(cells: list) -> dict:
    fresh, out, written, reread, answers, seconds = [sum(column) for column in zip(*(cell for *_, cell in cells))] or [0] * 6
    seen = fresh + written + reread
    return {"всего": fresh + out + written, "ввод": fresh, "вывод": out, "запись": written, "перечитано": reread,
            "доля_перечитанного": round(reread / seen * 100, 1) if seen else None, "ответов": answers, "идёт_с": seconds}


def _new(cell: list) -> int:
    return cell[0] + cell[1] + cell[2]


# ── график ──────────────────────────────────────────────────────────────────

def _marks(window: str, since: int, until: int) -> list:
    """Начала столбиков графика."""
    if window in STEPS:
        return list(range(since, until, STEPS[window]))
    return [_midnight(until - 60, back) for back in range(DAYS[window] - 1, -1, -1)]


def _spread(cells: list, marks: list, name) -> list:
    """Столбики графика: {в, слой: токены}; name — слой по тому, кто тратил."""
    points, place = [{"в": mark} for mark in marks], 0
    for at, who, _, cell in sorted(cells, key=lambda row: row[0]):
        while place + 1 < len(marks) and marks[place + 1] <= at:
            place += 1
        layer = name(who)
        points[place][layer] = points[place].get(layer, 0) + _new(cell)
    return points


# ── строки ──────────────────────────────────────────────────────────────────

def _service_titles() -> dict:
    try:
        return {row["id"]: row["название"] for row in state._process_library_module().registry()["процессы"]}
    except Exception:                                # noqa: BLE001 — без библиотеки службы останутся под своими именами
        return {}


def _model_name(model: str) -> str:
    found = MODEL.fullmatch(model)
    return f"{found[1].capitalize()} {found[2]}.{found[3]}" if found else "Служебные ответы" if model == "<synthetic>" else model


class Names:
    """Чья трата и как её назвать. Маска панели дороже всего остального в ответе, а строк за месяц тысячи: ею
    закрывается то, что идёт на экран, и то, по чему ищут."""

    def __init__(self, totals: dict):
        self.who, self.cards, self.services, self.scrub = totals["who"], totals["cards"], _service_titles(), str
        self.made: dict = {}

    def masked(self, row: dict) -> dict:
        return {**row, **{key: self.scrub(row[key]) if row[key] else None for key in ("имя", "карточка")}}

    def process(self, who: str) -> dict:
        kind, _, ident = who.partition(":")
        about = self.who.get(who) or {}
        if kind == "shift":
            name = "Смена"
        elif kind == "agent":
            name = overview._work({"описание": about.get("name") or "Помощник без записи о запуске"})
        else:
            name = self.services.get(ident) or ident if kind == "service" and ident else "Служба без имени"
        return {"имя": name, "вид": KINDS[kind], "карточка": self.cards.get(about.get("card"))}

    def task(self, who: str) -> dict:
        card = (self.who.get(who) or {}).get("card")
        return {"имя": (self.cards.get(card) or UNKNOWN_CARD) if card else NO_CARD[KINDS[who.partition(":")[0]]], "вид": None, "карточка": None}

    def row(self, by: str, who: str, model: str) -> tuple:
        """(ключ строки, как её показать)."""
        asked = (by, model if by == "model" else who)
        if asked not in self.made:
            shown = {"имя": _model_name(model), "вид": None, "карточка": None} if by == "model" else getattr(self, by)(who)
            # Работы и службы — по своему ключу, карточки и модели — по названию: у одного названия одна строка.
            key = who if by == "process" else shown["имя"]
            self.made[asked] = hashlib.sha256(f"{by} {key}".encode()).hexdigest()[:12], shown
        return self.made[asked]


def _rows(cells: list, names: Names, by: str, length: int) -> list:
    """Строки таблицы, ещё без маски."""
    people: dict = {}
    for row in cells:
        people.setdefault((row[1], row[2]), []).append(row)
    groups: dict = {}
    for (who, model), mine in people.items():
        ident, shown = names.row(by, who, model)
        groups.setdefault(ident, (shown, []))[1].extend(mine)
    whole = sum(_new(cell) for *_, cell in cells) or 1
    made = []
    for ident, (shown, mine) in groups.items():
        spent = _sum(mine)
        seconds = min(spent["идёт_с"], length) if by == "process" else spent["идёт_с"]
        if seconds < spent["ответов"]:
            seconds = None          # одиночные вызовы: время идёт между ответами, а у них его не видно
        made.append({"id": ident, **shown, "всего": spent["всего"], "перечитано": spent["перечитано"], "ответов": spent["ответов"],
                     "доля": round(spent["всего"] / whole * 100, 1), "идёт_с": seconds,
                     "в_минуту": round(spent["всего"] / max(1, seconds / 60)) if seconds else None})
    return made


def _table(rows: list, names: Names, by: str, params: dict) -> dict:
    words, key = params.get("find", "").strip().lower(), SORTS.get(params.get("sort"), "всего")
    if words:
        rows = [row for row in map(names.masked, rows) if words in f"{row['имя']} {row['карточка'] or ''} {row['вид'] or ''}".lower()]
    if key == "имя":
        rows.sort(key=lambda row: row["имя"].lower(), reverse=not params.get("up"))
    else:
        rows.sort(key=lambda row: (-1 if row[key] is None else row[key], row["всего"]), reverse=not params.get("up"))
    rest = rows[ROWS:]
    return {"разрез": by, "строк": len(rows), "строки": [names.masked(row) for row in rows[:ROWS]],
            "ещё": {"строк": len(rest), "всего": sum(row["всего"] for row in rest)} if rest else None}


# ── лимит ───────────────────────────────────────────────────────────────────

def _measures(window: str, reset: float) -> list:
    """[(момент, занято %)] этого окна. Аккаунт узнаётся по времени сброса: имён в журнале и на карте пишут по-разному."""
    found = []
    for line in state._log_tail(settings.журнал_дир() / "account-usage.log"):
        moment, _, told = line.decode("utf-8", "replace").partition(" ")
        numbers = re.search(rf"'{window}': \[(\d+), (\d+)\]", told)
        if numbers and abs(int(numbers[2]) - reset) <= SAME_RESET_S:
            found.append((dt.datetime.fromisoformat(moment).timestamp(), int(numbers[1])))
    return found


def _forecast(window: str, reset: float, now: float) -> dict | None:
    """Хватит ли до сброса при ходе последних часов. Замеров мало, они старые или прирост в пределах округления — None."""
    points = [(at, used) for at, used in _measures(window, reset) if at >= now - PACE_S]
    if not points:
        return None
    (first, was), (last, used) = points[0], points[-1]
    if last < now - MEASURE_OLD_S or last - first < PACE_MIN_S or used - was < PACE_RISE:
        return None
    ends = last + (100 - used) * (last - first) / (used - was)
    return {"хватит": ends >= reset, "кончится": dt.datetime.fromtimestamp(ends).astimezone().isoformat(timespec="seconds"),
            "прибавилось": used - was, "за_с": round(last - first)}


def _limit() -> dict | None:
    """Те же доля и сброс, что в плитке обзора «Лимит и сервер»."""
    try:
        shot = state.live_map()
        fuel = next((overview._dict(one.get("внутри")) for one in overview._list(shot.get("объекты")) if one.get("id") == "fuel"), {})
        share, reset = overview._number(fuel.get("доля")), fuel.get("сброс")
        if share is None:
            return None
        window = fuel.get("окно") if fuel.get("окно") in LIMIT_WINDOWS else None
        until = dt.datetime.fromisoformat(reset).timestamp() if reset else None
        told = _forecast(LIMIT_WINDOWS[window], until, time.time()) if window and until else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return {"доля": share, "окно": window, "сброс": reset, "прогноз": told}


# ── ответ ───────────────────────────────────────────────────────────────────

def _read_totals(path) -> dict:
    totals = json.loads(path.read_text(encoding="utf-8"))
    if totals["v"] != token_totals.VERSION:
        raise ValueError("свод другой версии")
    # Имена и суммы отрезков — один раз на свод: строк за месяц тысячи, а порядок и поиск спрашивают их снова и снова.
    return {**totals, "names": Names(totals), "made": {}}


def _peak(cells: list) -> dict | None:
    moments: dict = {}
    for at, _, _, cell in cells:
        moments[at] = moments.get(at, 0) + _new(cell)
    hours: dict = {}
    for at, spent in moments.items():
        hour = token_totals.hour_start(at)
        hours[hour] = hours.get(hour, 0) + spent
    best = max(hours, key=hours.get, default=None)
    return None if best is None else {"в": best, "всего": hours[best]}


def _branch(totals: dict, taken: float) -> dict | None:
    """Расход за сутки на одну слитую ветку: всё потраченное, включая смену и службы."""
    since, until, _ = _span("day", taken)
    merged = sum(number for hour, number in totals["merges"].items() if since <= int(hour) < until)
    return {"слито": merged, "всего": round(_sum(_cells(totals, since, until))["всего"] / merged)} if merged else None


def _calendar(totals: dict, taken: float) -> list:
    """Сегодня и вчера с полуночи — те же сутки, что в утренней сводке владельцу."""
    made = []
    for back in (0, 1):
        since = _midnight(taken, back)
        until = _midnight(taken) if back else int(taken) + 60
        made.append({"день": dt.date.fromtimestamp(since).isoformat(),
                     **{key: value for key, value in _sum(_cells(totals, since, until)).items() if key in ("ответов", "вывод", "перечитано", "доля_перечитанного")}})
    return made


def _once(totals: dict, key: tuple, build):
    if key not in totals["made"]:
        totals["made"][key] = build()
    return totals["made"][key]


def _figures(totals: dict, cells: list, window: str) -> dict:
    """Всё об отрезке, что не зависит от разреза таблицы."""
    since, until, length = _span(window, totals["taken"])
    # Журнал начался позже прошлого отрезка: сравнение с пустотой выглядело бы ростом.
    known = min(map(int, totals["hours"]), default=until) <= since - length
    points = _spread(cells, _marks(window, since, until), lambda who: LAYERS[who.partition(":")[0]])
    return {"итог": _sum(cells), "прежде": _sum(_cells(totals, since - length, until - length)) if known else None,
            "график": {"шаг_с": STEPS.get(window, DAY), "точки": [{"в": point["в"], **{layer: point.get(layer, 0) for layer in ("смена", "помощники", "службы")}} for point in points]},
            "пик": _peak(cells) if window != "hour" else None}


def _line(cells: list, names: Names, by: str, asked: str, window: str, span: tuple) -> tuple:
    """Одна строка таблицы по времени."""
    since, until, _ = span
    mine = [cell for cell in cells if names.row(by, cell[1], cell[2])[0] == asked]
    if not mine:
        return 404, {"нет данных": "За это время у этой строки расхода нет"}
    points = _spread(mine, _marks(window, since, until), lambda who: "всего")
    return 200, {"окно": {"id": window, "имя": WINDOWS[window]}, "строка": names.masked(_rows(mine, names, by, until - since)[0]) | {"доля": None},
                 "точки": [{"в": point["в"], "всего": point.get("всего", 0)} for point in points]}


def _spend(totals: dict, params: dict) -> tuple:
    window = params.get("window") if params.get("window") in WINDOWS else "day"
    by = params.get("by") if params.get("by") in ("process", "task", "model") else "process"
    taken, names = totals["taken"], totals["names"]
    names.scrub = overview._scrubber()      # маска — на каждый ответ: имена учётных записей меняются отдельно от свода
    span = since, until, _ = _span(window, taken)
    cells = _once(totals, ("cells", window), lambda: _cells(totals, since, until))
    if params.get("row"):
        return _line(cells, names, by, params["row"], window, span)
    rows = lambda split: _once(totals, (split, window), lambda: _rows(cells, names, split, until - since))  # noqa: E731
    return 200, {
        "снято": dt.datetime.fromtimestamp(taken).astimezone().isoformat(timespec="seconds"), "устарел": time.time() - taken > STALE_S,
        "окно": {"id": window, "имя": WINDOWS[window], "с": since, "по": until},
        **_once(totals, ("figures", window), lambda: _figures(totals, cells, window)),
        "таблица": _table(list(rows(by)), names, by, params),
        "дорогое": [names.masked(row) for row in sorted(rows("process"), key=lambda row: -row["всего"])[:5]],
        "ветка": _once(totals, ("branch",), lambda: _branch(totals, taken)), "сутки": _once(totals, ("days",), lambda: _calendar(totals, taken)), "лимит": _limit()}


def answer(rest: list, params: dict) -> tuple:
    """/tokens?window=hour|day|week|month&by=process|task|model&sort=&up=&find= — экран; &row=<id> — линия одной строки."""
    path = settings.журнал_дир() / token_totals.NAME
    if not path.exists():
        return 503, {"нет данных": "Свод расхода ещё не собран: сборщик делает его раз в пять минут"}
    try:
        return _spend(overview._by_version([path], _read_totals), params)
    except (OSError, ValueError, LookupError, TypeError, AttributeError, ArithmeticError) as error:
        return 503, {"нет данных": f"Свод расхода не прочитан: {type(error).__name__}"}
