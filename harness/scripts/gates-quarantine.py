#!/usr/bin/env python3
"""Суд итога ворот с карантином: красны только НОВЫЕ красные и беды самого карантина.

Договор — .tasks/hr.quarantine-red-checks/спека.md. Вердикты прогона берутся из
журнала gates-timing.jsonl (строки gate.check с data.run == --прогон), число
красных — от ворот (--красных): красный без строки журнала всегда новый.
Код выхода: min(новых + бед карантина, 255); нет файла или список пуст — молчим,
код min(красных, 255). Суд упал сам — код 1: падение не должно сойти за зелёное.
"""
import argparse
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
from collections import Counter
from datetime import date, datetime, time, timedelta
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import cards  # noqa: E402
import events  # noqa: E402

MAX_DAYS = 7
SRC = "scripts/gates-quarantine.py"
# 48 ч, а не 24 чек-листа: чек-лист идёт в день выпуска и ловит поздно; сторож даёт смене
# двое суток, чтобы продлить запись с причиной или починить гейт до поезда.
WATCH_HOURS = 48
ROOT = Path(__file__).resolve().parent.parent


SHARD_SUFFIX = re.compile(r" \d+/\d+$")


def base_name(name: str) -> str:
    """Имя проверки без шарда: карантин назван по проверке, а ворота гонят её шардами «имя i/N»."""
    return SHARD_SUFFIX.sub("", name or "")


def red_gates(journal: Path, run: str) -> tuple[Counter, set]:
    """(красные шарды по базовому имени, зелёные базовые имена) этого прогона; чужие прогоны не в счёт.
    Проверка зелёная, только если красных шардов у неё нет.

    Вердикт имени — ПОСЛЕДНЯЯ строка: ворота перепрогоняют красную соло, и у флейка
    вторая строка того же прогона — ok (RED его не считает)."""
    refused: dict = {}
    for line in journal.read_text(encoding="utf-8").splitlines():
        # Журнал — наблюдение (harness_event не роняет ворота и целых строк не
        # обещает): битая строка не вердикт, а красный без своей строки и так
        # новый — счёт красных идёт от RED ворот, не от журнала.
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        data = rec.get("data") or {}
        if rec.get("event") != "gate.check" or data.get("run") != run:
            continue
        # gates_check.sh пишет outcome только ok|refused: всё, что не refused, — ok.
        refused[data.get("name")] = rec.get("outcome") == "refused"
    red = Counter(base_name(n) for n, r in refused.items() if r)
    return red, {base_name(n) for n, r in refused.items() if not r} - set(red)


def load_entries(path: Path) -> list:
    """Записи карантина; файла нет — пусто."""
    if not path.is_file():
        return []
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("карантин") or []


def defect(entry: dict, today: date, card_ids: set, names: list) -> str:
    """Почему запись негодна (пусто — годна)."""
    try:
        made = date.fromisoformat(str(entry.get("заведено")))
        due = date.fromisoformat(str(entry.get("срок")))
    except ValueError:
        return "дата не разбирается"
    if due < today:
        return f"срок вышел {due}"
    if (due - made).days > MAX_DAYS:
        return f"срок {made}..{due} длиннее {MAX_DAYS} дней"
    if not entry.get("карточка"):
        return "нет карточки"
    if str(entry["карточка"]) not in card_ids:
        return "карточки нет в карте"
    if names.count(entry.get("гейт")) > 1:
        return "две записи на один гейт"
    return ""


def judge(args) -> int:
    entries = load_entries(Path(args.quarantine))
    if not entries:
        return min(args.red, 255)
    today = date.fromisoformat(args.today) if args.today else date.today()
    red, green = red_gates(Path(args.journal), args.run)
    devmap = yaml.safe_load(Path(args.devmap).read_text(encoding="utf-8")) or {}
    card_ids, names = cards.task_ids(devmap), [e.get("гейт") for e in entries]
    covered, bad, seen = 0, 0, set()
    for e in entries:
        gate, card = e.get("гейт"), e.get("карточка")
        if gate in seen:  # дубль — одна беда на гейт, она уже названа у первой записи
            continue
        seen.add(gate)
        why = defect(e, today, card_ids, names)
        if why:
            bad += 1
            print(f"  ПЛОХО · карантин: {gate} — {why} (карточка {card})")
        elif gate in red:
            covered += red[gate]
            print(f"  карантин · {gate} — красный, карточка {card}, до {e['срок']}")
        elif gate in green:
            print(f"  карантин можно снять · {gate} — зелёный в этом прогоне (карточка {card})")
    if covered > args.red:  # журнал и ворота считали разное — прикрытию не верим
        bad += 1
        print(f"  ПЛОХО · карантин: счёт расходится — под карантином {covered}, "
              f"а красных у ворот {args.red}")
        covered = 0
    new = args.red - covered
    print(f"=== карантин: красных всего {args.red}, в карантине {covered}, "
          f"новых красных {new}, бед карантина {bad} ===")
    return min(new + bad, 255)


