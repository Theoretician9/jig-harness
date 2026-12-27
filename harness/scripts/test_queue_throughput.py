#!/usr/bin/env python3
"""test_queue_throughput.py — замер пропускной способности очереди слияния (П5 разбора выкатов 12.12).

Стенд — свой временный каталог журналов с синтетическими строками merge-queue.jsonl,
release-train.jsonl и heavy-slots.jsonl. Интервалы заданы руками, часы известны заранее:

  01.12, пачка А (2 ветки): заявка подана 10:00 (имя заявки), вторая — 10:20; взята 10:30
    (ожидание головы 1800 с), итоги 11:30 — «слито» и отказ ворот. Занят 1 ч, ворота 0,5 ч,
    отказы 0,5 ч (половина пачки), простой 10:00–10:30 = 0,5 ч.
  01.12, пачка Б (1 ветка — отказанная из А, повторная подача): подана 11:45, взята 12:00, слито
    12:30. Занят 0,5 ч, простой 11:45–12:00 = 0,25 ч.
  Метка выпуска: шаг поезда 12:15, «всего» 1800 с → 11:45–12:15 = 0,5 ч; вся при живой очереди;
    простой при метке 0,25 ч.
  Слиятель ждал место пула: 11:00–11:10 = 1/6 ч; чужое ожидание места не считается.
  02.12 23:30 → 03.12 00:30 — пачка через полночь: по 0,5 ч занятости на каждые сутки.

Пустой журнал — явное сообщение и код не 0, а не таблица нулей.

Числа за сутки (вызов без --часы) — второй стенд, day_stand: 08.12 до первой записи прогона,
10.12 с повторной подачей, отказами всех родов и битыми строками, пустые 11.12, 12.12 со скрытыми
именами, пустым слиянием и строкой в UTC; карта — своё хранилище git с коммитами, у которых заданы
даты. Процесс замера идёт в чужом поясе: сутки обязаны считаться по поясу журнала.
"""
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "queue-throughput.py"
FAILS: list[str] = []
CHECKED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global CHECKED
    CHECKED += 1
    print(f"  {'ок   ' if ok else 'ПЛОХО'} {name}" + ("" if ok else f" — {detail}"))
    if not ok:
        FAILS.append(name)


def ts(text: str) -> str:
    return f"2026-{text}:00+05:00"


def ns(text: str) -> int:
    return int(datetime.fromisoformat(ts(text)).timestamp() * 1e9)


def mq_row(event: str, at: str, branch: str, pack: dict, wait: float | None, gates=0.0, sel=0.0) -> dict:
    data = {"ветка": branch, "ожидание_с": wait, "ворота_с": gates, "выбор_с": sel,
            "тяжёлых_с": sel, "повторы_с": 0.0, "повторов": 0, "пачка": pack}
    if event != "mq.возврат":
        data["итог"] = event.removeprefix("mq.")
    return {"v": 1, "ts": ts(at), "src": "scripts/merge-queue.py", "event": event,
            "outcome": "ok" if event == "mq.слито" else "error", "data": data}


