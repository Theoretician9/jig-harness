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
"""
import json
import subprocess
import sys
import tempfile
from datetime import datetime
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


def run(folder: Path, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPT), "--журналы", str(folder), *extra],
                          capture_output=True, text=True, timeout=60)


def near(got, want: float) -> bool:
    return isinstance(got, (int, float)) and abs(got - want) < 0.01


def case_known_hours(tmp: Path) -> None:
    print("известные интервалы → известные часы")
    stand(tmp)
    proc = run(tmp, "--json")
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
    text = run(tmp)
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


def main() -> int:
    for case in (case_known_hours, case_empty, case_missing):
        with tempfile.TemporaryDirectory(prefix="qt-") as tmp:
            case(Path(tmp))
    print(f"проверено {CHECKED}, упало {len(FAILS)}")
    return 1 if FAILS or CHECKED == 0 else 0


if __name__ == "__main__":
    sys.exit(main())
