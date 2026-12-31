#!/usr/bin/env python3
"""Проба: ветки, чьё пересечение — только реестры механизмов и мутаций, едут одной пачкой очереди слияния.

Откуда взята. За 18–24.12 при двух и больше ждущих одной веткой ушли 73 пачки из 120, и чаще всего мешал только
общий реестр. Объединять реестры очередь умела, но судила итог числом узлов YAML: две правки одной строки блока
`|` и две правки одного комментария она принимала, и в реестре лежали обе строки.

Что доказывает (на стенде scripts/test_merge_queue.py, реестры объединяет сама очередь):
  * с1 три ветки дописывают записи в одно место обоих реестров — одна пачка, один прогон, каждая запись ровно раз,
    собираемый документ свеж;
  * с2, с3 соседи правят одну строку блока `|` или один комментарий — вторая уходит следующей пачкой с причиной
    «сосед», а не отказом; первая красна — вторая сливается;
  * с4 соседи правят одну запись в разных строках, git сводит их чисто — всё равно разные пачки, обе правки в master;
  * с5 средняя из трёх красна — крайние слиты, прогонов столько же, сколько у пачки без общих файлов, документ
    свеж на каждом судимом префиксе;
  * с6 карта в пачке не объединяется: общее место dev-map.yaml — прежний код 1;
  * с7 MERGE_QUEUE_PACK_REGISTRIES=0 — прежнее поведение: каждая ветка своей пачкой;
  * с8 у итогов пачки общее имя и секунды каждого шага, сумма не больше целого;
  * с9 правка строки блока `|` веткой и master — перенос в rb-ветку не складывает обе строки, а зовёт смену;
  * с10 правки разных строк одной записи веткой и master — слито, как прежде;
  * с11 сверка с пакетом разбирает один текст реестра один раз, и не медленным разбором.

Дверь мутаций: HARNESS_MERGE_QUEUE — путь механизма (мутировать КОПИЮ). MQ_TEST_ONLY — выражение по имени случая.
Прогон: python3 scripts/test_merge_queue_shared_registries.py
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_merge_queue as mq  # noqa: E402
from test_merge_queue_conflict_rebase import alarms, rb_branches  # noqa: E402

MECHANISMS, MUTATIONS = "harness/config/mechanisms.yaml", "harness/config/probe-mutations.yaml"
BUILDER, BUILT = "scripts/build_names.py", "docs/имена.md"
STEPS = {"взятие", "rebase", "пересборка", "пакет", "выбор", "ворота", "слияние"}
BUILDER_TEXT = """import re
import sys
from pathlib import Path

root = Path(__file__).resolve().parent.parent
text = "".join(line + "\\n" for name in ("mechanisms", "probe-mutations")
               for line in (root / f"harness/config/{name}.yaml").read_text(encoding="utf-8").splitlines()
               if re.match(r"- файл: |  [^ #-]", line))
target = root / "docs" / "имена.md"
if "--проверить" in sys.argv[1:]:
    sys.exit(0 if target.exists() and target.read_text(encoding="utf-8") == text else 1)
