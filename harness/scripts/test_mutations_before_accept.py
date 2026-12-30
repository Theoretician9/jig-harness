#!/usr/bin/env python3
"""Probes of the "mutations" step judged at acceptance, written BEFORE its code.

Task hr.mutations-before-accept (plan 2026-10-28, item 4a/4b). The shift used
to wait for mutations before `test` (a third of a big task's time). Now the
step is debt: the task goes to `test`, acceptance refuses `принято` while the
debt is open, and the night run of the task's mechanisms closes it (holes 0)
or raises a "weak probe" card (holes found).

That debt mode is a knob: it holds only while `шаги_приёмки` lists the step.
The live knob lists it (owner's decision 30.11, see scripts/test_mutations_step.py
case 16); the debt cases still run on a stand knob and a stand git with real
`Dev-Map:` commits, so they hold whichever way the knob is set.

    python3 scripts/test_mutations_before_accept.py

Doors for mutation runs ([[probe-loads-the-live-mechanism]]):
    HARNESS_ACCEPTANCE       path of acceptance.py under test
    HARNESS_CHECK_PIPELINE   path of check-pipeline.py under test
Last line: `мутации до принятия: случаев N, падений F`.
"""
from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from selftest_cases import Cases  # noqa: E402
from stand import git_with  # noqa: E402

ACCEPTANCE = Path(os.environ.get("HARNESS_ACCEPTANCE") or HERE / "acceptance.py")
CHECK_PIPELINE = Path(os.environ.get("HARNESS_CHECK_PIPELINE") or HERE / "check-pipeline.py")
TASK = "hr.mut-probe"
MECHANISM = "scripts/m.py"

cases = Cases()
check = cases.check

# Подставной прибор мутаций: режим берётся из среды, как у боевого — из таблицы.
STUB_PROBE = '''#!/usr/bin/env python3
import os, sys
mode = os.environ["STUB_MUT_MODE"]
if mode == "none":
    print("mutation-probe: записей для механизма нет: " + sys.argv[-1])
    sys.exit(2)
holes = 0 if mode == "clean" else 2
print("2026-10-29 06:00:00  === мутационная проба: покраснели как надо 3, дыр %d, из кэша 0 ===" % holes)
sys.exit(holes)
'''

MAP = '''version: 1
lines:
  - id: harness
    layer: infra
    name: "Ядро"
    tasks:
      - id: hr.mut-probe
        status: test
        title: "Проба долга мутаций"
        summary: "x"
'''


def load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


STAND_PROBES = f"""пробы:
  scripts/test_m.py:
    механизм: {MECHANISM}
    доказательство: python3 scripts/test_m.py
    подмена: HARNESS_M
    мутация:
    - 's@a@b@'
"""


git = git_with(env={"GIT_AUTHOR_NAME": "p", "GIT_AUTHOR_EMAIL": "p@s",
                     "GIT_COMMITTER_NAME": "p", "GIT_COMMITTER_EMAIL": "p@s"})


def commit(root: Path, task: str = TASK) -> str:
    """Коммит задачи в механизм с записями мутаций; отдаёт его sha."""
    path = root / MECHANISM
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write("x = 1\n")
    git(root, "add", MECHANISM)
    git(root, "commit", "-q", "-m", f"правка\n\nDev-Map: {task}")
    return git(root, "rev-parse", "HEAD")


def stand(root: Path) -> str:
    """Свой git и своя таблица мутаций: механизм задачи судится по коммитам."""
    git(root, "init", "-q")
    config = root / "harness" / "config"
    config.mkdir(parents=True)
    (config / "probe-mutations.yaml").write_text(STAND_PROBES, encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "стенд")
    return commit(root)


def write_log(root: Path, sha: str, body: str) -> Path:
    log = root / ".tasks" / TASK / "мутации.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(f"коммит {sha}\n--- {MECHANISM}\n{body}\n", encoding="utf-8")
    return log


def summary(holes: int) -> str:
    return f"=== мутационная проба: покраснели как надо 3, дыр {holes}, из кэша 0 ==="


