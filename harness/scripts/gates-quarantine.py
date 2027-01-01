#!/usr/bin/env python3
"""Суд итога ворот с карантином: красны только НОВЫЕ красные и беды самого карантина.

Договор — .tasks/hr.quarantine-red-checks/спека.md. Вердикты прогона берутся из
журнала gates-timing.jsonl (строки gate.check с data.run == --прогон), число
красных — от ворот (--красных): красный без строки журнала всегда новый.
Код выхода: min(новых + бед карантина, 255); нет файла или список пуст — молчим,
код min(красных, 255). Суд упал сам — код 1: падение не должно сойти за зелёное.
"""
import argparse
import functools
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

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import cards  # noqa: E402
import config  # noqa: E402
import events  # noqa: E402
import yaml_fast  # noqa: E402
from roots import project_root  # noqa: E402

MAX_DAYS = 7
EXPIRED = "срок вышел"
SRC = "scripts/gates-quarantine.py"
# 48 ч, а не 24 чек-листа: чек-лист идёт в день выпуска и ловит поздно; сторож даёт смене
# двое суток, чтобы продлить запись с причиной или починить гейт до поезда.
WATCH_HOURS, ALERT_HOURS = 48, 24  # умолчания: запасы — данные harness.conf
ROOT = project_root(Path(__file__).resolve().parent.parent)
RENEW_KEY = "GATES_QUARANTINE_RENEW_DAYS"
SLICE_KEY = "не_гонять_в_срезе"  # признак записи: суд среза проверку не гонит, полный прогон гонит
QUARANTINE = "harness/config/gates-quarantine.yaml"
ENTRY_ANCHOR = re.compile(r"^\s*-\s+гейт:")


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
    return (yaml_fast.load(path.read_text(encoding="utf-8")) or {}).get("карантин") or []


def renew_days() -> int:
    """На сколько суток продлевается запись: ключ конфига; нет ключа или не число — продлений нет."""
    value = str(config.из_файла(config.путь_harness_conf()).get(RENEW_KEY) or "").strip()
    return int(value) if value.isdigit() else 0


def defect(entry: dict, today: date, card_ids: set, names: list) -> str:
    """Почему запись негодна (пусто — годна). У продлённой записи предел на N суток длиннее."""
    try:
        made = date.fromisoformat(str(entry.get("заведено")))
        due = date.fromisoformat(str(entry.get("срок")))
    except ValueError:
        return "дата не разбирается"
    if due < today:
        return f"{EXPIRED} {due}"
    limit = MAX_DAYS + (renew_days() if entry.get("продлено") else 0)
    if (due - made).days > limit:
        return f"срок {made}..{due} длиннее {limit} дней"
    if not entry.get("карточка"):
        return "нет карточки"
    if str(entry["карточка"]) not in card_ids:
        return "карточки нет в карте"
    if names.count(entry.get("гейт")) > 1:
        return "две записи на один гейт"
    return ""


def check_is_gone(gate: str, why: str) -> bool:
    """Просрочена запись на проверку, которой в воротах нет: прикрывать нечего. Иная беда записи — не сюда:
    там имя может быть опечаткой. Список ворот не прочитан — не доказано."""
    if not why.startswith(EXPIRED):
        return False
    try:
        return gate not in gate_names()
    except (OSError, SystemExit):
        return False


def judge(args) -> int:
    entries = load_entries(Path(args.quarantine))
    if not entries:
        return min(args.red, 255)
    today = date.fromisoformat(args.today) if args.today else date.today()
    red, green = red_gates(Path(args.journal), args.run)
    devmap = yaml_fast.load(Path(args.devmap).read_text(encoding="utf-8")) or {}
    card_ids, names = cards.task_ids(devmap), [e.get("гейт") for e in entries]
    covered, bad, seen = 0, 0, set()
    for e in entries:
        gate, card = e.get("гейт"), e.get("карточка")
        if gate in seen:  # дубль — одна беда на гейт, она уже названа у первой записи
            continue
        seen.add(gate)
        why = defect(e, today, card_ids, names)
        if gate not in red and gate not in green and check_is_gone(gate, why):
            print(f"  карантин можно снять · {gate} — такой проверки в воротах нет (карточка {card})")
        elif why:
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


