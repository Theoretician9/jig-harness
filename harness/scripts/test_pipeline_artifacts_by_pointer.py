#!/usr/bin/env python3
"""Пробы гейта трубы: бумага шага по ссылке карточки (поле `бумаги`).

Спека — каталог задачи, связь с ней — трейлер Dev-Map. Ночью 29.11 три
закрытия прошли дверью FORCE: план лежал в docs/plans, ревью кода — по фазам,
мутации — журналами по механизму, а гейт знал только жёсткие имена.

    python3 scripts/test_pipeline_artifacts_by_pointer.py

Стенд — временный каталог; для мутаций — свой git из test_mutations_step.py
(коммиты с трейлером, подставные таблицы мутаций).

Двери для мутационного прогона ([[probe-loads-the-live-mechanism]]):
    HARNESS_ACCEPTANCE       путь acceptance.py под пробой
    HARNESS_CHECK_PIPELINE   путь check-pipeline.py под пробой
Последняя строка: `бумага по ссылке: N путей, F ПЛОХО`.
"""
from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from selftest_cases import Cases  # noqa: E402

ACCEPTANCE = Path(os.environ.get("HARNESS_ACCEPTANCE") or HERE / "acceptance.py")
CHECK_PIPELINE = Path(os.environ.get("HARNESS_CHECK_PIPELINE") or HERE / "check-pipeline.py")

cases = Cases()
check = cases.check


def load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# Стенд с git и подставными таблицами мутаций — общий с пробами шага мутаций.
step = load(HERE / "test_mutations_step.py", "mutations_step_stand")
MECHANISM, SECOND, GREEN = step.MECHANISM, step.SECOND, step.GREEN


def put(root: Path, rel: str, text: str) -> str:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return rel


def card(task: str, **papers) -> dict:
    return {"id": task, "бумаги": papers} if papers else {"id": task}


def has(debts: list, *words: str) -> bool:
    return any(all(w in б for w in words) for б in debts)


def probe_plan(cp, root: Path) -> None:
    t = "hr.p"
    plan = put(root, "docs/plans/2026-11-26-limit-switch.md", "# план\nФ0\n")
    check("П1 бумаги.план на непустой файл вне .tasks — зелено", [],
          cp.проверить(card(t, план=plan), root, ["план"]))

    empty = put(root, "docs/plans/2026-11-29-пустой.md", "  \n")
    got = cp.проверить(card(t, план=empty), root, ["план"])
    check("П2 БОЛЬНОЙ: бумаги.план на пустой файл (одни пробелы) — «пуста» с путём", True,
          has(got, "пуст", empty))

    got = cp.проверить(card(t, план="docs/plans/нет-такого.md"), root, ["план"])
    check("П3 БОЛЬНОЙ: бумаги.план на несуществующий файл — красно с путём", True,
          has(got, "docs/plans/нет-такого.md"))

    got = cp.проверить(card("hr.p-none"), root, ["план"])
    check("П4 контроль: ссылки нет, .tasks/<id>/план.md нет — красно, как сейчас", True,
          has(got, ".tasks/hr.p-none/план.md"))

    outside = root.parent / "чужой-план.md"
    outside.write_text("# чужое\n", encoding="utf-8")
    (root / ".tasks" / t).mkdir(parents=True, exist_ok=True)
    (root / ".tasks" / t / "план-ссылка.md").symlink_to(outside)
    got = cp.проверить(card(t, план=f".tasks/{t}/план-ссылка.md"), root, ["план"])
    check("П5 БОЛЬНОЙ: бумаги.план — симлинк на файл вне корня — «симлинком»", True,
          has(got, "симлинком"))