def write_jsonl(path: Path, rows: list) -> None:
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def stand(folder: Path) -> None:
    pack_a = {"id": f"{ns('12-01T10:00')}-111", "ветки": ["ветка-1", "ветка-2"], "прогонов": 1}
    pack_b = {"id": f"{ns('12-01T11:45')}-222", "ветки": ["ветка-2"], "прогонов": 1}
    pack_c = {"id": f"{ns('12-02T23:00')}-333", "ветки": ["ветка-3"], "прогонов": 1}
    write_jsonl(folder / "merge-queue.jsonl", [
        # строка без пачки (отказ подачи) в счёт пачек не идёт
        {"v": 1, "ts": ts("11-30T09:00"), "src": "scripts/merge-queue.py", "event": "mq.грязное-дерево",
         "outcome": "error", "data": {"ветка": "x", "ожидание_с": 0, "итог": "грязное-дерево"}},
        mq_row("mq.слито", "12-01T11:30", "ветка-1", pack_a, 1800, gates=600, sel=1200),
        mq_row("mq.ворота", "12-01T11:30", "ветка-2", pack_a, 600, gates=600, sel=1200),
        mq_row("mq.слито", "12-01T12:30", "ветка-2", pack_b, 900, gates=300, sel=900),
        mq_row("mq.слито", "12-03T00:30", "ветка-3", pack_c, 1800, gates=1200, sel=2400),
    ])
    write_jsonl(folder / "release-train.jsonl", [
        {"v": 1, "ts": ts("12-01T12:00"), "src": "scripts/publish.sh", "event": "train.step", "outcome": "ok",
         "data": {"состояние": "ворота зелёные", "секунды": {"всего": 900}, "журнал_ворот": "g1"}},
        {"v": 1, "ts": ts("12-01T12:15"), "src": "scripts/publish.sh", "event": "train.step", "outcome": "ok",
         "data": {"состояние": "выпущен", "секунды": {"всего": 1800}, "журнал_ворот": "g1"}},
        # отказ чек-листа: метку не брал
        {"v": 1, "ts": ts("12-01T16:00"), "src": "scripts/publish.sh", "event": "train.step", "outcome": "refused",
         "data": {"состояние": "чек-лист", "секунды": {"всего": 0}, "журнал_ворот": ""}},
    ])
    write_jsonl(folder / "heavy-slots.jsonl", [
        {"v": 1, "ts": ts("12-01T11:10"), "src": "scripts/heavy-slot.sh", "event": "heavy.slot-wait", "outcome": "ok",
         "data": {"секунд": "600", "команда": 'bash -c rc=0; : > "$0"\nif [ -n "$1" ]; then b', "мест": "4"}},
        {"v": 1, "ts": ts("12-01T11:10"), "src": "scripts/heavy-slot.sh", "event": "heavy.slot-wait", "outcome": "ok",
         "data": {"секунд": "3000", "команда": "bash /var/www/x/scripts/pre-commit-gate.sh ", "мест": "4"}},
    ])


def prefix_row(at: str, pack: str, branches: list, ok: bool) -> dict:
    return {"v": 1, "ts": ts(at), "event": "mq.префикс", "outcome": "ok" if ok else "error",
            "data": {"пачка": pack, "ветки": branches, "итог": "зелёный" if ok else "красный"}}


def refused_row(event: str, at: str, branch: str, **fields) -> dict:
    """Отказ подачи: строка без пачки."""
    return {"v": 1, "ts": ts(at), "event": event, "outcome": "error",
            "data": {"ветка": branch, "ожидание_с": 0.0, "итог": event.removeprefix("mq."), **fields}}


def pack_of(name: str, *branches: str, runs: int = 0) -> dict:
    return {"id": name, "ветки": list(branches), "прогонов": runs}


def merged_row(at: str, branch: str, wait: float, files: int = 3) -> dict:
    row = mq_row("mq.слито", at, branch, pack_of(f"p-{at}", branch), wait)
    row["data"]["файлов"] = files
    return row


def train_step(at: str, state: str, tag: str) -> dict:
    return {"v": 1, "ts": ts(at), "event": "train.step", "outcome": "ok",
            "data": {"состояние": state, "тег": tag, "секунды": {"всего": 60}}}


