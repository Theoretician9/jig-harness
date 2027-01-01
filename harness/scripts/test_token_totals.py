#!/usr/bin/env python3
"""Почасовой свод расхода токенов и сборщик, который его пишет.

  суммы    — свод по часам и минутам равен прямому счёту по журналу, во всех четырёх видах токенов;
  дочитка  — второй проход берёт только новое, повтор ничего не меняет, переписанный журнал считается заново вместе с архивом;
  имена    — помощник назван записью о запуске, служба — журналом служб, карточка — своим названием, и из архива карты;
  срок     — старое уходит, минуты живут сутки;
  сутки    — отчёт за вчера, который уходит владельцу утром, полон и сходится со сводом;
  месяц    — проход, закрывающий последний день месяца, не уносит первые ответы нового месяца в прежний журнал;
  обрыв    — проход, оборванный посреди строки, и два прохода разом: ничего не пропало и не записано дважды;
  расписание — стоящую почасовую строку крона обновление переводит на пять минут;
  сборщик  — настоящий tokens-collector: ответ, который ещё пишется, ждёт следующего прохода и не теряет вывод.

Прогон:
    python3 scripts/test_token_totals.py [--случай <имя>]
"""
import datetime as dt
import fcntl
import gzip
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Двери TOKEN_TOTALS_LIB_DIR и HARNESS_TOKENS_COLLECTOR — живость пробы доказывается на копии кода.
sys.path.insert(0, str(HERE / "lib"))
sys.path.insert(0, os.environ.get("TOKEN_TOTALS_LIB_DIR") or str(HERE / "lib"))
import token_totals  # noqa: E402

COLLECTOR = Path(os.environ.get("HARNESS_TOKENS_COLLECTOR") or next(
    p for p in (HERE.parent / "harness/demons/tokens-collector.sh", HERE.parent / "demons/tokens-collector.sh") if p.exists()))
NOW = dt.datetime(2026, 12, 31, 16, 20, tzinfo=dt.timezone.utc).timestamp()
HOUR, DAY = 3600, 86400
KINDS = ("in", "out", "cache_w", "cache_r")
CASES = {}
total = failures = 0


def judge(ok: bool, text: str) -> None:
    global total, failures
    total += 1
    failures += 0 if ok else 1
    print(("ок  · " if ok else "ПЛОХО · ") + text)


def case(name: str):
    def keep(function):
        CASES[name] = function
        return function
    return keep


def stamp(at: float) -> str:
    return dt.datetime.fromtimestamp(at, dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def spent(at: float, numbers=(1, 20, 300, 4000), session="S1", model="claude-opus-5-6", **marks) -> dict:
    return {"ts": stamp(at), "session": session, "model": model, **dict(zip(KINDS, numbers)), "tools": 0, **marks}


class World:
    """Свои журналы, записи сессий и карта."""

    def __init__(self, root: Path):
        self.logs, self.sessions, self.project = root / "log", root / "sessions", root / "project"
        for folder in (self.logs, self.sessions, self.project / "docs"):
            folder.mkdir(parents=True)

    def add(self, name: str, *rows) -> None:
        with open(self.logs / name, "a", encoding="utf-8") as stream:
            stream.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)

    def helper(self, agent: str, call: str, description="", first="", **about) -> None:
        folder = self.sessions / "-project" / "S1" / "subagents"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"agent-{agent}.meta.json").write_text(json.dumps({"toolUseId": call, "description": description, "agentType": "harness-worker", **about}))
        (folder / f"agent-{agent}.jsonl").write_text(json.dumps({"timestamp": stamp(NOW), "message": {"content": first}}) + "\n")

    def roll(self, now=NOW) -> dict:
        token_totals.update(self.logs, self.sessions, self.project, now)
        return json.loads((self.logs / token_totals.NAME).read_text(encoding="utf-8"))


def launch(call: str, description: str, task="-", **data) -> dict:
    return {"ts": stamp(NOW), "event": "agent.launch", "outcome": "ok", "task": task, "session": "S1", "data": {"вызов": call, "описание": description, **data}}


def sums(buckets: dict, who=None) -> list:
    cells = [cell for people in buckets.values() for key, models in people.items() if who in (None, key) for cell in models.values()]
    return [sum(column) for column in zip(*cells)][:5]


