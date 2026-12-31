#!/usr/bin/env python3
"""Проба плана на вкладке живой карты: dev-plan.yaml сверен со спекой, доля и просрочка считаются верно.

Сверка — с разделом 4 спеки: этапы и их порядок, сроки, пункты этапа 0, наборы шагов. Дверь для
мутаций — BRANCH_PLAN_ROOT: корень со своими dev-plan.yaml и спекой. У копии плана нет — судится
только счёт на своём стенде.

Прогон: python3 scripts/test_branch_flow_plan.py
Последняя строка: «ПЛАН НА КАРТЕ: путей N, неудач M».
"""
import contextlib
import datetime as dt
import io
import os
import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import branch_flow_plan as bp  # noqa: E402

ROOT = Path(os.environ.get("BRANCH_PLAN_ROOT") or HERE.parent)
paths = failures = 0


def check(good, name, seen="") -> None:
    global paths, failures
    paths += 1
    failures += not good
    print(f"ок  · {name}" if good else f"ПЛОХО · {name}: {str(seen)[:500]}")


def spec_stages(text: str) -> list:
    """[(номер или None, имя, срок, {шаг: печать строки} по порядку, {номер пункта: (имя, срок, печать)})] раздела 4.
    В печать пункта клетка «Сейчас» не входит: она меняется каждый день, а обещание — нет."""
    section = re.search(r"^## 4\. .*?(?=^## )", text, re.M | re.S)[0]
    found = []
    for part in re.split(r"^### ", section, flags=re.M)[1:]:
        head = part.splitlines()[0]
        named = re.match(r"(?:Этап (\d+)\. )?(.+?) \((.+?)\)", head)
        if not named:
            continue
        cells = [[c.strip() for c in line.strip("|").split("|")] for line in part.splitlines() if line.startswith("| ")]
        steps = {row[0]: bp.seal(row) for row in cells if re.fullmatch(r"[А-Я]\d+[а-я]?", row[0])}
        points = {int(row[0]): (re.search(r"\*\*(.+?)\*\*", row[1])[1], row[4], bp.seal([row[1], *row[3:]])) for row in cells if row[0].isdigit()}
        found.append((named[1] and int(named[1]), named[2], named[3], steps, points))
    return found


def last_day(text: str) -> tuple:
    day, month = re.findall(r"(\d\d)\.(\d\d)", text)[-1]
    return int(day), int(month)


def case_spec(plan: dict) -> None:
    spec = spec_stages((ROOT / plan["спека"]).read_text(encoding="utf-8"))
    stages = plan["этапы"]
    check(len(spec) >= 6, "этапы спеки прочитаны", spec)
    check([(s.get("номер"), s["в_спеке"]["имя"], s["в_спеке"]["срок"]) for s in stages] == [row[:3] for row in spec],
          "этапы, порядок и сроки — как в спеке", [row[:3] for row in spec])
    check(set(plan["шаги"]) == {step for row in spec for step in row[3]} and all(set(w) == {"что", "даёт", "готово", "печать"} for w in plan["шаги"].values()),
          "у каждого шага спеки есть слова, лишних нет", set(plan["шаги"]) ^ {step for row in spec for step in row[3]})
    seals = {step: mark for row in spec for step, mark in row[3].items()}
    stale = [step for step, words in plan["шаги"].items() if words["печать"] != seals.get(step)]
    check(not stale, "строка шага в спеке прежняя; сменилась — перечитать слова и обновить печать", {s: seals.get(s) for s in stale})
    text = (ROOT / plan["спека"]).read_text(encoding="utf-8")
    was = next(i["файлы"]["было"] for i in stages[0]["пункты"] if i.get("файлы"))
    check(f"было {was}" in text, "сколько больших файлов было — из спеки", was)
    for stage, (_, name, term, steps, points) in zip(stages, spec):
        days = re.search(r"сутки \d+–(\d+)", term)
        end = plan["начало"] + dt.timedelta(days=int(days[1]) - 1) if days else None
        check(stage["срок"] == end if end else (stage["срок"].day, stage["срок"].month) == last_day(term), f"«{name}»: срок числом сходится", stage["срок"])
        if points:
            mine = {i["номер"]: (i["в_спеке"]["имя"], i["в_спеке"]["срок"], i["в_спеке"]["печать"]) for i in stage["пункты"]}
            check(mine == points, f"«{name}»: пункты, сроки и условия — как в спеке", points)
        else:
            check(stage["шаги"] == list(steps), f"«{name}»: шаги и их порядок — как в спеке", set(stage["шаги"]) ^ set(steps))
    # Срок пункта числом: последняя дата клетки до оценок и ссылок на другие шаги.
    for item in stages[0]["пункты"]:
        days = {(int(d), int(m)) for d, m in re.findall(r"(\d\d)\.(\d\d)", item["в_спеке"]["срок"])}
        check((item["срок"].day, item["срок"].month) == max(days, key=lambda d: (d[1] < 6, d[1], d[0])), f"пункт {item['номер']}: срок числом — последний день из спеки", days)