class FakePrice:
    """Цена без git: признаки задают уровень прямо."""

    @staticmethod
    def цена(признаки, веса):
        return признаки["значение"]

    @staticmethod
    def уровень(значение, пороги):
        return "крупная" if значение >= 6 else "мелкая"


def stand_settings(deferred: list) -> dict:
    return {"шаги": {"крупная": ["спека", "мутации"]}, "шаги_приёмки": deferred,
            "веса": {}, "пороги": {}}


def deferred_by(cp, settings: dict):
    """Отложенные шаги карточки — по стендовому пульту, судьёй пайплайна."""
    return lambda задача, корень: cp.шаги_закрытия(FakePrice, settings, {"значение": 10},
                                                   задача)[2]


def probe_pipeline(cp) -> None:
    deferred = {"шаги_приёмки": ["мутации"]}
    check("шаги делятся: мутации — до принятия, остальное — до test",
          (["спека"], ["мутации"]),
          cp.до_test_и_до_принятия(deferred, ["спека", "мутации"]))
    check("без ключа пульта ничего не откладывается",
          (["спека", "мутации"], []),
          cp.до_test_и_до_принятия({}, ["спека", "мутации"]))
    live = cp._модуль_цены().конфиг()
    # Пустой список законен: в пакете мутации судятся до test, у хозяина харнеса — при приёмке.
    check("живой пульт: к приёмке отложены разве что мутации, и они в списках уровней",
          (True, True),
          (set(live.get("шаги_приёмки") or []) <= {"мутации"},
           all("мутации" in ((live.get("шаги") or {}).get(л) or [])
               for л in ("мелкая", "обычная", "крупная"))))
    card = {"id": TASK, "status": "test", "when": {"started": "2026-10-29"}}
    settings = stand_settings(["мутации"])
    check("переход в test не требует отложенных мутаций (состояние test)",
          ["спека"], cp.шаги_под_состояние(settings, card))
    check("закрытие крупной: до test без мутаций, мутации — долг приёмки",
          (10, ["спека"], ["мутации"]),
          cp.шаги_закрытия(FakePrice, settings, {"значение": 10}, card))
    check("пульт без шаги_приёмки: мутации судятся до test, долга приёмки нет",
          (10, ["спека", "мутации"], []),
          cp.шаги_закрытия(FakePrice, stand_settings([]), {"значение": 10}, card))


def probe_debt(acc, root: Path) -> None:
    sha = stand(root)
    debt = acc.долг_мутаций(TASK, root, ["мутации"])
    check("нет журнала — долг называет мутации.log", True, "мутации.log" in str(debt))
    check("шаг не отложен — долга нет", None, acc.долг_мутаций(TASK, root, []))
    write_log(root, sha, summary(2))
    check("журнал с дырами — долг называет дыры", True,
          "дыр 2" in str(acc.долг_мутаций(TASK, root, ["мутации"])))
    write_log(root, sha, summary(0))
    check("свежий журнал «дыр 0» — долга нет", None,
          acc.долг_мутаций(TASK, root, ["мутации"]))
    write_log(root, sha, "мутаций не прогнано")
    check("журнал без итога — долг", True,
          acc.долг_мутаций(TASK, root, ["мутации"]) is not None)
    write_log(root, sha, summary(0))
    commit(root)
    check("журнал «дыр 0» старше правки задачи — долг", True,
          "старше правки" in str(acc.долг_мутаций(TASK, root, ["мутации"])))


