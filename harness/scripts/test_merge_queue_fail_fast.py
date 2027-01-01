#!/usr/bin/env python3
"""test_merge_queue_fail_fast.py — быстрый отказ очереди: обрыв круга по красному второго сервера и выбор
записей мутаций, которые сверяет предпроверка.

Обрыв (стенд — RunnerStand из test_merge_queue_runner.py): красный pre-commit второго сервера снимает местную часть и
собственный суд ветки, зелёный — ждёт их; прощённая красная не отменяет суда master; в пачке отказана одна
виновная; снимаются все потомки прогона и никто кроме них; место на втором сервере свободно сразу.
Выбор записей (стенд — test_merge_queue_presubmit.py): встречные мутации, удалённый файл механизма, «мутация_файл».

Дверь мутаций: HARNESS_MERGE_QUEUE — путь механизма (мутировать КОПИЮ).
Прогон: python3 scripts/test_merge_queue_fail_fast.py [--случай <часть имени>]
"""
from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_merge_queue_presubmit as pre  # noqa: E402
import test_merge_queue_runner as qr  # noqa: E402

mq = pre.mq
ANSWER_READY = b'started = time.strftime('
# «красен_с_файлом»: pre-commit красен, только если этот файл есть в предмете, — так виновную находит деление.
RED_WITH_FILE = r'''marked = answer.get("красен_с_файлом")
if marked:
    import subprocess
    if subprocess.run(["git", "-C", str(root / "repo" / "project.git"), "cat-file", "-e",
                       f"{job['предмет']}:{marked}"], stderr=subprocess.DEVNULL).returncode == 0:
        answer = {"ступени": {"pre-commit": {"код": 1, "вывод": "[pre-commit] GATE FAIL: гейт-пачки\n"}}}
'''.encode()
if qr.SERVER_FILES["runner-run"].count(ANSWER_READY) != 1:
    raise SystemExit("стенд: якорь тела прогона в test_merge_queue_runner.py не найден — стенд устарел")
qr.SERVER_FILES["runner-run"] = qr.SERVER_FILES["runner-run"].replace(ANSWER_READY, RED_WITH_FILE + ANSWER_READY)


def cut_short(s: qr.RunnerStand, label: str, branch: str, want: tuple) -> None:
    """Подача, где второй сервер красен сразу, а остальное шло бы пять минут: итог, срок, никого не осталось."""
    master, started = s.sha(), time.monotonic()
    code, data, out = s.queue(branch, "--json", MQ_STUB_GATES_SLEEP="300")
    mq.check(f"{label} код 3, master на месте, красная названа", (3, master, "pre-commit", *want),
             (code, s.sha(), data.get("ступень"), data.get("красные"), data.get("суд")))
    mq.check(f"{label} круг оборван, а не доведён", True, time.monotonic() - started < 240)
    mq.check(f"{label} сказано, что остальное не судилось", True, "остальное не судилось" in out)
    sleeper = s.logs / "stub-gates-sleep.pid"
    mq.check(f"{label} проверка здесь снята", False, sleeper.exists() and Path("/proc", sleeper.read_text().strip()).exists())
    mq.check(f"{label} деревьев очереди не осталось", [], s.mq_trees())


def case_kinds_red_cuts_here(tmp: Path) -> None:
    # Поломка: второй сервер ответил красным за минуту, а слиятель догоняет местную часть выбора.
    print("(к1д) красный pre-commit на runner обрывает местную часть выбора")
    red = {"sleep": 25, "ступени": {"pre-commit": {"код": 1, "вывод": "[pre-commit] GATE FAIL: гейт-икс\n"}}}
    s = qr.RunnerStand(tmp / "к1д", kinds="ворота", answers=[red])
    branch, _ = qr.branch_with(s, "k1d", {"scripts/node_lib.py": qr.GREEN_CHANGE.format("к1д"),
                                          "scripts/probe_other.py": "print('вторая, правка')\n"})
    cut_short(s, "(к1д)", branch, (["гейт-икс"], None))
    mq.check("(к1д) стенд: местная часть начата", True, (s.logs / "stub-gates-sleep.pid").exists())
    s.finish()