def day_stand(folder: Path) -> None:
    precheck = {"причина": "предпроверка", "без_ворот": True}
    red = mq_row("mq.ворота", "12-10T10:00", "в2", pack_of("p2", "в2", "в3", runs=2), 300)
    red["data"]["красные"] = ["устройство"]
    in_utc = mq_row("mq.слито", "12-12T00:30", "в5", pack_of("p5", "в5"), 30)
    in_utc["ts"] = "2026-12-11T19:30:00+00:00"
    returned = mq_row("mq.возврат", "12-10T10:06", "в4", pack_of("p7", "в2", "в4", runs=1), None)
    returned["outcome"] = "skipped"
    last_second = mq_row("mq.слито", "12-10T23:59", "в2", pack_of("p6", "в2", runs=1), 6000)     # судима, но без mq.префикс
    last_second["ts"] = "2026-12-10T23:59:59+05:00"
    write_jsonl(folder / "merge-queue.jsonl", [
        merged_row("12-08T12:00", "в0", 60),
        merged_row("12-09T23:59", "в0", 9000),
        prefix_row("12-09T23:58", "p1", ["в1"], True),                     # судима вчера, слита сегодня
        mq_row("mq.слито", "12-10T00:00", "в1", pack_of("p1", "в1", runs=1), 60),
        refused_row("mq.ворота", "12-10T09:00", "в2", **precheck,
                    предпроверка=[{"класс": "мутации стоят"}, {"класс": "мутации стоят"}, {"класс": "пайплайн"}]),
        refused_row("mq.конфликт", "12-10T09:30", "в2", **precheck, предпроверка=[{"класс": "конфликт с master"}]),
        prefix_row("12-10T09:50", "p2", ["в3", "в2"], False),
        prefix_row("12-10T09:55", "p2", ["в3"], True),
        mq_row("mq.слито", "12-10T10:00", "в3", pack_of("p2", "в2", "в3", runs=2), 120),
        red,
        # Голова p7 выпала конфликтом: прогон записан под именем следующей заявки, пачка та же.
        prefix_row("12-10T10:04", "p7-хвост", ["в4"], True),
        mq_row("mq.конфликт", "12-10T10:05", "в2", pack_of("p7", "в2", "в4", runs=1), 10),
        returned,
        prefix_row("12-10T10:50", "p4", ["в2"], True),
        mq_row("mq.слито", "12-10T11:00", "в2", pack_of("p4", "в2", runs=1), 600),
        refused_row("mq.грязное-дерево", "12-10T12:00", "в4"),
        last_second,
        in_utc,
        merged_row("12-12T01:00", "<СКРЫТО>", 60), merged_row("12-12T02:00", "<СКРЫТО>", 60),
        merged_row("12-12T03:00", "в6", 90), merged_row("12-12T04:00", "в7", 120),
        merged_row("12-12T05:00", "в8", 150), merged_row("12-12T06:00", "в9", 6000),
        merged_row("12-12T07:00", "в6", 9999, files=0),
    ])
    with (folder / "merge-queue.jsonl").open("a", encoding="utf-8") as out:
        out.write('{"v": 1, "ts": "2026-12-10T1\n')                       # оборванная запись
        out.write('{"ts": "не время", "event": "mq.слито", "data": {}}\n')
        out.write('{"ts": "2026-12-10T13:00:00+05:00", "event": "mq.слито", "data": null}\n')
    write_jsonl(folder / "release-train.jsonl", [
        train_step("12-10T01:00", "ворота зелёные", ""), train_step("12-10T02:00", "выпущен", "v1"),
        train_step("12-10T05:00", "красный выбор", ""), train_step("12-10T06:00", "выпущен", "v2"),
        {**train_step("12-10T06:01", "выпущен", "v2"), "event": "train.day"},
        {"ts": ts("11-17T06:05"), "состояние": "отказ", "код": 1}])        # старый вид, не порча
    with (folder / "release-train.jsonl").open("a", encoding="utf-8") as out:
        out.write('{"v": 1, "ts": "2026-12-1\n')