def probe_verdict(acc, cp, root: Path) -> None:
    sha = stand(root)
    acc.прогнать = lambda команда, корень, *a, **k: (0, "ПРОЙДЕН")
    card = {"id": TASK, "status": "test", "when": {"started": "2026-10-29"},
            "проверка": {"команда": "python3 scripts/x.py --selftest", "ждём": "ПРОЙДЕН"}}
    acc.шаги_приёмки_карточки = deferred_by(cp, stand_settings(["мутации"]))
    verdict = acc.судить(card, root)
    check("БОЛЬНОЙ: открытый долг мутаций не даёт принять", "ждёт-мутаций",
          verdict.get("исход"))
    acc.шаги_приёмки_карточки = deferred_by(cp, stand_settings([]))
    check("пульт без шаги_приёмки — приёмка мутаций не ждёт", "доказано",
          acc.судить(card, root).get("исход"))
    acc.шаги_приёмки_карточки = deferred_by(cp, stand_settings(["мутации"]))
    write_log(root, sha, summary(0))
    check("долг закрыт свежим «дыр 0» — принято", "доказано",
          acc.судить(card, root).get("исход"))
    acc.шаги_приёмки_карточки = lambda задача, корень: None
    check("история не прочитана — не принимаем", "ждёт-мутаций",
          acc.судить(card, root).get("исход"))
    (root / ".tasks" / TASK / "мутации.log").unlink()

    # Проверка доказана, не хватает только бумаги мутаций: повторный прогон команды ничего не решит.
    runs, answer = [], [0, "ПРОЙДЕН"]
    acc.прогнать = lambda команда, корень, *a, **k: runs.append(команда) or tuple(answer)
    acc.шаги_приёмки_карточки = deferred_by(cp, stand_settings(["мутации"]))
    waiting = {**card, "мутации_ждут": f"{acc.proof_stamp(card)}: мутации: нет бумаги"}
    check("БОЛЬНОЙ: доказанная карточка с открытым долгом — исход прежний, команда не идёт",
          ("ждёт-мутаций", 0), (acc.судить(waiting, root).get("исход"), len(runs)))
    acc.судить(card, root)
    check("долг без пометки — команда идёт", 1, len(runs))
    acc.судить({**waiting, "провал_проверки": "2026-12-29: команда вернула 1"}, root)
    check("пометка рядом с провалом — команда идёт", 2, len(runs))
    unfit = {**waiting, "проверка": {"команда": "python3 scripts/x.py --selftest"}}
    check("проверка потеряла «ждём» — долг строителя, а не мутаций", "доказать-нечем",
          acc.судить(unfit, root).get("исход"))
    # Пока долг открыт, о поломке скажет только сама приёмка: пропуск держится на этой же проверке и на сроке.
    def reruns(task: dict) -> int:
        before = len(runs)
        acc.судить(task, root)
        return len(runs) - before

    def proven_days_ago(days: int) -> dict:
        stamp = acc.proof_stamp(card, date.today() - timedelta(days=days))
        return {**card, "мутации_ждут": f"{stamp}: мутации: нет бумаги"}

    check("БОЛЬНОЙ: сменилось «ждём» — команда идёт", 1,
          reruns({**waiting, "проверка": {**card["проверка"], "ждём": "ПРО"}}))
    check("БОЛЬНОЙ: сменилась команда — команда идёт", 1,
          reruns({**waiting, "проверка": {**card["проверка"], "команда": "python3 scripts/y.py --selftest"}}))
    check("БОЛЬНОЙ: доказательству неделя — команда идёт", 1, reruns(proven_days_ago(7)))
    check("доказательству шесть дней — команда не идёт", 0, reruns(proven_days_ago(6)))
    check("пометка без отпечатка проверки — команда идёт", 1,
          reruns({**card, "мутации_ждут": f"{date.today()}: мутации: нет бумаги"}))
    path = root / "dev-map.yaml"
    path.write_text(MAP, encoding="utf-8")
    acc.применить([acc.судить(proven_days_ago(6), root)], path)
    check("БОЛЬНОЙ: пропуск не молодит доказательство — в карте день прогона", True,
          f'мутации_ждут: "{date.today() - timedelta(days=6)} [' in path.read_text(encoding="utf-8"))
    acc.применить([acc.судить(card, root)], path)
    check("прогон ставит в карту сегодняшний день и отпечаток", True,
          f'мутации_ждут: "{acc.proof_stamp(card)}: ' in path.read_text(encoding="utf-8"))
    runs.clear()
    write_log(root, sha, summary(0))
    check("долг закрыт — перед принятием команда идёт", ("доказано", 1),
          (acc.судить(waiting, root).get("исход"), len(runs)))
    answer[0] = 1
    check("долг закрыт, а проверка сломалась — провал", "провал",
          acc.судить(waiting, root).get("исход"))
    (root / ".tasks" / TASK / "мутации.log").unlink()

    path.write_text(MAP + '        провал_проверки: "2026-12-29: команда вернула 1"\n', encoding="utf-8")
    acc.применить([{"id": TASK, "исход": "ждёт-мутаций", "почему": "мутации: нет бумаги"}], path)
    text = path.read_text(encoding="utf-8")
    check("БОЛЬНОЙ: доказанная проверка снимает прежний провал и ждёт мутаций", (False, True),
          ("провал_проверки:" in text, "мутации_ждут:" in text))
    path.write_text(MAP + '        проверить_владельцу: "видно только на телефоне"\n', encoding="utf-8")
    acc.применить([{"id": TASK, "исход": "ждёт-мутаций", "почему": "мутации: нет бумаги"}], path)
    acc.применить([{"id": TASK, "исход": "провал", "почему": "команда вернула 1"}], path)
    text = path.read_text(encoding="utf-8")
    check("снимаются только пометки исхода: слово владельца цело, провал чужую пометку не трогает", (True, True, True),
          tuple(f"{mark}:" in text for mark in ("проверить_владельцу", "мутации_ждут", "провал_проверки")))
    path.write_text(MAP, encoding="utf-8")
    acc.применить([{"id": TASK, "исход": "ждёт-мутаций",
                    "почему": "мутации: нет .tasks/hr.mut-probe/мутации.log"}], path)
    text = path.read_text(encoding="utf-8")
    check("пометка долга в карточке", True, "мутации_ждут:" in text)
    check("статус остаётся test", True, "status: test" in text)
    acc.применить([{"id": TASK, "исход": "доказано"}], path)
    text = path.read_text(encoding="utf-8")
    check("принятая задача теряет пометку долга", False, "мутации_ждут:" in text)


