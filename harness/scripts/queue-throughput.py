#!/usr/bin/env python3
"""queue-throughput.py — пропускная способность очереди слияния по суткам (П5 разбора выкатов 12.12).

Только читает журналы и печатает в stdout. Источник часов слиятеля — интервал пачки по стене:
  начало — забор заявок: имя головы пачки (`пачка.id` = «<подано, нс>-<pid>») + её `ожидание_с`;
           голова — строка пачки с наибольшим ожиданием (все заявки пачки взяты одним забором);
  конец  — последняя строка итога пачки в merge-queue.jsonl.
Слиятель один (замок очереди — scripts/lib/queue_lock.py), поэтому начало не раньше конца прошлой пачки. Если
голова держалась (mq.держится: подачу переписали, имя осталось старым) или у пачки одни
возвраты (ожидания нет), начало — оценка снизу: конец минус ворота пачки.

Почему не счёт дежурного (merge-queue-duty.jsonl, run.end): слияние идёт в процессе подачи
(serve из await_result), дежурный cron сливает только сирот — его секунды не занятость.
Почему не сумма полей ворот по строкам: тяжёлых_с — часть выбор_с, повторы_с включает
последний круг, а стена пачки втрое больше ворот (перебазирование, деревья, слияние, пакет).

Колонки: занят — объединение интервалов пачек; ворота — ворота+выбор последнего круга и
повторы_с (не больше стены); место — слиятель ждал место пула (heavy-slots.jsonl, команда
очереди); простой — заявка ждёт, слиятель не занят; неясно — часть простоя перед пачками с
началом оценкой (там слиятель мог уже работать: верхняя граница занятости — занят + неясно); метка — метка выпуска (release-train.jsonl,
шаг поезда: [ts − секунды.всего, ts], ворота хода до его конца); отказы_ч — стена пачки по доле
отказанных строк; возвр_ч — так же по возвратам (пачку прервал выпуск или сбой, заявки
снова в очереди); повторно поданы — отказанная ветка подана снова (скрытые имена не сверить).

python3 scripts/queue-throughput.py [--журналы /var/log/harness] [--с 2026-11-28] [--json]
"""
import argparse
import json
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import config  # noqa: E402

HIDDEN = "<СКРЫТО>"
# Команда места очереди в slot_command merge-queue.py: метка «место» — первым делом.
MQ_SLOT_COMMANDS = ('bash -c : > "$0"', 'bash -c rc=0; : > "$0"')
NOT_REFUSAL = ("mq.слито", "mq.возврат")


def read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("{"):
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    return rows


def stamp(text: str) -> float:
    return datetime.fromisoformat(text).timestamp()


# ── интервалы ──────────────────────────────────────────────────────────────────

def union(spans: list) -> list:
    out = []
    for a, b in sorted(s for s in spans if s[1] > s[0]):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def intersect(left: list, right: list) -> list:
    out, i, j = [], 0, 0
    while i < len(left) and j < len(right):
        a, b = max(left[i][0], right[j][0]), min(left[i][1], right[j][1])
        if a < b:
            out.append([a, b])
        if left[i][1] < right[j][1]:
            i += 1
        else:
            j += 1
    return out


def subtract(left: list, right: list) -> list:
    out = []
    for a, b in left:
        for c, d in right:
            if d <= a or c >= b:
                continue
            if c > a:
                out.append([a, c])
            a = max(a, d)
            if a >= b:
                break
        if a < b:
            out.append([a, b])
    return out


def hours_by_day(spans: list, tz) -> dict:
    """Часы по местным суткам: интервал через полночь делится."""
    out = defaultdict(float)
    for a, b in spans:
        while a < b:
            day = datetime.fromtimestamp(a, tz).date()
            midnight = datetime.combine(day + timedelta(days=1), datetime.min.time(), tz).timestamp()
            out[day.isoformat()] += (min(b, midnight) - a) / 3600
            a = midnight
    return out


# ── пачки ──────────────────────────────────────────────────────────────────────

def group_packs(rows: list) -> list[list]:
    """Подряд идущие строки одной пачки. Один id бывает у нескольких пачек (голову вернули или
    держали — имя заявки прежнее): новая пачка, когда строк уже столько, сколько веток, или
    открытая ветка повторилась."""
    packs, current = [], None
    for row in rows:
        info, branch = row["data"]["пачка"], row["data"].get("ветка")
        if (current and current[0]["data"]["пачка"]["id"] == info["id"]
                and len(current) < len(info.get("ветки") or [])
                and (branch == HIDDEN or branch not in {r["data"].get("ветка") for r in current})):
            current.append(row)
        else:
            current = [row]
            packs.append(current)
    return packs


def gate_seconds(rows: list) -> float:
    last = max((r["data"].get("ворота_с") or 0) + (r["data"].get("выбор_с") or 0) for r in rows)
    return last + max(r["data"].get("повторы_с") or 0 for r in rows)


