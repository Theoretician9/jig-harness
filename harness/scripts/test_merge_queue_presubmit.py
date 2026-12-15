#!/usr/bin/env python3
"""Проба: предпроверка подачи очереди слияния — за секунды судит то, что очередь отказывает часами.

Откуда взята. Замер 13.12 (queue-throughput.py): 101 подача, 45 отказов, 29 слито; из 18,5 ч занятой
очереди 9,4 ч ушло на отказы. Классы отказов (разбор 64 брошенных веток): конфликт с master,
«пайплайн» (карточка трейлера в plan, карта не проходит схему), «мутации стоят». Ветка узнавала об
отказе через часы ожидания и прогон ворот; предпроверка говорит это до постановки заявки.

Что доказывает (стенд scripts/test_merge_queue.py: свой git-проект, пакет, LOG_DIR):
  * п1 конфликт с master в обычном файле — код 1, класс и имя файла, заявки нет, ворота не шли;
  * п2 конфликт только в реестре, который очередь снимает сама, — предпроверка пропускает;
  * п3 карта ветки поверх master красная у судьи карты — отказ классом «карта»;
  * п4 та же карта красна и на master — не судится;
  * п5 карточка трейлера Dev-Map в plan — отказ «пайплайн» с карточкой и причиной «в статусе plan»;
    карта стенда — `tasks: [{id, status, глубина}]`, как dev-map.yaml (плоская карта дала бы «карточки нет»);
  * п5б карточка трейлера с глубиной «кем: автомат» — отказ «пайплайн», причина «заготовка автомата»;
  * п5в карточки трейлера нет в карте — отказ «пайплайн», причина «карточки нет»;
  * п5г карточка трейлера в wip с глубиной смены — пайплайн не отказывает;
  * п6 текст мутации, чей файл ветка тронула, в версии ветки не найден — «мутации стоят»;
  * п7 текст мутации встал дважды — тоже отказ;
  * п8 мутация, что стоит и на master, — не судится;
  * п9 чистая ветка подаётся и сливается;
  * п10 дверь --без-предпроверки с причиной — заявка встаёт, причина в журнале;
  * п11 --только-предпроверка — говорит вердикт, заявку не ставит.

Дверь мутаций: HARNESS_MERGE_QUEUE — путь механизма (мутировать КОПИЮ, соседи — ссылки на scripts/*).
Прогон: python3 scripts/test_merge_queue_presubmit.py
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_merge_queue as mq  # noqa: E402

SOURCE = Path(__file__).resolve().parent
TABLE = "harness/config/probe-mutations.yaml"
# Судья карты стенда: красна карта со словом ПЛОХО. Прочие вызовы — ворота стенда, зелёные.
STUB_GATE = """#!/usr/bin/env bash
if [ "${1:-}" = "--devmap-only" ]; then
  echo "$2" >> "$LOG_DIR/stub-devmap.log"
  if grep -q ПЛОХО "$2"; then echo "[dev-map] ✗ стенд: в карте ПЛОХО"; exit 1; fi
  exit 0