@functools.cache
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
    devmap = yaml_fast.load(Path(args.devmap).read_text(encoding="utf-8")) or {}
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


def slice_plan(args) -> int:
    """Суд среза (judge-slice.sh): что из --имена он не гонит. По строке на имя с признаком SLICE_KEY:
    «пропуск<TAB>имя<TAB>срок» или «судить<TAB>имя<TAB>почему запись не действует».

    Запись судится и в дереве среза, и на master: иначе ветка сама освободила бы свою красную от суда."""
    root = Path(args.slice)
    here = load_entries(root / QUARANTINE)
    marked = {e.get("гейт") for e in here if e.get(SLICE_KEY) is True}
    wanted = [n for n in args.names.split("|") if base_name(n) in marked]
    if not wanted:
        return 0
    shown = subprocess.run(["git", "-C", str(root), "show", f"master:{QUARANTINE}"], capture_output=True, text=True)
    merged = (yaml_fast.load(shown.stdout) or {}).get("карантин") or [] if shown.returncode == 0 else []
    today = date.fromisoformat(args.today) if args.today else date.today()
    card_ids = cards.task_ids(yaml_fast.load((root / "dev-map.yaml").read_text(encoding="utf-8")) or {})

    def refusal(entries: list, gate: str) -> str:
        entry = next((e for e in entries if e.get("гейт") == gate and e.get(SLICE_KEY) is True), None)
        if entry is None:
            return "на master записи с признаком нет"
        return defect(entry, today, card_ids, [e.get("гейт") for e in entries])

    for name in wanted:
        gate = base_name(name)
        why = refusal(here, gate) or refusal(merged, gate)
        due = next(e.get("срок") for e in here if e.get("гейт") == gate)
        print(f"судить\t{name}\t{why}" if why else f"пропуск\t{name}\t{due}")
    return 0


def window_entries(args, card_ids: set | None = None) -> list:
    """Записи окна: (запись, почему негодна, почему в окне) — по одной на гейт.

    Запись годна до полуночи после дня «срок» (defect судит «срок < сегодня»). Ворота поезда идут
    десятки минут: запись, истёкшая в их середине, сжигает круг, поэтому смотрим вперёд, а не на сейчас.
    Годная вне окна не попадает в список; негодная — попадает всегда, кроме просрочки на снятую проверку.
    `card_ids` — id карты, если вызывающий её уже разобрал."""
    now = datetime.fromisoformat(args.now) if args.now else datetime.now().astimezone()
    entries = load_entries(Path(args.quarantine))
    if card_ids is None:
        card_ids = cards.task_ids(yaml_fast.load(Path(args.devmap).read_text(encoding="utf-8")) or {})
    names = [e.get("гейт") for e in entries]
    found, seen = [], set()
    for e in entries:
        gate = e.get("гейт")
        if gate in seen:
            continue
        seen.add(gate)
        bad, soon = defect(e, now.date(), card_ids, names), ""
        if check_is_gone(gate, bad):
            continue
        if not bad:
            ends = datetime.combine(date.fromisoformat(str(e["срок"])) + timedelta(days=1), time(), now.tzinfo)
            left = (ends - now).total_seconds() / 3600
            if left <= args.hours:
                soon = f"истекает {e['срок']} в 24:00, через {left:.0f} ч"
        if bad or soon:
            found.append((e, bad, soon))
    return found


def deadline_findings(args) -> list:
    """Находки по срокам: (гейт, карточка, почему, негодна) — запись негодна (стоп) или её срок кончается
    в ближайшие args.hours (тревога). Срок записи на снятую проверку никого не ждёт."""
    return [(e.get("гейт"), e.get("карточка"), bad or soon, bool(bad)) for e, bad, soon in window_entries(args)
            if bad or not check_is_gone(e.get("гейт"), EXPIRED)]


