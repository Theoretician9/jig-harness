#!/usr/bin/env python3
"""Проба хода второго сервера (scripts/lib/server_turn.py): ворота поезда и ворота пачки идут по очереди.

Стенды — очереди (test_merge_queue_runner.py) и поезда (test_release_train.py), вторая сторона — живой процесс
с её замком. Судится: собранная пачка ждёт один ход поезда
и добирает готовых, пока ждёт; идущая доводится или, за пределом, уступает без вины
и один раз; срочная проходит всегда; пустой заход и пропуск «красные прошлого хода» хода не берут; поезд берёт
сервер после чек-листа, отдаёт с концом зелёных ворот и ждёт пачку не дольше предела; убитый держатель никого не запирает; ключ 0
возвращает прежнее поведение.

    python3 scripts/test_server_turn.py [--случай <имя>]
Код возврата: 0 — все случаи ок, 1 — есть ПЛОХО.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS / "lib"))
import server_turn  # noqa: E402


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


qr = load("queue_runner_stand", SCRIPTS / "test_merge_queue_runner.py")
tr = load("train_stand", SCRIPTS / "test_release_train.py")
mq, RunnerStand, branch_with, GREEN_CHANGE, unit_queue = (
    qr.mq, qr.RunnerStand, qr.branch_with, qr.GREEN_CHANGE, qr.unit_queue)
Stand, at, RELEASED, RUN_CAP_SEC, TRAIN, reds_retry, skips = (
    tr.Stand, tr.at, tr.RELEASED, tr.RUN_CAP_SEC, tr.TRAIN, tr.reds_retry, tr.skips)

checked = failed = 0


def check(name: str, want, got) -> None:
    global checked, failed
    checked += 1
    failed += want != got
    print(f"  ок    {name}" if want == got else f"  ПЛОХО {name}: ждали «{want}», вышло «{got}»")


HOLDER = """
import sys
sys.path.insert(0, sys.argv[1])
import server_turn
lock = server_turn.take(sys.argv[2], sys.argv[3])
print("взят" if lock else "занят", flush=True)
sys.stdin.read()
"""


def holder(logs: Path, side: str) -> subprocess.Popen:
    """Вторая сторона стенда — поезд или пачка: живой процесс, что держит свой ход."""
    proc = subprocess.Popen([sys.executable, "-c", HOLDER, str(SCRIPTS / "lib"), str(logs), side],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    if proc.stdout.readline().strip() != "взят":
        raise RuntimeError(f"держатель стенда хода {side} не взял")
    return proc


def drop(proc: subprocess.Popen) -> None:
    proc.kill()
    proc.wait()


def turn_stand(tmp: Path, name: str, minutes: str, answers: list | None = None) -> RunnerStand:
    s = RunnerStand(tmp / name, kinds="ворота", answers=answers)
    with s.conf.open("a", encoding="utf-8") as fh:
        fh.write(f'RUNNER_QUEUE_GATES_JOBS_IN_RELEASE="3"\nRUNNER_TURN_WAIT_MIN="{minutes}"\n')
    return s


def turns(s: RunnerStand) -> list:
    return [row["data"] for row in s.rows() if row["event"] == "mq.ход"]


def at_the_door(s: RunnerStand, proc: subprocess.Popen, sent: int = 0) -> bool:
    """Пачка собрана и ждёт поезд (так сказано в её метке), а новых заданий на runner нет: без ожидания поезда
    задание уходит за секунды."""
    mark = mq.mq_dir(s) / "пачка-идёт.json"
    reached = mq.wait_for(lambda: mark.exists() and "поезда" in (mq.read_json(mark) or {}).get("причина_раунда", ""),
                           90, (proc,))
    time.sleep(20)
    return bool(reached) and proc.poll() is None and len(s.received()) == sent


def case_turn_pack_waits(tmp: Path) -> None:
    # Поломка: ворота пачки идут рядом с воротами поезда и делят его ядра: обе идут вдвое дольше.
    print("(х1) едет поезд — собранная пачка ждёт; убит (kill -9) — его замок её не держит")
    s = turn_stand(tmp, "х1", "20")
    branch, tip = branch_with(s, "h1", {"scripts/node_lib.py": GREEN_CHANGE.format("х1")})
    train = holder(s.logs, server_turn.TRAIN)
    proc = mq.spawn(s, branch, "--json")
    try:
        check("(х1) пока поезд держит ход, пачка взята, а задания нет", True, at_the_door(s, proc))
    finally:
        drop(train)
    code, _, _ = mq.collect(proc)
    check("(х1) поезд убит — пачка влита", (0, tip), (code, s.sha()))
    rows = turns(s)
    check("(х1) событие mq.ход одно, ожидание в нём и в шагах пачки", (1, True, True),
          (len(rows), bool(rows) and rows[0]["ждал_с"] >= 15,
           any(r["data"]["пачка"]["шаги_с"].get("ждёт поезд", 0) >= 15 for r in mq.rows_of(s, branch, "mq.слито"))))
    env = (s.received() or [{}])[-1].get("среда") or {}
    check("(х1) свой ход — все потоки сервера", False, "HARNESS_GATES_JOBS" in env)
    s.finish()


def case_turn_pack_yields_once(tmp: Path) -> None:
    # Поломки: пачка дольше предела держит поезд; уступка считается виной; уступает каждому ходу подряд.
    print("(х2) пачка не уложилась в предел — уступает поезду без вины, но один раз")
    s = turn_stand(tmp, "х2", "0.1", [{"sleep": 60}, {"sleep": 15}])
    branch, tip = branch_with(s, "h2", {"scripts/node_lib.py": GREEN_CHANGE.format("х2")})
    proc = mq.spawn(s, branch, "--json")
    check("(х2) ворота пачки идут", True, mq.wait_for(lambda: len(s.received()) == 1, 120, (proc,)))
    train = holder(s.logs, server_turn.TRAIN)
    try:
        yielded = mq.wait_for(lambda: mq.rows_of(s, branch, "mq.возврат"), 40, (proc,))
        row = (mq.rows_of(s, branch, "mq.возврат") or [{"data": {}}])[0]["data"]
        check("(х2) возвращена с причиной «поезд», счётчики вины нулевые", (True, "поезд", 1, 0, 0, 0),
              (bool(yielded), *(row.get(key) for key in ("причина_возврата", "уступок_поезду", "падений",
                                                         "возвратов_хвостом", "уступок_срочной"))))
        check("(х2) и снова ждёт конца хода", True, at_the_door(s, proc, 1))
    finally:
        drop(train)
    check("(х2) поезд кончил — ворота пошли снова", True, mq.wait_for(lambda: len(s.received()) == 2, 60, (proc,)))
    train = holder(s.logs, server_turn.TRAIN)
    try:
        code, _, _ = mq.collect(proc)
    finally:
        drop(train)
    check("(х2) второму поезду не уступила: влита, возврат один", (0, tip, 1),
          (code, s.sha(), len(mq.rows_of(s, branch, "mq.возврат"))))
    s.finish()


def case_turn_pack_finishes(tmp: Path) -> None:
    # Поломка: пачка уступает, едва поезд встал, — её почти готовые ворота выброшены.
    print("(х3) осталось немного — пачка доводится, и поезд видит её замок до итога")
    s = turn_stand(tmp, "х3", "20", [{"sleep": 15}])
    branch, tip = branch_with(s, "h3", {"scripts/node_lib.py": GREEN_CHANGE.format("х3")})
    proc = mq.spawn(s, branch, "--json")
    mq.wait_for(lambda: len(s.received()) == 1, 120, (proc,))
    train = holder(s.logs, server_turn.TRAIN)
    try:
        held = server_turn.holders(s.logs, server_turn.PACK)
        code, _, _ = mq.collect(proc)
    finally:
        drop(train)
    check("(х3) замок пачки держит слиятель", [proc.pid], held)
    check("(х3) влита без возврата, замок отпущен", (0, tip, 0, []),
          (code, s.sha(), len(mq.rows_of(s, branch, "mq.возврат")), server_turn.holders(s.logs, server_turn.PACK)))
    s.finish()


def case_turn_urgent_passes(tmp: Path) -> None:
    # Поломка: починка красной поезда ждёт поезд, который без неё не поедет.
    print("(х4) срочная поезда не ждёт и не уступает; сервер делит с ним — доля потоков")
    s = turn_stand(tmp, "х4", "0.05", [{"sleep": 12}])
    branch, tip = branch_with(s, "h4", {"scripts/node_lib.py": GREEN_CHANGE.format("х4")})
    train = holder(s.logs, server_turn.TRAIN)
    try:
        code, _, _ = s.queue(branch, "--первой", "--json")
    finally:
        drop(train)
    env = (s.received() or [{}])[-1].get("среда") or {}
    check("(х4) влита при живом ходе поезда, без возврата, доля 3", (0, tip, 0, "3"),
          (code, s.sha(), len(mq.rows_of(s, branch, "mq.возврат")), env.get("HARNESS_GATES_JOBS")))
    s.finish()


def case_turn_urgent_cuts_waiting(tmp: Path) -> None:
    # Поломка: срочная стоит за пачкой, которая сама ждёт поезд, — починка ждёт его ход.
    print("(х5) пачка ждёт поезд, встала срочная — входит сразу")
    s = turn_stand(tmp, "х5", "20")
    branch, _ = branch_with(s, "h5", {"scripts/node_lib.py": GREEN_CHANGE.format("х5")})
    train = holder(s.logs, server_turn.TRAIN)
    proc = mq.spawn(s, branch, "--json")
    try:
        check("(х5) пачка ждёт", True, at_the_door(s, proc))
        fix, tip = branch_with(s, "h5b", {"a.txt": "срочная\n"})
        urgent = mq.spawn(s, fix, "--первой", "--json")
        merged = mq.wait_for(lambda: mq.rows_of(s, fix, "mq.слито"), mq.FF_WAIT, (proc, urgent))
        check("(х5) срочная слита при живом ходе поезда", (True, None), (bool(merged), train.poll()))
    finally:
        drop(train)
    check("(х5) обе подачи — код 0", (0, 0), (mq.collect(proc)[0], mq.collect(urgent)[0]))
    s.finish()


def case_turn_off(tmp: Path) -> None:
    print("(х6) RUNNER_TURN_WAIT_MIN=0 — прежнее поведение: пачка идёт рядом с поездом")
    s = turn_stand(tmp, "х6", "0")
    branch, tip = branch_with(s, "h6", {"scripts/node_lib.py": GREEN_CHANGE.format("х6")})
    train = holder(s.logs, server_turn.TRAIN)
    try:
        code, _, _ = s.queue(branch, "--json")
    finally:
        drop(train)
    check("(х6) влита при живом ходе поезда, хода не брала", (0, tip, []), (code, s.sha(), turns(s)))
    s.finish()


def case_turn_one_train(tmp: Path) -> None:
    # Поломка: поезда идут подряд быстрее шага опроса, и пачка ждёт их без конца.
    print("(х7) держатель хода сменился — пачка больше не ждёт")
    queue = unit_queue(tmp / "х7")
    seen = iter([[7], [7], [8]])
    queue.server_turn = types.SimpleNamespace(holders=lambda *_: next(seen), TRAIN="т")
    queue.beat = queue.update_mark = queue.yield_to_release = lambda *_: None
    ctx = types.SimpleNamespace(log_dir=tmp, cut_until=0.0, urgent_cut_seconds=480)
    queue.await_train(ctx, [7])
    check("(х7) второй поезд пачку не держит; прерванную раньше срочная не прервёт", ([], 0.0),
          (list(seen), ctx.cut_until))


def case_turn_both_at_door(tmp: Path) -> None:
    # Поломка: пачка смотрит поезд раньше, чем взяла свой замок, — вошедшие в один миг не видят друг друга.
    print("(х8) поезд взял ход в миг входа пачки — пачка свой замок отдаёт и ждёт")
    queue = unit_queue(tmp / "х8")
    logs = tmp / "х8-журналы"
    logs.mkdir()
    looking, waiting = [], []

    def holders(log_dir, _side):
        looking.append(bool(server_turn.holders(log_dir, server_turn.PACK)))
        return [7]

    queue.server_turn = types.SimpleNamespace(holders=holders, take=server_turn.take, TRAIN=server_turn.TRAIN,
                                              PACK=server_turn.PACK)
    queue.turns_on = lambda _: True
    queue.await_train = lambda *_: waiting.append(bool(server_turn.holders(logs, server_turn.PACK)))
    ctx = types.SimpleNamespace(log_dir=logs, turn=None, turn_urgent=False, turn_waited=0.0)
    queue.enter_turn(ctx)
    check("(х8) смотрит поезд со своим замком, ждёт без него, входит с ним", ([True], [False], True),
          (looking, waiting, bool(server_turn.holders(logs, server_turn.PACK))))
    ctx.turn.close()


def packs_of(s: RunnerStand, *branches: str) -> list:
    """Состав пачки, в которой слита каждая из веток."""
    return [rows[-1]["data"]["пачка"]["ветки"] if (rows := mq.rows_of(s, branch, "mq.слито")) else None
            for branch in branches]


def case_turn_waiting_pack_grows(tmp: Path) -> None:
    # Поломка: состав закрыт до получения сервера — готовая ветка пропускает ход и едет следующим кругом.
    print("(х9) пачка ждёт поезд, пришла ещё заявка — едут вместе, судится то дерево, что влито")
    s = turn_stand(tmp, "х9", "20")
    first, _ = branch_with(s, "h9", {"scripts/node_lib.py": GREEN_CHANGE.format("х9")})
    train = holder(s.logs, server_turn.TRAIN)
    procs = [mq.spawn(s, first, "--json")]
    try:
        check("(х9) пачка ждёт", True, at_the_door(s, procs[0]))
        second, _ = branch_with(s, "h9b", {"a.txt": "подсела\n"})
        procs.append(mq.spawn(s, second, "--json"))
        mq.wait_for(lambda: len(mq.mq_names(s, "взяты")) == 2, 60, tuple(procs))
        check("(х9) и с подсевшей ждёт дальше", True, at_the_door(s, procs[0]))
    finally:
        drop(train)
    check("(х9) обе подачи — код 0", [0, 0], [mq.collect(proc)[0] for proc in procs])
    check("(х9) в пачке обе", [[first, second]] * 2, packs_of(s, first, second))
    check("(х9) задание одно, его предмет и влит", [s.sha()], [job.get("предмет") for job in s.received()])
    s.finish()


def case_turn_started_pack_closed(tmp: Path) -> None:
    # Поломка: заявка подсела к пачке, чьи ворота уже идут, — влито дерево, которого никто не судил.
    print("(х10) ворота пачки начались — новая заявка едет следующей")
    s = turn_stand(tmp, "х10", "20", [{"sleep": 20}, {}])
    first, _ = branch_with(s, "h10", {"scripts/node_lib.py": GREEN_CHANGE.format("х10")})
    second, _ = branch_with(s, "h10b", {"a.txt": "опоздала\n"})
    procs = [mq.spawn(s, first, "--json")]
    check("(х10) ворота идут", True, mq.wait_for(lambda: len(s.received()) == 1, 120, tuple(procs)))
    procs.append(mq.spawn(s, second, "--json"))
    check("(х10) обе подачи — код 0", [0, 0], [mq.collect(proc)[0] for proc in procs])
    check("(х10) пачки разные", [[first], [second]], packs_of(s, first, second))
    s.finish()


def case_turn_seats(tmp: Path) -> None:
    # Поломки: подсевшие превышают потолок; к одиночке или срочной подсаживают; срочная садится ждать поезд; общий файл.
    print("(х11) кого берёт ждущая пачка")
    queue = unit_queue(tmp / "х11")
    where = tmp / "х11-очередь"
    queue.batch_size = lambda _: 3
    queue.built_files = lambda *_: {}
    queue.pack_files = lambda _ctx, branch, _exempt: {"общий"} if branch.startswith("о") else {branch}
    queue.claim = lambda _ctx, name, request: types.SimpleNamespace(name=name, branch=request["ветка"], request=request,
                                                                    done=False)
    ctx = types.SimpleNamespace(queue_dir=where, project=tmp, pack_registries=())

    def seated(head: dict, *waiting: dict) -> list:
        for name in queue.list_names(where / "заявки"):
            (where / "заявки" / name).unlink()
        for number, request in enumerate(waiting, 2):
            queue.write_json_atomic(where / "заявки" / f"{number}-1.json", {"дерево": "", **request})
        (where / queue.URGENT_SIGN).write_text("знак", encoding="utf-8")
        pack = [types.SimpleNamespace(name="1-1.json", branch=head["ветка"], request=head, done=False)]
        return [entry.branch for entry in queue.claim_pack(ctx, pack)]

    a, b, c = ({"ветка": name} for name in "абв")
    check("(х11) потолок считает и сидящих", ["а", "б"], seated({"ветка": "г"}, a, b, c))
    check("(х11) к одиночке и к срочной не садятся", ([], []),
          (seated({"ветка": "г", "одна": True}, a), seated({"ветка": "г", "первой": True}, a)))
    check("(х11) одиночка и срочная не садятся", ([], []),
          (seated({"ветка": "г"}, {**a, "одна": True}), seated({"ветка": "г"}, {**a, "первой": True})))
    check("(х11) общий файл с сидящей — мимо", ["а"], seated({"ветка": "о1"}, {"ветка": "о2"}, a))
    check("(х11) знак срочной подсадка не снимает", True, (where / queue.URGENT_SIGN).exists())


def case_turn_all_settled_yields(tmp: Path) -> None:
    # Поломка: у ждущей пачки все заявки уже с итогом, выпуск просит замок — слиятель падает, очередь стоит.
    print("(х12) уступать выпуску нечего: все заявки уже отложены")
    queue = unit_queue(tmp / "х12")
    pack = [types.SimpleNamespace(name="1-1.json", branch="а", done=False)]

    def settled_then_yields(_ctx, entries, _info):
        entries[0].done = True
        raise queue.PackYields()

    queue.run_pack = settled_then_yields
    queue.mark_pack = lambda *_: None
    try:
        queue.run_pack_safely(types.SimpleNamespace(cut_by_train=False, cut_for=""), pack)
        ended = "без падения"
    except ValueError as exc:
        ended = f"упал: {exc}"
    check("(х12) слиятель жив", "без падения", ended)


# publish.sh стенда: стадии чек-листа, ожидания и ворот — как у настоящего, после ворот ещё «сборка» 6 с.
TURN_PUBLISH = """#!/usr/bin/env bash
row() {{ printf '{{"v":1,"ts":"%s","src":"scripts/publish.sh","event":"train.stage","outcome":"ok","data":{{%s}}}}\\n' \\
    "$(date -Iseconds)" "$1" >> '{log}/release-train.jsonl'; }}
