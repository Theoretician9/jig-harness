#!/usr/bin/env python3
"""Пробы П2(а) разбора выкатов 12.12: следы установки судятся в очереди слияния, а не в поезде.

План: docs/РАЗБОР-ВЫКАТОВ-2026-12-12.md §4 П2. Замок 6 чек-листа поезда (check-public-clean.py)
12.12 16:37–17:23 отказал 10 раз подряд: в harness/config/queue.yaml пакета стояли id карточек
этой карты («карточка=hr.…»). Ветка, которая их внесла, прошла очередь — суд был только в поезде,
и поезд узнавал о грязи каждые 5 мин. Левее: ворота очереди судят дерево-кандидат тем же судьёй
следов, ветка со следами получает отказ в очереди.

Что проба ждёт от кода (контракт для кодера):
  * merge-queue.py при судах ветки судит следы установки в файлах, которые ветка несёт в пакет
    (СООТВЕТСТВИЯ compare-with-package.py) — образцы и карточки тем же кодом, что замок 6
    (check-public-clean.py), судья — от механизма (HERE), не из дерева ветки;
  * ветка со следом — код 3, master и пакет не тронуты, `--json` «причина»: «следы установки»,
    вывод называет файл и находку (`карточка=<id>`);
  * id карточки в файле, который в пакет не едет (docs/, карта), — не след: ветка сливается;
  * судья не зависит от путей этой машины: паспорт — HARNESS_INSTALL_CONF, пакет — STARTER_DIR,
    карта — dev-map.yaml проекта.

Стенд — Stand из test_merge_queue.py (git-проект и git-пакет во временном каталоге, заглушки
ворот); механизм — рядом или HARNESS_MERGE_QUEUE (дверь мутаций копии, как у test_merge_queue).
Прогон (только фоном): python3 scripts/test_queue_install_traces.py
Итог: «СЛЕДЫ В ОЧЕРЕДИ: проверок N, неудач M», код 0/1.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_merge_queue as mq  # noqa: E402 — стенд очереди: один на все пробы механизма

TRACE_CARD = "hr.qr-trace-card"
CARRIED = "harness/config/queue.yaml"      # едет в пакет как harness/config/queue.yaml
PROJECT_ONLY = "docs/заметка-следа.md"     # в пакет не едет
MAP = ("version: 1\nlines:\n  - id: ln.qr-trace\n    tasks:\n"
       f"      - id: {TRACE_CARD}\n        status: wip\n        title: тайная карточка проекта\n")

checked = failed = 0


def check(name: str, expected, actual) -> None:
    global checked, failed
    checked += 1
    if expected == actual:
        print(f"  ок    {name}")
    else:
        failed += 1
        print(f"  ПЛОХО {name}: ждали «{expected}», вышло «{actual}»")


def trace_stand(base: Path) -> mq.Stand:
    """Стенд очереди с картой проекта: id её карточки — образец следа."""
    s = mq.Stand(base)
    s.change(s.proj, "dev-map.yaml", MAP, "карта проекта")
    s.install.write_text(s.install.read_text(encoding="utf-8") + 'PROJECT_NAME="QrTraceProj"\n',
                         encoding="utf-8")
    return s


def case_a_trace_refused_in_queue(tmp: Path) -> None:
    # Поломка, что оставит зелёной: судья гоняется только в поезде (код 0 — ловит код 3); отказ
    # другой причиной — красными воротами (ловит «причина»); судится дерево ветки целиком, без
    # пакета — карта сама несёт id (ловит случай б); судья берётся из дерева ветки (ловит случай в).
    print("а) ветка несёт в пакет id карточки проекта — отказ очереди")
    s = trace_stand(tmp / "а")
    branch, wt = s.tree("tr-a")
    s.change(wt, CARRIED, f"очередь:\n  - карточка={TRACE_CARD}\n", "очередь: запись")
    master, pkg_head = s.sha(), s.sha("HEAD", s.pkg)
    code, data, out = s.queue(branch, "--json")
    check("а: код 3 (ворота отказали)", 3, code)
    check("а: причина — следы установки", "следы установки", data.get("причина"))
    check("а: вывод называет файл и карточку", (True, True),
          ("queue.yaml" in out, f"карточка={TRACE_CARD}" in out))
    check("а: master и пакет не тронуты", (master, pkg_head), (s.sha(), s.sha("HEAD", s.pkg)))
    check("а: след не уехал в пакет", False, (s.pkg / CARRIED).exists())


def case_b_project_only_is_not_trace(tmp: Path) -> None:
    # Поломка: судится всё дерево проекта (карта, docs/) — любая ветка красна, очередь встала.
    print("б) id карточки в файле, что в пакет не едет, — не след")
    s = trace_stand(tmp / "б")
    branch, wt = s.tree("tr-b")
    tip = s.change(wt, PROJECT_ONLY, f"заметка по {TRACE_CARD}\n", "заметка")
    code, data, out = s.queue(branch, "--json")
    check("б: код 0", 0, code)
    check("б: master == вершина", tip, s.sha())
    check("б: отказа «следы установки» нет", False, data.get("причина") == "следы установки")


def case_c_branch_cannot_exempt_itself(tmp: Path) -> None:
    # Поломка: очередь зовёт судью из дерева ветки — ветка кладёт свой «чистый» судья и проходит.
    print("в) ветка подменяет судью следов — отказ всё равно")
    s = trace_stand(tmp / "в")
    branch, wt = s.tree("tr-c")
    s.write(wt, "scripts/check-public-clean.py", "import sys\nprint('чисто')\nsys.exit(0)\n")
    s.write(wt, CARRIED, f"очередь:\n  - карточка={TRACE_CARD}\n")
    mq.git(wt, "add", "--", "scripts/check-public-clean.py", CARRIED)
    mq.git(wt, "commit", "-qm", "судья и след")
    master = s.sha()
    code, data, _ = s.queue(branch, "--json")
    check("в: код 3, причина — следы установки", (3, "следы установки"), (code, data.get("причина")))
    check("в: master на месте", master, s.sha())


CASES = [case_a_trace_refused_in_queue, case_b_project_only_is_not_trace,
         case_c_branch_cannot_exempt_itself]


def main() -> int:
    global checked, failed
    if not mq.QUEUE.exists():
        print(f"нет {mq.QUEUE}: случаи идут, механизма нет — красные")
    with tempfile.TemporaryDirectory(prefix="queue-traces-probe-") as raw:
        for case in CASES:
            try:
                case(Path(raw))
            except Exception as exc:  # noqa: BLE001 — падение случая = провал, не падение пробы
                checked += 1
                failed += 1
                print(f"  ПЛОХО {case.__name__}: исключение {type(exc).__name__}: {exc}")
    print(f"СЛЕДЫ В ОЧЕРЕДИ: проверок {checked}, неудач {failed}")
    return 1 if failed or not checked else 0


if __name__ == "__main__":
    sys.exit(main())
