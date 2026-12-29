#!/usr/bin/env python3
"""Проба: незакоммиченная карта основного дерева спорит с master — очередь слияния видит это до ворот.

Зачем. Без этого один спор в одной карточке отказывает подряд всем подачам: каждая проходит полный круг
ворот и лишь на слиянии получает код 4.

  с1 спор стоит — ветка с картой лежит в держатся/, ветка без карты слита тем же заходом, ворота шли один
     раз; тревога одна и с именем карточки; спор снят — ветка с картой слита сама, тревога погашена;
  с2 то же на быстром пути хакатона: ворот у ветки с картой нет, ветка без карты слита;
  с3 карта не читается как yaml — ветка с архивом лежит без ворот;
  с4 предел возвратов исчерпан — итог 4, ветка нигде не лежит, ворот не было.

Стенд — из test_merge_queue.py: свой временный каталог, боевые журналы и канал не трогаются.
Дверь мутаций: HARNESS_MERGE_QUEUE — путь механизма (мутировать КОПИЮ).
Прогон: python3 scripts/test_merge_queue_map_dispute.py [--случай <часть имени>]
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_merge_queue as mq  # noqa: E402

KEY = "merge-queue:map-dispute"
BROKEN_MAP = mq.MAP_TEXT + "  - id: [t4\n"


def dispute_stand(tmp: Path, name: str, **conf: str) -> tuple:
    """(стенд, ветка с картой, её дерево, ветка без карты): писатель правит t2 по старому снимку."""
    s, plain = mq.stale_map_stand(tmp, name, mq.MAP_TEXT.replace("t2\n    status: plan", "t2\n    status: wip"))
    mq.set_conf(s, **conf)
    mq.Stand.write(s.proj, "scripts/alert-task.py", mq.STUB_ALERT)
    (s.base / "beats").mkdir()
    branch, tree = s.tree(f"{name}-map")
    s.change(tree, "dev-map.yaml", s.read("dev-map.yaml", tree).replace(
        "t1\n    status: plan", "t1\n    status: test"))
    return s, branch, tree, plain


def duty(s: mq.Stand) -> int:
    return s.queue("--дослужить", HEARTBEAT_DIR=str(s.base / "beats"))[0]


def result(s: mq.Stand, branch: str) -> dict:
    return mq.results_by_branch(s).get(branch) or {}


def alarms(s: mq.Stand) -> list:
    return [mark for mark in (mq.read_json(mq.mq_dir(s, "тревоги") / name) for name in mq.mq_names(s, "тревоги"))
            if mark.get("ключ") == KEY]


def master_map(s: mq.Stand) -> str:
    return mq.git(s.proj, "show", "master:dev-map.yaml")


def settle_dispute(s: mq.Stand) -> None:
    s.write(s.proj, "dev-map.yaml", master_map(s) + "# писатель разобрал спор\n")


def case_dispute_holds_map_branch(tmp: Path) -> None:
    # Поломка: отказ коммита карты лишь печатается — вся пачка проходит ворота и отпадает кодом 4;
    # либо пачка ждёт разбора спора, и ветка без карты стоит с ней.
    print("с1) спор карты: ветка с картой держится, ветка без карты слита")
    s, branch, _, plain = dispute_stand(tmp, "s1")
    written = s.read("dev-map.yaml")
    codes = {name: got[0] for name, got in mq.submit_batch(s, "с1", [branch, plain]).items()}
    mq.check("с1: ветка с картой — код 4, без карты — слита", {branch: 4, plain: 0}, codes)
    mq.check("с1: ворота шли один раз", 1, len(s.gate_blocks()))
    mq.check("с1: лежит одна, мешает карта, правка писателя цела", (1, ["dev-map.yaml"], written),
             (len(mq.mq_names(s, "держатся")), result(s, branch).get("мешают"), s.read("dev-map.yaml")))
    mq.check("с1: тревога одна, карточка t2 названа", [True], ["t2" in mark["текст"] for mark in alarms(s)])
    duty(s)
    duty(s)
    mq.check("с1: спор стоит — ворот нет, возврата нет, карточка одна, не погашена", (1, 1, 1, 0),
             (len(s.gate_blocks()), len(mq.mq_names(s, "держатся")),
              len(mq.alert_calls(s, f"--key={KEY}")), len(mq.alert_calls(s, f"--resolve={KEY}"))))
    settle_dispute(s)
    duty(s)
    mq.check("с1: спор снят — ветка слита сама", ("слито", []),
             (result(s, branch).get("итог"), mq.mq_names(s, "держатся")))
    mq.check("с1: в master правки ветки и писателя", (True, True),
             ("t1\n    status: test" in master_map(s), "разобрал спор" in master_map(s)))
    duty(s)
    duty(s)
    mq.check("с1: тревога погашена один раз, новых нет", (1, 1),
             (len(mq.alert_calls(s, f"--resolve={KEY}")), len(mq.alert_calls(s, f"--key={KEY}"))))


def case_fast_lane_dispute(tmp: Path) -> None:
    # Поломка: быстрый путь спора не видит — pre-commit ветки с картой идёт впустую.
    print("с2) быстрый путь хакатона: тот же порядок")
    s, branch, _, plain = dispute_stand(tmp, "s2", HARNESS_MODE="хакатон", HACKATHON_SCOPE="copy")
    codes = {name: got[0] for name, got in mq.submit_batch(s, "с2", [branch, plain]).items()}
    mq.check("с2: ветка с картой — код 4, без карты — слита", {branch: 4, plain: 0}, codes)
    mq.check("с2: обе шли быстрым путём", ["хакатон"] * 2, [result(s, b).get("путь") for b in (branch, plain)])
    mq.check("с2: ворота шли один раз", 1, len(s.gate_blocks()))
    mq.check("с2: тревога одна", 1, len(alarms(s)))


def case_broken_map_holds_archive(tmp: Path) -> None:
    # Поломка: держится только спор карточек, а нечитаемая карта гонит ворота; архив не считается картой.
    print("с3) карта не читается — ветка с архивом лежит без ворот")
    s, *_ = dispute_stand(tmp, "s3")
    s.write(s.proj, "dev-map.yaml", BROKEN_MAP)
    branch, tree = s.tree("s3-archive")
    s.change(tree, mq.ARCHIVE, mq.ARCHIVE_TEXT)
    code = s.queue(branch, "--json")[0]
    mq.check("с3: код 4, ворот нет, лежит, правка писателя цела", (4, 0, 1, True),
             (code, len(s.gate_blocks()), len(mq.mq_names(s, "держатся")), "[t4" in s.read("dev-map.yaml")))
    mq.check("с3: тревога одна", 1, len(alarms(s)))


def case_dispute_return_limit(tmp: Path) -> None:
    # Поломка: держание по спору мимо счётчика — ветка ходит из держатся/ в заявки/ без конца.
    print("с4) возвратов не больше предела")
    s, branch, tree, _ = dispute_stand(tmp, "s4", MERGE_QUEUE_RETURN_LIMIT="1")
    mq.write_request(s, "заявки", branch, tree, отказов_помехой=1)
    duty(s)
    mq.check("с4: итог 4, нигде не лежит, ворот нет", (4, [], [], 0),
             (result(s, branch).get("код"), mq.mq_names(s, "держатся"), mq.mq_names(s, "заявки"),
              len(s.gate_blocks())))


CASES = (case_dispute_holds_map_branch, case_fast_lane_dispute, case_broken_map_holds_archive,
         case_dispute_return_limit)


def main() -> int:
    only = sys.argv[2] if sys.argv[1:2] == ["--случай"] and len(sys.argv) == 3 else ""
    cases = [case for case in CASES if only in case.__name__]
    if not cases:
        print(f"--случай {only}: ни одного случая — провал")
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