def case_count() -> None:
    day = dt.date(2026, 12, 29)
    later = day + dt.timedelta(days=9)
    words = {"что": "Шаг", "даёт": "польза", "готово": "сделан"}
    data = {"начало": day, "шаг_карточки": {"hr.a": "У1", "hr.old": "У1", "hr.p": "П"}, "шаги": {"У1": words, "У2": words}, "этапы": [
        {"номер": 0, "имя": "Нулевой", "срок": day, "пункты": [
            {"номер": 1, "имя": "Первый", "в_спеке": {}, "срок": day, "карточки": ["hr.x", "hr.y", "hr.z", "hr.b"], "ждёт": "места"},
            {"номер": 2, "имя": "Письма", "в_спеке": {}, "срок": later, "новые": ["hr.evo-*"]},
            {"номер": 3, "имя": "Код", "в_спеке": {}, "срок": later, "карточки": ["hr.code"], "файлы": {"было": 5, "что_за_файл": {"a.py": "Первый файл"}},
             "большие": [("a.py", 3000), ("b.py", 1300)]}]},
        {"номер": 1, "имя": "Следующий", "срок": later, "шаги": ["У1", "У2"]},
        {"номер": 2, "имя": "Дальний", "срок": later, "шаги": []}]}
    cards = {"hr.x": {"status": "test"}, "hr.y": {"status": "plan"}, "hr.z": {"status": "wip"}, "hr.b": {"status": "plan", "blocked": "чего-то"},
             "hr.a": {"status": "plan"}, "hr.p": {"status": "plan"}, "hr.code": {"status": "wip"},
             "hr.evo-new": {"status": "wip", "заведено": "2026-12-30"}, "hr.evo-old": {"status": "plan", "заведено": "2026-11-01"},
             "hr.done": {"status": "done"}}
    plan = bp.Plan(data)
    now = dt.datetime(2026, 12, 30, 12).astimezone().timestamp()
    titles = lambda task, card: (f"имя {task}", None, None)  # noqa: E731
    view = plan.view(cards, {"hr.evo-new": "проверяется"}, {"b.py": "в_очереди"}, titles, now)
    zero_sum = view["сейчас"]
    first, letters, code = zero_sum["пункты"]
    check((first["осталось"], first["сделано"], first["просрочен"]) == (3, 1, True), "осталось и сделано по статусам, срок прошёл — просрочен", first)
    check((first["ждут_проверки"], zero_sum["ждут_проверки"], view["дальше"]["ждут_проверки"], first["готовые_ждут"]) == (1, 1, 0, ["имя hr.x"]),
          "сделанное, но не проверенное — отдельным числом", first)
    check([(t["id"], t["где"]) for t in first["задачи"]] == [("hr.b", "ждёт"), ("hr.z", "статус не определён"), ("hr.y", "не начата")],
          "место задачи без ветки: ждёт, не определён, не начата — без догадок", first["задачи"])
    check((letters["осталось"], letters["позже"]["осталось"], letters["позже"]["задачи"][0]["где"]) == (0, 1, "проверяется"),
          "пришедшее после начала плана — отдельным числом, место — по его ветке", letters)
    check((code["осталось"], code["сделано"], [f["имя"] for f in code["файлы"]]) == (2, 3, ["b.py", "Первый файл"]),
          "порядок в коде: счёт по списку больших файлов, двинутый — первым", code)
    rows = [{"имя": name, "где": "не начата", "ранг": 0} for name in (bp.NEW_LETTER, "Дело", bp.NEW_LETTER)]
    check([(r["имя"], r.get("штук")) for r in plan.gathered(rows)] == [("Дело", None), (f"{bp.NEW_LETTER}: 2", 2)], "безымянные письма — одной строкой с числом", plan.gathered(rows))
    step = view["дальше"]["шаги"][0]
    check((view["дальше"]["имя"], step["осталось"], step["сделано"]) == ("Следующий", 1, 1), "следующий этап назван, карточка из архива — сделана", step)
    check([s["имя"] for s in view["потом"]] == ["Дальний"], "остальные этапы — потом", view["потом"])
    check(view["вне_плана"] == 2, "открытые вне плана сочтены, закрытые — нет", view["вне_плана"])
    check(plan.label(["hr.p"], cards) == "Вне плана" and plan.label(["hr.p", "hr.evo-new"], cards) == "План: Письма", "ветка знает свой пункт")