def direct(rows: list) -> list:
    """Прямой счёт по журналу: четыре вида токенов и число ответов."""
    return [sum(row[kind] for row in rows) for kind in KINDS] + [len(rows)]


@case("суммы")
def direct_count(world: World) -> None:
    rows = [spent(NOW - k * 1700, (k, k * 7, k * 11, k * 1000), model=f"claude-opus-{k % 2}", **({"side": True, "agent": f"a{k % 3}"} if k % 4 else {})) for k in range(1, 60)]
    world.add("tokens-2026-12.jsonl", *rows)
    with open(world.logs / "tokens-2026-12.jsonl", "a") as stream:
        stream.write('{"ts": "битая\n')
    shot = world.roll()
    judge(sums(shot["hours"]) == direct(rows), f"по часам — как прямым счётом: {sums(shot['hours'])}")
    fresh = [row for row in rows if dt.datetime.fromisoformat(row["ts"].replace("Z", "+00:00")).timestamp() >= NOW - DAY]
    judge(sums({k: v for k, v in shot["minutes"].items() if int(k) >= NOW - DAY}) == direct(fresh), "за сутки по минутам — тоже")
    judge(sums(shot["hours"], "agent:a1") == direct([row for row in rows if row.get("agent") == "a1"]), "и у отдельного помощника")
    judge(oct((world.logs / token_totals.NAME).stat().st_mode)[-3:] == "644", "свод читает служба панели")


