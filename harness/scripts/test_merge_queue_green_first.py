#!/usr/bin/env python3
"""Проба: зелёные ветки красной пачки очередь слияния сливает сразу, а не после поиска виновной.

Откуда взята. Пачка из шести краснела, деление нашло зелёными первые три (среди них починка поезда), но слиты
они были бы ещё через один-два круга ворот по 10–20 минут: деление отдавало зелёное, лишь назвав виновную.

Что доказывает (на стенде scripts/test_merge_queue.py):
  * П40 красная пятая из шести — первые три слиты до следующего прогона, целый остаток второй раз не судится,
    размер пачки срезан один раз, пакет догнан за слитыми;
  * П40б красная первая — зелёного нет, порядок прежний;
  * П40в прогонов при любой виновной столько же, сколько у деления до конца;
  * П40г master ушёл после слияния префикса: чужим файлом — зелёное остатка пересобрано и досужено, картой —
    лишних прогонов нет;
  * П40д слияние префикса отказано — остаток не внесён вместе с ним и судится следующей пачкой;
  * П40е слиятель убит после слияния префикса — остаток вернулся, слитые не судятся снова;
  * П40ж ветки префикса выпали на повторе слияния — с остатком они в master не попадают;
  * П41 красная на pre-commit ищется одной этой ступенью, выбор идёт один раз по пачке без неё;
  * П41б за ней находится и красная выбора — обе отказаны, первая не потеряна;
  * П42 итог называет судимое дерево и зелёных поимённо, и сдвиг master картой их не подменяет.

Дверь мутаций: HARNESS_MERGE_QUEUE — путь механизма (мутировать КОПИЮ). MQ_TEST_ONLY — выражение по имени случая.
Прогон: python3 scripts/test_merge_queue_green_first.py
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_merge_queue as mq  # noqa: E402

GREEN_FIRST_PATHS = ("a.txt", "b.txt", "scripts/tool.py", "c.txt", "e.txt", "f.txt")


def green_first_stand(tmp: Path, name: str, guilty: int) -> tuple:
    """Шесть веток, красная — с номером guilty; третья правит файл, который едет и в пакет."""
    s = mq.Stand(tmp / name)
    mq.set_conf(s, MERGE_QUEUE_BATCH_MAX="12")
    mq.put_batch_size(s, 12)
    s.change(s.proj, "dev-map.yaml", mq.MAP_TEXT, "карта")
    trees = [s.tree(f"{name}{number}") for number in range(1, 7)]
    for number, ((_, wt), rel) in enumerate(zip(trees, GREEN_FIRST_PATHS), 1):
        if number == guilty:
            mq.red_selection(s, wt)
        else:
            s.change(wt, rel, f"{rel}-{name}\n")
    return s, [branch for branch, _ in trees]


def pack_story(s: mq.Stand, branches: list) -> list:
    """Журнал по порядку: «прогон 1-6 красный», «слито 1», «ворота 5», «возврат 6»."""
    number = {branch: k for k, branch in enumerate(branches, 1)}
    story = []
    for row in s.rows():
        data, event = row.get("data") or {}, row["event"].removeprefix("mq.")
        if event == "префикс":
            judged = [number[b] for b in data["ветки"]]
            story.append(f"прогон {judged[0]}-{judged[-1]} {data['итог']}")
        elif data.get("ветка") in number:
            story.append(f"{event} {number[data['ветка']]}")
    return story


GREEN_FIRST_STORY = ["прогон 1-6 красный", "прогон 1-3 зелёный", "слито 1", "слито 2", "слито 3",
                     "прогон 1-5 красный", "прогон 1-4 зелёный", "слито 4", "ворота 5", "возврат 6",
                     "прогон 6-6 зелёный", "слито 6"]


def case_p40_green_prefix_merged_first(tmp: Path) -> None:
    """Зелёный префикс красной пачки сливается сразу, а не после поиска виновной: три зелёные
    ветки (с починкой поезда) ждали ещё один-два круга по 10–20 минут."""
    # Поломка: слияние после деления — «слито 1» за последним прогоном; остаток судится целиком ещё
    # раз — лишний «прогон 1-6»; размер режется на каждом куске — меньше 6.
    print("П40) шесть веток, красная пятая — первые три слиты до конца деления")
    s, branches = green_first_stand(tmp, "p40", 5)
    res = mq.submit_batch(s, "П40", branches)
    mq.check("П40: коды 0, 0, 0, 0, 3, 0", [0, 0, 0, 0, 3, 0], [res[b][0] for b in branches])
    mq.check("П40: порядок событий", GREEN_FIRST_STORY, pack_story(s, branches))
    mq.check("П40: размер 12 срезан один раз и вырос на хвосте — 8", 8, mq.batch_size_state(s))
    mq.check("П40: файл пакета слитой ветки в пакете, расхождений с судимым нет",
             ("scripts/tool.py-p40\n", [[]] * 5),
             (s.read("harness/scripts/tool.py", s.pkg),
              [res[b][1].get("пакет_разошёлся") for b in branches if res[b][0] == 0]))
    runs = {(row["data"] or {}).get("пачка") for row in s.rows() if row["event"] == "mq.префикс"}
    mq.check("П40: прогоны остатка записаны той же пачкой (пачек две: шесть веток и хвост)", 2, len(runs))


def case_p40b_red_first_as_before(tmp: Path) -> None:
    # Поломка: слияние чего-либо до вердикта первой или лишний прогон на одной оставшейся.
    print("П40б) шесть веток, красная первая — зелёного префикса нет, поведение прежнее")
    s, branches = green_first_stand(tmp, "p40b", 1)
    res = mq.submit_batch(s, "П40б", branches)
    mq.check("П40б: коды 3, 0 ×5", [3, 0, 0, 0, 0, 0], [res[b][0] for b in branches])
    mq.check("П40б: порядок событий", ["прогон 1-6 красный", "прогон 1-3 красный", "прогон 1-2 красный",
                                       "прогон 1-1 красный", "ворота 1"], pack_story(s, branches)[:5])


def case_p40c_runs_not_more(tmp: Path) -> None:
    """Число прогонов при любой виновной — как у деления до конца; зелёное отдаётся по частям."""
    # Поломка: середина остатка берётся иначе или целый остаток судится снова — прогонов больше.
    print("П40в) прогонов не больше, чем у деления до конца")
    queue = mq.load_queue("merge_queue_green_first")
    queue.yield_to_release = queue.note_round = lambda *_: None
    runs = []

    def judge(ctx, base, chain, count, *_):
        runs.append(count)
        return types.SimpleNamespace(ok=ctx not in chain[:count], fields={})

    queue.run_prefix = judge
    wrong = []
    for size in range(1, 13):
        for guilty in range(size):
            chain = [types.SimpleNamespace(name=f"{k}.json", k=k) for k in range(size)]
            low, high, before = 0, size, 1
            while high - low > 1:
                middle, before = (low + high + 1) // 2, before + 1
                low, high = (middle, high) if middle <= guilty else (low, middle)
            runs.clear()
            result = queue.gate_chain(chain[guilty], "base", chain)
            merged, total = list(result.green), result.runs
            while result.resume:
                result = result.resume()
                merged, total = merged + result.green, total + result.runs
            if (merged, result.guilty, len(runs), total) != (chain[:guilty], (chain[guilty],), before, before):
                wrong.append((size, guilty, len(runs), before))
    mq.check("П40в: размеры 1–12, любая виновная — те же прогоны, слиты все до неё", [], wrong)


def green_first_shift(tmp: Path, name: str, rel: str, text: str) -> tuple:
    """Пока слиятель стоит после слияния первого префикса, master получает чужой коммит rel."""
    s, branches = green_first_stand(tmp, name, 5)
    mark = mq.pause_mark(s, "после_ff")
    procs = []
    with mq.HeldLock(s, pulse=True) as held:
        for branch in branches:
            procs.append(mq.spawn(s, branch, "--json", MQ_TEST_PAUSE="после_ff:4"))
            mq.wait_for(lambda: held.beat() or len(mq.mq_names(s, "заявки")) >= len(procs), mq.QUEUED_WAIT)
    marked = mq.wait_for(mark.exists, mq.MARK_WAIT, tuple(procs))
    mq.check(f"{name}: слиятель встал после слияния префикса, прогонов два", (True, 2),
             (marked, len(s.gate_blocks())))
    s.change(s.proj, rel, text, "чужой коммит")
    codes = [mq.collect(proc)[0] for proc in procs]
    mq.check(f"{name}: коды 0, 0, 0, 0, 3, 0, чужой коммит цел", ([0, 0, 0, 0, 3, 0], text),
             (codes, s.read(rel)))
    mq.check(f"{name}: правка четвёртой в master, красной нет", (f"c.txt-{name}\n", False),
             (s.read("c.txt"), "SystemExit" in s.read("scripts/probe_other.py")))
    return s, branches


def case_p40d_master_moved_between(tmp: Path) -> None:
    # Поломка: остаток слит вершиной, которую судили без чужого коммита, или потерян; сдвиг картой
    # гонит остаток целиком заново.
    print("П40г) master сдвинут между слиянием префикса и следующим кругом")
    s, _ = green_first_shift(tmp, "p40d", "o.txt", "o-чужое\n")
    mq.check("p40d: прогонов 6 — четыре деления, узкий повтор четвёртой, хвост", 6, len(s.gate_blocks()))
    s, branches = green_first_shift(tmp, "p40e", "dev-map.yaml", mq.MAP_TEXT.replace("plan", "wip", 1))
    mq.check("p40e: сдвиг картой — порядок прежний, лишних прогонов нет", (GREEN_FIRST_STORY, 5),
             (pack_story(s, branches), len(s.gate_blocks())))


def case_p40e_prefix_refused(tmp: Path) -> None:
    """Слияние зелёного префикса отказано правкой основного дерева: остаток стоит на неслитом и
    возвращается в очередь, а не сливается вместе с ним."""
    # Поломка: деление идёт дальше — ff четвёртой внёс бы отказанные 1–3; остаток потерян.
    print("П40д) префикс не слит из-за правки основного дерева — остаток судится следующей пачкой")
    s, branches = green_first_stand(tmp, "p40f", 5)
    s.write(s.proj, "a.txt", "a-чужая\n")
    res = mq.submit_batch(s, "П40д", branches)
    mq.check("П40д: коды 4, 4, 4, 0, 3, 0", [4, 4, 4, 0, 3, 0], [res[b][0] for b in branches])
    mq.check("П40д: чужая правка цела, отказанных в master нет, четвёртая слита",
             ("a-чужая\n", "b0\n", "c.txt-p40f\n"), (s.read("a.txt"), s.read("b.txt"), s.read("c.txt")))


def case_p40f_killed_after_prefix(tmp: Path) -> None:
    # Поломка: слитые поданы и судимы снова или остаток пропал вместе со слиятелем.
    print("П40е) слиятель убит после слияния префикса — остаток вернулся, слитые без ворот")
    s, branches = green_first_stand(tmp, "p40g", 5)
    for branch in branches:
        mq.write_request(s, "заявки", branch, s.proj / ".claude/worktrees" / branch.removeprefix("worktree-"))
    own, wt = s.tree("p40own")
    s.change(wt, "h.txt", "h-p40\n")
    proc = mq.spawn(s, own, "--json", MQ_TEST_PAUSE="после_ff:30")
    marked = mq.wait_for(mq.pause_mark(s, "после_ff").exists, mq.MARK_WAIT, (proc,))
    mq.check("П40е: слиятель встал после слияния префикса", True, marked)
    mq.kill_hard(proc)
    mq.check("П40е: до смерти слиты 1–4 из семи, итогов нет", ([True] * 4 + [False], {}),
             ([s.read(rel).endswith("-p40g\n") for rel in GREEN_FIRST_PATHS[:4]]
              + ["SystemExit" in s.read("scripts/probe_other.py")], mq.results_by_branch(s)))
    before = len(pack_story(s, [*branches, own]))
    code, _, _ = s.queue(own, "--json")
    results = mq.results_by_branch(s)
    mq.check("П40е: итоги 0, 0, 0, 0, 3, 0 и своя 0", ([0, 0, 0, 0, 3, 0], 0),
             ([(results.get(b) or {}).get("код") for b in branches], code))
    after = pack_story(s, [*branches, own])[before:]
    mq.check("П40е: слитые после смерти не судятся", (True, []),
             (any(line.startswith("прогон") for line in after), [x for x in after if re.match("прогон [1-4]", x)]))


def case_p40g_prefix_branches_dropped(tmp: Path) -> None:
    """Слияние префикса ждало лок карты, master стоял, а вторая и третья на повторе выпали: остаток
    собран поверх них, и его ff внёс бы отказанные. Первая стоит прямо на master — её вершина прежняя."""
    # Поломка: деление остатка переживает неполный повтор — правки отказанных в master при их коде 5.
    print("П40ж) вторая и третья выпали на повторе из-за лока карты — остаток их не вносит")
    s, branches = green_first_stand(tmp, "p40h", 5)
    mq.set_conf(s, COMMIT_LOCK_WAIT_SEC="1")
    mark = mq.pause_mark(s, "после_отказа_ff")
    before = (s.read("b.txt"), s.read("scripts/tool.py"))
    procs = []
    with mq.HeldLock(s, pulse=True) as held:
        for branch in branches:
            procs.append(mq.spawn(s, branch, "--json", MQ_TEST_PAUSE="после_отказа_ff:4"))
            mq.wait_for(lambda: held.beat() or len(mq.mq_names(s, "заявки")) >= len(procs), mq.QUEUED_WAIT)
        writer = mq.hold_map_lock(s, 300)
    marked = mq.wait_for(mark.exists, mq.MARK_WAIT, tuple(procs))
    for branch in branches[1:3]:
        s.write(s.proj / ".claude/worktrees" / branch.removeprefix("worktree-"), "черновик.txt", "x\n")
    mq.kill_hard(writer)
    codes = [mq.collect(proc)[0] for proc in procs]
    mq.check("П40ж: слиятель встал на локе карты, коды 0, 5, 5, 0, 3, 0", (True, [0, 5, 5, 0, 3, 0]),
             (marked, codes))
    mq.check("П40ж: отказанных в master нет, четвёртая слита", (before, "c.txt-p40h\n"),
             ((s.read("b.txt"), s.read("scripts/tool.py")), s.read("c.txt")))


def cheap_red_stand(tmp: Path, name: str, *files: str) -> tuple:
    """Ветка на каждый файл: GATE_RED красен на pre-commit, файлы scripts/ задевают выбор."""
    s = mq.Stand(tmp / name)
    mq.set_conf(s, MERGE_QUEUE_BATCH_MAX="12", MERGE_QUEUE_BATCH_MIN="1")
    mq.put_batch_size(s, 12)
    branches = []
    for number, rel in enumerate(files, 1):
        branch, wt = s.tree(f"{name}{number}")
        if rel == "выбор красный":
            mq.red_selection(s, wt)
        else:
            s.change(wt, rel, f"# {name}\n" + (s.read(rel) if (s.proj / rel).exists() else ""))
        branches.append(branch)
    return s, branches


def selections(s: mq.Stand) -> int:
    return sum(line.startswith("только=") for line in s.gates_sh_log())


def case_p41_cheap_red_one_selection(tmp: Path) -> None:
    """Виновная красна на pre-commit (две минуты), а каждый зелёный префикс при её поиске гнал ещё и
    выбор на 15–45 минут."""
    # Поломка: префиксы судятся полными воротами — выборов два; хвост уходит следующей пачкой.
    print("П41) пять веток, третья красна на pre-commit — выбор один раз, остальные слиты той же пачкой")
    s, branches = cheap_red_stand(tmp, "p41", "scripts/node_lib.py", "b.txt", "GATE_RED",
                                  "scripts/probe_other.py", "e.txt")
    res = mq.submit_batch(s, "П41", branches)
    mq.check("П41: коды 0, 0, 3, 0, 0", [0, 0, 3, 0, 0], [res[b][0] for b in branches])
    mq.check("П41: выбор запускался ровно один раз", 1, selections(s))
    mq.check("П41: виновная названа по pre-commit, возвратов нет", ("pre-commit", 0),
             (res[branches[2]][1].get("ступень"), sum(r["event"] == "mq.возврат" for r in s.rows())))
    mq.check("П41: хвост в master, красной нет, размер срезан один раз — 6", ("# p41\ne0\n", False, 6),
             (s.read("e.txt"), (s.proj / "GATE_RED").exists(), mq.batch_size_state(s)))
    mq.check("П41: в ветках хвоста нет коммита виновной — master без него", 0,
             mq.git(s.proj, "log", "--format=%H", "master", "--", "GATE_RED").count("\n"))


def case_p41b_cheap_then_selection_red(tmp: Path) -> None:
    # Поломка: вина первой найденной теряется, когда остаток делится дальше, — код 0 или возврат вместо 3.
    print("П41б) вторая красна на pre-commit, четвёртая — на выборе: обе отказаны в одной пачке")
    s, branches = cheap_red_stand(tmp, "p41b", "a.txt", "GATE_RED", "b.txt", "выбор красный", "e.txt")
    res = mq.submit_batch(s, "П41б", branches)
    mq.check("П41б: коды 0, 3, 0, 3, 0", [0, 3, 0, 3, 0], [res[b][0] for b in branches])
    mq.check("П41б: ступени отказов", ["pre-commit", "выбор"], [res[branches[k]][1].get("ступень") for k in (1, 3)])
    mq.check("П41б: назад ушёл только хвост за красной выбора", ["возврат 5"],
             [line for line in pack_story(s, branches) if line.startswith("возврат")])


def case_p42_judged_tree(tmp: Path) -> None:
    """Итог называет дерево, которое судили ворота, и зелёных поимённо: по ним поезд зачитывает зелёное."""
    # Поломка: у ветки в середине пачки судимым названо её дерево, а зеленила его чужая правка выше; флейк
    # и не прогнанная карантином числятся зелёными.
    print("П42) три ветки одним прогоном: судили вершину, флейк зелёным не назван")
    s, branches = cheap_red_stand(tmp, "p42", "scripts/node_lib.py", "b.txt", "scripts/probe_other.py")
    res = mq.submit_batch(s, "П42", branches, MQ_STUB_FLAKE="проба-вторая")
    reports = [res[b][1] for b in branches]
    mq.check("П42: все слиты, выбраны обе пробы", [(0, {"проба-узла", "проба-вторая"})] * 3,
             [(res[b][0], set(res[b][1].get("выбор") or [])) for b in branches])
    mq.check("П42: судимое дерево у всех — дерево вершины", [s.sha("master^{tree}")] * 3,
             [r.get("судили_дерево") for r in reports])
    mq.check("П42: зелёная названа, флейк — нет", [["проба-узла"]] * 3, [r.get("зелёные") for r in reports])


def case_p42b_judged_tree_kept(tmp: Path) -> None:
    # Поломка: после сдвига master картой ворота не повторяются, а судимым названо новое дерево — или вердикт потерян.
    print("П42б) master сдвинут картой во время ворот: судимое дерево — прежнее")
    s, (branch,) = cheap_red_stand(tmp, "p42b", "scripts/node_lib.py")
    code, data, _ = s.queue(branch, "--json", MQ_STUB_MOVE_ONCE=f"{s.proj}:dev-map.yaml")
    mq.check("П42б: стенд — слита без повтора ворот", (0, 1), (code, data.get("повторов_без_ворот")))
    judged = data.get("судили_дерево") or "нет"
    mq.check("П42б: от судимого дерева до слитого — одна карта", "dev-map.yaml",
             mq.git(s.proj, "diff", "--name-only", judged, "master", check=False).strip())
    mq.check("П42б: зелёная не потеряна", ["проба-узла"], data.get("зелёные"))


CASES = (case_p42_judged_tree, case_p42b_judged_tree_kept, case_p41_cheap_red_one_selection, case_p41b_cheap_then_selection_red,
         case_p40_green_prefix_merged_first, case_p40b_red_first_as_before, case_p40c_runs_not_more,
         case_p40d_master_moved_between, case_p40e_prefix_refused, case_p40f_killed_after_prefix,
         case_p40g_prefix_branches_dropped)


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