def line_stand(statuses: dict) -> tuple:
    """Четыре вехи по одному шагу: statuses — {карточка: статус}; шаг «Ш4» — без карточек."""
    words = {"что": "Шаг", "даёт": "польза", "готово": "сделан"}
    day = dt.date(2026, 12, 29)
    data = {"начало": day, "шаг_карточки": {"hr.a": "Ш1", "hr.b": "Ш2", "hr.c": "Ш3"}, "шаги": {f"Ш{n}": words for n in range(1, 5)},
            "этапы": [{"номер": n, "имя": f"Веха {n}", "срок": day, "шаги": [f"Ш{n}"]} for n in range(1, 5)]}
    cards = {task: {"status": statuses.get(task, "plan"), "when": {"done": f"2026-12-{done}"}} for task, done in (("hr.a", 28), ("hr.b", 30), ("hr.c", 31))}
    return data, cards


def shown_line(data: dict, cards: dict, places=None, titles=lambda task, card: (task, None, None)) -> dict:
    view = bp.Plan(data).view(cards, places or {}, {}, titles, dt.datetime(2026, 12, 30, 12).astimezone().timestamp())
    names = [(view.get(key) or {}).get("имя") for key in ("прошлая", "сейчас", "дальше")]
    return {**view, "линия": (*names, [stage["имя"] for stage in view["потом"]])}


def case_line() -> None:
    """Линия вех: закрылась текущая — всё сдвинулось само, прошлая всегда одна."""
    line = shown_line(*line_stand({}))["линия"]
    check(line == (None, "Веха 1", "Веха 2", ["Веха 3", "Веха 4"]), "закрытых вех нет — прошлой на линии нет", line)
    view = shown_line(*line_stand({"hr.a": "test"}))
    check(view["линия"] == ("Веха 1", "Веха 2", "Веха 3", ["Веха 4"]), "закрылась текущая веха — линия сдвинулась", view["линия"])
    check((view.get("прошлая") or {}).get("закрыта") == "28.12", "веха закрыта днём последней задачи", view.get("прошлая"))
    line = shown_line(*line_stand({"hr.a": "done", "hr.b": "done"}))["линия"]
    check(line == ("Веха 2", "Веха 3", "Веха 4", []), "закрылась и следующая — прежняя прошлая ушла", line)
    line = shown_line(*line_stand({"hr.a": "done", "hr.c": "done"}))["линия"]
    check(line == ("Веха 3", "Веха 2", "Веха 4", []), "веха закрылась раньше своей очереди — она прошлая, а не следующая", line)

    data, cards = line_stand({"hr.a": "done", "hr.b": "done", "hr.c": "done"})
    cards["hr.b"]["when"] = {"tested": dt.date(2027, 1, 2)}
    line = shown_line(data, cards)["линия"]
    check(line == ("Веха 2", "Веха 4", None, []), "прошлая — закрытая последней, а не последняя в плане", line)

    data, cards = line_stand({"hr.a": "done"})
    data["этапы"][0]["шаги"] = ["Ш1", "Ш4"]
    view = shown_line(data, cards)
    check(view["линия"][:2] == (None, "Веха 1"), "пачка без задач не даёт вехе закрыться", view["линия"])
    data["этапы"][1]["шаги"] = ["Ш2", "Ш1"]
    taken = shown_line(data, cards)["дальше"]["шаги"][1].get("взят")
    check(taken == {"веха": "Веха 1", "пачка": None}, "шаг, взятый другой вехой, назван её именем", taken)

    data, cards = line_stand({"hr.a": "done"})
    data["этапы"] = data["этапы"][:1]
    data["шаг_карточки"]["hr.d"] = "Ш1"
    cards["hr.d"] = {"status": "done"}
    view = shown_line(data, cards)
    check(view["линия"] == ("Веха 1", None, None, []), "единственная веха закрыта — осталась прошлой", view["линия"])
    check((view.get("прошлая") or {"закрыта": "?"})["закрыта"] is None, "у одной задачи дня нет — веха закрыта без даты", view.get("прошлая"))
    cards["hr.a"]["status"] = "wip"
    line = shown_line(data, cards)["линия"]
    check(line == (None, "Веха 1", None, []), "единственная веха в работе — она текущая", line)