fi
echo "== $PWD" >> "$LOG_DIR/stub-gate.log"
exit 0
"""
DEPTH = "{ уровень: обычная, характер: разработка, кем: смена, когда: 2026-12-14 }"
AUTO_DEPTH = "{ уровень: обычная, характер: починка, кем: автомат, когда: 2026-12-14 }"


def card(task_id: str, status: str, depth: str = DEPTH) -> str:
    return f"      - {{ id: {task_id}, status: {status}, глубина: {depth} }}\n"


def devmap(*cards: str) -> str:
    """Карта стенда той же формы, что dev-map.yaml: tracks[].tasks[] с id, status, глубина."""
    return ("version: 1\ntracks:\n  - id: harness\n    tasks:\n"
            + card("hr.a", "wip") + card("hr.p", "plan") + card("hr.auto", "wip", AUTO_DEPTH) + "".join(cards))


TABLE_TEXT = ("пробы:\n  scripts/test_tool.py:\n    механизм: scripts/tool.py\n"
              "    мутация: ['s@x = 1@x = 2@']\n")


def stand(tmp: Path, name: str) -> mq.Stand:
    """Стенд с включённой предпроверкой, судьями карты и пайплайна и прибором сверки текстов мутаций."""
    s = mq.Stand(tmp / name)
    with s.conf.open("a", encoding="utf-8") as fh:
        fh.write('MERGE_QUEUE_PRESUBMIT="1"\n')
    files = {"scripts/pre-commit-gate.sh": STUB_GATE,
             "dev-map.yaml": devmap(), "scripts/tool.py": "x = 1\n",
             TABLE: TABLE_TEXT, "harness/config/invariants.yaml": "инварианты: []\n"}
    for rel in ("scripts/mutation-probe.sh", "scripts/lib/config.sh", "scripts/lib/config.py"):
        files[rel] = (SOURCE.parent / rel).read_text(encoding="utf-8")
    mq.commit_files(s.proj, files, "стенд предпроверки")
    # Пакет несёт файлы harness/ master: иначе слияние п9 отказало бы кодом 7, а не предпроверкой.
    mq.commit_files(s.pkg, {"harness/" + r if not r.startswith("harness/") else r: t
                            for r, t in files.items() if r.startswith(("harness/", "scripts/"))},
                    "стенд в пакете")
    return s


def queued(s: mq.Stand) -> list:
    folder = s.logs / "merge-queue" / "заявки"
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


def gates_ran(s: mq.Stand) -> bool:
    return (s.logs / "stub-gate.log").exists()


def presubmit_fields(data: dict) -> list:
    return [f.get("класс") for f in data.get("предпроверка") or []]


def case_conflict(tmp: Path) -> None:
    # Поломка: конфликт узнаётся через часы в пачке; файл не назван; заявка встала.
    print("п1) конфликт с master — отказ при подаче")
    s = stand(tmp, "p1")
    branch, wt = s.tree("p1")
    s.change(wt, "c.txt", "помощник\n", "ветка правит c")
    mq.commit_files(s.proj, {"c.txt": "master\n"}, "master правит c")
    code, data, out = s.queue(branch, "--json")
    mq.check("п1: код 1", 1, code)
    mq.check("п1: причина — предпроверка", "предпроверка", data.get("причина"))
    mq.check("п1: класс «конфликт с master»", ["конфликт с master"], presubmit_fields(data))
    mq.check("п1: файл назван", ["c.txt"], data.get("конфликт"))
    mq.check("п1: в выводе файл и что делать", (True, True), ("c.txt" in out, "rebase" in out))
    mq.check("п1: заявки нет, ворота не шли", ([], False), (queued(s), gates_ran(s)))


def case_removable_conflict(tmp: Path) -> None:
    # Поломка: предпроверка отказывает конфликт, который очередь снимает сама (реестр объединением).
    print("п2) конфликт только в снимаемом реестре — пропускается")
    s = stand(tmp, "p2")
    branch, wt = s.tree("p2")
    s.change(wt, TABLE, TABLE_TEXT + "  scripts/test_b.py: {}\n", "ветка дописала реестр")
    mq.commit_files(s.proj, {TABLE: TABLE_TEXT + "  scripts/test_m.py: {}\n"}, "master дописал реестр")
    code, data, out = s.queue(branch, "--только-предпроверка", "--json")
    mq.check("п2: код 0, отказов нет", (0, []), (code, presubmit_fields(data)))


def case_bad_map(tmp: Path) -> None:
    # Поломка: карта ветки не судится при подаче; судится карта ветки без master.
    print("п3) карта ветки поверх master красная — отказ «карта»")
    s = stand(tmp, "p3")
    branch, wt = s.tree("p3")
    s.change(wt, "dev-map.yaml", devmap(card("hr.b", "ПЛОХО")), "ветка портит карту")
    mq.commit_files(s.proj, {"c.txt": "master\n"}, "master ушёл")
    code, data, out = s.queue(branch, "--json")
    mq.check("п3: код 3", 3, code)
    mq.check("п3: класс «карта»", ["карта"], presubmit_fields(data))
    mq.check("п3: вывод несёт слово судьи", True, "в карте ПЛОХО" in out)
    mq.check("п3: заявки нет", [], queued(s))


def case_map_red_on_master(tmp: Path) -> None:
    # Поломка: красное master приписывается ветке — подача отказана за чужую беду.
    print("п4) карта красна и на master — не судится")
    s = stand(tmp, "p4")
    mq.commit_files(s.proj, {"dev-map.yaml": devmap(card("hr.m", "ПЛОХО"))}, "master портит карту")
    branch, wt = s.tree("p4")
    s.change(wt, "dev-map.yaml", devmap(card("hr.m", "ПЛОХО"), card("hr.b", "wip")), "ветка дописала карту")
    code, data, _ = s.queue(branch, "--только-предпроверка", "--json")
    mq.check("п4: код 0, отказов нет", (0, []), (code, presubmit_fields(data)))


def trailer_commit(s: mq.Stand, name: str, task_id: str) -> str:
    branch, wt = s.tree(name)
    s.write(wt, "e.txt", "работа\n")
    mq.git(wt, "add", "e.txt")
    mq.git(wt, "commit", "-qm", f"работа\n\nDev-Map: {task_id}")
    return branch


def pipeline_verdict(data: dict) -> list:
    return [(f.get("где"), f.get("что_делать")) for f in data.get("предпроверка") or []
            if f.get("класс") == "пайплайн"]


def case_pipeline(tmp: Path) -> None:
    # Поломка: трейлер не судится; статус plan не отказывает; карта читается плоско и hr.p — «карточки нет».
    print("п5) карточка трейлера в plan — отказ «пайплайн»")
    s = stand(tmp, "p5")
    code, data, out = s.queue(trailer_commit(s, "p5", "hr.p"), "--json")
    mq.check("п5: код 3", 3, code)
    mq.check("п5: класс «пайплайн»", ["пайплайн"], presubmit_fields(data))
    verdict = pipeline_verdict(data)
    mq.check("п5: вердикт назвал карточку", ["hr.p"], [where for where, _ in verdict])
    mq.check("п5: причина — статус plan", [True], ["в статусе plan" in todo for _, todo in verdict])
    mq.check("п5: карточка и причина в выводе", (True, True), ("hr.p" in out, "в статусе plan" in out))
    mq.check("п5: заявки нет, ворота не шли", ([], False), (queued(s), gates_ran(s)))


def case_pipeline_auto(tmp: Path) -> None:
    # Поломка: глубина-заготовка автомата не судится; судится как «нет карточки».
    print("п5б) глубина карточки трейлера «кем: автомат» — отказ «пайплайн»")
    s = stand(tmp, "p5b")
    code, data, _ = s.queue(trailer_commit(s, "p5b", "hr.auto"), "--только-предпроверка", "--json")
    mq.check("п5б: код 3, «пайплайн»", (3, ["пайплайн"]), (code, presubmit_fields(data)))
    verdict = pipeline_verdict(data)
    mq.check("п5б: карточка и причина «заготовка автомата»", [("hr.auto", True)],
             [(where, "заготовка автомата" in todo) for where, todo in verdict])


def case_pipeline_missing(tmp: Path) -> None:
    # Поломка: трейлер без карточки пропускается — гейт пайплайна откажет через часы.
    print("п5в) карточки трейлера нет в карте — отказ «пайплайн»")
    s = stand(tmp, "p5c")
    code, data, _ = s.queue(trailer_commit(s, "p5c", "hr.none"), "--только-предпроверка", "--json")
    mq.check("п5в: код 3, «пайплайн»", (3, ["пайплайн"]), (code, presubmit_fields(data)))
    mq.check("п5в: карточка и причина «карточки нет»", [("hr.none", True)],
             [(where, "карточки нет" in todo) for where, todo in pipeline_verdict(data)])


def case_pipeline_ok(tmp: Path) -> None:
    # Поломка: пайплайн отказывает карточку в работе с глубиной смены.
    print("п5г) карточка трейлера в wip с глубиной смены — не отказ")
    s = stand(tmp, "p5d")
    code, data, _ = s.queue(trailer_commit(s, "p5d", "hr.a"), "--только-предпроверка", "--json")
    mq.check("п5г: код 0, отказов нет", (0, []), (code, presubmit_fields(data)))


def case_mutation_lost(tmp: Path) -> None:
    # Поломка: тексты мутаций не сверяются при подаче; сверяются по master, а не по ветке.
    print("п6) текст мутации не найден в коде ветки — отказ «мутации стоят»")
    s = stand(tmp, "p6")
    branch, wt = s.tree("p6")
    s.change(wt, "scripts/tool.py", "x = 3\n", "ветка правит код под мутацией")
    code, data, out = s.queue(branch, "--json")
    mq.check("п6: код 3", 3, code)
    mq.check("п6: класс «мутации стоят»", ["мутации стоят"], presubmit_fields(data))
    mq.check("п6: файл назван", True, "scripts/tool.py" in out)
    mq.check("п6: заявки нет, ворота не шли", ([], False), (queued(s), gates_ran(s)))


def case_mutation_twice(tmp: Path) -> None:
    # Поломка: «ровно один раз» не судится — sed сядет не туда.
    print("п7) текст мутации встал дважды — отказ")
    s = stand(tmp, "p7")
    branch, wt = s.tree("p7")
    s.change(wt, "scripts/tool.py", "x = 1\nx = 1\n", "ветка удвоила строку")
    code, data, _ = s.queue(branch, "--только-предпроверка", "--json")
    mq.check("п7: код 3, «мутации стоят»", (3, ["мутации стоят"]), (code, presubmit_fields(data)))


def case_mutation_red_on_master(tmp: Path) -> None:
    # Поломка: стоящая и на master мутация отказывает ветку, которая её не ломала.
    print("п8) мутация отстала и на master — не судится")
    s = stand(tmp, "p8")
    mq.commit_files(s.proj, {"scripts/tool.py": "x = 5\n"}, "master увёл код из-под мутации")
    branch, wt = s.tree("p8")
    s.change(wt, "scripts/tool.py", "x = 5\ny = 0\n", "ветка правит тот же файл")
    code, data, _ = s.queue(branch, "--только-предпроверка", "--json")
    mq.check("п8: код 0, отказов нет", (0, []), (code, presubmit_fields(data)))


def case_clean(tmp: Path) -> None:
    # Поломка: предпроверка отказывает чистую ветку или ломает обычное слияние.
    print("п9) чистая ветка подаётся и сливается")
    s = stand(tmp, "p9")
    branch, wt = s.tree("p9")
    tip = s.change(wt, "a.txt", "ветка\n", "чистая правка")
    code, data, _ = s.queue(branch, "--json")
    mq.check("п9: код 0, слито", (0, "слито"), (code, data.get("итог")))
    mq.check("п9: master на вершине ветки", tip, s.sha())


def case_door(tmp: Path) -> None:
    # Поломка: дверь не открывается; открывается без следа в журнале.
    print("п10) --без-предпроверки — заявка встаёт, причина в журнале")
    s = stand(tmp, "p10")
    branch, wt = s.tree("p10")
    s.change(wt, "c.txt", "помощник\n", "ветка правит c")
    mq.commit_files(s.proj, {"c.txt": "master\n"}, "master правит c")
    code, data, _ = s.queue(branch, "--без-предпроверки", "проверка двери", "--json")
    mq.check("п10: отказ — конфликтом очереди, не предпроверкой", (1, None),
             (code, data.get("предпроверка")))
    rows = [r for r in s.rows() if r.get("event") == "mq.предпроверка-обход"]
    mq.check("п10: строка обхода с причиной", ["проверка двери"],
             [(r.get("data") or {}).get("причина_обхода") for r in rows])


def case_dry(tmp: Path) -> None:
    # Поломка: «только сказать» ставит заявку или сливает.
    print("п11) --только-предпроверка — вердикт без заявки")
    s = stand(tmp, "p11")
    branch, wt = s.tree("p11")
    s.change(wt, "a.txt", "ветка\n", "чистая правка")
    before = s.sha()
    code, data, _ = s.queue(branch, "--только-предпроверка", "--json")
    mq.check("п11: код 0, master не тронут, заявки нет", (0, before, []), (code, s.sha(), queued(s)))
    mq.check("п11: время предпроверки в отчёте", True, isinstance(data.get("предпроверка_с"), (int, float)))


CASES = (case_conflict, case_removable_conflict, case_bad_map, case_map_red_on_master, case_pipeline,
         case_pipeline_auto, case_pipeline_missing, case_pipeline_ok,
         case_mutation_lost, case_mutation_twice, case_mutation_red_on_master, case_clean, case_door, case_dry)


def main() -> int:
    if not shutil.which("git"):
        print("нет git — проба не судит")
        return 1
    # Под прибором мутаций глубина 1 доходит до сверки текстов стенда, и та отказывает как вложенный
    # прибор: п6/п7 зеленели бы молча, а чистая копия краснела. Подача в жизни идёт с глубины 0.
    os.environ.pop("HARNESS_MUTPROBE_DEPTH", None)
    with tempfile.TemporaryDirectory(prefix="mq-presubmit-") as raw:
        for case in CASES:
            try:
                case(Path(raw))
            except Exception as exc:  # noqa: BLE001 — падение случая = провал, не падение пробы
                mq.checked += 1
                mq.failed += 1
                print(f"  ПЛОХО {case.__name__}: исключение {type(exc).__name__}: {exc}")
    print(f"SELFTEST: {'зелёный' if not mq.failed else 'КРАСНЫЙ'} ({mq.checked} проверок, "
          f"{len(CASES)} случаев, неудач {mq.failed})")
    return 1 if mq.failed else 0


if __name__ == "__main__":
    sys.exit(main())