def place_packs(packs: list, held: dict) -> list[dict]:
    placed, previous_end = [], 0.0
    for rows in packs:
        end = max(stamp(r["ts"]) for r in rows)
        gates = gate_seconds(rows)
        waits = [r["data"]["ожидание_с"] for r in rows if r["data"].get("ожидание_с") is not None]
        submitted = int(str(rows[0]["data"]["пачка"]["id"]).split("-")[0]) / 1e9
        head = rows[0]["data"]["пачка"].get("ветки", [HIDDEN])[0]
        # Держание до забора переписало «подано» головы: её ожидание считается от возврата из
        # держания, а тот не раньше последнего mq.держится до конца прошлой пачки.
        holds = [t for t in held.get(head, ()) if submitted <= t <= previous_end]
        start = submitted + max(waits) if waits else None
        estimated = bool(start is None or holds or not previous_end - 1 <= start <= end)
        if estimated:
            bounds = [end - gates] + ([max(holds) + max(waits)] if holds and waits else [])
            start = max(bounds)
        start = min(max(start, previous_end), end)
        placed.append({"rows": rows, "start": start, "end": end, "estimated": estimated,
                       "gap": [previous_end, start] if estimated and previous_end else [start, start],
                       "gates": min(gates, end - start), "waits": waits})
        previous_end = end
    return placed


# ── сборка суток ───────────────────────────────────────────────────────────────

def mark_spans(train_rows: list, since: str) -> list:
    """Метка выпуска: последний шаг хода с «секунды.всего» > 0 — от начала ворот до конца хода."""
    runs = {}
    for row in train_rows:
        if row.get("event") != "train.step" or row["ts"] < since:
            continue
        data = row.get("data") or {}
        total = (data.get("секунды") or {}).get("всего") or 0
        if not total:
            continue
        key = data.get("журнал_ворот") or row["ts"]
        if key not in runs or row["ts"] > runs[key]["ts"]:
            runs[key] = {"ts": row["ts"], "total": total}
    return union([[stamp(r["ts"]) - r["total"], stamp(r["ts"])] for r in runs.values()])


def slot_spans(slot_rows: list, since: str) -> list:
    spans = []
    for row in slot_rows:
        data = row.get("data") or {}
        if (row.get("event") in ("heavy.slot-wait", "heavy.slot-overflow") and row["ts"] >= since
                and str(data.get("команда", "")).startswith(MQ_SLOT_COMMANDS)):
            end = stamp(row["ts"])
            spans.append([end - float(data.get("секунд") or 0), end])
    return union(spans)


def quantile(values: list, q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(q * (len(ordered) - 1))))]


def empty_counts() -> dict:
    return {"пачек": 0, "ширины": [], "заявок": 0, "отказов": 0, "повторно_поданы": 0,
            "отказы_с": 0.0, "возвратов": 0, "возвраты_с": 0.0, "ожидания": []}


def count_rows(placed: list, tz) -> dict:
    """Счёты по суткам конца пачки: пачки, ширина, заявки, отказы, ожидание слитых."""
    day_of = lambda t: datetime.fromtimestamp(t, tz).date().isoformat()  # noqa: E731
    later = defaultdict(list)
    for pack in placed:
        for row in pack["rows"]:
            later[row["data"].get("ветка")].append(stamp(row["ts"]))
    out = defaultdict(empty_counts)
    for pack in placed:
        day = out[day_of(pack["end"])]
        rows = pack["rows"]
        day["пачек"] += 1
        day["ширины"].append(len(rows[0]["data"]["пачка"].get("ветки") or rows))
        day["заявок"] += len(rows)
        refused = [r for r in rows if r["event"] not in NOT_REFUSAL]
        day["отказов"] += len(refused)
        returned = [r for r in rows if r["event"] == "mq.возврат"]
        day["отказы_с"] += (pack["end"] - pack["start"]) * len(refused) / len(rows)
        day["возвратов"] += len(returned)
        day["возвраты_с"] += (pack["end"] - pack["start"]) * len(returned) / len(rows)
        for row in refused:
            branch = row["data"].get("ветка")
            if branch != HIDDEN and any(t > stamp(row["ts"]) for t in later[branch]):
                day["повторно_поданы"] += 1
        day["ожидания"] += [r["data"]["ожидание_с"] for r in rows
                            if r["event"] == "mq.слито" and r["data"].get("ожидание_с") is not None]
    return out