def probe_review(cp, root: Path) -> None:
    t = "hr.r"
    a = put(root, f".tasks/{t}/ревью-ф1а.md", "CRITICAL 0\n")
    b = put(root, f".tasks/{t}/ревью-финал.md", "MAJOR 0\n")
    check("Р1 бумаги.ревью_кода списком из двух непустых — зелено", [],
          cp.проверить(card(t, ревью_кода=[a, b]), root, ["ревью_кода"]))

    check("Р2 бумаги.ревью_кода строкой — зелено, как сейчас", [],
          cp.проверить(card(t, ревью_кода=b), root, ["ревью_кода"]))

    empty = put(root, f".tasks/{t}/ревью-ф2.md", "")
    got = cp.проверить(card(t, ревью_кода=[a, empty]), root, ["ревью_кода"])
    check("Р3 БОЛЬНОЙ: в списке ревью пустой файл — «пуста» именно с ним", True,
          has(got, "пуст", empty) and not has(got, a))

    missing = f".tasks/{t}/ревью-ф3.md"
    got = cp.проверить(card(t, ревью_кода=[a, missing]), root, ["ревью_кода"])
    check("Р4 БОЛЬНОЙ: в списке ревью несуществующий — красно именно с ним", True,
          has(got, missing) and not has(got, a))

    got = cp.проверить(card(t, ревью_кода=[]), root, ["ревью_кода"])
    check("Р5 БОЛЬНОЙ: пустой список ревью — красно", True, bool(got))

    got = cp.проверить(card("hr.r-none"), root, ["ревью_кода"])
    check("Р6 контроль: ссылки нет, harness-code-review.md нет — красно, как сейчас", True,
          has(got, ".tasks/hr.r-none/harness-code-review.md"))


def log_text(mechanism: str, tail: str) -> str:
    return (f"очередь: заявка --механизм {mechanism} подана\n"
            f"заход  с 29.11 02:23:03\n2026-11-29 02:23:21  {tail}\n")


def committed_log(stand, task: str, mechanism: str, tail: str) -> str:
    rel = f".tasks/{task}/мутации-{Path(mechanism).stem}.log"
    put(stand.root, rel, log_text(mechanism, tail))
    stand.git("add", rel)
    stand.git("commit", "-q", "-m", f"журнал мутаций\n\nDev-Map: {task}")
    return rel


def mut(cp, stand, task: str, **papers) -> list:
    return cp.проверить(card(task, **papers), stand.root, ["мутации"])


