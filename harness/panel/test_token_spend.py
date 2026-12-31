#!/usr/bin/env python3
"""Экран «Токены»: сколько ушло, на что, когда и сколько осталось.

  вход    — без входа, с поддельным входом и по пропуску зрителя ни числа, ни названия работы; ответ не кешируется;
  суммы   — итог, прошлый отрезок, график, таблицы и сводка за сутки равны прямому счёту по журналу;
  таблица — названия работ, карточек и моделей, порядок, поиск, своя линия у каждой строки;
  время   — сколько работал: без простоев, у одиночных вызовов — неизвестно;
  лимит   — прогноз есть, только когда замеров хватает, и сходится с ручным счётом;
  секреты — ключи, почта, пути и адреса из описаний закрыты, внутренние имена наружу не идут;
  нет     — свода нет, битый или старый: сказано словами, а не нулями;
  цена    — свод на две тысячи работ отдаётся быстрее 0,3 с;
  поля    — каждое поле, которое читает вид (harness/config/panel-tokens-fields.txt), в ответах есть.

Прогон:
    python3 harness/panel/test_token_spend.py [--случай <имя>]
VIEW_DATA_SHOTS=<каталог> — сложить туда ответы случая «поля»: по ним проверяет себя сам вид.
"""
import datetime as dt
import json
import os
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

import test_view_data as base
from test_view_data import JSON, Stand, field_paths, judge, moment, write

import settings  # noqa: F401  ставит путь к scripts/lib
import token_spend
import token_totals

FIELDS = base.CONFIG / "panel-tokens-fields.txt"
KINDS = ("in", "out", "cache_w", "cache_r")
HOUR, DAY = 3600, 86400
KEY, MAIL, PLACE = "ghp_" + "a1B2" * 9, "dev@firma.example", "203.0.113.77"  # не-секрет: образцы пробы
CASES = {}


def case(name: str):
    def keep(function):
        CASES[name] = function
        return function
    return keep