def gate_names() -> set:
    """Имена проверок ворот — тем же разбором, что у выбора проверок; пустой разбор — суд падает."""
    spec = importlib.util.spec_from_file_location("select_checks", ROOT / "scripts" / "select-checks.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    text = (ROOT / "scripts" / "gates.sh").read_text(encoding="utf-8")
    found = {c.name for c in mod.parse_checks(text)} | mod.heavy_names(text)
    if not found:
        raise SystemExit(1)
    return found


def judge_gate(args) -> int:
    """pre-commit копии: прикрыт ли карантином один гейт (имя через «_» — пробелы имени ворот)."""
    entries = load_entries(Path(args.quarantine))
    today = date.fromisoformat(args.today) if args.today else date.today()
    devmap = yaml.safe_load(Path(args.devmap).read_text(encoding="utf-8")) or {}
    card_ids, names = cards.task_ids(devmap), [e.get("гейт") for e in entries]
    wanted = {args.gate, args.gate.replace("_", " ")}
    for e in entries:
        if e.get("гейт") in wanted and not defect(e, today, card_ids, names):
            if not wanted & gate_names():
                print(f"карантин не действует на {args.gate}: не гейт ворот")
                return 1
            print(f"  карантин · {e['гейт']} — карточка {e['карточка']}, до {e['срок']}")
            return 0
    return 1


def deadline_findings(args) -> list:
    """Находки по срокам: (гейт, карточка, почему) — запись негодна или её срок кончается в ближайшие args.hours.

    Запись годна до полуночи после дня «срок» (defect судит «срок < сегодня»). Ворота поезда идут
    десятки минут: запись, истёкшая в их середине, сжигает круг, поэтому смотрим вперёд, а не на сейчас."""
    now = datetime.fromisoformat(args.now) if args.now else datetime.now().astimezone()
    entries = load_entries(Path(args.quarantine))
    devmap = yaml.safe_load(Path(args.devmap).read_text(encoding="utf-8")) or {}
    card_ids, names = cards.task_ids(devmap), [e.get("гейт") for e in entries]
    found, seen = [], set()
    for e in entries:
        gate = e.get("гейт")
        if gate in seen:
            continue
        seen.add(gate)
        why = defect(e, now.date(), card_ids, names)
        if not why:
            ends = datetime.combine(date.fromisoformat(str(e["срок"])) + timedelta(days=1), time(), now.tzinfo)
            left = (ends - now).total_seconds() / 3600
            if left <= args.hours:
                why = f"истекает {e['срок']} в 24:00, через {left:.0f} ч"
        if why:
            found.append((gate, e.get("карточка"), why))
    return found


def judge_deadlines(args) -> int:
    """Чек-лист выпуска: запись негодна или её срок кончается в ближайшие --часов — находка."""
    found = deadline_findings(args)
    for gate, card, why in found:
        print(f"  ПЛОХО · карантин: {gate} — {why} (карточка {card})")
    print(f"=== сроки карантина: находок {len(found)}, запас {args.hours:g} ч ===")
    return 1 if found else 0


def gate_label(gate: str) -> str:
    """Стабильная латинская метка гейта: имя кириллическое, а ключ тревоги — [a-z0-9:._-]."""
    return hashlib.sha1(str(gate).encode("utf-8")).hexdigest()[:10]


def alert_command() -> list:
    """Писатель задач: дверь HARNESS_ALERT_TASK — исполняемый файл, иначе боевой alert-task.py."""
    door = os.environ.get("HARNESS_ALERT_TASK")
    return [door] if door else [sys.executable, str(ROOT / "scripts" / "alert-task.py")]


def watch(args) -> int:
    """Сторож: по задаче смене на каждую запись, что истекает в запас или негодна.

    Дубли держит alert-task.py: ключ у гейта стабильный, повтор того же ключа — не новая задача."""
    if not Path(args.quarantine).is_file():
        return 0
    failed = 0
    for gate, card, why in deadline_findings(args):
        command = alert_command() + [
            "--key", f"gates-quarantine:{gate_label(gate)}", "--watcher", "gates-quarantine",
            "--title", f"Карантин ворот «{gate}»: срок записи — {why}",
            "--text", f"Запись карантина гейта «{gate}» (карточка {card}): {why}. Срок кончится до "
                      "поезда — продлить с причиной или починить гейт, пока выпуск не встал."]
        try:
            done = subprocess.run(command, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
            failed += done.returncode != 0
        except (OSError, subprocess.SubprocessError):
            failed += 1
    return 1 if failed else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--сроки", dest="deadlines", action="store_true")
    ap.add_argument("--сейчас", dest="now")
    ap.add_argument("--сторож", dest="watch", action="store_true")
    ap.add_argument("--часов", dest="hours", type=float)
    ap.add_argument("--гейт", dest="gate")
    for flag, dest in (("--карантин", "quarantine"), ("--карта", "devmap"), ("--журнал", "journal"),
                       ("--прогон", "run"), ("--сегодня", "today")):
        ap.add_argument(flag, dest=dest)
    ap.add_argument("--красных", dest="red", type=int)
    args = ap.parse_args()
    if args.gate is None and args.red is None and not args.deadlines and not args.watch:
        ap.error("нужен --красных (суд прогона), --гейт (суд одного имени), --сроки или --сторож")
    if args.hours is None:
        args.hours = WATCH_HOURS if args.watch else 24
    if args.watch:  # пути по умолчанию — боевые: расписание зовёт сторожа без доводов
        args.quarantine = args.quarantine or str(ROOT / "harness/config/gates-quarantine.yaml")
        args.devmap = args.devmap or os.environ.get("HARNESS_DEVMAP") or str(ROOT / "dev-map.yaml")
    try:
        if args.watch:
            # Под кроном: событие запуска и метка жизни ставит events.run, иначе смерть сторожа не видна.
            return events.run(SRC, lambda: watch(args), journal="gates-quarantine-watch",
                              name="gates-quarantine-watch", heartbeat="gates-quarantine")
        if args.deadlines:
            return judge_deadlines(args)
        return judge_gate(args) if args.gate else judge(args)
    except Exception as err:  # суд упал — это красный, а не молчание
        print(f"ПЛОХО · суд карантина упал: {err}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