def probe_mutations(cp, stand) -> None:
    stand.commit("hr.m-ok", MECHANISM)
    rel = committed_log(stand, "hr.m-ok", MECHANISM, GREEN)
    check("М1 бумаги.мутации {механизм: журнал} с итогом «дыр 0» — зелено", [],
          mut(cp, stand, "hr.m-ok", мутации={MECHANISM: rel}))

    stand.commit("hr.m-holes", MECHANISM)
    rel = committed_log(stand, "hr.m-holes", MECHANISM, GREEN.replace("дыр 0", "дыр 9"))
    got = mut(cp, stand, "hr.m-holes", мутации={MECHANISM: rel})
    check("М2 БОЛЬНОЙ: журнал по ссылке с итогом «дыр 9» — красно с механизмом", True,
          has(got, MECHANISM, "дыр 9"))

    stand.commit("hr.m-short", MECHANISM)
    rel = committed_log(stand, "hr.m-short", MECHANISM, GREEN + "\nмутация НЕДОГНАНА: срок")
    got = mut(cp, stand, "hr.m-short", мутации={MECHANISM: rel})
    check("М3 БОЛЬНОЙ: журнал по ссылке «НЕДОГНАНА» — красно", True,
          has(got, MECHANISM, "НЕДОГНАН"))

    stand.commit("hr.m-gone", MECHANISM)
    rel = committed_log(stand, "hr.m-gone", MECHANISM,
                        "очередь: дерево заявки ушло — заявка закрыта, команда не звана")
    got = mut(cp, stand, "hr.m-gone", мутации={MECHANISM: rel})
    check("М4 БОЛЬНОЙ: журнал без итога прибора («команда не звана») — красно", True,
          has(got, MECHANISM, "нет итога"))

    stand.commit("hr.m-missing", MECHANISM)
    rel = ".tasks/hr.m-missing/мутации-m.log"
    got = mut(cp, stand, "hr.m-missing", мутации={MECHANISM: rel})
    check("М5 БОЛЬНОЙ: ссылка на несуществующий журнал — красно с путём", True, has(got, rel))

    stand.commit("hr.m-two", MECHANISM, SECOND)
    rel = committed_log(stand, "hr.m-two", MECHANISM, GREEN)
    got = mut(cp, stand, "hr.m-two", мутации={MECHANISM: rel})
    check("М6 БОЛЬНОЙ: два механизма, журнал на один — «нет журнала» у второго", True,
          has(got, SECOND, "нет журнала") and not has(got, MECHANISM))

    stand.commit("hr.m-stale", MECHANISM)
    rel = committed_log(stand, "hr.m-stale", MECHANISM, GREEN)
    stand.commit("hr.m-stale", MECHANISM)
    got = mut(cp, stand, "hr.m-stale", мутации={MECHANISM: rel})
    check("М7 БОЛЬНОЙ: механизм правлен после коммита журнала — «старше правки»", True,
          has(got, "старше правки", MECHANISM))

    stand.commit("hr.m-loose", MECHANISM)
    rel = put(stand.root, ".tasks/hr.m-loose/мутации-m.log", log_text(MECHANISM, GREEN))
    got = mut(cp, stand, "hr.m-loose", мутации={MECHANISM: rel})
    check("М8 БОЛЬНОЙ: журнал по ссылке не закоммичен — «не закоммичен»", True,
          has(got, "не закоммичен"))

    stand.commit("hr.m-abs", MECHANISM)
    got = mut(cp, stand, "hr.m-abs", мутации={MECHANISM: "/var/log/harness/lf2r-mut.log"})
    check("М9 БОЛЬНОЙ: абсолютный путь в /var/log — «абсолютный»", True,
          has(got, "абсолютный"))

    stand.commit("hr.m-none", MECHANISM)
    got = mut(cp, stand, "hr.m-none")
    check("М10 контроль: ссылки нет, мутации.log нет — красно, как сейчас", True,
          has(got, "нет .tasks/hr.m-none/мутации.log"))

    stand.commit("hr.m-shared", MECHANISM, SECOND)
    rel = put(stand.root, ".tasks/hr.m-shared/общий.log",
              f"=== мутации задачи hr.m-shared\n--- {MECHANISM}\n"
              f"{GREEN.replace('дыр 0', 'дыр 3')}\n--- {SECOND}\n{GREEN}\n")
    stand.git("add", rel)
    stand.git("commit", "-q", "-m", "журнал мутаций\n\nDev-Map: hr.m-shared")
    got = mut(cp, stand, "hr.m-shared", мутации={MECHANISM: rel, SECOND: rel})
    check("М11 БОЛЬНОЙ: общий журнал с разделами — механизм судит СВОЙ раздел (дыр 3)", True,
          has(got, MECHANISM, "дыр 3") and not has(got, SECOND))

    stand.commit("hr.m-dirty", MECHANISM)
    rel = committed_log(stand, "hr.m-dirty", MECHANISM, GREEN.replace("дыр 0", "дыр 5"))
    put(stand.root, rel, log_text(MECHANISM, GREEN))
    got = mut(cp, stand, "hr.m-dirty", мутации={MECHANISM: rel})
    check("М12 БОЛЬНОЙ: закоммичен красный журнал, в дереве переписан в зелёный — красно", True,
          has(got, "правлен после коммита"))


def main() -> int:
    acc = load(ACCEPTANCE, "acceptance_under_test")
    cp = load(CHECK_PIPELINE, "check_pipeline_under_test")
    cp._SIBLINGS["acceptance"] = acc
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        os.environ["GIT_CEILING_DIRECTORIES"] = str(tmp)
        for name, probe in (
                ("план", lambda: probe_plan(cp, tmp / "plan")),
                ("ревью", lambda: probe_review(cp, tmp / "review")),
                ("мутации", lambda: probe_mutations(cp, step.Stand(tmp / "mut")))):
            try:
                probe()
            except Exception as error:  # упавший судья — красный путь, а не трассировка
                check(f"{name}: судья отвечает", "ответ", f"{type(error).__name__}: {error}")
    print(f"бумага по ссылке: {cases.paths} путей, {cases.failures} ПЛОХО")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