target.parent.mkdir(parents=True, exist_ok=True)
target.write_text(text, encoding="utf-8")
"""
# Ворота стенда судят и свежесть документа: устаревший на префиксе — красный прогон невиновной ветки.
STALE_RED = f"""echo "прогон $(ls br*.txt 2>/dev/null | tr '\\n' ' ')" >> "$LOG_DIR/shared-runs.log"
if [ -f {BUILDER} ] && ! python3 {BUILDER} --проверить; then echo "ворота: документ устарел"; exit 1; fi
"""
GATE_RED_LINE = "if [ -f GATE_RED ]; then"
BLOCK = "  общая.py:\n    # пояснение общей\n    команда: |\n      первая\n      run --старое\n      последняя\n    корни: 1\n"
MUTATIONS_BASE = "# шапка реестра\nпробы:\n" + BLOCK + "  вторая.py:\n    механизм: x\n"
MECHANISMS_BASE = f"механизмы:\n- файл: {BUILDER}\n  собирает: {BUILT}\n- файл: scripts/tool.py\n  вид: 1\n"


def registry_names(text: str) -> list:
    return [line for line in text.splitlines() if re.match(r"- файл: |  [^ #-]", line)]


def stand(tmp: Path, name: str, **conf: str) -> mq.Stand:
    s = mq.Stand(tmp / name)
    stub = mq.STUB_GATE.replace(GATE_RED_LINE, STALE_RED + GATE_RED_LINE, 1)
    registries = {MECHANISMS: MECHANISMS_BASE, MUTATIONS: MUTATIONS_BASE}
    built = "".join(line + "\n" for line in registry_names(MECHANISMS_BASE + MUTATIONS_BASE))
    mq.commit_files(s.proj, {**registries, BUILDER: BUILDER_TEXT, BUILT: built, "scripts/pre-commit-gate.sh": stub}, "реестры")
    mq.commit_files(s.pkg, {**registries, "harness/" + BUILDER: BUILDER_TEXT}, "реестры")
    if conf:
        mq.set_conf(s, **conf)
    return s


def mutation_record(name: str) -> str:
    """Запись с общими для всех строками: по ним объединение могло бы склеить соседей."""
    return f"  # зачем {name}\n  {name}.py:\n    механизм: scripts/tool.py\n    мутация:\n    - 's@{name}@@'\n"


def mechanism_record(name: str) -> str:
    return f"- файл: {name}.py\n  вид: гейт\n"


def branch_with(s: mq.Stand, name: str, files: dict, red: bool = False) -> str:
    """Ветка с правками files и своим файлом; red — ворота на ней красны."""
    branch, where = s.tree(name)
    own = {f"br-{name}.txt": name + "\n", **({"scripts/probe_other.py": "raise SystemExit(1)\n"} if red else {})}
    mq.commit_files(where, {**files, **own}, f"ветка {name}")
    return branch


def adding(s: mq.Stand, name: str, red: bool = False) -> str:
    """Ветка дописывает по записи в конец обоих реестров."""
    return branch_with(s, name, {MECHANISMS: MECHANISMS_BASE + mechanism_record(name),
                                 MUTATIONS: MUTATIONS_BASE + mutation_record(name)}, red)


def editing(s: mq.Stand, name: str, old: str, new: str, red: bool = False) -> str:
    assert MUTATIONS_BASE.count(old) == 1, old
    return branch_with(s, name, {MUTATIONS: MUTATIONS_BASE.replace(old, new)}, red)


def codes(res: dict) -> list:
    return [code for code, _, _ in res.values()]


def pack_of(res: dict, branch: str) -> list:
    return ((res[branch][1] or {}).get("пачка") or {}).get("ветки") or []


def return_reasons(s: mq.Stand, branch: str) -> list:
    return [(row.get("data") or {}).get("причина_возврата") for row in mq.rows_of(s, branch, "mq.возврат")]


def runs(s: mq.Stand) -> int:
    path = s.logs / "shared-runs.log"
    return len(path.read_text(encoding="utf-8").splitlines()) if path.exists() else 0


def fresh(s: mq.Stand) -> bool:
    return s.read(BUILT).splitlines() == registry_names(s.read(MECHANISMS) + s.read(MUTATIONS))


def case_three_ride_together(tmp: Path) -> None:
    # Поломка: общий реестр делит пачку; объединения в цепочке нет — вторая выпадает конфликтом.
    print("с1) три ветки дописали оба реестра в одном месте — одна пачка")
    s = stand(tmp, "s1")
    names = ["n1", "n2", "n3"]
    trees = [adding(s, name) for name in names]
    res = mq.submit_batch(s, "с1", trees)
    mq.check("с1: коды 0, 0, 0", [0, 0, 0], codes(res))
    mq.check("с1: все три в одной пачке", [trees] * 3, [pack_of(res, b) for b in trees])
    mq.check("с1: прогон ворот один", 1, runs(s))
    text = s.read(MUTATIONS)
    mq.check("с1: каждая запись мутаций с её комментарием — ровно раз", [1, 1, 1],
             [text.count(mutation_record(name)) for name in names])
    mq.check("с1: каждая запись механизмов — ровно раз", [1, 1, 1],
             [s.read(MECHANISMS).count(mechanism_record(name)) for name in names])
    mq.check("с1: записи master целы", True, text.startswith(MUTATIONS_BASE))
    mq.check("с1: документ собран по всем трём", True, fresh(s))
    mq.check("с1: пакет получил оба реестра", (text, s.read(MECHANISMS)),
             (s.read(MUTATIONS, s.pkg), s.read(MECHANISMS, s.pkg)))


def same_place(tmp: Path, label: str, old: str, first: str, second: str) -> None:
    s = stand(tmp, label + "a")
    a, b = editing(s, "a", old, first), editing(s, "b", old, second)
    res = mq.submit_batch(s, label, [a, b])
    mq.check(f"{label}: вторая забрана с первой и ушла следующей пачкой: причина «сосед»", ["сосед"],
             return_reasons(s, b))
    mq.check(f"{label}: вторую судит следующая пачка, спор теперь с master", ([b], "master"),
             (pack_of(res, b), res[b][1].get("конфликт_с")))
    text = s.read(MUTATIONS)
    mq.check(f"{label}: в master одна строка, не обе", (1, 0), (text.count(first), text.count(second)))
    s = stand(tmp, label + "b")
    a, b = editing(s, "a", old, first, red=True), editing(s, "b", old, second)
    res = mq.submit_batch(s, label, [a, b])
    text = s.read(MUTATIONS)
    mq.check(f"{label}: первая красна — вторая слита, автору не вернулась", [3, 0], codes(res))
    mq.check(f"{label}: в master правка второй", (0, 1), (text.count(first), text.count(second)))


def case_block_line(tmp: Path) -> None:
    # Поломка: суд числом узлов — блок `|` для него один узел, обе строки в master.
    print("с2) соседи правят одну строку блока |")
    same_place(tmp, "с2", "run --старое\n", "run --a\n", "run --b\n")


def case_comment(tmp: Path) -> None:
    # Поломка: комментариев суд не видит — в master оба подряд.
    print("с3) соседи правят один комментарий")
    same_place(tmp, "с3", "# пояснение общей\n", "# пояснение от a\n", "# пояснение от b\n")


def case_one_record_apart(tmp: Path) -> None:
    # Поломка: судят только конфликт git; чистое сведение двух правок одной записи никто не читал.
    print("с4) соседи правят одну запись в разных строках")
    s = stand(tmp, "s4")
    a, b = editing(s, "a", "# пояснение общей", "# пояснение от a"), editing(s, "b", "корни: 1", "корни: 2")
    res = mq.submit_batch(s, "с4", [a, b])
    mq.check("с4: коды 0, 0", [0, 0], codes(res))
    mq.check("с4: вторая — следующей пачкой, причина «сосед»", (["сосед"], [b]), (return_reasons(s, b), pack_of(res, b)))
    mq.check("с4: обе правки в master", (1, 1),
             (s.read(MUTATIONS).count("# пояснение от a"), s.read(MUTATIONS).count("корни: 2")))


def plain_middle_red(tmp: Path) -> int:
    """Сколько прогонов стоит та же пачка, когда общих файлов нет."""
    s = stand(tmp, "s5-plain")
    trees = [branch_with(s, name, {}, red=name == "p2") for name in ("p1", "p2", "p3")]
    mq.check("с5: стенд — без общих файлов коды 0, 3, 0", [0, 3, 0], codes(mq.submit_batch(s, "с5", trees)))
    return runs(s)


def case_middle_red(tmp: Path) -> None:
    # Поломка: документ собран только на вершине — префикс из одной красен, виновной названа первая.
    print("с5) средняя из трёх красна")
    s = stand(tmp, "s5")
    trees = [adding(s, "n1"), adding(s, "n2", red=True), adding(s, "n3")]
    res = mq.submit_batch(s, "с5", trees)
    mq.check("с5: коды 0, 3, 0", [0, 3, 0], codes(res))
    mq.check("с5: все три взяты одной пачкой", trees, pack_of(res, trees[0]))
    mq.check("с5: третья отказа не получила: один возврат в очередь, «хвост»", ["хвост"], return_reasons(s, trees[2]))
    mq.check("с5: прогонов столько же, сколько без общих файлов", plain_middle_red(tmp), runs(s))
    text = s.read(MUTATIONS)
    mq.check("с5: записи крайних в master, красной нет", [1, 0, 1],
             [text.count(mutation_record(name)) for name in ("n1", "n2", "n3")])
    mq.check("с5: документ свеж", True, fresh(s))


def case_map_not_united(tmp: Path) -> None:
    # Поломка: объединение включено всем реестрам переноса, карта молча складывается в цепочке.
    print("с6) две ветки дописали карту в одном месте")
    s = stand(tmp, "s6", MERGE_QUEUE_CONFLICT_REBASE="0")
    trees = [branch_with(s, name, {"dev-map.yaml": mq.STAND_MAP + f"      - id: hr.{name}\n        status: wip\n"
                                                                  f"        title: карточка {name}\n"})
             for name in ("m1", "m2")]
    res = mq.submit_batch(s, "с6", trees)
    mq.check("с6: одна пачка", trees, pack_of(res, trees[1]))
    mq.check("с6: вторая — конфликт карты, код 1", ([0, 1], ["dev-map.yaml"]),
             (codes(res), res[trees[1]][1].get("конфликт")))
    mq.check("с6: в карте master только первая", (True, False),
             ("hr.m1" in s.read("dev-map.yaml"), "hr.m2" in s.read("dev-map.yaml")))


def case_switched_off(tmp: Path) -> None:
    # Поломка: ключ не читается.
    print("с7) MERGE_QUEUE_PACK_REGISTRIES=0 — каждая своей пачкой")
    s = stand(tmp, "s7", MERGE_QUEUE_PACK_REGISTRIES="0", MERGE_QUEUE_CONFLICT_REBASE="0")
    a, b = adding(s, "n1"), adding(s, "n2")
    res = mq.submit_batch(s, "с7", [a, b])
    mq.check("с7: пачки по одной", ([a], [b]), (pack_of(res, a), pack_of(res, b)))
    mq.check("с7: место занято master — код 1, объединения нет", [0, 1], codes(res))


def case_step_seconds(tmp: Path) -> None:
    # Поломка: шаг не назван; вложенный шаг сосчитан дважды; строки одной пачки не связать.
    print("с8) секунды шагов у итогов пачки")
    s = stand(tmp, "s8")
    trees = [adding(s, "n1"), adding(s, "n2")]
    mq.submit_batch(s, "с8", trees, MQ_STUB_SLEEP="2")
    packs = [(row.get("data") or {}).get("пачка") or {} for b in trees for row in mq.rows_of(s, b, "mq.слито")]
    mq.check("с8: у двух итогов одно имя пачки", (2, 1), (len(packs), len({p.get("id") for p in packs})))
    steps = (packs[-1].get("шаги_с") or {}) if packs else {}
    mq.check("с8: названы все семь шагов", set(), STEPS - set(steps))
    mq.check("с8: ворота — не меньше сна заглушки", True, steps.get("ворота", 0) >= 2)
    total = steps.get("всего", 0)
    mq.check("с8: сумма шагов не больше целого", True, 0 < sum(v for k, v in steps.items() if k != "всего") <= total + 0.5)


def against_master(tmp: Path, name: str, own: tuple, moved: tuple) -> tuple:
    """Одна ветка с правкой own, а master (и пакет) ушёл правкой moved. → (стенд, код)."""
    s = stand(tmp, name)
    branch = editing(s, "a", *own)
    for root in (s.proj, s.pkg):
        mq.commit_files(root, {MUTATIONS: MUTATIONS_BASE.replace(*moved)}, "master правит")
    code, _, _ = s.queue(branch, "--json")
    return s, code


def case_transfer_judges_records(tmp: Path) -> None:
    # Поломка: перенос судит числом узлов — rb-ветка с обеими строками встаёт в очередь и сливается.
    print("с9) одну строку блока | правят ветка и master")
    s, code = against_master(tmp, "s9", ("run --старое\n", "run --a\n"), ("run --старое\n", "run --m\n"))
    mq.check("с9: код 1, rb-ветки нет, тревога одна", (1, [], 1), (code, rb_branches(s), len(alarms(s))))


def case_master_apart_still_merges(tmp: Path) -> None:
    # Поломка: суд записей судит и сдвиг master — ветка, которую git сводит чисто, перестаёт сливаться.
    print("с10) разные строки одной записи правят ветка и master")
    s, code = against_master(tmp, "s10", ("корни: 1", "корни: 2"), ("# пояснение общей", "# пояснение master"))
    record = yaml.safe_load(s.read(MUTATIONS))["пробы"]["общая.py"]
    mq.check("с10: слито, обе правки на месте", (0, 2, 1),
             (code, record["корни"], s.read(MUTATIONS).count("# пояснение master")))


def case_registry_parsed_once(tmp: Path) -> None:
    # Поломка: реестр в мегабайты разбирается заново на каждый взгляд — минуты на ветку.
    print("с11) сверка с пакетом: один текст — один разбор")
    queue = mq.load_queue("mq_parse_count")
    loaders, parse = [], yaml.load
    yaml.load = lambda source, Loader: loaders.append(Loader) or parse(source, Loader)  # noqa: N803
    try:
        extras = queue.record_extras(MUTATIONS_BASE, MUTATIONS_BASE, MUTATIONS_BASE)
    finally:
        yaml.load = parse
    mq.check("с11: один разбор, расхождений нет", (1, []), (len(loaders), extras))
    mq.check("с11: разбор быстрый", {getattr(yaml, "CSafeLoader", yaml.SafeLoader)}, set(loaders))


CASES = (case_three_ride_together, case_block_line, case_comment, case_one_record_apart, case_middle_red,
         case_map_not_united, case_switched_off, case_step_seconds, case_transfer_judges_records,
         case_master_apart_still_merges, case_registry_parsed_once)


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