def case_kinds_green_waits_here(tmp: Path) -> None:
    # Поломка: обрывает любой конец клиента, а не красный: зелёный второй сервер снимает местную часть.
    print("(к1е) зелёный runner раньше местной части — она доводится, её красная держит ветку")
    s = qr.RunnerStand(tmp / "к1е", kinds="ворота")
    branch, _ = qr.branch_with(s, "k1e", {"scripts/probe_other.py": "import sys\nsys.exit(1)\n"})
    code, data, _ = s.queue(branch, "--json", MQ_STUB_GATES_SLEEP="20")
    mq.check("(к1е) код 3, красна местная", (3, [qr.HERE_NAME]), (code, data.get("красные")))
    s.finish()


def case_kinds_master_cuts_body(tmp: Path) -> None:
    # Поломка: суд master красен за минуту, а круг ждёт, пока второй сервер прогонит весь выбор ветки.
    print("(к1ж) красный суд master обрывает собственный суд ветки, задание снято и на runner")
    red = {"pre-commit": {"код": 1, "вывод": "[pre-commit] GATE FAIL: гейт-мастер\n"}}
    s = qr.RunnerStand(tmp / "к1ж", kinds="ворота", answers=[{"sleep": 300, "один_шаг": {"ступени": red}}])
    part = qr.judged_part(s)
    branch, _ = qr.branch_with(s, "k1j", {"scripts/node_lib.py": qr.GREEN_CHANGE.format("к1ж"), part: "exit 0\n"})
    cut_short(s, "(к1ж)", branch, (["гейт-мастер"], "master"))
    mq.check("(к1ж) долгое задание снято на runner", True, any("отменить" in json.dumps(c, ensure_ascii=False) for c in s.ssh_calls()))
    # Поломка: снятое задание держит место или свою запись, и следующая пачка ждёт его потолка.
    mq.check("(к1ж) записей идущих заданий не осталось", [], sorted(p.name for p in (s.state / "runner" / "идут").iterdir()))
    s.body([{}])
    following, tip = qr.branch_with(s, "k1j2", {"scripts/node_lib.py": qr.GREEN_CHANGE.format("следующая")})
    code, data, _, wall = qr.timed_queue(s, following)
    mq.check("(к1ж) следующая ветка судится на runner сразу и слита", (0, tip, "runner", True),
             (code, s.sha(), data.get("машина"), wall < 200))
    s.finish()


def case_kinds_master_after_forgiven(tmp: Path) -> None:
    # Поломка: выбор ветки красен только тем, что красно и на master, суд master ещё не ответил — его снимают,
    # а прощённая красная сливает ветку без его вердикта.
    print("(к1з) прощённая красная выбора не отменяет суд master, который ответит позже")
    late = {"sleep": 40, "ступени": {"pre-commit": {"код": 1, "вывод": "[pre-commit] GATE FAIL: гейт-мастер\n"}}}
    for label, second, want in (("красен", late, (3, True, ["гейт-мастер"], "master")),
                                ("зелёный", {"sleep": 20}, (0, False, [qr.THERE_NAME], None))):
        s = qr.RunnerStand(tmp / f"к1з-{label}", kinds="ворота", answers=[{**qr.RED_THERE, "один_шаг": second}])
        part = qr.judged_part(s)
        mq.commit_files(s.proj, {"scripts/node_lib.py": mq.RED_NODE}, "master красный")
        mq.commit_files(s.pkg, {"harness/scripts/node_lib.py": mq.RED_NODE}, "master красный")
        branch, _ = qr.branch_with(s, "k1z", {"scripts/node_lib.py": "# правка ветки\n" + mq.RED_NODE, part: "exit 0\n"})
        master = s.sha()
        code, data, _ = s.queue(branch, "--json")
        reds = data.get("красные") if code else data.get("красны_на_master")
        mq.check(f"(к1з) суд master {label}: код, master на месте, красные, чей суд", want,
                 (code, s.sha() == master, reds, data.get("суд")))
        s.finish()


