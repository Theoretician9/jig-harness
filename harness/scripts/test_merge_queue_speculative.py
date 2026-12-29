#!/usr/bin/env python3
"""Пробы спекулятивной пачки очереди слияния (план «поезд каждый час» Ф4.3, как Zuul).

Откуда взята. Журнал merge-queue.jsonl за 7 дней до 05.12.2026: 44 красные пачки из ≥ 2 веток,
49 веток хвоста за виновной ушли назад в очередь (mq.возврат) и судились заново полным кругом;
виновная стояла первой в 20 из 44 — тогда назад шла вся пачка. ожидание_с p50 3861 с, мерило
Ф4.3 — p50 ≤ 900 с при 10 ветках в час.

Контракт (ключ MQ_SPECULATIVE в harness.conf):
  * «0» или нет ключа — как сейчас: бисекция ищет первую виновную, зелёная голова влита,
    хвост за виновной — mq.возврат и следующей пачкой;
  * «1» — красная пачка не возвращает хвост: виновная (код 3) выкидывается, остальные судятся
    поверх зелёной головы В ТОЙ ЖЕ пачке (тот же пачка.id у всех итогов, ни одного mq.возврат);
    первый круг — целое и половина на двух местах сразу (пик одновременных прогонов ворот 2, не
    больше: мест пула у очереди два).
Прогонов ворот (вызовов pre-commit стенда) не больше, чем у деления на двух местах:
  * 4 ветки, красна 3-я: 4 (целое ‖ 1–2, затем 1–3 ‖ 1,2,4);
  * 4 ветки, красны 2-я и 4-я: 6;
  * красная только вместе (ветка с PAIR_A и ветка с PAIR_B, каждая зелена одна): как одна
    красная — виновна поздняя, 4;
  * конфликт rebase одной ветки: она — код 1, остальные судятся без неё, 4;
  * все зелены: 2 (половина — спекуляция на втором месте).

Стенд — Stand из scripts/test_merge_queue.py (свой проект, пакет, LOG_DIR); заглушку ворот
проба кладёт свою в master стенда: краснеет по файлу RED_* в дереве или по паре PAIR_A+PAIR_B,
пишет в $LOG_DIR/f43-runs.log строки «старт/конец <время> <файлы веток>». Боевые журналы не
трогаются. Дверь мутаций: HARNESS_MERGE_QUEUE — путь механизма (мутировать КОПИЮ).

Прогон: python3 scripts/test_merge_queue_speculative.py
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_merge_queue as mq  # noqa: E402

RUNS_LOG = "f43-runs.log"
# Заглушка pre-commit стенда: прежняя (GATE_RED и двери MQ_STUB_*) плюс свои красные — RED_* у
# каждой красной ветки свой файл (две красные иначе конфликтовали бы друг с другом на rebase) и
# пара PAIR_A+PAIR_B (красна только вместе).
OWN_RED = """seen=$(ls br*.txt RED_* PAIR_* 2>/dev/null | tr '\\n' ' ')
echo "старт $(date +%s.%N) $seen" >> "$LOG_DIR/f43-runs.log"
[ -z "${F43_SLEEP:-}" ] || sleep "$F43_SLEEP"
echo "конец $(date +%s.%N) $seen" >> "$LOG_DIR/f43-runs.log"
if ls RED_* >/dev/null 2>&1; then echo "ворота: красный"; exit 1; fi
if [ -f PAIR_A ] && [ -f PAIR_B ]; then echo "ворота: красный — PAIR_A и PAIR_B вместе"; exit 1; fi
"""
GATE_RED_LINE = "if [ -f GATE_RED ]; then"


def stand(tmp: Path, name: str, speculative: str) -> mq.Stand:
    s = mq.Stand(tmp / name)
    stub = mq.STUB_GATE.replace(GATE_RED_LINE, OWN_RED + GATE_RED_LINE, 1)
    s.change(s.proj, "scripts/pre-commit-gate.sh", stub, "заглушка ворот Ф4.3")
    mq.set_conf(s, MERGE_QUEUE_BATCH_MAX="4", MQ_SPECULATIVE=speculative)
    return s


def branches(s: mq.Stand, label: str, files: list) -> list:
    """Ветка на каждое имя файла: [(ветка, дерево)] в порядке подачи."""
    trees = []
    for index, rel in enumerate(files, 1):
        branch, where = s.tree(f"{label}{index}")
        s.change(where, rel, f"{rel} {label}\n")
        trees.append((branch, where))
    return trees


def runs(s: mq.Stand) -> list:
    """[(вид, время, файлы)] из журнала заглушки."""
    path = s.logs / RUNS_LOG
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    found = []
    for line in lines:
        kind, moment, *files = line.split()
        found.append((kind, float(moment), tuple(files)))
    return found


def peak(found: list) -> int:
    """Наибольшее число прогонов ворот, шедших одновременно."""
    now = top = 0
    for kind, _, _ in sorted(found, key=lambda x: (x[1], x[0] == "старт")):
        now += 1 if kind == "старт" else -1
        top = max(top, now)
    return top


def started(s: mq.Stand) -> int:
    return sum(1 for kind, _, _ in runs(s) if kind == "старт")


def pack_ids(res: dict) -> set:
    return {((data or {}).get("пачка") or {}).get("id") for _, data, _ in res.values()}


def returned(s: mq.Stand, trees: list) -> int:
    return sum(len(mq.rows_of(s, b, "mq.возврат")) for b, _ in trees)


def codes(res: dict, trees: list) -> list:
    return [res[b][0] for b, _ in trees]


def case_off_as_now(tmp: Path) -> None:
    """MQ_SPECULATIVE=0 — нынешнее поведение: хвост за виновной уходит назад в очередь."""
    # Поломка: ключ «0» читается как «1» (или новая ветка кода без ключа) — возврата нет.
    print("ф43-0) ключ 0: красна 3-я из 4 — как сейчас, 4-я возвращается в очередь")
    s = stand(tmp, "off", "0")
    trees = branches(s, "off", ["br1.txt", "br2.txt", "scripts/probe_other.py", "br4.txt"])
    res = mq.submit_batch(s, "ф43-0", [b for b, _ in trees])
    mq.check("ф43-0: коды 0, 0, 3, 0", [0, 0, 3, 0], codes(res, trees))
    mq.check("ф43-0: 4-я вернулась в очередь (одна строка mq.возврат)", 1,
             len(mq.rows_of(s, trees[3][0], "mq.возврат")))
    mq.check("ф43-0: прогонов ворот 4 (целое, 2, 3, затем 4-я одна)", 4, started(s))
    mq.check("ф43-0: прогоны шли по одному", 1, peak(runs(s)))


def case_bisect_journal(tmp: Path) -> None:
    """Бисекция пишет в merge-queue.jsonl строку на каждый прогон префикса: пачка, ветки, итог, красные."""
    # Поломка: бисекция молчит до выхода слиятеля (17.12) — строк mq.префикс 0, виновную не видно.
    print("ф43-0б) ключ 0: красна 3-я из 4 — строка журнала на каждый прогон префикса")
    s = stand(tmp, "bisect", "0")
    trees = branches(s, "bisect", ["br1.txt", "br2.txt", "scripts/probe_other.py", "br4.txt"])
    mq.submit_batch(s, "ф43-0б", [b for b, _ in trees])
    rows = [r.get("data") or {} for r in s.rows() if r.get("event") == "mq.префикс"]
    mq.check("ф43-0б: строк mq.префикс столько же, сколько прогонов ворот", started(s), len(rows))
    names = [b for b, _ in trees]
    head = [r for r in rows if r.get("ветки") == names[:3]]
    mq.check("ф43-0б: префикс 1–3 — красный, у всех строк пачка и список красных", (True, True),
             (bool(head) and head[0].get("итог") == "красный",
              all(r.get("пачка") and isinstance(r.get("красные"), list) for r in rows)))
    mq.check("ф43-0б: префикс 1–2 — зелёный", ["зелёный"],
             [r.get("итог") for r in rows if r.get("ветки") == names[:2]])


def case_red_third(tmp: Path) -> None:
    """Красна 3-я из 4: слиты 1, 2, 4 в той же пачке, 3 отказана, прогонов ≤ 4, два места сразу."""
    # Поломка: хвост назад в очередь (как при «0») — mq.возврат 1, у 4-й другая пачка.
    # Поломка: деление одним прогоном за раз — пик 1, прогонов 3 + 1 по очереди.
    # Поломка: Zuul без предела мест — 4 префикса сразу, пик 4.
    print("ф43-1) ключ 1: красна 3-я из 4 — 1, 2, 4 слиты той же пачкой")
    s = stand(tmp, "red3", "1")
    trees = branches(s, "red3", ["br1.txt", "br2.txt", "RED_c", "br4.txt"])
    res = mq.submit_batch(s, "ф43-1", [b for b, _ in trees], F43_SLEEP="2")
    mq.check("ф43-1: коды 0, 0, 3, 0", [0, 0, 3, 0], codes(res, trees))
    mq.check("ф43-1: ни одного mq.возврат", 0, returned(s, trees))
    mq.check("ф43-1: у всех итогов один пачка.id", 1, len(pack_ids(res)))
    mq.check("ф43-1: прогонов ворот ≤ 4", True, started(s) <= 4)
    mq.check("ф43-1: пачка.прогонов у 4-й ≤ 4", True,
             ((res[trees[3][0]][1].get("пачка") or {}).get("прогонов") or 99) <= 4)
    mq.check("ф43-1: пик одновременных прогонов — ровно 2 места", 2, peak(runs(s)))
    mq.check("ф43-1: RED_c не в master, br4.txt в master", (False, True),
             ((s.proj / "RED_c").exists(), (s.proj / "br4.txt").exists()))


def case_two_red(tmp: Path) -> None:
    """Красны 2-я и 4-я: обе отказаны, 1 и 3 слиты той же пачкой, прогонов ≤ 6."""
    # Поломка: после первой виновной пачка кончается — 3-я и 4-я назад в очередь.
    print("ф43-2) ключ 1: красны 2-я и 4-я из 4")
    s = stand(tmp, "red24", "1")
    trees = branches(s, "red24", ["br1.txt", "RED_b", "br3.txt", "RED_d"])
    res = mq.submit_batch(s, "ф43-2", [b for b, _ in trees])
    mq.check("ф43-2: коды 0, 3, 0, 3", [0, 3, 0, 3], codes(res, trees))
    mq.check("ф43-2: ни одного mq.возврат", 0, returned(s, trees))
    mq.check("ф43-2: у всех итогов один пачка.id", 1, len(pack_ids(res)))
    mq.check("ф43-2: прогонов ворот ≤ 6", True, started(s) <= 6)


def case_interaction(tmp: Path) -> None:
    """Каждая зелена одна, вместе красны: виновна поздняя из пары, прочие слиты той же пачкой."""
    # Поломка: судить ветки поодиночке над master (не поверх головы) — пара слилась бы, master красен.
    # Поломка: хвост за виновной назад в очередь — mq.возврат у 4-й.
    print("ф43-3) ключ 1: PAIR_A (1-я) и PAIR_B (3-я) красны только вместе")
    s = stand(tmp, "pair", "1")
    trees = branches(s, "pair", ["PAIR_A", "br2.txt", "PAIR_B", "br4.txt"])
    res = mq.submit_batch(s, "ф43-3", [b for b, _ in trees])
    mq.check("ф43-3: коды 0, 0, 3, 0", [0, 0, 3, 0], codes(res, trees))
    mq.check("ф43-3: в master нет пары", False, (s.proj / "PAIR_A").exists() and (s.proj / "PAIR_B").exists())
    mq.check("ф43-3: ни одного mq.возврат", 0, returned(s, trees))
    mq.check("ф43-3: у всех итогов один пачка.id", 1, len(pack_ids(res)))
    mq.check("ф43-3: прогонов ворот ≤ 4", True, started(s) <= 4)


def case_conflict_one(tmp: Path) -> None:
    """Конфликт rebase одной ветки не валит остальные: она — код 1, красная — 3, прочие слиты."""
    # Поломка: выпавшая при сборке ветка сдвигает счёт префиксов — виновной названа не та.
    # Поломка: хвост за виновной назад в очередь — mq.возврат у 4-й.
    print("ф43-4) ключ 1: 2-я конфликтует с master, 3-я красна")
    s = stand(tmp, "conf", "1")
    trees = branches(s, "conf", ["br1.txt", "e.txt", "RED_c", "br4.txt"])
    s.change(s.proj, "e.txt", "e-master\n", "master правит e.txt")
    res = mq.submit_batch(s, "ф43-4", [b for b, _ in trees])
    mq.check("ф43-4: коды 0, 1, 3, 0", [0, 1, 3, 0], codes(res, trees))
    mq.check("ф43-4: ни одного mq.возврат", 0, returned(s, trees))
    mq.check("ф43-4: у всех итогов один пачка.id", 1, len(pack_ids(res)))
    mq.check("ф43-4: прогонов ворот ≤ 4", True, started(s) <= 4)


def case_all_green(tmp: Path) -> None:
    """Все зелены: прогонов ≤ 2 — спекуляция стоит одно место, а не K префиксов."""
    # Поломка: Zuul-префиксы на каждую ветку — 4 прогона.
    print("ф43-5) ключ 1: все 4 зелены")
    s = stand(tmp, "green", "1")
    trees = branches(s, "green", ["br1.txt", "br2.txt", "br3.txt", "br4.txt"])
    res = mq.submit_batch(s, "ф43-5", [b for b, _ in trees])
    mq.check("ф43-5: коды 0 × 4", [0, 0, 0, 0], codes(res, trees))
    mq.check("ф43-5: прогонов ворот ≤ 2", True, 1 <= started(s) <= 2)


CASES = (case_off_as_now, case_bisect_journal, case_red_third, case_two_red, case_interaction, case_conflict_one,
         case_all_green)


def main() -> int:
    if not mq.QUEUE.exists():
        print(f"нет {mq.QUEUE}: случаи идут, механизма нет — красные")
    only = re.compile(os.environ.get("MQ_TEST_ONLY") or "")
    cases = [case for case in CASES if only.search(case.__name__)]
    if not cases:
        print(f"MQ_TEST_ONLY={only.pattern!r}: ни одного случая — провал")
        return 1
    with tempfile.TemporaryDirectory() as raw:
        for case in cases:
            try:
                case(Path(raw))
            except Exception as exc:  # noqa: BLE001 — падение случая = провал, не падение пробы
                mq.checked += 1
                mq.failed += 1
                print(f"  ПЛОХО {case.__name__}: исключение {type(exc).__name__}: {exc}")
    print(f"SELFTEST: {'зелёный' if not mq.failed else 'КРАСНЫЙ'} ({mq.checked} проверок, "
          f"{len(cases)} случаев, неудач {mq.failed})")
    return 1 if mq.failed else 0


if __name__ == "__main__":
    sys.exit(main())