def probe_night(acc, root: Path) -> None:
    stand(root)
    stub = root / "stub-probe.py"
    stub.write_text(STUB_PROBE, encoding="utf-8")
    acc.шаги_приёмки_карточки = lambda задача, корень: ["мутации"]
    card_map = {"lines": [{"id": "harness", "tasks": [{"id": TASK, "status": "test"}]}]}
    probe = [sys.executable, str(stub)]

    def run(mode: str) -> list:
        # Каждая ночь — после нового коммита: прежний журнал долга не закрывает.
        commit(root)
        os.environ["STUB_MUT_MODE"] = mode
        calls: list = []
        acc.ночные_мутации(card_map, root, probe, calls.append)
        return calls

    calls = run("clean")
    check("БОЛЬНОЙ: ночь «дыр 0» закрывает долг", None,
          acc.долг_мутаций(TASK, root, ["мутации"]))
    check("ночь «дыр 0» гасит карточку слабой пробы", True,
          any("--resolve" in c for c in calls))
    calls = run("holes")
    check("БОЛЬНОЙ: дыра заводит карточку слабой пробы", True,
          any("--key" in c for c in calls))
    check("с дырой долг остаётся", True,
          "дыр 2" in str(acc.долг_мутаций(TASK, root, ["мутации"])))
    calls = run("none")
    check("у механизмов задачи нет мутаций — карточка и долг остаются", (True, True),
          (any("--key" in c for c in calls),
           acc.долг_мутаций(TASK, root, ["мутации"]) is not None))
    acc.шаги_приёмки_карточки = lambda задача, корень: []
    os.environ["STUB_MUT_MODE"] = "clean"
    calls = []
    check("задача без долга ночью не гоняется", [],
          acc.ночные_мутации(card_map, root, probe, calls.append))


RECORDING_PROBE = '''#!/usr/bin/env python3
import os, sys
with open(os.environ["STUB_MUT_CALLS"], "a") as fh:
    fh.write(os.environ.get("MUT_ONLY_LINES", "-") + "\\n")
holes = 0 if os.environ["STUB_MUT_MODE"] == "clean" else 2
print("2026-10-29 06:00:00  === мутационная проба: покраснели как надо 3, дыр %d, из кэша 0 ===" % holes)
sys.exit(holes)
'''