def judge_deadlines(args) -> int:
    """Чек-лист выпуска: негодная запись — находка; действующая, но с запасом < --часов — тревога смене.
    Стоп на ещё действующей записи держал поезд 03–08.12 (22.6 ч), а починить её — дело смены."""
    found = deadline_findings(args)
    dead, soon = [f for f in found if f[3]], [f for f in found if not f[3]]
    for gate, card, why, _ in dead:
        print(f"  ПЛОХО · карантин: {gate} — {why} (карточка {card})")
    for gate, card, why, _ in soon:
        print(f"  тревога · карантин: {gate} — {why} (карточка {card})")
    if alert(soon):
        print("  тревога · писатель задач не принял — смена узнает от сторожа сроков")
    print(f"=== сроки карантина: находок {len(dead)}, тревог {len(soon)}, запас {args.hours:g} ч ===")
    return 1 if dead else 0


def renewable(entry: dict, card_ids: set, days: int) -> str:
    """Почему запись не продлевается (пусто — можно): один раз, на N суток, с владельцем и карточкой."""
    if days < 1:
        return f"нет ключа {RENEW_KEY} — продлений нет"
    if not entry.get("владелец"):
        return "нет владельца"
    if str(entry.get("карточка")) not in card_ids:
        return "карточки нет в карте"
    if entry.get("продлено"):
        return "уже продлена один раз"
    return ""


def renew_text(text: str, gate: str, due: date, days: int, today: date) -> str:
    """Срок записи гейта +N суток и «продлено» под ним — вставкой текста: комментарии файла целы."""
    lines = text.split("\n")
    start = next(i for i, line in enumerate(lines) if ENTRY_ANCHOR.match(line)
                 and (yaml_fast.load(line.strip()[1:]) or {}).get("гейт") == gate)
    end = next((i for i in range(start + 1, len(lines)) if ENTRY_ANCHOR.match(lines[i])), len(lines))
    for i in range(start + 1, end):
        if re.match(r"^\s+срок:", lines[i]):
            indent = re.match(r"^\s*", lines[i]).group(0)
            lines[i:i + 1] = [f'{indent}срок: "{due + timedelta(days=days)}"', f'{indent}продлено: "{today}"']
            return "\n".join(lines)
    raise ValueError(f"у записи «{gate}» нет строки срок")


def renew(args) -> int:
    """Продлевает записи окна, которым можно; остальным в окне — строка с именем и код 1."""
    path, days = Path(args.quarantine), renew_days()
    devmap = yaml_fast.load(Path(args.devmap).read_text(encoding="utf-8")) or {}
    card_ids = cards.task_ids(devmap)
    today = (datetime.fromisoformat(args.now) if args.now else datetime.now().astimezone()).date()
    text, refused, renewed = path.read_text(encoding="utf-8"), 0, 0
    before = len(load_entries(path))
    for entry, bad, soon in window_entries(args, card_ids):
        gate = entry.get("гейт")
        why = renewable(entry, card_ids, days) if soon and not bad else bad
        if why:
            refused += 1
            print(f"  ПЛОХО · карантин: {gate} — не продлена: {why}")
            continue
        text = renew_text(text, gate, date.fromisoformat(str(entry["срок"])), days, today)
        renewed += 1
        print(f"  карантин · {gate} — продлена на {days} сут. до {date.fromisoformat(str(entry['срок'])) + timedelta(days=days)}")
    if renewed:
        after = (yaml_fast.load(text) or {}).get("карантин") or []
        if len(after) != before:
            raise ValueError(f"записей было {before}, стало {len(after)} — файл не тронут")
        path.write_text(text, encoding="utf-8")
    print(f"=== продление карантина: продлено {renewed}, отказано {refused} ===")
    return 1 if refused else 0


KEY_PREFIX = "gates-quarantine:"


def alert_key(gate: str) -> str:
    """Стабильный латинский ключ гейта: имя кириллическое, а ключ тревоги — [a-z0-9:._-]."""
    return KEY_PREFIX + hashlib.sha1(str(gate).encode("utf-8")).hexdigest()[:10]