@case("дочитка")
def only_new(world: World) -> None:
    world.add("tokens-2026-12.jsonl", spent(NOW - 100), spent(NOW - 40))
    first = world.roll()
    judge(first["hours"][str(int(NOW // HOUR * HOUR))]["shift"]["claude-opus-5-6"][5] == 60, "между ответами минута — столько и работал")
    seen = []
    real = token_totals.append_reader.appended

    def watched(path, mark):
        got = real(path, mark)
        seen.append(len(got.lines))
        return got
    token_totals.append_reader.appended = watched
    again = world.roll()
    world.add("tokens-2026-12.jsonl", spent(NOW - 10))
    third = world.roll(NOW + 60)
    token_totals.append_reader.appended = real
    judge(sums(again["hours"]) == sums(first["hours"]), "повтор без нового ничего не прибавил")
    judge(sums(third["hours"])[4] == 3 and seen == [0, 1], f"прочитано только новое: {seen}")
    archive = world.logs / "archive"
    archive.mkdir()
    (archive / "tokens-2026-12-0001.jsonl.gz").write_bytes(gzip.compress((world.logs / "tokens-2026-12.jsonl").read_bytes()))
    (world.logs / "tokens-2026-12.jsonl").unlink()
    judge(sums(world.roll(NOW + 120)["hours"])[4] == 3, "журнал ушёл в архив — накопленное на месте")
    world.add("tokens-2026-12.jsonl", spent(NOW - 5))
    judge(sums(world.roll(NOW + 180)["hours"])[4] == 4, "месяц начат заново — посчитан вместе с архивом, не дважды")
    (world.logs / token_totals.NAME).write_text("битый")
    judge(sums(world.roll(NOW + 240)["hours"])[4] == 4, "битый свод собран заново")


@case("имена")
def names(world: World) -> None:
    (world.project / "dev-map.yaml").write_text("lines:\n  - id: line\n    tasks:\n      - id: hr.one\n        status: wip\n        title: \"Первая работа\"\n      - id: hr.two\n        title: >-\n          Вторая\n          работа\n")
    (world.project / "docs/dev-map-archive.yaml").write_text("tasks:\n      - id: hr.old\n        status: принято\n        title: Давняя работа\n")
    world.helper("a1", "c1")
    world.helper("a2", "c2")
    world.helper("a3", "c3", parentAgentId="a1")
    world.helper("a6", "c6")
    world.helper("a4", "c4", "из описания", "Часть: hr.old#2\nВид работы: код")
    world.add("вызовы-агентов.jsonl", launch("c1", "экран «Токены»", "hr.one"), launch("c2", "вторая", "hr.one/С1/hr.two."), launch("c3", "помощник помощника"), launch("c6", "по части", часть="Часть: hr.two/С2#1"))
    world.add("demon-spend.jsonl", {"event": "demon.start", "демон": "check-builder", "session_id": "D1", "когда": stamp(NOW)})
    (world.sessions / "-tmp-ask-model-1").mkdir()
    (world.sessions / "-tmp-ask-model-1" / "Q1.jsonl").write_text("{}\n")
    world.add("tokens-2026-12.jsonl", *(spent(NOW - 60, side=True, agent=f"a{k}") for k in range(1, 7)), *(spent(NOW - 60, session=s, headless=True) for s in ("D1", "Q1", "X1")))
    shot = world.roll()
    told = {key.partition(":")[2]: (one.get("name"), one.get("card")) for key, one in shot["who"].items() if key.startswith("agent:")}
    judge(told["a1"] == ("экран «Токены»", "hr.one") and told["a2"] == ("вторая", "hr.two") and told["a6"] == ("по части", "hr.two"), f"помощник назван записью о запуске, карточка — из неё, из пути или из части: {told}")
    judge(told["a3"] == ("помощник помощника", "hr.one"), "помощник без своей карточки работает по карточке того, кто его запустил")
    judge(told["a4"] == ("из описания", "hr.old"), "записи о запуске нет — названо по описанию и поручению")
    judge(told["a5"] == (None, None), "ничего не известно — имя не выдумано")
    judge(shot["cards"] == {"hr.one": "Первая работа", "hr.two": "Вторая работа", "hr.old": "Давняя работа"}, f"карточки названы, и из архива: {shot['cards']}")
    judge({"service:check-builder", "service:ask-the-model", "head:X1"} <= set(shot["who"]), f"служба названа, неизвестная ждёт: {sorted(shot['who'])}")
    judge("Вид работы" not in json.dumps(shot, ensure_ascii=False), "текста поручения в своде нет")
    world.add("demon-spend.jsonl", {"демон": "session-warden", "session_id": "X1", "когда": stamp(NOW)})
    shot = world.roll(NOW + 60)
    judge("service:session-warden" in shot["who"] and "head:X1" not in shot["who"] and sums(shot["hours"])[4] == 9, "имя пришло позже — расход перешёл к службе, сумма та же")


@case("срок")
def ages(world: World) -> None:
    world.add("tokens-2026-11.jsonl", spent(NOW - 40 * DAY))
    world.add("tokens-2026-12.jsonl", spent(NOW - 2 * DAY), spent(NOW - 60))
    world.add("merge-queue.jsonl", *({"ts": stamp(NOW - k * HOUR), "event": event} for k, event in ((30, "mq.слито"), (1, "mq.слито"), (1, "mq.слито"), (1, "mq.ворота"))))
    shot = world.roll()
    judge(sums(shot["hours"])[4] == 3 and sums(shot["minutes"])[4] == 1, "два месяца — по часам, минуты — только за сутки")
    judge(sum(shot["merges"].values()) == 3, "слитые ветки сосчитаны, и пачка с одним временем, остальное в очереди — нет")
    judge(sum(world.roll(NOW + 60)["merges"].values()) == 3, "и второй раз не прибавлены")
    (world.logs / "merge-queue.jsonl").write_text("")
    world.add("merge-queue.jsonl", {"ts": stamp(NOW - HOUR), "event": "mq.слито"}, {"ts": stamp(NOW), "event": "mq.слито"})
    judge(sum(world.roll(NOW + 120)["merges"].values()) == 4, "журнал очереди переписан — прежнее второй раз не сосчитано")
    late = world.roll(NOW + 40 * DAY)
    judge(sums(late["hours"])[4] == 2 and list(late["who"]) == ["shift"] and not late["minutes"], "старше двух месяцев — ушло")


def collector_of(world: World) -> tuple:
    """(проход настоящего сборщика, дописать ответ в запись сессии)."""
    root = world.logs.parent
    (root / "hb").mkdir()
    (root / "install.conf").write_text(f'AGENT_USER="no-such-user-totals"\nHEARTBEAT_DIR="{root / "hb"}"\nLOG_DIR="{world.logs}"\n')
    (root / "harness.conf").write_text("")
    env = {**os.environ, "HARNESS_INSTALL_CONF": str(root / "install.conf"), "HARNESS_CONF": str(root / "harness.conf"), "TOKENS_TRANSCRIPTS_DIR": str(world.sessions),
           "LOG_DIR": str(world.logs), "HEARTBEAT_DIR": str(root / "hb"), "AGENT_USER": "no-such-user-totals"}
    env.pop("PROJECT_DIR", None)
    env.pop("TOKENS_TODAY", None)
    session = world.sessions / "-project" / "S9.jsonl"
    session.parent.mkdir()

    def line(at, ident, out):
        with open(session, "a") as stream:
            stream.write(json.dumps({"type": "assistant", "timestamp": stamp(at), "requestId": f"r{ident}", "sessionId": "S9",
                                     "message": {"id": f"m{ident}", "model": "claude-opus-5-6", "usage": {"input_tokens": 1, "output_tokens": out}}}) + "\n")

    def run(rows=True, **extra):
        done = subprocess.run(["bash", str(COLLECTOR)], capture_output=True, text=True, env={**env, **extra}, timeout=120)
        if not rows:
            return done, []
        rows = [json.loads(row) for path in sorted(world.logs.glob("tokens-2*.jsonl")) for row in path.read_text().splitlines()]
        return done, sorted(row["out"] for row in rows)
    return run, line


@case("расписание")
def schedule(world: World) -> None:
    """Почасовая строка крона, которая стоит на машинах, с обновлением становится пятиминутной; своё время хозяина цело."""
    spec = importlib.util.spec_from_file_location("install_new", HERE / "install-new.py")
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    jobs = [job for job in installer.прочитать_данные()[0] if job["имя"] == "tokens-collector"]
    line = "{}    /p/scripts/run-background.sh tokens-collector -- /p/harness/demons/tokens-collector.sh      >>/l/tokens-collector.log 2>&1\n"
    moved = [installer.перевести_расписание(line.format(at), jobs, "/p").split("  ")[0] for at in ("10 * * * *", "7 3 * * *")]
    judge(moved == ["*/5 * * * *", "7 3 * * *"], f"почасовая строка переведена, своя — нет: {moved}")


@case("сборщик")
def collector(world: World) -> None:
    run, line = collector_of(world)
    session, now = world.sessions / "-project" / "S9.jsonl", time.time()
    line(now - 300, 1, 70)
    line(now - 1, 2, 5)
    done, outs = run()
    judge(done.returncode == 0 and outs == [70], f"ответ, который ещё пишется, ждёт: rc {done.returncode}, {outs} {done.stderr[-200:]}")
    line(now, 2, 900)
    judge(run()[1] == [70], "и на следующем проходе, пока он свежий")
    session.write_text(session.read_text().replace(stamp(now - 1), stamp(now - 200)).replace(stamp(now), stamp(now - 190)))
    outs = run()[1]
    judge(outs == [70, 900], f"дописан — взят целиком, а не первой строкой: {outs}")
    totals = world.logs / token_totals.NAME
    judge(sums(json.loads(totals.read_text())["hours"])[1] == 970, "и свод собран тем же проходом")
    totals.unlink()
    totals.mkdir()
    (world.logs / "tokens-daily.json").unlink()
    done, _ = run()
    judge(done.returncode != 0 and (world.logs / "tokens-daily.json").exists(), f"свод не записался — проход назван неудачным, прежняя сводка цела: rc {done.returncode}")


@case("обрыв")
def torn(world: World) -> None:
    """Проход оборвали посреди записи, два прохода пошли разом: ничего не пропало и не записано дважды."""
    run, line = collector_of(world)
    now = time.time()
    line(now - 300, 1, 70)
    month = world.logs / f"tokens-{dt.date.today():%Y-%m}.jsonl"
    month.write_text('{"ts": "2026-')
    run_rows = lambda: [json.loads(row)["out"] for row in month.read_text().splitlines() if row.endswith("}")]  # noqa: E731
    with open(world.logs / ".tokens-collector.lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        done = run(rows=False, TOKENS_LOCK_WAIT_S="1")[0]
        judge(done.returncode == 0 and run_rows() == [], f"пока идёт другой проход, этот не пишет: rc {done.returncode}, {run_rows()}")
    done = run(rows=False)[0]
    judge(done.returncode == 0 and run_rows() == [70], f"обрывок строки нового события не съел: {run_rows()} {done.stderr[-200:]}")
    judge(sums(json.loads((world.logs / token_totals.NAME).read_text())["hours"])[1] == 70, "и в своде оно есть")


@case("сутки")
def closing_day(world: World) -> None:
    """Вчерашний отчёт уходит владельцу утром: в нём все вчерашние ответы, и те, что пришли после последнего прохода дня."""
    run, line = collector_of(world)
    today = dt.datetime.fromtimestamp(time.time() - 120).replace(hour=0, minute=0, second=0, microsecond=0)
    yesterday = today - dt.timedelta(days=1)
    line(yesterday.timestamp() + 10 * HOUR, 1, 100)
    run(TOKENS_TODAY=yesterday.date().isoformat())
    line(today.timestamp() - 300, 2, 200)
    line(today.timestamp() + 1, 3, 400)
    done, outs = run()
    report = (world.logs / "tokens-daily.report.вчера").read_text()
    judge(done.returncode == 0 and yesterday.date().isoformat() in report.splitlines()[0], "отчёт за вчера отложен")
    judge("Шаги (обращения к модели)   2\n" in report and "  всего                     300\n" in report, f"в нём и ответ за пять минут до полуночи: {report.splitlines()[2]}")
    daily = json.loads((world.logs / "tokens-daily.json").read_text())
    judge((daily["дата"], daily["ответов всего"], outs) == (today.date().isoformat(), 400, [100, 200, 400]), f"сегодня — только сегодняшнее, ничего не посчитано дважды: {daily['ответов всего']}")
    shot = json.loads((world.logs / token_totals.NAME).read_text())
    judge(sums({k: v for k, v in shot["hours"].items() if int(k) < today.timestamp()})[1] == 300, "свод экрана за вчера — то же число")


@case("месяц")
def month_edge(world: World) -> None:
    """Сутки названы явно: стык месяцев есть в любой день прогона, а не только первого числа."""
    run, line = collector_of(world)
    first = dt.datetime(2026, 12, 1).astimezone()
    line(first.timestamp() - 300, 1, 200)
    line(first.timestamp() + 1, 2, 400)
    run(TOKENS_TODAY=(first - dt.timedelta(days=1)).date().isoformat())
    _, outs = run(TOKENS_TODAY=first.date().isoformat())
    daily = json.loads((world.logs / "tokens-daily.json").read_text())
    judge((daily["дата"], daily["ответов всего"], outs) == ("2026-12-01", 400, [200, 400]), f"первое число: сегодняшнее на месте, дважды не посчитано: {daily['ответов всего']}, {outs}")
    # Год сменился, а у двух ответов время битое: они остаются в журнале прохода, и сборщик на них не встаёт.
    session = world.sessions / "-project" / "S9.jsonl"
    new_year = dt.datetime(2027, 1, 1).astimezone()
    for number, (at, broken) in enumerate(((new_year.timestamp() + 1, None), (new_year.timestamp() + 2, "2031-05-01T00:00:00Z"),
                                           (new_year.timestamp() + 3, "2027/01/01")), 3):
        line(at, number, 1000 + number)
        if broken:
            session.write_text(session.read_text().replace(stamp(at), broken))
    done, _ = run(TOKENS_TODAY=(new_year - dt.timedelta(days=1)).date().isoformat(), rows=False)
    rows = {path.name: [json.loads(row)["out"] for row in path.read_text().splitlines()] for path in world.logs.glob("tokens-20*.jsonl")}
    judge((done.returncode, rows.get("tokens-2026-12.jsonl", [])[-2:], rows.get("tokens-2027-01.jsonl"), len(rows)) == (0, [1004, 1005], [1003], 3),
          f"новый год: январское — в январе, битое время — в журнале прохода: rc {done.returncode}, {rows} {done.stderr[-200:]}")


def main() -> int:
    chosen = [sys.argv[sys.argv.index("--случай") + 1]] if "--случай" in sys.argv else list(CASES)
    if set(chosen) - set(CASES):
        print(f"нет случая {chosen}; есть: {', '.join(CASES)}")
        return 2
    for name in chosen:
        with tempfile.TemporaryDirectory() as tmp:
            try:
                CASES[name](World(Path(tmp)))
            except Exception as error:          # noqa: BLE001 — сбой случая виден строкой и остальных не роняет
                judge(False, f"случай «{name}» оборвался: {type(error).__name__}: {error}")
    print(f"СВОД ТОКЕНОВ: путей {total}, неудач {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
