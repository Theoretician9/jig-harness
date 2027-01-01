#!/usr/bin/env python3
"""queue-throughput.py — числа очереди слияния за сутки; с --часы — на что ушли часы слиятеля.

python3 scripts/queue-throughput.py [--день 2026-12-24] [--дней 7] [--json]
python3 scripts/queue-throughput.py --часы [--с 2026-11-28] [--json]
python3 scripts/queue-throughput.py --места [--день 2026-12-26] [--дней 7] [--json]

Только читает журналы и историю карты, печатает в stdout.

ЧИСЛА ЗА СУТКИ (по умолчанию — сегодня; --дней N — N суток, последние — --день):
  слито — строки mq.слито с файлами; ветка, слитая дважды за сутки, — два слияния, разных веток —
           рядом. Заявка, которой слить было нечего (файлов 0), — не слияние, она в «пустых»;
  закрыто карточек — закрыты (test, принято, done) к концу суток и не были закрыты к началу, по
           карте и архиву на master, без заведённых тревогой: те — в «тревог». Число стоит возле
           слитых веток нарочно: больше веток при тех же карточках — дробление, а не рост;
  возвраты очереди — отказы веткам, взятым в пачку; предпроверка — отказы до заявки: очередь их
           не судила, в возвраты они не идут; отказы подачи — прочие отказы без пачки;
           снова в очередь — пачку прервал выпуск или сбой, автору ветка не возвращалась;
  пачки  — дошедшие до ворот: по записям прогонов (mq.префикс), ширина — самый длинный судимый
           префикс; прогон без такой записи виден по полю «прогонов» в строке итога, ширина —
           сколько веток пачки получили итог «слито» или «ворота».
Нет данных — «—» (null), а не ноль. Сутки со «*» (закончены: false) ещё идут, числа вырастут;
будущие сутки — отказ. Битые строки — порча merge-queue.jsonl и release-train.jsonl.

ЧАСЫ СЛИЯТЕЛЯ (--часы). Источник часов слиятеля — интервал пачки по стене:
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

МЕСТА ТЯЖЁЛЫХ ПРОГОНОВ (--места): ожидания здешнего места (дольше 5 с), часы, медиана и максимум; то же на
втором сервере, пробы и ворота отдельно, с числом не дождавшихся (runner.place; у ворот в ожидание входит
сама постановка, 1–2 с); доля суток, когда на
втором сервере нет ни одного задания (runner.start … runner.end); часы, когда он пуст, а здесь ждут, и
отдельно — ждёт команда, которая может ехать; сколько прогонов уехало и сколько осталось, по причинам; сколько шло вне очереди и почему;
во сколько раз проверка ворот на нём идёт дольше себя же без соседей (медиана за сутки; обычная
длительность — медиана прогонов без соседей за неделю, от трёх). Идущее задание без конца не видно.

Колонки --часы: занят — объединение интервалов пачек; ворота — ворота+выбор последнего круга и
повторы_с (не больше стены); место — слиятель ждал место пула (heavy-slots.jsonl, команда
очереди); простой — заявка ждёт, слиятель не занят; неясно — часть простоя перед пачками с
началом оценкой (там слиятель мог уже работать: верхняя граница занятости — занят + неясно); метка — метка выпуска (release-train.jsonl,
шаг поезда: [ts − секунды.всего, ts], ворота хода до его конца); отказы_ч — стена пачки по доле
отказанных строк; возвр_ч — так же по возвратам (пачку прервал выпуск или сбой, заявки
снова в очереди); повторно поданы — отказанная ветка подана снова (скрытые имена не сверить).
"""
import argparse
import json
import re
import statistics
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import cards  # noqa: E402
import config  # noqa: E402
from roots import project_root  # noqa: E402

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


# ── числа за сутки ─────────────────────────────────────────────────────────────

CLOSED = ("test",) + cards.TESTED_STATUSES
MAP_FILES = ("dev-map.yaml", "docs/dev-map-archive.yaml")
ALERT_AUTHOR = "scripts/alert-task.py"
# Разбор YAML карты и архива — секунды на снимок, а снимков на один больше суток; двум полям хватает строк.
CARD_LINE = re.compile(r"^ +(- id|status|завёл): (\S+)", re.M)