def map_repo(folder: Path) -> Path:
    """Хранилище с картой: за 10.12 закрыты а, б (и уехала в архив) и тревога т; в закрыта раньше,
    д закрыта и вновь открыта тем же днём; 12.12 закрыта г."""
    repo = folder / "проект"
    (repo / "docs").mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")

    def git(*args: str, at: str = "12-09T12:00") -> None:
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                       env={**env, "GIT_AUTHOR_DATE": ts(at), "GIT_COMMITTER_DATE": ts(at)})

    def cards_text(states: dict) -> str:
        return "tasks:\n" + "".join(
            f"  - id: {name}\n    status: {state}\n    проверка:\n      status: plan\n"
            + ("    завёл: scripts/alert-task.py\n" if name == "т" else "") for name, state in states.items())

    def commit(at: str, live: dict, archived: dict) -> None:
        (repo / "dev-map.yaml").write_text(cards_text(live), encoding="utf-8")
        (repo / "docs/dev-map-archive.yaml").write_text(cards_text(archived), encoding="utf-8")
        git("add", "-A")
        git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "карта", at=at)

    git("init", "-q", "-b", "master")
    commit("12-09T12:00", {"а": "plan", "б": "wip", "в": "test", "г": "plan", "д": "wip"}, {})
    commit("12-10T12:00", {"а": "test", "б": "принято", "в": "принято", "г": "plan", "д": "test", "т": "принято"}, {})
    commit("12-10T23:00", {"а": "test", "в": "принято", "г": "plan", "д": "wip", "т": "принято"}, {"б": "принято"})
    # Коммит ветки датирован 11.12, на master он с 12.12: закрытие — за 12.12.
    git("checkout", "-qb", "ветка")
    commit("12-11T10:00", {"а": "test", "в": "принято", "г": "done", "д": "wip", "т": "принято"}, {"б": "принято"})
    git("checkout", "-q", "master")
    git("-c", "user.name=t", "-c", "user.email=t@t", "merge", "-q", "--no-ff", "-m", "слияние", "ветка", at="12-12T10:00")
    return repo


def run(folder: Path, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPT), "--журналы", str(folder), *extra],
                          capture_output=True, text=True, timeout=60, env={**os.environ, "TZ": "America/New_York"})


def near(got, want: float) -> bool:
    return isinstance(got, (int, float)) and abs(got - want) < 0.01


def case_known_hours(tmp: Path) -> None:
    print("известные интервалы → известные часы")
    stand(tmp)
    proc = run(tmp, "--часы", "--json")
    check("код 0", proc.returncode == 0, proc.stderr[-400:])
    try:
        days = json.loads(proc.stdout)["дни"]
    except (ValueError, KeyError) as error:
        check("--json разбирается", False, f"{error}: {proc.stdout[:300]}")
        return
    check("сутки — ровно 01.12, 02.12, 03.12", sorted(days) == ["2026-12-01", "2026-12-02", "2026-12-03"],
          str(sorted(days)))
    d1 = days.get("2026-12-01", {})
    want = {"занят_ч": 1.5, "ворота_ч": 0.5 + 0.3333, "простой_ч": 0.75, "метка_ч": 0.5,
            "метка_при_очереди_ч": 0.5, "простой_при_метке_ч": 0.25, "место_ч": 0.1667,
            "отказы_ч": 0.5, "пачек": 2, "заявок": 3, "отказов": 1, "повторно_поданы": 1,
            "ширина": 1.5, "ожидание_медиана_ч": 0.375}
    for key, value in want.items():
        check(f"01.12 {key} = {value}", near(d1.get(key), value), f"получено {d1.get(key)!r}")
    for day in ("2026-12-02", "2026-12-03"):
        check(f"{day[5:]} занят 0,5 ч (пачка через полночь)", near(days.get(day, {}).get("занят_ч"), 0.5),
              f"получено {days.get(day, {}).get('занят_ч')!r}")
    text = run(tmp, "--часы")
    check("таблица без --json: строка 2026-12-01", text.returncode == 0 and "2026-12-01" in text.stdout,
          text.stdout[:300] + text.stderr[-300:])


def case_empty(tmp: Path) -> None:
    print("пустой журнал → явное сообщение")
    (tmp / "merge-queue.jsonl").write_text("", encoding="utf-8")
    proc = run(tmp)
    out = proc.stdout + proc.stderr
    check("код не 0", proc.returncode != 0, f"код {proc.returncode}")
    check("сообщение «нет данных»", "нет данных" in out, out[:300])
    check("таблицы нулей нет", "0.0" not in out and "занят" not in out, out[:300])