def case_kinds_cut_pack(tmp: Path) -> None:
    # Поломка: после обрыва виновной названа не та ветка, невиновная отказана вместе с ней или слита не судимой.
    print("(к1и) пачка из трёх, красна средняя: круг оборван, отказана она одна, соседи слиты")
    s = qr.RunnerStand(tmp / "к1и", kinds="ворота", answers=[{"sleep": 5, "красен_с_файлом": "ВИНОВНАЯ"}])
    first, _ = qr.branch_with(s, "p1", {"a.txt": "первая\n"})
    guilty, _ = qr.branch_with(s, "p2", {"ВИНОВНАЯ": "да\n", "scripts/probe_other.py": "import time\ntime.sleep(400)\n"})
    last, last_tip = qr.branch_with(s, "p3", {"scripts/node_lib.py": qr.GREEN_CHANGE.format("третья")})
    started = time.monotonic()
    got = mq.submit_batch(s, "(к1и)", [first, guilty, last])
    mq.check("(к1и) коды: соседи слиты, виновная отказана", {first: 0, guilty: 3, last: 0},
             {branch: code for branch, (code, _, _) in got.items()})
    mq.check("(к1и) красная названа у виновной", ("pre-commit", ["гейт-пачки"]),
             (got[guilty][1].get("ступень"), got[guilty][1].get("красные")))
    mq.check("(к1и) в master правки соседей, виновной нет", ("первая\n", True, False),
             (s.read("a.txt"), "третья" in s.read("scripts/node_lib.py"), (s.proj / "ВИНОВНАЯ").exists()))
    mq.check("(к1и) выбор соседей судим после виновной", True, any(
        [st["имя"] for st in job["ступени"]] == ["pre-commit", "выбор"] and qr.THERE_NAME in job["ступени"][1]["имена"]
        for job in s.received()[1:]))
    mq.check("(к1и) долгая проверка виновной не доведена", True, time.monotonic() - started < 380)
    mq.check("(к1и) деревьев очереди не осталось", [], s.mq_trees())
    s.finish()