def probe_night_scope(acc, root: Path) -> None:
    """Проход долга: хакатон с открытым <id>-prod-debt гоняется (иначе его мутации
    не идут никогда); дыры в бумаге неизменного кода не перегоняются (тот же прогон
    даст те же дыры); гонятся строки задачи, как в шаге, а не весь механизм."""
    stand(root)
    stub = root / "stub-probe.py"
    stub.write_text(RECORDING_PROBE, encoding="utf-8")
    calls = root / "calls.txt"
    os.environ["STUB_MUT_CALLS"] = str(calls)
    acc.шаги_приёмки_карточки = lambda задача, корень: ["мутации"]
    probe = [sys.executable, str(stub)]

    def night(tasks: list, mode: str) -> list:
        calls.write_text("", encoding="utf-8")
        os.environ["STUB_MUT_MODE"] = mode
        acc.ночные_мутации({"lines": [{"id": "harness", "tasks": tasks}]}, root, probe,
                           lambda доводы: None)
        return calls.read_text(encoding="utf-8").split()

    parent = {"id": TASK, "status": "test", "глубина": {"уровень": "хакатон"}}
    debt = {"id": TASK + "-prod-debt", "status": "plan"}
    ran = night([parent, debt], "holes")
    check("БОЛЬНОЙ: хакатон с открытым -prod-debt — проход гонит его мутации", 1, len(ran))
    check("проход гонит строки задачи (MUT_ONLY_LINES), а не весь механизм", True,
          bool(ran) and ran[0] != "-")
    check("бумага хакатона записана", True, (root / ".tasks" / TASK / "мутации.log").is_file())
    check("БОЛЬНОЙ: дыры в бумаге неизменного кода повторно не гоняются", [],
          night([parent, debt], "holes"))
    check("test-задача с дырами в бумаге того же кода не перегоняется", [],
          night([{"id": TASK, "status": "test"}], "holes"))
    commit(root)
    check("закрытый долг хакатона не гоняется", [],
          night([parent, {**debt, "status": "done"}], "holes"))
    check("правка механизма после бумаги — задача гонится снова", 1,
          len(night([{"id": TASK, "status": "test"}], "clean")))


def probe_hackathon(acc, root: Path) -> None:
    """Задача хакатона: мутации — долг карточки <id>-prod-debt, не её приёмки."""
    stand(root)
    acc.прогнать = lambda команда, корень, *a, **k: (0, "ПРОЙДЕН")
    acc.шаги_приёмки_карточки = lambda задача, корень: ["мутации"]
    proof = {"команда": "python3 scripts/x.py --selftest", "ждём": "ПРОЙДЕН"}
    hackathon = {"id": TASK, "status": "test", "проверка": proof,
                 "глубина": {"уровень": "хакатон", "характер": "разработка"}}
    ordinary = {**hackathon, "глубина": {"уровень": "крупная", "характер": "разработка"}}
    check("БОЛЬНОЙ: хакатон без мутации.log — долга мутаций нет (он у -prod-debt)", None,
          acc.долг_мутаций_задачи(hackathon, root))
    check("БОЛЬНОЙ: хакатон без мутации.log — принято", "доказано",
          acc.судить(hackathon, root).get("исход"))
    check("не хакатон без мутации.log — долг называет мутации.log", True,
          "мутации.log" in str(acc.долг_мутаций_задачи(ordinary, root)))
    check("не хакатон без мутации.log — не принято", "ждёт-мутаций",
          acc.судить(ordinary, root).get("исход"))


KEYED_PROBES = f"""пробы:
  scripts/././test_m.py:
    механизм: {MECHANISM}
    доказательство: python3 scripts/test_m.py
    подмена: HARNESS_M
    мутация:
    - 's@a@b@'
  scripts/test_n.py#якорь:
    механизм: {MECHANISM}
    доказательство: python3 scripts/test_n.py
    подмена: HARNESS_M
    мутация:
    - 's@a@b@'
"""


