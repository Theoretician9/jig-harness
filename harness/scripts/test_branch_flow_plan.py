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
    print(f"ПЛАН НА КАРТЕ: путей {paths}, неудач {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