row '"стадия":"чек-лист","фаза":"начало"'
touch '{log}/чек-лист-идёт'; sleep 5
row '"стадия":"ждёт пачку","фаза":"начало"'; sleep 3
row '"стадия":"ждёт пачку","фаза":"конец","код":0,"секунды":7'
touch '{log}/ворота-идут'; sleep 4
row '"стадия":"ворота","фаза":"конец","код":{code},"секунды":4'
echo ворота кончились; touch '{log}/ворота-кончились'; sleep 6
exec python3 '{proj}/scripts/stub_publish.py' '{log}' '{pkg}' '{proj}' "$@"
"""


def until(ready, limit: float = 120) -> bool:
    deadline = time.monotonic() + limit
    while not ready() and time.monotonic() < deadline:
        time.sleep(0.1)
    return bool(ready())


def turn_ride(root: Path, name: str, code: int, **knobs: str) -> tuple:
    """Ход с чек-листом 5 с, воротами 4 с и сборкой 6 с → (стенд, держит ли поезд на чек-листе, в воротах,
    через 3 с после них, после хода)."""
    s = Stand(root, name)
    s.plan({"head": RELEASED, s.p2: RELEASED})
    s.knobs.update(knobs)
    s.constants = {"HANG_POLL_SEC": 0.5}
    (s.proj / "scripts" / "publish.sh").write_text(
        TURN_PUBLISH.format(log=s.logs, pkg=s.pkg, proj=s.proj, code=code), encoding="utf-8")
    # Прошлый ход снят на ожидании пачки: его стадия без конца осталась в журнале.
    left = {"v": 1, "ts": at("11:00"), "src": "scripts/publish.sh", "event": "train.stage", "outcome": "ok",
            "data": {"стадия": "ждёт пачку", "фаза": "начало"}}
    with open(s.logs / "release-train.jsonl", "a", encoding="utf-8") as journal:
        journal.write(json.dumps(left, ensure_ascii=False) + "\n")
    ride = s.start("--ход", "--на", at("12:05"))
    until((s.logs / "чек-лист-идёт").exists)
    time.sleep(3)
    checklist = bool(server_turn.holders(s.logs, server_turn.TRAIN))
    until((s.logs / "ворота-идут").exists)
    inside = server_turn.holders(s.logs, server_turn.TRAIN) == [ride.pid]
    until((s.logs / "ворота-кончились").exists)
    time.sleep(3)
    after = server_turn.holders(s.logs, server_turn.TRAIN) == [ride.pid]
    alive = ride.poll() is None
    ride.communicate(timeout=RUN_CAP_SEC)
    check(f"{name}: стенд — сборка ещё шла, ход кончился кодом 0", (True, 0), (alive, ride.returncode))
    return s, checklist, inside, after, bool(server_turn.holders(s.logs, server_turn.TRAIN))


def case_turn_until_gates_end(root: Path) -> None:
    # Поломки, которые ловит: сервер стоит, пока чек-лист идёт здесь; пачка входит в ворота рядом с
    # поездом; сервер стоит, пока поезд собирает и публикует; стадия снятого хода принята за свою; красные ворота отдают ход, хотя тем же заходом едет прошлый зелёный срез.
    s, *held = turn_ride(root, "ход-сервера", 0)
    check("ход-сервера: на чек-листе — никто, в воротах держит поезд, после зелёных — никто",
          [False, True, False, False], held)
    rows = [r["data"] for r in s.rows("train.turn")]
    check("ход-сервера: событие одно, с ожиданием пачки и длиной хода", [(7, True)],
          [(row["ждал_с"], 4 <= row["ход_с"] < 10) for row in rows])
    _, *held = turn_ride(root, "ход-сервера-красные", 1)
    check("ход-сервера-красные: держит до конца захода", [False, True, True, False], held)
    s, *held = turn_ride(root, "ход-сервера-выкл", 0, RUNNER_TURN_WAIT_MIN="0")
    check("ход-сервера-выкл: хода нет — прежнее поведение", ([False] * 4, []), (held, s.rows("train.turn")))


def case_turn_not_taken(root: Path) -> None:
    # Поломка, которую ловит: пустой заход и пропуск «красные прошлого хода» занимают очередь.
    s = Stand(root, "ход-нечего-везти", package_after=False)
    s.go()
    check("ход-нечего-везти: сервер не брался", False, (s.logs / server_turn.TRAIN).exists())
    s, _, _ = reds_retry(root, "ход-красные", ("проба-икс",))
    s.train("--ход", "--на", at("12:10"))
    check("ход-красные: пропуск был, хода не брал", (1, False),
          (len(skips(s)), (s.logs / server_turn.TRAIN).exists()))


def case_turn_train_killed(root: Path) -> None:
    # Поломка, которую ловит: убитый поезд запирает пачку — владение отметкой, а не замком процесса.
    s = Stand(root, "ход-убит")
    s.plan({"head": RELEASED, s.p2: RELEASED})
    (s.proj / "scripts" / "publish.sh").write_text(
        TURN_PUBLISH.format(log=s.logs, pkg=s.pkg, proj=s.proj, code=0), encoding="utf-8")
    s.constants = {"HANG_POLL_SEC": 0.5}
    ride = s.start("--ход", "--на", at("12:05"))
    until(lambda: server_turn.holders(s.logs, server_turn.TRAIN))
    held = server_turn.holders(s.logs, server_turn.TRAIN)
    ride.kill()
    ride.wait()
    check("ход-убит: держал, убит — свободен, хотя publish.sh ещё жив", ([ride.pid], []),
          (held, server_turn.holders(s.logs, server_turn.TRAIN)))


def await_pack(s: Stand, minutes: str) -> tuple[float, str]:
    """train_await_pack живого publish_train.sh: (секунд, что записала и сказала)."""
    with open(s.harness, "a", encoding="utf-8") as fh:
        fh.write(f'RUNNER_TURN_WAIT_MIN="{minutes}"\n')
    script = ('source "$1/lib/publish_train.sh"; SCRIPTS_REAL=$1; say() { echo "$*"; }\n'
              'train_stage() { echo "стадия: $*"; }; train_await_pack "$2"; echo "код $?"')
    started = time.monotonic()
    done = subprocess.run(["bash", "-c", script, "_", str(TRAIN.parent), str(s.logs)], env=s.env, capture_output=True,
                          text=True, timeout=RUN_CAP_SEC)
    return time.monotonic() - started, done.stdout


def case_turn_waits_pack(root: Path) -> None:
    # Поломки, которые ловит: поезд не ждёт пачку; ждёт дольше предела; срок считается не от взятия хода;
    # смотрит пачку раньше, чем взял ход, — и вошедшая перед взятием едет рядом;
    # мёртвая пачка держит поезд; ожидание роняет выпуск.
    s = Stand(root, "ждёт-пачку")
    pack, train = holder(s.logs, server_turn.PACK), holder(s.logs, server_turn.TRAIN)
    threading.Timer(4, pack.kill).start()
    spent, out = await_pack(s, "20")
    pack.wait()
    drop(train)
    check("ждёт-пачку: ждал, пока пачка жива, убита — пошёл один", (True, True, True),
          (3 <= spent < 20, "ждёт пачку конец 0 вместе 0" in out, "код 0" in out))
    late = []

    def pack_then_train() -> None:
        late.extend((holder(s.logs, server_turn.PACK), holder(s.logs, server_turn.TRAIN)))
        time.sleep(4)
        late[0].kill()

    entering = threading.Timer(3, pack_then_train)
    entering.start()
    spent, out = await_pack(s, "20")
    entering.join()
    for proc in late:
        drop(proc)
    check("ждёт-пачку: ход ещё не взят — пачку, вошедшую до взятия, ждёт", (True, True),
          (7 <= spent < 25, "вместе 0" in out))
    pack, train = holder(s.logs, server_turn.PACK), server_turn.take(s.logs, server_turn.TRAIN)
    try:
        # Ход взят 70 с назад, предел 12 с и запас на уступку 60 с: ждать осталось две секунды.
        train.truncate(0)
        train.write(str(time.time() - 70))
        train.flush()
        spent, out = await_pack(s, "0.2")
        check("ждёт-пачку: предел от взятия хода вышел — едет рядом, код 0", (True, True, True),
              (spent < 15, "ждёт пачку конец 0 вместе 1" in out, "код 0" in out))
        spent, out = await_pack(s, "0")
        check("ждёт-пачку: ключ 0 — не ждёт", (True, True), (spent < 10, "вместе 0" in out))
    finally:
        train.close()
        pack.kill()
        pack.wait()


def case_turn_waits_before_typical(root: Path) -> None:
    # Поломка, которую ловит: 6г поезда занимает второй сервер раньше, чем кончилась пачка.
    folder = root / "порядок"
    script = ('source "$1/lib/publish_checks.sh"; say() { :; }; train_stage() { :; }\n'
              'checklist_build() { :; }; checklist_status_lock() { :; }; checklist_consent_lock() { :; }\n'
              'checklist_live() { :; }; checklist_run() { [ -z "$BAD" ] || CHECKLIST_FINDINGS+=("беда"); }\n'
              'train_await_pack() { echo ждёт; }; typical_background_start() { echo 6г; }\n'
              'SCRIPTS_REAL=$2 PROJECT_DIR=$2 LOG_DIR=$2 CHECKLIST_BUILD=$2/сборка; release_checklist "$3"')

    def order(mode: str, bad: str = "") -> list[str]:
        (folder / "сборка").mkdir(parents=True, exist_ok=True)
        done = subprocess.run(["bash", "-c", script, "_", str(TRAIN.parent), str(folder), mode], capture_output=True,
                              text=True, env={**os.environ, "BAD": bad}, timeout=RUN_CAP_SEC)
        return [line for line in done.stdout.splitlines() if line in ("ждёт", "6г")]

    check("порядок: поезд ждёт пачку до 6г; с находками и в проверке без поезда — не ждёт",
          (["ждёт", "6г"], [], []), (order("поезд"), order("поезд", "да"), order("проверка")))


CASES = (case_turn_pack_waits, case_turn_pack_yields_once, case_turn_pack_finishes, case_turn_urgent_passes,
         case_turn_urgent_cuts_waiting, case_turn_off, case_turn_one_train, case_turn_both_at_door,
         case_turn_waiting_pack_grows, case_turn_started_pack_closed, case_turn_seats,
         case_turn_all_settled_yields,
         case_turn_until_gates_end, case_turn_not_taken, case_turn_train_killed, case_turn_waits_pack,
         case_turn_waits_before_typical)


def main(argv: list[str]) -> int:
    global checked, failed
    only = argv[argv.index("--случай") + 1] if "--случай" in argv else ""
    chosen = [case for case in CASES if only in ("", case.__name__.removeprefix("case_turn_"))]
    if not chosen:
        print(f"нет случая «{only}» — разбор пуст, это провал")
        return 1
    with tempfile.TemporaryDirectory(prefix="server-turn-") as raw:
        for case in chosen:
            print(f"— {case.__name__}")
            try:
                case(Path(raw))
            except Exception as exc:  # noqa: BLE001 — падение случая = провал, не падение пробы
                checked, failed = checked + 1, failed + 1
                print(f"  ПЛОХО {case.__name__}: исключение {type(exc).__name__}: {exc}")
            finally:
                while tr.STUBS:
                    tr.STUBS.pop().close()
    print(f"SELFTEST: {'зелёный' if not failed else 'КРАСНЫЙ'} ({checked} проверок, {len(chosen)} случаев, "
          f"неудач {failed})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