def alert_command() -> list:
    """Писатель задач: дверь HARNESS_ALERT_TASK — исполняемый файл, иначе боевой alert-task.py."""
    door = os.environ.get("HARNESS_ALERT_TASK")
    return [door] if door else [sys.executable, str(ROOT / "scripts" / "alert-task.py")]


def watch(args) -> int:
    """Сторож: по задаче смене на каждую запись, что истекает в запас или негодна; тревоги гейтов,
    чьей записи больше нет или она продлена, гаснут здесь же — снять их больше некому."""
    found = deadline_findings(args) if Path(args.quarantine).is_file() else []
    failed = alert(found)
    settled = call_writer(["--settle", KEY_PREFIX, "--red", *(alert_key(gate) for gate, *_ in found)])
    return 1 if failed or not settled else 0


def call_writer(arguments: list) -> bool:
    try:
        return subprocess.run(alert_command() + arguments, capture_output=True, text=True, timeout=60,
                              stdin=subprocess.DEVNULL).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def alert(found: list) -> int:
    """Задачи смене, число неудач. Дубли держит alert-task.py: ключ у гейта стабильный, повтор того
    же ключа (чек-лист и сторож) — не новая задача."""
    failed = 0
    for gate, card, why, _ in found:
        failed += not call_writer([
            "--key", alert_key(gate), "--watcher", "gates-quarantine",
            "--title", f"Карантин ворот «{gate}»: срок записи — {why}",
            "--text", f"Запись карантина гейта «{gate}» (карточка {card}): {why}. Срок кончится до "
                      "поезда — продлить с причиной или починить гейт, пока выпуск не встал."])
    return failed


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--сроки", dest="deadlines", action="store_true")
    ap.add_argument("--сейчас", dest="now")
    ap.add_argument("--сторож", dest="watch", action="store_true")
    ap.add_argument("--продлить", dest="renew", action="store_true")
    ap.add_argument("--часов", dest="hours", type=float)
    ap.add_argument("--гейт", dest="gate")
    ap.add_argument("--срез", dest="slice")
    ap.add_argument("--имена", dest="names", default="")
    for flag, dest in (("--карантин", "quarantine"), ("--карта", "devmap"), ("--журнал", "journal"),
                       ("--прогон", "run"), ("--сегодня", "today")):
        ap.add_argument(flag, dest=dest)
    ap.add_argument("--красных", dest="red", type=int)
    args = ap.parse_args()
    if args.gate is None and args.red is None and not (args.deadlines or args.watch or args.renew or args.slice):
        ap.error("нужен --красных (суд прогона), --гейт (суд одного имени), --срез, --сроки, --сторож или --продлить")
    if args.hours is None:
        key, default = ("QUARANTINE_WATCH_HOURS", WATCH_HOURS) if args.watch or args.renew else ("QUARANTINE_ALERT_HOURS", ALERT_HOURS)
        args.hours = float(os.environ.get(key) or config.из_файла(config.путь_harness_conf()).get(key) or default)
    if args.watch or args.renew:  # пути по умолчанию — боевые: расписание зовёт сторожа без доводов
        args.quarantine = args.quarantine or str(ROOT / "harness/config/gates-quarantine.yaml")
        args.devmap = args.devmap or os.environ.get("HARNESS_DEVMAP") or str(ROOT / "dev-map.yaml")
    try:
        if args.watch:
            # Под кроном: событие запуска и метка жизни ставит events.run, иначе смерть сторожа не видна.
            return events.run(SRC, lambda: watch(args), journal="gates-quarantine-watch",
                              name="gates-quarantine-watch", heartbeat="gates-quarantine")
        if args.renew:
            return renew(args)
        if args.slice:
            return slice_plan(args)
        if args.deadlines:
            return judge_deadlines(args)
        return judge_gate(args) if args.gate else judge(args)
    except Exception as err:  # суд упал — это красный, а не молчание
        print(f"ПЛОХО · суд карантина упал: {err}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