def stamp(at: float) -> str:
    return dt.datetime.fromtimestamp(at, dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Spend:
    """Журнал расхода стенда и прямой счёт по нему: свод собирает настоящий сборщик."""

    def __init__(self, stand: Stand, now: float | None = None):
        self.stand, self.now, self.rows = stand, now or time.time(), []
        self.sessions = stand.root / "записи"
        self.sessions.mkdir(exist_ok=True)
        for path in stand.logs.glob("token*"):
            path.unlink()

    def add(self, ago: float, numbers=(1, 20, 300, 4000), who="shift", model="claude-opus-5-6", **marks) -> None:
        if who.startswith("a"):
            marks.update(side=True, agent=who)
        elif who != "shift":
            marks.update(headless=True, session=who)
        self.rows.append({"ts": stamp(self.now - ago), "session": "S1", "model": model, **dict(zip(KINDS, numbers)), "who": who, "at": self.now - ago, **marks})

    def helper(self, agent: str, description: str, task="-") -> None:
        folder = self.sessions / "-project" / "S1" / "subagents"
        write(folder / f"agent-{agent}.meta.json", {"toolUseId": f"c{agent}", "agentType": "harness-worker"})
        with open(self.stand.logs / "вызовы-агентов.jsonl", "a", encoding="utf-8") as stream:
            stream.write(json.dumps({"ts": stamp(self.now), "event": "agent.launch", "outcome": "ok", "task": task, "session": "S1", "data": {"вызов": f"c{agent}", "описание": description}}, ensure_ascii=False) + "\n")

    def roll(self) -> None:
        months = {}
        for row in self.rows:
            months.setdefault(row["ts"][:7], []).append(json.dumps({key: value for key, value in row.items() if key not in ("who", "at")}) + "\n")
        for month, lines in months.items():
            write(self.stand.logs / f"tokens-{month}.jsonl", "".join(lines))
        (self.stand.logs / token_totals.NAME).unlink(missing_ok=True)
        token_totals.update(self.stand.logs, self.sessions, self.stand.root / "проект", self.now)

    def direct(self, since: float, until: float, fits=lambda row: True) -> dict:
        """Прямой счёт по журналу за отрезок."""
        rows = [row for row in self.rows if since <= row["at"] < until and fits(row)]
        numbers = {kind: sum(row[kind] for row in rows) for kind in KINDS}
        return {"всего": numbers["in"] + numbers["out"] + numbers["cache_w"], "ввод": numbers["in"], "вывод": numbers["out"],
                "запись": numbers["cache_w"], "перечитано": numbers["cache_r"], "ответов": len(rows)}


def ask(stand: Stand, **asked) -> dict:
    code, body = stand.data("/tokens?" + urllib.parse.urlencode(asked))
    judge(code == 200, f"/tokens {asked}: {code} {body.get('нет данных', '')}")
    return body


def same(shown: dict, wanted: dict) -> bool:
    return {key: shown[key] for key in wanted} == wanted


def month_of_work(stand: Stand) -> Spend:
    """Два месяца расхода: смена, помощники, служба, две модели; моменты стоят неровно, чтобы попасть по обе стороны границ."""
    spend = Spend(stand)
    write(stand.root / "проект/dev-map.yaml", "tasks:\n  - id: hr.one\n    title: Экран расхода\n  - id: hr.two\n    title: Чистка\n")
    spend.helper("a1", "экран «Токены»", "hr.one")
    spend.helper("a2", "ревью экрана", "hr.one")
    spend.helper("a3", "чистка кода", "hr.two")
    write(stand.logs / "demon-spend.jsonl", {"демон": "check-builder", "session_id": "D1", "когда": stamp(spend.now)})
    people = ("shift", "a1", "a2", "a3", "D1")
    for k in range(1, 900):
        ago = 37 + k * 211 if k < 500 else 500 * 211 + (k - 500) * 12_345
        spend.add(ago, (k % 7, k, k * 3, k * 100), people[k % 5], "claude-haiku-5-5" if people[k % 5] == "D1" else "claude-opus-5-6")
    write(stand.logs / "merge-queue.jsonl", "".join(json.dumps({"ts": stamp(spend.now - k * 7 * HOUR), "event": "mq.слито"}, ensure_ascii=False) + "\n" for k in (5, 3, 2, 1)))
    spend.roll()
    return spend


@case("вход")
def entry(stand: Stand) -> None:
    import new_view
    month_of_work(stand)
    viewer = {"Cookie": f"{new_view.PASS_COOKIE}={new_view.issue_pass()}"}
    for name, headers in (("без входа", {}), ("с поддельным входом", {"Cookie": "panel=x.y"}), ("по пропуску зрителя", viewer)):
        code, _, body = stand.ask("/tokens?window=day", {**JSON, **headers})
        judge(code == 401 and "всего" not in body and "экран" not in body.lower(), f"{name}: {code}")
    code, headers, body = stand.ask("/tokens?window=day", {**JSON, **stand.owner})
    parsed = json.loads(body)
    judge(code == 200 and (parsed.get("v"), parsed.get("копия")) == (1, "proba-kopiya"), f"со входом: {code}, версия и имя копии")
    judge(headers.get("cache-control") == "no-store", "ответ не кешируется")
    code, _ = stand.send("/tokens", csrf=stand.mark())
    judge(code == 404, f"записи у экрана нет: {code}")
    judge("tokens" in token_spend.overview.collect(True)["управление"] and "управление" not in token_spend.overview.collect(), "раздел назван только вошедшему")


@case("суммы")
def numbers(stand: Stand) -> None:
    spend = month_of_work(stand)
    # Конец отрезка — минута прохода сборщика: дальше неё данных нет.
    end = spend.now // 60 * 60 + 60
    midnight = dt.datetime.fromtimestamp(spend.now).replace(hour=0, minute=0, second=0, microsecond=0)
    starts = {"hour": end - HOUR, "day": token_totals.hour_start(spend.now) - 23 * HOUR,
              "week": (midnight - dt.timedelta(days=6)).timestamp(), "month": (midnight - dt.timedelta(days=29)).timestamp()}
    for window, start in starts.items():
        body = ask(stand, window=window)
        wanted = spend.direct(start, end)
        judge(wanted["ответов"] > 5 and same(body["итог"], wanted), f"{window}: итог — как прямым счётом: {body['итог']}")
        judge(body["итог"]["доля_перечитанного"] == round(wanted["перечитано"] / (wanted["ввод"] + wanted["запись"] + wanted["перечитано"]) * 100, 1), f"{window}: доля повторно прочитанного")
        points = body["график"]["точки"]
        drawn = {name: sum(point[name] for point in points) for name in ("смена", "помощники", "службы")}
        people = {"смена": lambda r: r["who"] == "shift", "помощники": lambda r: r["who"].startswith("a"), "службы": lambda r: r["who"] == "D1"}
        judge(drawn == {name: spend.direct(start, end, fits)["всего"] for name, fits in people.items()}, f"{window}: слои графика вместе дают итог: {drawn}")
        judge(len(points) == {"hour": 12, "day": 24, "week": 7, "month": 30}[window], f"{window}: точек {len(points)}")
        for by in ("process", "task", "model"):
            rows = ask(stand, window=window, by=by)["таблица"]["строки"]
            judge(sum(row["всего"] for row in rows) == wanted["всего"] and sum(row["перечитано"] for row in rows) == wanted["перечитано"], f"{window}: строки «{by}» вместе дают итог")
    for window, length in (("hour", HOUR), ("day", DAY)):
        judge(same(ask(stand, window=window)["прежде"], spend.direct(starts[window] - length, end - length)), f"{window}: прошлый такой же отрезок — до той же минуты")
    week = ask(stand, window="week")["прежде"]
    cut = end - 7 * DAY
    near = [spend.direct(starts["week"] - 7 * DAY, token_totals.hour_start(cut) + extra)["всего"] for extra in (0, HOUR)]
    judge(week["всего"] in near, f"week: прошлый отрезок — до ближайшего часа: {week['всего']} из {near}")
    day = ask(stand, window="day")
    today, yesterday = day["сутки"]
    for shown, start, stop in ((today, midnight, end), (yesterday, midnight - dt.timedelta(days=1), midnight.timestamp())):
        wanted = spend.direct(start.timestamp(), stop)
        judge(same(shown, {"день": start.date().isoformat(), **{key: wanted[key] for key in ("ответов", "вывод", "перечитано")}}), f"сутки владельца, как в сводке: {shown}")
    hours = {}
    for row in spend.rows:
        if row["at"] >= starts["day"]:
            hour = token_totals.hour_start(row["at"])
            hours[hour] = hours.get(hour, 0) + row["in"] + row["out"] + row["cache_w"]
    judge(day["пик"] == {"в": max(hours, key=hours.get), "всего": max(hours.values())}, f"самый дорогой час: {day['пик']}")
    judge(day["ветка"]["слито"] == 3 and day["ветка"]["всего"] == round(day["итог"]["всего"] / 3), f"средний расход на слитую ветку за сутки: {day['ветка']}")
    judge(ask(stand, window="hour")["ветка"] == day["ветка"] and ask(stand, window="hour")["пик"] is None, "ветка — всегда за сутки, пика внутри одного часа нет")
    top = day["дорогое"]
    judge(len(top) == 5 and [row["всего"] for row in top] == sorted((row["всего"] for row in top), reverse=True), "пять самых дорогих, сверху — самое")


@case("таблица")
def table(stand: Stand) -> None:
    spend = month_of_work(stand)
    end = spend.now // 60 * 60 + 60
    rows = {row["имя"]: row for row in ask(stand, window="hour")["таблица"]["строки"]}
    judge({"Смена", "Экран «Токены»", "Ревью экрана", "Чистка кода"} <= set(rows) and len(rows) == 5, f"смена, помощники и служба названы: {sorted(rows)}")
    judge({row["вид"] for row in rows.values()} == {"смена", "помощник", "служба"} and rows["Экран «Токены»"]["карточка"] == "Экран расхода", "у помощника — его карточка словами")
    judge(sum(row["доля"] for row in rows.values()) > 99, "доли вместе — всё")
    tasks = {row["имя"]: row["всего"] for row in ask(stand, window="week", by="task")["таблица"]["строки"]}
    both = lambda row: row["who"] in ("a1", "a2")  # noqa: E731
    midnight = dt.datetime.fromtimestamp(spend.now).replace(hour=0, minute=0, second=0, microsecond=0)
    judge(tasks["Экран расхода"] == spend.direct((midnight - dt.timedelta(days=6)).timestamp(), end, both)["всего"], f"карточка — сумма своих помощников: {tasks}")
    judge({"Смена, без карточки", "Службы, без карточки"} <= set(tasks), "работа без карточки названа, а не потеряна")
    models = [row["имя"] for row in ask(stand, window="week", by="model")["таблица"]["строки"]]
    judge(models == ["Opus 5.6", "Haiku 5.5"], f"модели словами: {models}")
    for sort, key in (("new", "всего"), ("reread", "перечитано"), ("time", "идёт_с"), ("rate", "в_минуту"), ("answers", "ответов")):
        for up in ("", "1"):
            values = [row[key] if row[key] is not None else -1 for row in ask(stand, window="week", sort=sort, up=up)["таблица"]["строки"]]
            judge(values == sorted(values, reverse=not up), f"порядок «{sort}» {'снизу' if up else 'сверху'}")
    found = ask(stand, window="week", find="ТОКЕНЫ")["таблица"]
    judge([row["имя"] for row in found["строки"]] == ["Экран «Токены»"] and found["строк"] == 1, "поиск по названию")
    judge([row["имя"] for row in ask(stand, window="week", find="расхода")["таблица"]["строки"]] == ["Экран «Токены»", "Ревью экрана"] or
          {row["имя"] for row in ask(stand, window="week", find="расхода")["таблица"]["строки"]} == {"Экран «Токены»", "Ревью экрана"}, "и по карточке")
    judge(ask(stand, window="week", find="нет такого")["таблица"]["строки"] == [], "не нашлось — пусто")
    for by in ("process", "task", "model"):
        first = ask(stand, window="week", by=by)["таблица"]["строки"][0]
        line = ask(stand, window="week", by=by, row=first["id"])
        judge(line["строка"]["имя"] == first["имя"] and sum(point["всего"] for point in line["точки"]) == first["всего"] and len(line["точки"]) == 7, f"«{by}»: линия строки вместе даёт её число")
    code, body = stand.data("/tokens?window=week&row=0123456789ab")
    judge(code == 404 and bool(body.get("нет данных")), f"чужая строка: {code}")
    judge(ask(stand, window="чужое", by="x", sort="y")["окно"]["id"] == "day", "непонятный отрезок — сутки")
    few = token_spend.ROWS
    token_spend.ROWS = 2
    cut = ask(stand, window="week")
    token_spend.ROWS = few
    judge(len(cut["таблица"]["строки"]) == 2 and cut["таблица"]["ещё"]["строк"] == 3 and
          cut["таблица"]["ещё"]["всего"] + sum(row["всего"] for row in cut["таблица"]["строки"]) == cut["итог"]["всего"], f"длинная таблица: остальное — числом: {cut['таблица']['ещё']}")


@case("время")
def worked(stand: Stand) -> None:
    spend = Spend(stand)
    spend.helper("a1", "работал")
    spend.helper("a2", "спросил один раз")
    for ago in (1500, 1440, 1380, 300, 240):            # между третьим и четвёртым — восемнадцать минут простоя
        spend.add(ago, (0, 100, 0, 0), "a1")
    spend.add(200, who="a2")
    spend.roll()
    rows = {row["имя"]: row for row in ask(stand, window="hour")["таблица"]["строки"]}
    judge(rows["Работал"]["идёт_с"] == 180 and rows["Работал"]["в_минуту"] == 167, f"работал три минуты, простой не в счёт: {rows['Работал']}")
    judge((rows["Спросил один раз"]["идёт_с"], rows["Спросил один раз"]["в_минуту"]) == (None, None), "одиночный вызов — время неизвестно, а не ноль")


def fuel(stand: Stand, **inside) -> None:
    write(stand.panel / "live-map.json", {"v": 1, "снято": moment(), "период_с": 5, "исполнители": [], "объекты": [{"id": "fuel", "внутри": inside}] if inside else []})


@case("лимит")
def limit(stand: Stand) -> None:
    spend = month_of_work(stand)
    now = time.time()
    reset = round(now + 60 * HOUR)
    local = lambda at: dt.datetime.fromtimestamp(at).isoformat(timespec="seconds")  # noqa: E731

    def measured(*points, reset_at=reset) -> dict:
        write(stand.logs / "account-usage.log", "".join(f"{local(now - ago)} tajny-akkaunt: {{'seven_day': [{used}, {reset_at}]}}\n" for ago, used in points) + f"{local(now)} drugoj: cli_auth_403\n")
        fuel(stand, доля=points[-1][1] if points else 40, окно="7 дн", сброс=dt.datetime.fromtimestamp(reset).astimezone().isoformat(), аккаунт="tajny-akkaunt")
        return ask(stand, window="day")["лимит"]
    shown = measured((5 * HOUR, 30), (3 * HOUR, 34), (600, 40))
    judge((shown["доля"], shown["окно"]) == (40, "7 дн") and shown["сброс"], f"занято и сброс — как на обзоре: {shown}")
    judge(shown["доля"] == token_spend.overview.collect()["лимит"]["доля"], "и число то же, что в плитке обзора")
    rate = 10 / (5 * HOUR - 600)
    ends = now - 600 + 60 / rate
    told = shown["прогноз"]
    judge(told["хватит"] is False and abs(dt.datetime.fromisoformat(told["кончится"]).timestamp() - ends) < 120, f"при нынешнем ходе кончится через {(ends - now) / HOUR:.1f} ч, раньше сброса: {told}")
    judge(measured((5 * HOUR, 30), (600, 33))["прогноз"]["хватит"] is True, "ход медленнее — до сброса хватит")
    judge(measured((3000, 30), (600, 40))["прогноз"] is None, "замеры меньше чем за час — прогноза нет")
    judge(measured((5 * HOUR, 39), (600, 40))["прогноз"] is None, "прибавился один процент — округление, а не ход")
    judge(measured((9 * HOUR, 30), (3 * HOUR, 40))["прогноз"] is None, "последний замер старый — прогноза нет")
    judge(measured((5 * HOUR, 30), (600, 40), reset_at=reset - DAY)["прогноз"] is None, "замеры другого аккаунта в счёт не идут")
    judge("akkaunt" not in json.dumps(ask(stand, window="day"), ensure_ascii=False), "имени аккаунта в ответе нет")
    fuel(stand)
    judge(ask(stand, window="day")["лимит"] is None, "лимит неизвестен — не показан")
    judge(spend.rows != [], "расход при этом на месте")


@case("секреты")
def secrets(stand: Stand) -> None:
    spend = Spend(stand)
    write(stand.root / "проект/dev-map.yaml", f"tasks:\n  - id: hr.sec\n    title: \"Карточка {MAIL} {PLACE}\"\n")
    spend.helper("a1", f"проверить {KEY} и /etc/harness/secrets/bot.token на {PLACE} для {MAIL}", "hr.sec")
    spend.add(100, who="a1")
    spend.add(50, who="shift", model=f"claude-{KEY}")
    spend.roll()
    first = ask(stand, window="hour")
    texts = [first, *(ask(stand, window="hour", by=by) for by in ("task", "model")), ask(stand, window="hour", row=first["таблица"]["строки"][0]["id"])]
    text = json.dumps(texts, ensure_ascii=False)
    judge("проверить" in text.lower() and "Карточка" in text, "названия на месте")
    leaked = [word for word in (KEY, MAIL, PLACE, "/etc/", "agent:", "hr.sec", "\"a1\"", "S1") if word in text]
    judge(not leaked, f"ни ключа, ни почты, ни адреса, ни пути, ни внутренних имён: {leaked}")


@case("нет")
def nothing(stand: Stand) -> None:
    Spend(stand)
    code, body = stand.data("/tokens")
    judge(code == 503 and "ещё не собран" in body["нет данных"], f"свода нет: {code} {body['нет данных']}")
    judge("tokens" not in token_spend.overview.collect(True)["управление"], "и раздела нет")
    write(stand.logs / token_totals.NAME, "битый")
    code, body = stand.data("/tokens")
    judge(code == 503 and bool(body.get("нет данных")), f"свод битый: {code} {body.get('нет данных')}")
    write(stand.logs / token_totals.NAME, {**token_totals._empty(), "taken": 1e300})
    code, body = stand.data("/tokens")
    judge(code == 503 and bool(body.get("нет данных")), f"время в своде невозможное: {code} {body.get('нет данных')}")
    old = Spend(stand, time.time() - 3 * HOUR)
    old.add(60)
    old.roll()
    body = ask(stand, window="hour")
    judge(body["устарел"] is True and body["итог"]["ответов"] == 1, "сборщик стоит три часа — сказано, час показан тот, что собран")
    fresh = Spend(stand)
    fresh.add(60)
    fresh.roll()
    body = ask(stand, window="week")
    judge(body["устарел"] is False and body["прежде"] is None, "прошлого отрезка в журнале нет — сравнивать не с чем, а не «выросло вдвое»")


@case("цена")
def price(stand: Stand) -> None:
    now = time.time()
    hours, who = {}, {"shift": {"last": now}}
    for k in range(3000):
        who[f"agent:x{k}"] = {"last": now, "name": f"Работа номер {k}", "card": f"hr.c{k % 300}", "known": True}
        for shift in range(4):
            hour = str(token_totals.hour_start(now - (k % 1400 + shift) * HOUR))
            hours.setdefault(hour, {}).setdefault(f"agent:x{k}", {})["claude-opus-5-6"] = [1, 2, 3, 4, 5, 600]
    write(stand.logs / token_totals.NAME, {**token_totals._empty(), "taken": round(now), "hours": hours, "who": who, "cards": {f"hr.c{k}": f"Карточка {k}" for k in range(300)}})
    size = (stand.logs / token_totals.NAME).stat().st_size
    spent = []
    for by in ("process", "task", "process", "model", "process"):
        started = time.perf_counter()
        stand.data(f"/tokens?window=month&by={by}")
        spent.append(time.perf_counter() - started)
    judge(max(spent) < 0.3, f"ответ за 30 дней: {', '.join(f'{one * 1000:.0f}' for one in spent)} мс, свод {size / 1e6:.1f} МБ")


@case("поля")
def fields_read(stand: Stand) -> None:
    month_of_work(stand)
    now = time.time()
    write(stand.logs / "account-usage.log", "".join(f"{dt.datetime.fromtimestamp(now - ago).isoformat(timespec='seconds')} x: {{'seven_day': [{used}, {round(now + 60 * HOUR)}]}}\n" for ago, used in ((5 * HOUR, 30), (600, 40))))
    fuel(stand, доля=40, окно="7 дн", сброс=dt.datetime.fromtimestamp(round(now + 60 * HOUR)).astimezone().isoformat())
    few = token_spend.ROWS
    token_spend.ROWS = 4
    spend = ask(stand, window="week")
    token_spend.ROWS = few
    answers = {"spend": spend, "row": ask(stand, window="week", row=spend["таблица"]["строки"][0]["id"])}
    seen = {name: field_paths(body) for name, body in answers.items()}
    if os.environ.get("VIEW_DATA_SHOTS"):
        for name, body in {**answers, "hour": ask(stand, window="hour"), "task": ask(stand, window="day", by="task")}.items():
            write(Path(os.environ["VIEW_DATA_SHOTS"]) / f"{name}.json", body)
    wanted = [line.split(maxsplit=1) for line in FIELDS.read_text(encoding="utf-8").splitlines() if line and not line.startswith("#")]
    judge({name for name, _ in wanted} == set(seen), f"вид читает поля обоих ответов: {len(wanted)}")
    lost = [f"{name} {path}" for name, path in wanted if path not in seen.get(name, ())]
    judge(not lost, f"каждое поле, которое читает вид, служба отдаёт: {lost[:12]}")


def main() -> int:
    chosen = [sys.argv[sys.argv.index("--случай") + 1]] if "--случай" in sys.argv else list(CASES)
    if set(chosen) - set(CASES):
        print(f"нет случая {chosen}; есть: {', '.join(CASES)}")
        return 2
    with tempfile.TemporaryDirectory() as tmp:
        stand = Stand(Path(tmp))
        stand.serve()
        for name in chosen:
            stand.server.ЧАСТОТА_ЧТЕНИЯ.следы.clear()
            stand.server.OWN_RATES["/tokens"][0].следы.clear()
            try:
                CASES[name](stand)
            except Exception as error:          # noqa: BLE001 — сбой случая виден строкой и остальных не роняет
                judge(False, f"случай «{name}» оборвался: {type(error).__name__}: {error}")
    print(f"ТОКЕНЫ: путей {base.total}, неудач {base.failures}")
    return 1 if base.failures else 0


if __name__ == "__main__":
    sys.exit(main())