def probe_keyed_paths(acc, root: Path) -> None:
    """Ключ таблицы — не путь: `scripts/././x.py` (уникальность ключа YAML) и
    `x.py#якорь` git не знает. Поломка: ключ идёт в git как путь — неизменный
    файл судится «изменился», а правка доказательства после бумаги не видна."""
    git(root, "init", "-q")
    config = root / "harness" / "config"
    config.mkdir(parents=True)
    (config / "probe-mutations.yaml").write_text(KEYED_PROBES, encoding="utf-8")
    for name in ("scripts/test_m.py", "scripts/test_n.py"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("x = 1\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "стенд")
    sha = commit(root)
    check("ключи ./././ и #якорь, файлы те же — бумага судила тот же код", [],
          acc.paper_code_debts(root, sha, [MECHANISM]))
    check("ключи ./././ и #якорь, правок после бумаги нет — долга нет", [],
          acc.stale_debts(TASK, root, sha, [MECHANISM]))
    for name in ("scripts/test_m.py", "scripts/test_n.py"):
        with (root / name).open("a", encoding="utf-8") as fh:
            fh.write("y = 2\n")
        git(root, "add", name)
        git(root, "commit", "-q", "-m", f"правка пробы\n\nDev-Map: {TASK}")
        check(f"{name} изменён после бумаги — «другой код» по пути файла", True,
              any(f"{name} изменился" in d for d in acc.paper_code_debts(root, sha, [MECHANISM])))
        check(f"{name} правлен задачей после бумаги — «бумага старше правки»", True,
              any(f"правила {name} " in d for d in acc.stale_debts(TASK, root, sha, [MECHANISM])))


ANCHORED_PROBES = """пробы:
  scripts/g.sh#часть:
    механизм: scripts/a.py
    доказательство: bash scripts/g.sh
    подмена: HARNESS_A
    мутация:
    - 's@a@b@'
  scripts/w.sh:
    механизм: scripts/b.py
    доказательство: bash scripts/w.sh
    подмена: HARNESS_B
    мутация:
    - 's@a@b@'
"""


def probe_anchor_step(acc, root: Path) -> None:
    """Якорь `g.sh#часть` — доказательство в части файла: правка файла задачей
    механизм в её шаг не тянет; доказательство без якоря — тянет. Поломка:
    якорный ключ судится как целый файл — правка gates.sh тянула в шаг задачи
    двенадцать чужих механизмов."""
    git(root, "init", "-q")
    config = root / "harness" / "config"
    config.mkdir(parents=True)
    (config / "probe-mutations.yaml").write_text(ANCHORED_PROBES, encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "стенд")
    for name in ("scripts/g.sh", "scripts/w.sh"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("x = 1\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", f"правка доказательств\n\nDev-Map: {TASK}")
    check("правка g.sh (ключ g.sh#часть) механизм не тянет; w.sh без якоря — тянет",
          ["scripts/b.py"], acc.механизмы_задачи(TASK, root))


def main() -> int:
    cp = load(CHECK_PIPELINE, "check_pipeline_under_test")
    for name, probe in (("пайплайн", lambda: probe_pipeline(cp)),):
        try:
            probe()
        except Exception as error:  # проба без функции — красный путь, а не трассировка
            check(f"{name}: судья отвечает", "ответ", f"{type(error).__name__}: {error}")
    acc = load(ACCEPTANCE, "acceptance_under_test")
    # Судья пайплайна берёт acceptance.py под пробой, а не своего соседа.
    cp._SIBLINGS["acceptance"] = acc
    for name, probe in (("долг", probe_debt), ("вердикт", lambda a, r: probe_verdict(a, cp, r)),
                        ("ночь", probe_night), ("проход долга", probe_night_scope),
                        ("хакатон", probe_hackathon),
                        ("ключи-пути", probe_keyed_paths), ("якорь-шаг", probe_anchor_step)):
        with tempfile.TemporaryDirectory() as tmp:
            try:
                probe(acc, Path(tmp))
            except Exception as error:
                check(f"{name}: судья отвечает", "ответ", f"{type(error).__name__}: {error}")
    print(f"мутации до принятия: случаев {cases.paths}, падений {cases.failures}")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