def case_missing(tmp: Path) -> None:
    print("журнала нет → явное сообщение")
    proc = run(tmp)
    out = proc.stdout + proc.stderr
    check("код не 0", proc.returncode != 0, f"код {proc.returncode}")
    check("сообщение называет журнал", "merge-queue.jsonl" in out, out[:300])


def day_report(tmp: Path, *extra: str) -> dict:
    proc = run(tmp, *extra, "--json")
    check("числа за сутки: код 0", proc.returncode == 0, proc.stderr[-400:])
    try:
        return json.loads(proc.stdout)
    except ValueError as error:
        check("--json разбирается", False, f"{error}: {proc.stdout[:300]}")
        return {}


def case_day_numbers(tmp: Path) -> None:
    print("числа за сутки: известный журнал → известные числа")
    day_stand(tmp)
    repo = map_repo(tmp)
    before = {p: p.read_bytes() for p in tmp.glob("*.jsonl")}
    report = day_report(tmp, "--день", "2026-12-12", "--дней", "3", "--проект", str(repo))
    days = report.get("дни", {})
    check("трое суток, пустые названы", list(days) == ["2026-12-10", "2026-12-11", "2026-12-12"], str(list(days)))
    want = {
        "слито": 4, "слито_пустых": 0, "слито_разных_веток": 3, "закрыто_карточек": 2, "закрыто_тревог": 1,
        "отказы_предпроверки": 2, "предпроверка_по_классам": {"мутации стоят": 1, "пайплайн": 1, "конфликт с master": 1},
        "отказы_подачи": {"грязное-дерево": 1},
        "возвраты_очереди": 2, "возвраты_по_причинам": {"ворота": 1, "конфликт": 1},
        "красные_проверки": {"устройство": 1}, "снова_в_очередь": 1,
        "ожидание_медиана_мин": 6.0, "ожидание_p90_мин": 100.0,
        "пачек": 4, "пачек_больше_одной": 1, "доля_больше_одной": 0.25, "выпусков": 2}
    for key, value in want.items():
        got = days.get("2026-12-10", {}).get(key)
        check(f"10.12 {key} = {value}", got == value, f"получено {got!r}")
    empty = days.get("2026-12-11", {})
    check("пустые сутки: слито, возвратов, карточек, выпусков — 0",
          [empty.get(k) for k in ("слито", "возвраты_очереди", "закрыто_карточек", "выпусков")] == [0, 0, 0, 0], str(empty))
    check("пустые сутки: ожидания и доли нет, а не 0",
          "ожидание_медиана_мин" in empty and empty["ожидание_медиана_мин"] is None and empty["доля_больше_одной"] is None,
          str(empty))
    last = days.get("2026-12-12", {})
    check("граница суток: строка в UTC легла на местные 12.12", last.get("слито") == 7, str(last))
    check("12.12: слияние без файлов — отдельно, в слитые и ожидание не идёт",
          last.get("слито_пустых") == 1 and last.get("ожидание_медиана_мин") == 1.5, str(last))
    check("12.12: скрытые имена — разные ветки", last.get("слито_разных_веток") == 7, str(last))
    check("12.12: p90 — не максимум", last.get("ожидание_p90_мин") == 2.5, str(last))
    check("12.12 закрыта одна карточка", last.get("закрыто_карточек") == 1, str(last))
    check("битые строки обоих журналов: 4, старый вид не в счёт", report.get("битых_строк") == 4,
          repr(report.get("битых_строк")))
    check("прошлые сутки закончены", [row.get("закончены") for row in days.values()] == [True] * 3, str(days)[:200])
    check("журналы не тронуты", before == {p: p.read_bytes() for p in tmp.glob("*.jsonl")})
    text = run(tmp, "--день", "2026-12-10", "--проект", str(repo)).stdout
    check("текст: сутки, причина возврата и битые строки", all(s in text for s in (
        "2026-12-10", "конфликт 1", "устройство 1", "битых строк 4")), text[:600])
    early = day_report(tmp, "--день", "2026-12-08", "--проект", str(repo)).get("дни", {}).get("2026-12-08", {})
    check("08.12: прогоны ещё не писались — пачек null", "пачек" in early and early["пачек"] is None, str(early))
    text = run(tmp, "--день", "2026-12-10", "--дней", "2", "--проект", str(repo)).stdout
    total = next((line for line in text.splitlines() if line.startswith("всего")), "")
    check("всего: карточки с пропуском в одних из суток — «—», не часть суммы", total.count("—") == 2, text[:900])