def case_kill_tree_own_only(tmp: Path) -> None:
    # Поломка: сосед снят вместе с прогоном; ушедший в свою группу потомок жив; снято, а след в кэш лёг.
    print("(к1к) снятие прогона: все его потомки, и никто кроме них")
    trace = tmp / "к1к-след"
    pids = tmp / "к1к-номера"
    sleeper = [sys.executable, "-c", "import time; time.sleep(120)"]
    neighbour = subprocess.Popen(["timeout", "120", *sleeper], start_new_session=True)
    same_group = subprocess.Popen(sleeper)
    run = subprocess.Popen(["bash", "-c", f"""
        (timeout 100 bash -c 'echo $$ >> {pids}; sleep 100 & echo $! >> {pids}; wait'; echo снято >> {trace}) &
        setsid bash -c 'echo $$ >> {pids}; sleep 100; echo снято >> {trace}' &
        (sleep 100 & echo $! >> {pids})
        wait"""], start_new_session=True)
    qr.wait_for(lambda: pids.exists() and len(pids.read_text().split()) == 4, 30)
    space: dict = {"subprocess": subprocess, "contextlib": contextlib, "os": os, "signal": signal, "Path": Path}
    text = (mq.QUEUE.parent / "lib" / "merge_queue_context.py").read_text(encoding="utf-8")
    exec(text[text.index("def kill_tree("):text.index("\ndef say(")], space)  # noqa: S102 — часть исполняется так и в очереди
    space["kill_tree"](run)
    time.sleep(1)
    alive = [pid for pid in pids.read_text().split() if Path("/proc", pid).exists()
             and Path("/proc", pid, "stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"]
    mq.check("(к1к) потомки сняты: своя группа, своя сессия, осиротевший; следа нет", (4, [], False),
             (len(pids.read_text().split()), alive, trace.exists()))
    mq.check("(к1к) соседи целы", (None, None), (neighbour.poll(), same_group.poll()))
    os.killpg(neighbour.pid, signal.SIGKILL)
    same_group.kill()
    neighbour.wait()
    same_group.wait()


def mutation_verdict(s: mq.Stand, name: str, files: dict, table: str, record: str, drop: str = "",
                     text: str = "x = 3\n") -> tuple:
    """Запись таблицы и файлы — в master, ветка пишет text в scripts/tool.py или удаляет drop: (код, классы находок)."""
    mq.commit_files(s.proj, {**files, table: record}, "запись и код")
    branch, wt = s.tree(name)
    if drop:
        mq.git(wt, "rm", "-q", drop)
        mq.git(wt, "commit", "-qm", "ветка удалила файл")
    else:
        s.change(wt, "scripts/tool.py", text, "ветка увела код")
    code, data, _ = s.queue(branch, "--только-предпроверка", "--json")
    return code, pre.presubmit_fields(data)


def case_mutation_picked(tmp: Path) -> None:
    lost = (3, ["мутации стоят"])
    # Поломка: выражения записи идут цепочкой, и встречные (True→False, False→True) гасят друг друга.
    print("п6б) встречные мутации одной записи — уведённый текст найден")
    record = ("пробы:\n  scripts/test_tool.py:\n    механизм: scripts/tool.py\n"
              "    мутация: ['s@return True@return False@', 's@return False@return True@']\n"
              "    мутация_случай: ['раз', 'два']\n")
    mq.check("п6б: код 3, «мутации стоят»", lost, mutation_verdict(
        pre.stand(tmp, "p6b"), "p6b", {"scripts/tool.py": "return True\nreturn False\n"}, pre.TABLE, record,
        text="return None\nreturn False\n"))
    # Поломка: удалённый файл механизма текста не нёс, и запись не сверяется; ворота скажут «файла нет на диске».
    print("п6в) ветка удалила файл механизма без текста мутации — отказ")
    record = pre.TABLE_TEXT.replace("scripts/tool.py", "[scripts/tool.py, scripts/tool2.py]")
    mq.check("п6в: код 3, «мутации стоят»", lost, mutation_verdict(
        pre.stand(tmp, "p6v"), "p6v", {}, pre.TABLE, record, drop="scripts/tool2.py"))
    # Поломка: предмет мутации инварианта назван полем «мутация_файл», а сверяется только «файл».
    print("п6г) инвариант с полем «мутация_файл» — текст ищется в нём")
    record = ("инварианты:\n- id: и\n  файл: scripts/tool2.py\n  мутация_файл: scripts/tool.py\n"
              "  мутация: 's@x = 1@x = 2@'\n  мутация_случай: 'раз'\n")
    s = pre.stand(tmp, "p6g")
    mq.commit_files(s.proj, {pre.TABLE: "пробы: {}\n"}, "только инвариант")
    mq.check("п6г: код 3, «мутации стоят»", lost, mutation_verdict(
        s, "p6g", {}, "harness/config/invariants.yaml", record))


CASES = (case_kinds_red_cuts_here, case_kinds_green_waits_here, case_kinds_master_cuts_body,
         case_kinds_master_after_forgiven, case_kinds_cut_pack, case_kill_tree_own_only, case_mutation_picked)


def main() -> int:
    only = sys.argv[2] if sys.argv[1:2] == ["--случай"] and len(sys.argv) == 3 else ""
    cases = [case for case in CASES if only in case.__name__]
    if not cases:
        print(f"--случай {only}: ни одного случая — провал")
        return 1
    with tempfile.TemporaryDirectory(prefix="mqr-") as raw:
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