def case_states() -> None:
    """Состояние — у каждой задачи, у ждущей сказано чего; доли пачки сходятся со счётом."""
    data, _ = line_stand({})
    tasks = [f"hr.t{n}" for n in range(100)]
    data["шаг_карточки"] = dict.fromkeys(tasks, "Ш1")
    cards = {task: {"status": "done" if n < 40 else "plan"} for n, task in enumerate(tasks)}
    places = {task: "пишется" for task in tasks[40:50]} | {task: "слита" for task in tasks[50:65]}
    cards["hr.t70"]["blocked"] = "ждёт ответа владельца"
    cards["hr.t71"]["blocked"] = "ждёт слияния worktree-agent-ab0988155aaba3895"
    first = shown_line(data, cards, places)["сейчас"]
    step = first["шаги"][0]
    check(step.get("доли") == {"сделано": 40, "делается": 10, "ждёт": 17, "не начата": 33}, "сотня задач: доли сходятся", step.get("доли"))
    empty = shown_line(*line_stand({}))["потом"][1]["шаги"][0]
    check(empty.get("доли") == {"сделано": 0, "делается": 0, "ждёт": 0, "не начата": 0}, "пустая пачка: доли нулевые", empty.get("доли"))
    waits = {row["id"]: (row.get("состояние"), row.get("ждёт")) for row in step["задачи"]}
    check(len(waits) == 60 and waits["hr.t50"] == ("ждёт", "проверки на работающей системе"), "ждущая задача говорит, чего ждёт", waits.get("hr.t50"))
    check((waits["hr.t70"][1], waits["hr.t71"][1]) == ("ответа владельца", None),
          "причина из карточки — словами, служебная не показана", (waits["hr.t70"], waits["hr.t71"]))
    check(set(bp.STATES) == set(bp.PLACES), "у каждого места есть состояние")

    names = {"hr.t50": "say() определена 42 раза", "hr.t51": "Поиск писем быстрее", "hr.t0": bp.NEW_LETTER, "hr.t1": bp.NEW_LETTER, "hr.t2": "Правка lib/git.py"}
    step = shown_line(data, cards, places, lambda task, card: (names.get(task, "Дело"), None, None))["сейчас"]["шаги"][0]
    coded = {row["id"]: row.get("без_названия") for row in step["задачи"]}
    check((coded["hr.t50"], coded["hr.t51"]) == (True, False), "название из кода помечено, человеческое нет", coded)
    done = step.get("готовые") or []
    check(len(done) == 39 and done[-2:] == [f"{bp.NEW_LETTER}: 2", f"{bp.NO_NAME}: 1"], "сделанные без названия — одной строкой с числом", done[-3:])


def case_mutations(plan: dict) -> None:
    """Сверка ловит перестановку шагов, подмену критерия и срока: судим своим же судом на испорченной копии спеки."""
    global paths, failures
    text = (ROOT / plan["спека"]).read_text(encoding="utf-8")
    lines = text.splitlines()
    second, third = (next(n for n, line in enumerate(lines) if line.startswith(f"| {step} |")) for step in ("У2", "У3"))
    swapped = list(lines)
    swapped[second], swapped[third] = lines[third], lines[second]
    spoiled = {"перестановка шагов": "\n".join(swapped), "подмена критерия шага": text.replace("дольше 360 мин", "дольше 60 мин"),
               "подмена условия пункта": text.replace("11 дефектов в master, копиям отвечено", "5 дефектов в master"),
               "сдвиг срока этапа": text.replace("(сутки 1–4, 32 ветки)", "(сутки 1–6, 32 ветки)")}
    for name, broken in spoiled.items():
        with tempfile.TemporaryDirectory(prefix="test-branch-flow-") as tmp:
            target = Path(tmp) / plan["спека"]
            target.parent.mkdir(parents=True)
            target.write_text(broken, encoding="utf-8")
            kept, root = (paths, failures), ROOT
            globals()["ROOT"] = Path(tmp)
            with contextlib.redirect_stdout(io.StringIO()):
                case_spec(plan)
            red = failures - kept[1]
            globals()["ROOT"] = root
            paths, failures = kept
        check(broken != text and red > 0, f"{name} в спеке — красно", red)


def main() -> int:
    plan = bp.load(ROOT)
    if plan:
        case_spec(plan)
        case_mutations(plan)
    case_count()
    case_line()
    case_states()
    print(f"ПЛАН НА КАРТЕ: путей {paths}, неудач {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