def case_no_map(tmp: Path) -> None:
    print("карты нет → карточки не посчитаны, а не ноль")
    day_stand(tmp)
    (tmp / "release-train.jsonl").unlink()
    report = day_report(tmp, "--день", "2026-12-10", "--проект", str(tmp))
    row = report.get("дни", {}).get("2026-12-10", {})
    check("закрыто_карточек — null", "закрыто_карточек" in row and row["закрыто_карточек"] is None, str(row))
    check("журнала поезда нет — выпусков null", "выпусков" in row and row["выпусков"] is None, str(row))
    check("слияния посчитаны", row.get("слито") == 4, str(row))


def case_before_journal(tmp: Path) -> None:
    print("сутки раньше журнала → отказ, а не нули")
    day_stand(tmp)
    proc = run(tmp, "--день", "2026-12-01", "--проект", str(tmp))
    check("код 1 и «нет данных»", proc.returncode == 1 and "нет данных" in proc.stdout, proc.stdout + proc.stderr[-300:])


def case_unfinished(tmp: Path) -> None:
    print("сегодня — помечено, будущее — отказ")
    now = datetime.now().astimezone()
    rows = [merged_row("12-10T10:00", f"в{n}", 60) for n in range(2)]
    rows[0]["ts"], rows[1]["ts"] = (now - timedelta(days=2)).isoformat(), now.isoformat()
    write_jsonl(tmp / "merge-queue.jsonl", rows)
    days = day_report(tmp, "--дней", "2", "--проект", str(tmp)).get("дни", {})
    check("--json: вчера закончено, сегодня нет", [r.get("закончены") for r in days.values()] == [True, False], str(days)[:300])
    text = run(tmp, "--дней", "2", "--проект", str(tmp)).stdout
    check("текст: помечены только сегодняшние", text.count("не закончены") == 1 and f"{max(days, default='?')}*" in text, text[:600])
    tomorrow = (now + timedelta(days=1)).date().isoformat()
    proc = run(tmp, "--день", tomorrow, "--дней", "2", "--проект", str(tmp))
    check("завтра: код 1 и причина", proc.returncode == 1 and "не наступили" in proc.stdout,
          proc.stdout[:200] + proc.stderr[-200:])