class NoData(Exception):
    """Считать нечего; текст — почему."""


def read_dated(path: Path) -> tuple[list, list]:
    """Строки журнала с разобранным временем [(datetime, строка)] и времена битых (None — не прочесть)."""
    rows, broken = [], []
    if not path.is_file():
        return rows, broken
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            at = datetime.fromisoformat(row["ts"])
        except (ValueError, KeyError, TypeError):
            broken.append(None)
            continue
        if isinstance(row.get("data"), dict) and row.get("event"):
            rows.append((at, row))
        else:
            broken.append(at)
    return rows, broken


def by_day(dated: list, tz) -> dict:
    out = defaultdict(list)
    for at, row in dated:
        out[at.astimezone(tz).date()].append(row)
    return out


def card_states(text: str) -> dict:
    """{id: {"status": …, "завёл": …}} — первое значение поля после строки «- id:»."""
    found, current = {}, {}
    for field, value in CARD_LINE.findall(text):
        if field == "- id":
            current = found.setdefault(value, {})
        else:
            current.setdefault(field, value)
    return found


def boundary_commits(project: Path, moments: list) -> list:
    """Вершина master к каждому из моментов (по возрастанию); нет такой — None."""
    # Один проход истории вместо запуска git на каждые сутки: под нагрузкой запуск стоит до секунды.
    found, left = {}, list(moments)
    with subprocess.Popen(["git", "-C", str(project), "rev-list", "--first-parent", "--timestamp", "master"],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as proc:
        for line in proc.stdout:
            at, commit = line.split()
            while left and int(at) < left[-1].timestamp():
                found[left.pop()] = commit
            if not left:
                break
        proc.terminate()
    return [found.get(moment) for moment in moments]


def map_states(project: Path, moments: list) -> list:
    """Карточки карты и архива к каждому из моментов; карты нет — None."""
    commits, parsed, out = boundary_commits(project, moments), {}, []
    with subprocess.Popen(["git", "-C", str(project), "cat-file", "--batch"], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        for commit in commits:
            states = {}
            for path in MAP_FILES if commit else ():
                proc.stdin.write(f"{commit}:{path}\n".encode())
                proc.stdin.flush()
                head = proc.stdout.readline().split()
                if len(head) != 3 or head[1] != b"blob":        # «<имя> missing»: файла ещё не было
                    continue
                text = proc.stdout.read(int(head[2]) + 1)
                # Архив между сутками часто тот же — разбирается один раз.
                if head[0] not in parsed:
                    parsed[head[0]] = card_states(text.decode("utf-8", "replace"))
                states.update(parsed[head[0]])
            out.append(states or None)
        proc.stdin.close()
    return out


def closed_cards(before: dict | None, after: dict | None) -> dict:
    if before is None or after is None:
        return {"закрыто_карточек": None, "закрыто_тревог": None}
    closed = [card for name, card in after.items()
              if card.get("status") in CLOSED and before.get(name, {}).get("status") not in CLOSED]
    alerts = sum(card.get("завёл") == ALERT_AUTHOR for card in closed)
    return {"закрыто_карточек": len(closed) - alerts, "закрыто_тревог": alerts}


def ranked(names) -> dict:
    return dict(Counter(names).most_common())


def refusal_counts(rows: list) -> dict:
    """Отказы тремя родами: предпроверка до заявки, прочие отказы подачи, возвраты очереди."""
    refused = [r for r in rows if r.get("outcome") == "error" and r["event"] != "mq.префикс"]
    precheck = [r["data"] for r in refused if r["data"].get("причина") == "предпроверка"]
    submit = [r for r in refused if "пачка" not in r["data"] and r["data"].get("причина") != "предпроверка"]
    queue = [r for r in refused if "пачка" in r["data"]]
    reason = lambda row: row["event"].removeprefix("mq.")  # noqa: E731
    return {
        "отказы_предпроверки": len(precheck),
        "предпроверка_по_классам": ranked(
            kind for data in precheck for kind in {f.get("класс") for f in data.get("предпроверка") or []}),
        "отказы_подачи": ranked(map(reason, submit)),
        "возвраты_очереди": len(queue),
        "возвраты_по_причинам": ranked(map(reason, queue)),
        "красные_проверки": ranked(
            name for r in queue if r["event"] == "mq.ворота"
            for name in r["data"].get("красные") or [r["data"].get("причина") or "без имени"]),
        "снова_в_очередь": sum(r["event"] == "mq.возврат" for r in rows)}


def recorded_packs(rows: list) -> set:
    """Пачки, у которых есть запись прогона. Прогон назван первой веткой цепочки, итог — первой
    заявкой пачки: выпала голова — имена разные, и связывают их ветки. Слиятель один, поэтому
    прогоны пачки стоят в журнале между итогами прошлой и её собственными."""
    found, pending = set(), []
    for row in rows:
        pack = row["data"].get("пачка")
        if row["event"] == "mq.префикс":
            found.add(pack)
            pending.append(set(row["data"].get("ветки") or []))
        elif isinstance(pack, dict):
            if any(branches <= set(pack.get("ветки") or []) for branches in pending):
                found.add(pack["id"])
            pending = []
    return found


def pack_counts(rows: list, recorded: set | None) -> dict:
    """Ширина пачек, дошедших до ворот. recorded — пачки с записью прогона за всю жизнь журнала:
    такая считается сутками прогона, а не ещё раз сутками итога. None — прогоны ещё не писались."""
    if recorded is None:
        return {"пачек": None, "пачек_больше_одной": None, "доля_больше_одной": None}
    widths = defaultdict(int)
    for row in rows:
        pack = row["data"].get("пачка")
        if row["event"] == "mq.префикс":
            widths[pack] = max(widths[pack], len(row["data"].get("ветки") or []))
        elif isinstance(pack, dict) and pack.get("прогонов") and pack["id"] not in recorded:
            widths[pack["id"]] += row["event"] in ("mq.слито", "mq.ворота")
    wide = sum(width > 1 for width in widths.values())
    return {"пачек": len(widths), "пачек_больше_одной": wide,
            "доля_больше_одной": round(wide / len(widths), 3) if widths else None}


def merge_counts(rows: list) -> dict:
    done = [r["data"] for r in rows if r["event"] == "mq.слито"]
    merged = [data for data in done if data.get("файлов") != 0]
    names = [data.get("ветка") for data in merged]
    waits = [data["ожидание_с"] for data in merged if data.get("ожидание_с") is not None]
    minutes = lambda seconds: round(seconds / 60, 1)  # noqa: E731
    return {"слито": len(merged), "слито_пустых": len(done) - len(merged),
            # Скрытые маскировщиком имена не сверить: каждое — своя ветка.
            "слито_разных_веток": len(set(names) - {HIDDEN}) + names.count(HIDDEN),
            "ожидание_медиана_мин": minutes(statistics.median(waits)) if waits else None,
            "ожидание_p90_мин": minutes(quantile(waits, 0.9)) if waits else None}


def day_counts(rows: list, train_rows: list | None, recorded: set | None, before: dict | None, after: dict | None) -> dict:
    releases = None if train_rows is None else sum(
        r["event"] == "train.step" and r["data"].get("состояние") == "выпущен" for r in train_rows)
    return {**merge_counts(rows), **closed_cards(before, after), **refusal_counts(rows),
            **pack_counts(rows, recorded), "выпусков": releases}


def measure_days(log_dir: Path, project: Path, last: date | None, count: int) -> dict:
    queue_path, train_path = log_dir / "merge-queue.jsonl", log_dir / "release-train.jsonl"
    queue, broken = read_dated(queue_path)
    if not queue:
        raise NoData(f"в {queue_path} нет ни одной целой строки (журнала нет или он пуст)")
    # Сутки — по поясу журнала, а не процесса: у службы и на втором сервере TZ бывает другой.
    tz = queue[0][0].tzinfo
    today = datetime.now(tz).date()
    last = last or today
    if last > today:
        raise NoData(f"сутки {last} ещё не наступили, сегодня {today}")
    first = max(last - timedelta(days=count - 1), queue[0][0].date())
    if first > last:
        raise NoData(f"{queue_path} начат {first}, позже {last}")
    train, train_broken = read_dated(train_path)
    queue_days, train_days = by_day(queue, tz), by_day(train, tz)
    recorded = recorded_packs([row for _, row in queue])
    recorded_since = min((at.astimezone(tz).date() for at, r in queue if r["event"] == "mq.префикс"), default=date.max)
    # С временем, но без data — порча, только если она в окне: у поезда в ноябре был такой вид записи.
    damaged = sum(at is None or first <= at.astimezone(tz).date() <= last for at in broken + train_broken)
    dates = [first + timedelta(days=n) for n in range((last - first).days + 1)]
    midnights = [datetime.combine(day, datetime.min.time(), tz) for day in dates + [last + timedelta(days=1)]]
    states, days = map_states(project, midnights), {}
    for day, before, after in zip(dates, states, states[1:]):
        days[day.isoformat()] = {"закончены": day < today, **day_counts(
            queue_days.get(day, []), train_days.get(day, []) if train_path.is_file() else None,
            recorded if day >= recorded_since else None, before, after)}
    return {"дни": days, "битых_строк": damaged, "журналы": str(log_dir)}


DAY_COLUMNS = [("слито", "слито"), ("слито_пустых", "пустых"), ("слито_разных_веток", "веток"), ("закрыто_карточек", "карточек"),
               ("закрыто_тревог", "тревог"), ("возвраты_очереди", "возвр"), ("отказы_предпроверки", "предпров"),
               ("снова_в_очередь", "снова"), ("ожидание_медиана_мин", "ож.мед"), ("ожидание_p90_мин", "ож.p90"),
               ("пачек", "пачек"), ("пачек_больше_одной", ">1"), ("доля_больше_одной", "доля>1"),
               ("выпусков", "выпуск")]
DAY_REASONS = [("возвраты_по_причинам", "возвраты очереди"), ("красные_проверки", "красные проверки"),
               ("предпроверка_по_классам", "предпроверка до заявки"), ("отказы_подачи", "прочие отказы подачи")]
REASONS_SHOWN = 8
NOT_SUMMED = ("слито_разных_веток", "ожидание_медиана_мин", "ожидание_p90_мин", "доля_больше_одной")


def print_days(report: dict) -> None:
    days = report["дни"]
    show = lambda key, value: f"{value:.0%}" if key == "доля_больше_одной" and value is not None else cell(value)  # noqa: E731
    print(f"очередь слияния за сутки ({report['журналы']}); ожидание слитых — мин; битых строк {report['битых_строк']}")
    print("сутки       " + " ".join(f"{title:>8}" for _, title in DAY_COLUMNS))
    for day, row in days.items():
        print(f"{day}{' ' if row['закончены'] else '*'} " + " ".join(f"{show(key, row[key]):>8}" for key, _ in DAY_COLUMNS))
    if len(days) > 1:
        # Сумма при пропуске в одних из суток была бы неполной и выглядела бы полной.
        columns = {key: [row[key] for row in days.values()] for key, _ in DAY_COLUMNS if key not in NOT_SUMMED}
        sums = {key: None if None in values else sum(values) for key, values in columns.items()}
        print(f"{'всего':<11} " + " ".join(f"{cell(sums[key]) if key in sums else '':>8}" for key, _ in DAY_COLUMNS))
    if not all(row["закончены"] for row in days.values()):
        print("* сутки не закончены: числа ещё вырастут")
    for key, title in DAY_REASONS:
        total = sum((Counter(row[key]) for row in days.values()), Counter())
        rest = f", ещё {len(total) - REASONS_SHOWN} — в --json" if len(total) > REASONS_SHOWN else ""
        print(f"{title}: " + (", ".join(f"{name} {n}" for name, n in total.most_common(REASONS_SHOWN)) or "нет") + rest)


# ── места тяжёлых прогонов ─────────────────────────────────────────────────────

BASE_DAYS = 7
BASE_RUNS = 3
SHORT_CHECK_S = 5  # короче — мерили бы запуск, а не работу


def runner_spans(rows: list) -> list:
    begun, spans = {}, []
    for row in rows:
        run = (row.get("data") or {}).get("id")
        if row.get("event") == "runner.start":
            begun[run] = stamp(row["ts"])
        elif row.get("event") == "runner.end" and run in begun:
            spans.append([begun.pop(run), stamp(row["ts"])])
    return spans


def gate_slowdowns(rows: list, runs: list, start: float, end: float) -> list:
    """Длительности проверок ворот за [start, end) в долях обычной: 1 — как без соседей."""
    checks = []
    for row in rows:
        secs = float((row.get("data") or {}).get("secs") or 0)
        at = stamp(row.get("at") or row["ts"])
        if row.get("event") == "gate.check" and secs >= SHORT_CHECK_S and at >= start - BASE_DAYS * 86400:
            middle = at - secs / 2
            checks.append((row["data"].get("name"), at, secs, sum(a <= middle <= b for a, b in runs)))
    alone = defaultdict(list)
    for name, _, secs, jobs in checks:
        if jobs <= 1:
            alone[name].append(secs)
    return [secs / statistics.median(alone[name]) for name, at, secs, _ in checks
            if start <= at < end and len(alone[name]) >= BASE_RUNS]


def wait_numbers(seconds: list, prefix: str = "") -> dict:
    long = [s for s in seconds if s > 5]
    return {"ожиданий": len(long), "ожидание_ч": round(sum(long) / 3600, 2),
            f"{prefix}медиана_мин": round(statistics.median(long) / 60, 1) if long else None,
            f"{prefix}максимум_мин": round(max(long) / 60, 1) if long else None}


def measure_places(log_dir: Path, last: date | None, count: int) -> dict:
    slots = read_jsonl(log_dir / "heavy-slots.jsonl")
    if not slots:
        raise NoData(f"в {log_dir / 'heavy-slots.jsonl'} нет ни одной целой строки")
    tz = datetime.fromisoformat(slots[-1]["ts"]).tzinfo
    now = datetime.now(tz)
    last = last or now.date()
    runner_rows = read_jsonl(log_dir / "runner.jsonl")
    runs = runner_spans(runner_rows)
    first_there = [(stamp(r["ts"]), r["data"]["вне_очереди"]) for r in runner_rows
                   if r.get("event") == "runner.place" and r["data"].get("вне_очереди")]
    there = [(stamp(r["ts"]), r["data"]["кто"], float(r["data"]["ждал_с"]), r["outcome"])
             for r in runner_rows if r.get("event") == "runner.place"]
    timing = read_jsonl(log_dir / "runner" / "gates-timing.jsonl")
    waits = [(stamp(r["ts"]), float(r["data"]["секунд"]), r["data"].get("едет") == "1",
              r["data"].get("где") == "runner")
             for r in slots if r.get("event") == "heavy.slot-wait"]
    days = {}
    for back in range(count - 1, -1, -1):
        day = last - timedelta(days=back)
        start = datetime.combine(day, datetime.min.time(), tz).timestamp()
        end = min(start + 86400, now.timestamp())
        if end <= start:
            raise NoData(f"сутки {day} ещё не наступили")
        empty = subtract([[start, end]], union(runs))

        def idle_hours(chosen: list) -> float:
            return round(sum(b - a for a, b in intersect(empty, union([[at - s, at] for at, s, *_ in chosen]))) / 3600, 2)

        ended = [s for at, s, _, away in waits if start <= at < end and not away]

        def there_numbers(owner: str) -> dict:
            mine = [(s, outcome) for at, who, s, outcome in there if start <= at < end and who == owner]
            return {**wait_numbers([s for s, _ in mine]), "не_дождались": sum(outcome != "ok" for _, outcome in mine)}

        placed = [r["data"] for r in slots if r.get("event") == "heavy.slot-place" and start <= stamp(r["ts"]) < end]
        # Уехавшая из пула пишет обе строки: в счёт клиента идут только прямые вызовы сверх неё.
        first = Counter(p["вне_очереди"] for p in placed if p.get("вне_очереди"))
        first += (Counter(why for at, why in first_there if start <= at < end)
                  - Counter(p["вне_очереди"] for p in placed if p.get("вне_очереди") and p["где"] == "runner"))
        slow = gate_slowdowns(timing, runs, start, end)
        days[day.isoformat()] = {
            "закончены": end == start + 86400, **wait_numbers(ended, "ожидание_"),
            "там_пробы": there_numbers("проба"), "там_ворота": there_numbers("ворота"),
            "runner_пуст_%": round(100 * sum(b - a for a, b in empty) / (end - start)),
            "пуст_пока_ждут_ч": idle_hours(waits), "пуст_пока_ждёт_едущая_ч": idle_hours([w for w in waits if w[2]]) if placed else None,
            "уехало": sum(p["где"] == "runner" for p in placed), "осталось": sum(p["где"] != "runner" for p in placed),
            "причины": ranked(p["причина"].split(":")[0] or "место здесь нашлось раньше" for p in placed if p["где"] != "runner"),
            "вне_очереди": ranked(first.elements()),
            "ворота_дольше_раз": round(statistics.median(slow), 2) if slow else None}
    return days


def print_places(days: dict) -> None:
    for day, row in days.items():
        print(day + ("" if row["закончены"] else " (идут)"))
        for key, value in row.items():
            if key == "причины":
                print("  причины: " + (", ".join(f"{name} {n}" for name, n in value.items()) or "нет"))
            elif isinstance(value, dict):
                print(f"  {key}: " + (", ".join(f"{name} {'—' if n is None else n}" for name, n in value.items()) or "нет"))
            elif key != "закончены":
                print(f"  {key}: {'—' if value is None else value}")


# ── вызов ──────────────────────────────────────────────────────────────────────

def parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--день", dest="day", type=date.fromisoformat, help="последние сутки, ГГГГ-ММ-ДД; иначе сегодня")
    parser.add_argument("--дней", dest="count", type=int, help="сколько суток, по умолчанию 1")
    parser.add_argument("--часы", dest="hours", action="store_true", help="часы слиятеля вместо чисел за сутки")
    parser.add_argument("--места", dest="places", action="store_true", help="места тяжёлых прогонов здесь и на втором сервере")
    parser.add_argument("--с", dest="since", help="только с --часы: первые сутки, по умолчанию 2026-11-28")
    parser.add_argument("--журналы", dest="logs", default=None)
    parser.add_argument("--проект", dest="project", type=Path, default=project_root(Path(__file__).resolve().parent.parent),
                        help="хранилище с картой: откуда считать закрытые карточки")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.since and not args.hours:
        parser.error("--с — только с --часы; для чисел за сутки — --день и --дней")
    if args.hours and (args.day or args.count):
        parser.error("--день и --дней — без --часы; для часов — --с")
    if args.hours and args.places:
        parser.error("--часы и --места — по отдельности")
    if args.count is not None and args.count < 1:
        parser.error("--дней — от 1")
    return args


def main(argv: list[str]) -> int:
    args = parse(argv)
    log_dir = Path(args.logs or config.log_dir())
    since = args.since or "2026-11-28"
    try:
        if args.places:
            report = measure_places(log_dir, args.day, args.count or 1)
        elif args.hours:
            report = measure(log_dir, since)
        else:
            report = measure_days(log_dir, args.project, args.day, args.count or 1)
        if report is None:
            raise NoData(f"в {log_dir / 'merge-queue.jsonl'} нет строк пачек с {since} "
                         "(журнала нет, он пуст или пачек ещё не было)")
    except NoData as reason:
        print(f"нет данных: {reason} — замер не сделан")
        return 1
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=1))
    elif args.hours:
        print_table(report)
    elif args.places:
        print_places(report)
    else:
        print_days(report)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