def measure(log_dir: Path, since: str) -> dict | None:
    mq = [r for r in read_jsonl(log_dir / "merge-queue.jsonl")
          if r.get("ts", "") >= since and isinstance((r.get("data") or {}).get("пачка"), dict)]
    if not mq:
        return None
    tz = datetime.fromisoformat(mq[0]["ts"]).tzinfo
    held = defaultdict(list)
    for row in read_jsonl(log_dir / "merge-queue.jsonl"):
        if row.get("event") == "mq.держится":
            held[row["data"].get("ветка")].append(stamp(row["ts"]))
    placed = place_packs(group_packs(mq), held)
    busy = union([[p["start"], p["end"]] for p in placed])
    waiting = union([[p["start"] - w, p["start"]] for p in placed for w in p["waits"]])
    alive = union(busy + waiting)
    idle = subtract(waiting, busy)
    mark = mark_spans(read_jsonl(log_dir / "release-train.jsonl"), since)
    slots = slot_spans(read_jsonl(log_dir / "heavy-slots.jsonl"), since)
    gates = defaultdict(float)
    for pack in placed:
        for day, hours in hours_by_day([[pack["end"] - pack["gates"], pack["end"]]], tz).items():
            gates[day] += hours
    columns = {"занят_ч": busy, "простой_ч": idle, "метка_ч": mark, "метка_при_очереди_ч": intersect(mark, alive),
               "простой_при_метке_ч": intersect(idle, mark), "место_ч": slots,
               "неясно_ч": intersect(idle, union([p["gap"] for p in placed]))}
    by_column = {name: hours_by_day(spans, tz) for name, spans in columns.items()}
    counts = count_rows(placed, tz)
    days = sorted(set(hours_by_day(alive, tz)) | set(counts))
    result = {}
    for day in days:
        c = counts.get(day) or empty_counts()
        row = {name: round(by_column[name].get(day, 0.0), 4) for name in columns}
        row.update(ворота_ч=round(gates.get(day, 0.0), 4), отказы_ч=round(c["отказы_с"] / 3600, 4),
                   возвраты_ч=round(c["возвраты_с"] / 3600, 4), возвратов=c["возвратов"],
                   пачек=c["пачек"], заявок=c["заявок"], отказов=c["отказов"],
                   повторно_поданы=c["повторно_поданы"],
                   ширина=round(statistics.mean(c["ширины"]), 2) if c["ширины"] else None,
                   ширина_макс=max(c["ширины"]) if c["ширины"] else None,
                   ожидание_медиана_ч=round(statistics.median(c["ожидания"]) / 3600, 4) if c["ожидания"] else None,
                   ожидание_p90_ч=round(quantile(c["ожидания"], 0.9) / 3600, 4) if c["ожидания"] else None,
                   слито=len(c["ожидания"]))
        result[day] = row
    estimated = sum(p["estimated"] for p in placed)
    return {"дни": result, "пачек": len(placed), "начало_оценкой": estimated,
            "с": since, "журналы": str(log_dir)}


# ── вывод ──────────────────────────────────────────────────────────────────────

COLUMNS = [("занят_ч", "занят"), ("ворота_ч", "ворота"), ("место_ч", "место"), ("отказы_ч", "отказы_ч"), ("возвраты_ч", "возвр_ч"),
           ("простой_ч", "простой"), ("неясно_ч", "неясно"), ("простой_при_метке_ч", "пр.метка"), ("метка_ч", "метка"),
           ("метка_при_очереди_ч", "метка∩оч"), ("пачек", "пачек"), ("ширина", "ширина"),
           ("заявок", "заявок"), ("отказов", "отказов"), ("повторно_поданы", "повт"), ("возвратов", "возвр"),
           ("ожидание_медиана_ч", "ож.мед"), ("ожидание_p90_ч", "ож.p90")]


def cell(value) -> str:
    if value is None:
        return "—"
    return f"{value:.1f}" if isinstance(value, float) else str(value)


def print_table(report: dict) -> None:
    print(f"очередь слияния по суткам с {report['с']} ({report['журналы']}); часы — ч, ожидание слитых — ч")
    print(f"пачек {report['пачек']}, начало оценкой снизу (держание головы, одни возвраты) — "
          f"{report['начало_оценкой']}")
    print("сутки      " + " ".join(f"{title:>8}" for _, title in COLUMNS))
    days = report["дни"]
    for day, row in days.items():
        print(f"{day} " + " ".join(f"{cell(row[key]):>8}" for key, _ in COLUMNS))
    for title, keys in (("всего", list(days)), ("с 08.12", [d for d in days if d >= "2026-12-08"])):
        if not keys:
            continue
        # Ширина и ожидание — не суммы: в итоговой строке их нет.
        sums = {k: sum(days[d][k] for d in keys) for k, _ in COLUMNS
                if k not in ("ширина", "ожидание_медиана_ч", "ожидание_p90_ч")}
        print(f"{title:<10} " + " ".join(f"{cell(sums[k]) if k in sums else '':>8}" for k, _ in COLUMNS))


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--журналы", dest="logs", default=None)
    parser.add_argument("--с", dest="since", default="2026-11-28")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    log_dir = Path(args.logs or config.log_dir())
    report = measure(log_dir, args.since)
    if report is None:
        print(f"нет данных: в {log_dir / 'merge-queue.jsonl'} нет строк пачек с {args.since} "
              "(журнала нет, он пуст или пачек ещё не было) — замер не сделан")
        return 1
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=1))
    else:
        print_table(report)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