def places_stand(folder: Path) -> None:
    """20.12: runner занят 01:00–13:00; ждут здесь 12:30–14:00 (может ехать) и 20:00–21:00 (не может)."""
    def row(event: str, at: str, **data) -> dict:
        return {"v": 1, "ts": ts(at), "event": event, "outcome": "ok", "data": data}

    write_jsonl(folder / "heavy-slots.jsonl", [
        row("heavy.slot-wait", "12-20T14:00", секунд="5400", едет="1"),
        row("heavy.slot-place", "12-20T14:00", где="runner", причина=""),
        row("heavy.slot-wait", "12-20T21:00", секунд="3600", едет="0"),
        row("heavy.slot-wait", "12-20T02:00", секунд="60", едет="1", где="runner"),
        row("heavy.slot-place", "12-20T21:00", где="3", причина="путь вне дерева: /tmp/x"),
        row("heavy.slot-place", "12-20T22:00", где="1", причина="", вне_очереди="выпуск стоит"),
        row("heavy.slot-place", "12-20T22:10", где="runner", причина="", вне_очереди="ждёт владелец"),
        row("heavy.slot-place", "12-21T01:00", где="runner", причина="")])
    # Соседи — 10:00–13:00: второе задание рядом с длинным.
    write_jsonl(folder / "runner.jsonl", [
        row("runner.start", "12-20T01:00", id="а"), row("runner.start", "12-20T10:00", id="б"),
        row("runner.end", "12-20T13:00", id="б"), row("runner.end", "12-20T13:00", id="а"),
        *(row("runner.place", f"12-20T1{hour}:00", кто="проба", ждал_с=wait)
          for hour, wait in ((0, 2), (1, 600), (2, 1800), (3, 5400))),
        {**row("runner.place", "12-20T14:00", кто="проба", ждал_с=600), "outcome": "skipped"},
        row("runner.place", "12-20T14:00", кто="ворота", ждал_с=60),
        # Первая — та же проба, что уехала из пула; вторая — прямой вызов клиента.
        *(row("runner.place", f"12-20T22:1{minute}", кто="проба", ждал_с=1, вне_очереди="ждёт владелец") for minute in (1, 2)),
        row("runner.place", "12-21T14:00", кто="ворота", ждал_с=6000)])
    (folder / "runner").mkdir()
    write_jsonl(folder / "runner" / "gates-timing.jsonl", [
        *(row("gate.check", f"12-20T0{hour}:00", name="п", secs=100) for hour in (3, 4, 5)),
        *(row("gate.check", f"12-20T1{hour}:30", name="п", secs=300) for hour in (0, 1, 2)),
        row("gate.check", "12-20T12:00", name="п", secs=300), row("gate.check", "12-20T12:10", name="редкая", secs=900)])


def case_places(tmp: Path) -> None:
    print("места: пусто там, пока ждут здесь")
    places_stand(tmp)
    proc = run(tmp, "--места", "--день", "2026-12-20", "--json")
    day = json.loads(proc.stdout or "{}").get("2026-12-20", {})
    want = {"закончены": True, "ожиданий": 2, "ожидание_ч": 2.5, "runner_пуст_%": 50, "пуст_пока_ждут_ч": 2.0,
            "пуст_пока_ждёт_едущая_ч": 1.0, "ожидание_медиана_мин": 75.0, "ожидание_максимум_мин": 90.0,
            "там_пробы": {"ожиданий": 4, "ожидание_ч": 2.33, "медиана_мин": 20.0, "максимум_мин": 90.0, "не_дождались": 1},
            "там_ворота": {"ожиданий": 1, "ожидание_ч": 0.02, "медиана_мин": 1.0, "максимум_мин": 1.0, "не_дождались": 0}, "уехало": 2, "осталось": 2, "вне_очереди": {"ждёт владелец": 2, "выпуск стоит": 1},
            "причины": {"путь вне дерева": 1, "место здесь нашлось раньше": 1}, "ворота_дольше_раз": 3.0}
    for key, value in want.items():
        check(f"места: {key} = {value}", day.get(key) == value, f"получено {day.get(key)!r} {proc.stderr[-200:]}")
    text = run(tmp, "--места", "--день", "2026-12-20")
    check("места: печать словами", text.returncode == 0 and "причины: путь вне дерева 1" in text.stdout
          and "там_пробы: ожиданий 4" in text.stdout and "вне_очереди: ждёт владелец 2, выпуск стоит 1" in text.stdout, text.stdout[:400])
    check("места: без журнала — «нет данных»", "нет данных" in run(tmp / "runner", "--места").stdout, "")


def main() -> int:
    for case in (case_known_hours, case_empty, case_missing, case_day_numbers, case_no_map, case_before_journal,
                 case_unfinished, case_places):
        with tempfile.TemporaryDirectory(prefix="qt-") as tmp:
            case(Path(tmp))
    print(f"проверено {CHECKED}, упало {len(FAILS)}")
    return 1 if FAILS or CHECKED == 0 else 0


if __name__ == "__main__":
    sys.exit(main())
