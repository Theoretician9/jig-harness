#!/usr/bin/env python3
"""Проба: очередь слияния сама подаёт отмеченную ветку, сама возвращает отпавшую не по своей вине
и сама говорит о простое.

Зачем. Спор карты основного дерева отказывал пачкам кодом 4, хотя ветки ни при чём; подавала их снова
смена руками, готовую ветку ставила тоже она, а о простое в часы не говорил никто.

  г1 отметка — файл с веткой, вершиной и автором; дежурный подаёт ветку, сливает, отметка снята;
  г2 зависимость не слита — не подана; слита — подана (вершина зависимости после rebase другая);
  г3 вершина сдвинулась — не подана, тревога одна на два хода; отметка заново — подана;
  г4 предпроверка красная — одна тревога с причиной, отметка с причиной; дерева у ветки нет — заводится;
  г5 каталога нет — дежурный ничего не делает; ветка уже в очереди или слита руками — второй заявки нет;
  г6 отметку грязного дерева и неизвестной зависимости не принимают;
  г7 битая отметка не роняет дежурного: соседняя подана, о битой — тревога;
  г8 две ветки ждут друг друга дольше срока — по одной тревоге на ветку, отметки целы;
  г9 ветка уже в заявках, отмечена с --после — снята из заявок и ждёт зависимость, срочная тоже;
  г10 отметка на новую вершину, пока прежняя в пачке, — цела; прежняя слита — новая подана;
  г11 заявка вернулась от убитого слиятеля или лежит в держатся/ — отметка с --после снимает и её, сразу;
  г12 новая вершина — тот же коммит с правкой (--amend): не принята за слитую;
  г13 прежняя вершина ждёт rb-веткой — новая подаётся после её итога;
  г14 ручной подаче, чью заявку сняла отметка, сказано об отметке, а не о стоящей очереди;
  г15 отказ отметки — толчок смене тем же ходом, один на вершину; занятой панели досылается;
  г16 отказанные отметки, о которых смене не сказано, — один толчок за ход, а не по толчку на отметку;
  в1 код 4: помеха стоит — ветка лежит, ворота зря не идут; помеха ушла — возврат и слияние сами;
  в2 код 4 больше предела возвратов — обычный отказ; красные ворота и конфликт не возвращаются;
  в3 слиятель дважды умер на заявке — она судится одна; умер и на одной — итог 6;
  п1 40 минут без слияния при отказах и заявках — одна весть с причиной, слияние прошло — погашена;
  п2 три пачки подряд без слияния — весть раньше порога;
  п3 долгая пачка без отказов, пустая очередь, отказ сразу после слияния — вести нет;
  п4 дежурный, что сливает сам, следующему ходу не мешает;
  у1 срочная подаётся зовом: слиятеля нет — слита без хода дежурного; красная — код 3 и отметка с причиной;
  у2 срочная при молодой пачке: ворота прерваны, срочная едет одна, прерванная — после неё, счётчики
     невиновной целы, деревья и дети прерванных ворот убраны; вторая срочная первую не прерывает;
  у3 срочная при пачке старше порога и при пороге 0 — пачка доводится;
  у4 срочная на стадии переноса в master — пачка доводится;
  у5 ветка уже ждёт в очереди — отметка --первой делает срочной её заявку, второй заявки нет;
  у6 слиятель-подача получил свой итог и вышел, а срочная ждёт — она слита без хода дежурного;
  у7 дежурный занят предпроверкой отметок — срочная и поданные до того ветки сливаются, не ждут его;
  у10 срочная красна или в конфликте — отказана одна, прерванная пачка едет целиком и в прежнем порядке;
  у11 слиятель убит посреди срочной — она снова первая и одна, «сирота» растёт только у неё.

Стенд — из test_merge_queue.py: свой временный каталог, боевые журналы и канал не трогаются.
Прогон: python3 scripts/test_merge_queue_ready.py [--случай <часть имени>]
"""
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_merge_queue as mq  # noqa: E402
import test_merge_queue_red_master as red_master  # noqa: E402

READY = "готовы"
STALL_KEY = "--key=merge-queue:drought"
STALL_GONE = "--resolve=merge-queue:drought"


def stand(tmp: Path, name: str, **keys: str) -> mq.Stand:
    s = mq.Stand(tmp / name)
    mq.Stand.write(s.proj, "scripts/alert-task.py", mq.STUB_ALERT)
    mq.Stand.write(s.proj, "scripts/tg_send.sh", mq.STUB_TG)
    mq.git(s.proj, "add", "scripts/alert-task.py", "scripts/tg_send.sh")
    mq.git(s.proj, "commit", "-qm", "двери стенда")
    with s.conf.open("a", encoding="utf-8") as conf:
        conf.writelines(f'{key}="{value}"\n' for key, value in keys.items())
    (s.base / "beats").mkdir()
    return s


def duty(s: mq.Stand, **extra: str) -> int:
    return s.queue("--дослужить", HEARTBEAT_DIR=str(s.base / "beats"), **extra)[0]


def helper(s: mq.Stand, name: str, rel: str) -> tuple[str, Path, str]:
    branch, where = s.tree(name)
    return branch, where, s.change(where, rel, f"{rel}-{name}\n", f"правка {name}")


def alerts(s: mq.Stand, word: str) -> list:
    path = s.logs / "alert-calls.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return [call for call in map(json.loads, lines) if any(word in arg for arg in call)
            and call[0] != "--settle"]


def news(s: mq.Stand) -> list:
    path = s.logs / "tg-calls.log"
    return [x for x in path.read_text(encoding="utf-8").split("\0") if x] if path.exists() else []


def write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def marks(s: mq.Stand) -> list:
    return [mq.read_json(mq.mq_dir(s, READY) / name) for name in mq.mq_names(s, READY)]


def case_ready_submitted(tmp: Path) -> None:
    print("г1) отмеченная ветка встаёт и сливается без смены")
    s = stand(tmp, "g1")
    branch, _, tip = helper(s, "g1", "a.txt")
    code, _, out = s.queue(branch, "--готова", CLAUDE_CODE_SESSION_ID="сессия-пробы")
    mark = (marks(s) or [{}])[0]
    mq.check("г1: отметка принята, заявки ещё нет", (0, []), (code, mq.mq_names(s, "заявки")))
    mq.check("г1: в отметке ветка, вершина, кто", (branch, tip, "сессия-пробы"),
             (mark.get("ветка"), mark.get("sha"), mark.get("кто")))
    mq.check("г1: дежурный — код 0", 0, duty(s))
    mq.check("г1: правка в master, отметка снята", (f"a.txt-g1\n", []), (s.read("a.txt"), marks(s)))
    mq.check("г1: ворота один раз — подана одна заявка", 1, len(s.gate_blocks()))


def case_ready_after(tmp: Path) -> None:
    print("г2) ветка ждёт зависимость и встаёт после её слияния")
    s = stand(tmp, "g2")
    first, _, first_tip = helper(s, "g2a", "a.txt")
    second, _, _ = helper(s, "g2b", "b.txt")
    s.queue(second, "--готова", "--после", first)
    duty(s)
    mq.check("г2: зависимость не слита — ветка не подана, отметка цела", ("b0\n", 1, []),
             (s.read("b.txt"), len(marks(s)), mq.mq_names(s, "заявки")))
    s.change(s.proj, "c.txt", "сдвиг\n", "master ушёл")
    s.queue(first)
    mq.check("г2: вершина зависимости после rebase в master не та, что была", False, mq.in_master(s, first_tip))
    duty(s)
    mq.check("г2: зависимость слита — ветка слита, отметки нет", ("b.txt-g2b\n", []),
             (s.read("b.txt"), marks(s)))


def case_ready_moved(tmp: Path) -> None:
    print("г3) вершина сдвинулась после отметки")
    s = stand(tmp, "g3")
    branch, where, _ = helper(s, "g3", "a.txt")
    s.queue(branch, "--готова")
    s.change(where, "b.txt", "позже\n", "правка после отметки")
    duty(s)
    s.change(where, "b.txt", "ещё позже\n", "вторая правка после отметки")
    duty(s)
    said = alerts(s, "--key=merge-queue:ready:")
    mq.check("г3: не подана", ("a0\n", 1), (s.read("a.txt"), len(marks(s))))
    mq.check("г3: сказано один раз, ветка названа", (1, True), (len(said), branch in " ".join(sum(said, []))))
    s.queue(branch, "--готова")
    duty(s)
    mq.check("г3: отмечена заново — слита", "ещё позже\n", s.read("b.txt"))


def case_ready_red(tmp: Path) -> None:
    print("г4) красная предпроверка — одна тревога; ветка без дерева")
    s = stand(tmp, "g4", MERGE_QUEUE_PRESUBMIT="1")
    branch, _, _ = helper(s, "g4", "c.txt")
    s.queue(branch, "--готова")
    s.change(s.proj, "c.txt", "master\n", "спорная правка")
    duty(s)
    duty(s)
    said = alerts(s, "--key=merge-queue:ready:")
    mq.check("г4: одна тревога с веткой и файлом спора", (1, True, True),
             (len(said), branch in " ".join(sum(said, [])), "c.txt" in " ".join(sum(said, []))))
    mark = (marks(s) or [{}])[0]
    mq.check("г4: отметка осталась с причиной, заявки нет", (True, []),
             ("c.txt" in str(mark.get("причина")), mq.mq_names(s, "заявки")))

    s = stand(tmp, "g4b")
    branch, where, _ = helper(s, "g4b", "a.txt")
    s.queue(branch, "--готова")
    mq.git(s.proj, "worktree", "remove", "--force", str(where))
    trees = s.base / "trees.log"
    mq.git(s.proj, "config", "core.hooksPath", str(s.base / "hooks"))
    mq.Stand.write(s.base, "hooks/post-checkout", f'#!/bin/sh\npwd >> "{trees}"\n')
    (s.base / "hooks/post-checkout").chmod(0o755)
    duty(s)
    seen = trees.read_text(encoding="utf-8") if trees.exists() else ""
    mq.check("г4: ветка без дерева слита, дерево заведено службой", ("a.txt-g4b\n", True),
             (s.read("a.txt"), "/q-g4b" in seen))


def shift_pane(s: mq.Stand) -> tuple:
    """Панель смены стенда: (прочитать толчки, файл «панель занята»)."""
    log, busy = s.logs / "pane-calls.log", s.logs / "pane-busy"
    mq.Stand.write(s.proj, "scripts/lib/config.sh", "konf_zagruzit() { TMUX_SESSION=стенд; }\n")
    mq.Stand.write(s.proj, "scripts/lib/pane.sh", red_master.PANE_STUB.format(log=log, busy=busy))
    return (lambda: [x for x in log.read_text(encoding="utf-8").split("\0") if x] if log.exists() else []), busy


def case_ready_refusals_one_kick(tmp: Path) -> None:
    # Поломка: толчок на каждую отметку. Старые отказы после обновления идут шквалом, а занятая панель держит
    # дежурного до минуты на отметку, и годные ветки не подаются.
    print("г16) старые отказанные отметки — один толчок за ход")
    s = stand(tmp, "g16", MERGE_QUEUE_PRESUBMIT="1")
    told, busy = shift_pane(s)
    busy.touch()
    branches = [helper(s, name, "c.txt")[0] for name in ("g16a", "g16b", "g16c")]
    for branch in branches:
        s.queue(branch, "--готова")
    for name in mq.mq_names(s, READY):
        path = mq.mq_dir(s, READY) / name
        mark = {key: value for key, value in mq.read_json(path).items() if key != "сказано"}
        write_json(path, {**mark, "причина": f"старый отказ {mark['ветка']} " + "слово " * 400})
    duty(s)
    mq.check("г16: панель занята — одна попытка за ход", 1, len(told()))
    busy.unlink()
    duty(s)
    last = (told() or [""])[-1]
    mq.check("г16: один толчок на все, каждый отказ назван", (2, [True] * 3),
             (len(told()), [f"старый отказ {branch}" in last for branch in branches]))
    mq.check("г16: толчок короткий", True, len(last) < 1500)
    duty(s)
    mq.check("г16: отданы — тишина", 2, len(told()))


def case_ready_refusal_told(tmp: Path) -> None:
    # Поломка: отказ лежит в отметке и в карточке под потолком, смена узнаёт о нём через полдня; весть
    # уходит каждым ходом дежурного; занятая панель её теряет.
    print("г15) отказ отметки — весть смене сразу, одна на вершину")
    s = stand(tmp, "g15", MERGE_QUEUE_PRESUBMIT="1")
    told, busy = shift_pane(s)
    busy.touch()
    branch, where, _ = helper(s, "g15", "c.txt")
    s.queue(branch, "--готова")
    s.change(s.proj, "c.txt", "master\n", "спорная правка")
    duty(s)
    first = told()
    mq.check("г15: отказ — весть тем же ходом, названы ветка и файл спора", (1, True, True),
             (len(first), branch in "".join(first), "c.txt" in "".join(first)))
    busy.unlink()
    duty(s)
    mq.check("г15: панель была занята — следующий ход дослал", 2, len(told()))
    duty(s)
    mq.check("г15: отдана — ходы дальше молчат", 2, len(told()))
    s.queue(branch, "--готова")
    duty(s)
    mq.check("г15: та же вершина отмечена снова — повтора нет", 2, len(told()))
    s.change(where, "b.txt", "позже\n", "новая вершина")
    duty(s)
    duty(s)
    mq.check("г15: новая вершина — одна новая весть", 3, len(told()))
    s.change(where, "b.txt", "ещё позже\n", "третья вершина")
    duty(s)
    mq.check("г15: ещё одна вершина с той же причиной — ещё весть", 4, len(told()))


def case_ready_idle(tmp: Path) -> None:
    print("г5) отметок нет — бездействие; ветка уже в очереди — не дважды")
    s = stand(tmp, "g5")
    branch, where, _ = helper(s, "g5", "a.txt")
    code = duty(s)
    mq.check("г5: без отметок ветка не тронута", (0, "a0\n", False),
             (code, s.read("a.txt"), mq.mq_dir(s, READY).exists()))
    s.queue(branch, "--готова")
    mq.write_request(s, "заявки", branch, where)
    with mq.HeldLock(s):
        duty(s)
    mq.check("г5: заявка одна, отметка снята", (1, []), (len(mq.mq_names(s, "заявки")), marks(s)))

    s = stand(tmp, "g5b")
    branch, _, _ = helper(s, "g5b", "a.txt")
    s.queue(branch, "--готова")
    s.queue(branch)
    duty(s)
    mq.check("г5: слита руками мимо отметки — отметка снята, тревоги нет", ([], []),
             (marks(s), alerts(s, "--key=merge-queue:ready:")))


def case_ready_refused(tmp: Path) -> None:
    print("г6) чего отметка не принимает")
    s = stand(tmp, "g6")
    branch, where, _ = helper(s, "g6", "a.txt")
    unknown, _, _ = s.queue(branch, "--готова", "--после", "нет-такой")
    itself, _, _ = s.queue(branch, "--готова", "--после", branch)
    s.write(where, "b.txt", "не закоммичено\n")
    dirty, _, _ = s.queue(branch, "--готова")
    mq.check("г6: неизвестная зависимость 2, сама себя 2, грязное дерево 5, отметок нет",
             (2, 2, 5, []), (unknown, itself, dirty, marks(s)))


def ended_merged(s: mq.Stand, branch: str) -> None:
    """Итог «слито» в журнале очереди — как его пишет слиятель."""
    data = {"ветка": branch, "итог": "слито", "красные": [], "пачка": {"id": "п1"}}
    with (s.logs / "merge-queue.jsonl").open("a", encoding="utf-8") as out:
        out.write(json.dumps({"ts": dt.datetime.now().astimezone().isoformat(), "event": "mq.слито", "data": data},
                             ensure_ascii=False) + "\n")


def case_ready_queued_waits(tmp: Path) -> None:
    # Поломка: заявка, что уже ждёт, становится срочной или сливается раньше ветки, которую ей назвали.
    print("г9) ветка уже в заявках, отмечена с --после")
    for name, keys in (("g9", ()), ("g9f", ("--первой",))):
        s = stand(tmp, name)
        first, _, _ = helper(s, f"{name}a", "a.txt")
        second, where, _ = helper(s, f"{name}b", "b.txt")
        mq.write_request(s, "заявки", second, where)
        with mq.HeldLock(s):
            s.queue(second, "--готова", "--после", first, *keys, HEARTBEAT_DIR=str(s.base / "beats"))
            duty(s)
        mq.check(f"г9: {name} — из заявок снята, отметка ждёт зависимость", ([], [first]),
                 (mq.mq_names(s, "заявки"), [mark["после"] for mark in marks(s)]))
        s.queue(first)
        duty(s)
        mq.check(f"г9: {name} — зависимость слита, слита и она", ("b.txt-%sb\n" % name, []), (s.read("b.txt"), marks(s)))


def case_ready_new_tip_in_pack(tmp: Path) -> None:
    # Поломка: отметка на новую вершину снята, потому что прежняя вершина той же ветки в пачке.
    print("г10) отметка на новую вершину, пока прежняя в пачке")
    s = stand(tmp, "g10")
    branch, where, old = helper(s, "g10", "a.txt")
    s.change(where, "b.txt", "новая вершина\n", "правка после заявки")
    mq.write_request(s, "взяты", branch, where, orig_sha=old, слиятель=os.getpid())
    s.queue(branch, "--готова")
    with mq.HeldLock(s):
        duty(s)
    mq.check("г10: отметка цела, тревоги нет", (1, []), (len(marks(s)), alerts(s, "--key=merge-queue:ready:")))
    (mq.mq_dir(s, "взяты") / mq.mq_names(s, "взяты")[0]).unlink()
    ended_merged(s, branch)
    duty(s)
    mq.check("г10: прежняя слита — новая подана и слита", ("новая вершина\n", []), (s.read("b.txt"), marks(s)))


def case_ready_after_returned(tmp: Path) -> None:
    # Поломка: заявка убитого слиятеля помнит вершину забора, а лежащую очередь возвращает сама — ветка едет
    # раньше названной ей зависимости; до хода дежурного её забирает любой слиятель.
    print("г11) заявка вернулась от убитого слиятеля или лежит, ветка отмечена с --после")
    for name, sub, fields in (("g11o", "заявки", {}), ("g11h", "держатся", {"причина": "мешают-правки", "мешают": []})):
        s = stand(tmp, name)
        first, _, _ = helper(s, f"{name}a", "a.txt")
        second, where, old = helper(s, f"{name}b", "b.txt")
        mq.write_request(s, sub, second, where, orig_sha=old, **fields)
        s.change(where, "b.txt", "новая вершина\n", "правка после забора")
        s.queue(second, "--готова", "--после", first)
        mq.check(f"г11: {name} — заявка снята самой отметкой", [], mq.mq_names(s, sub))
        duty(s)
        mq.check(f"г11: {name} — раньше зависимости не слита, отметка цела", ("b0\n", [first]),
                 (s.read("b.txt"), [mark["после"] for mark in marks(s)]))


def case_ready_amended_in_pack(tmp: Path) -> None:
    # Поломка: темы коммитов уже в master, и отметка на исправленную той же темой вершину снята молча.
    print("г12) прежняя вершина слита, новая — тот же коммит с правкой")
    for name, moved in (("g12", False), ("g12m", True)):
        s = stand(tmp, name)
        branch, where, old = helper(s, name, "a.txt")
        mq.write_request(s, "взяты", branch, where, orig_sha=old, слиятель=os.getpid())
        mq.Stand.write(where, "b.txt", "исправлено\n")
        mq.git(where, "add", "b.txt")
        mq.git(where, "commit", "-q", "--amend", "--no-edit")
        s.queue(branch, "--готова")
        mq.git(s.proj, "merge", "-q", "--ff-only", old)
        (mq.mq_dir(s, "взяты") / mq.mq_names(s, "взяты")[0]).unlink()
        ended_merged(s, branch)
        if moved:
            s.change(where, "c.txt", "без отметки\n", "правка после отметки")
        duty(s)
        if moved:
            mq.check("г12: сдвинулась после отметки — сказано, отметка цела", (1, 1),
                     (len(alerts(s, "--key=merge-queue:ready:")), len(marks(s))))
        else:
            mq.check("г12: правка той же темой слита, отметки нет", ("исправлено\n", []), (s.read("b.txt"), marks(s)))


def case_ready_while_rebased(tmp: Path) -> None:
    # Поломка: ветка и её rb-ветка едут обе: прежние коммиты судятся дважды.
    print("г13) прежняя вершина перенесена в rb-ветку и ждёт, новая отмечена")
    s = stand(tmp, "g13")
    branch, where, old = helper(s, "g13", "a.txt")
    rebased = "rb-" + branch.removeprefix("worktree-agent-")
    mq.git(s.proj, "branch", rebased, old)
    s.change(where, "b.txt", "новая вершина\n", "правка после заявки")
    mq.write_request(s, "заявки", rebased, Path(""), дерево="")
    s.queue(branch, "--готова")
    with mq.HeldLock(s):
        duty(s)
        mq.check("г13: в заявках одна rb-ветка, отметка ждёт", ([rebased], 1),
                 ([mq.read_json(mq.mq_dir(s, "заявки") / name)["ветка"] for name in mq.mq_names(s, "заявки")], len(marks(s))))
    # При заявке и отметке разом дежурный будит фонового слиятеля: замок бывает у того, и ход пробы пуст.
    # Ворота медленнее хода, чтобы это случалось всегда, а не под нагрузкой.
    want = ("новая вершина\n", [])
    mq.wait_for(lambda: duty(s, MQ_STUB_SLEEP="3") or (s.read("b.txt"), marks(s)) == want, 120)
    mq.check("г13: rb слита — слита и новая вершина", want, (s.read("b.txt"), marks(s)))


def case_ready_takes_manual(tmp: Path) -> None:
    # Поломка: ждущей подаче сказано «очередь не двигалась», хотя её заявку сняла отметка.
    print("г14) ручная подача, чью заявку сняла отметка")
    s = stand(tmp, "g14")
    first, _, _ = helper(s, "g14a", "a.txt")
    second, _, _ = helper(s, "g14b", "b.txt")
    with mq.HeldLock(s, pulse=True):
        waiting = mq.spawn(s, second, "--json")
        mq.wait_for(lambda: mq.mq_names(s, "заявки"), 60)
        s.queue(second, "--готова", "--после", first, "--первой")
        code, data, said = mq.collect(waiting)
    mq.check("г14: код 8, причина — отметка, не стоящая очередь и не код ветки", (8, "снята отметкой", True, False),
             (code, data.get("причина"), first in said, "не двигалась" in said))
    mq.check("г14: отметка ждёт зависимость", [first], [mark["после"] for mark in marks(s)])


def case_ready_poisoned(tmp: Path) -> None:
    print("г7) битая отметка не останавливает очередь")
    s = stand(tmp, "g7")
    branch, _, _ = helper(s, "g7", "a.txt")
    s.queue(branch, "--готова")
    write_json(mq.mq_dir(s, READY) / "битая.json", {"ветка": "битая", "когда": "2020-01-01T00:00:00+05:00"})
    code = duty(s)
    mq.check("г7: дежурный цел, соседняя слита", (0, "a.txt-g7\n"), (code, s.read("a.txt")))
    duty(s)
    mq.check("г7: о битой — одна тревога", 1, len(alerts(s, "--key=merge-queue:ready:")))


def case_ready_deadlock(tmp: Path) -> None:
    print("г8) ветки ждут друг друга")
    s = stand(tmp, "g8")
    one, _, _ = helper(s, "g8a", "a.txt")
    two, _, _ = helper(s, "g8b", "b.txt")
    s.queue(one, "--готова", "--после", two)
    s.queue(two, "--готова", "--после", one)
    duty(s)
    mq.check("г8: свежие ждут молча", 0, len(alerts(s, "--key=merge-queue:ready:")))
    long_ago = (dt.datetime.now().astimezone() - dt.timedelta(hours=7)).isoformat(timespec="seconds")
    for name, mark in zip(mq.mq_names(s, READY), marks(s)):
        write_json(mq.mq_dir(s, READY) / name, {**mark, "когда": long_ago})
    duty(s)
    duty(s)
    mq.check("г8: дольше срока — по одной тревоге, отметки ждут дальше", (2, [None, None]),
             (len(alerts(s, "--key=merge-queue:ready:")), [mark.get("причина") for mark in marks(s)]))


def case_blocked_returns(tmp: Path) -> None:
    print("в1) код 4: возврат, когда помеха ушла")
    s = stand(tmp, "v1")
    branch, _, _ = helper(s, "v1", "e.txt")
    s.write(s.proj, "e.txt", "чужая правка\n")
    code, data, _ = s.queue(branch, "--json")
    mq.check("в1: подаче — код 4 и мешающий файл, как раньше", (4, ["e.txt"]), (code, data.get("мешают")))
    rounds = len(s.gate_blocks())
    duty(s)
    mq.check("в1: помеха стоит — ворота зря не идут, чужая правка цела", (rounds, "чужая правка\n"),
             (len(s.gate_blocks()), s.read("e.txt")))
    s.write(s.proj, "e.txt", "e0\n")
    duty(s)
    mq.check("в1: помеха ушла — слита сама", ("e.txt-v1\n", []), (s.read("e.txt"), mq.mq_names(s, "держатся")))

    s, branch = mq.map_stand(tmp, "v1map")
    (s.base / "beats").mkdir()
    s.write(s.proj, "dev-map.yaml", mq.MAP_TEXT + "  - id: [t4\n")
    code, data, _ = s.queue(branch, "--json")
    mq.check("в1: спор карты — код 4", (4, ["dev-map.yaml"]), (code, data.get("мешают")))
    s.write(s.proj, "dev-map.yaml", mq.git(s.proj, "show", "HEAD:dev-map.yaml"))
    duty(s)
    mq.check("в1: карта исправна — итог ветки «слито»", "слито",
             (mq.results_by_branch(s).get(branch) or {}).get("итог"))


def case_blocked_limits(tmp: Path) -> None:
    print("в2) предел возвратов; вина ветки не возвращается")
    s = stand(tmp, "v2", MERGE_QUEUE_RETURN_LIMIT="1")
    branch, where, _ = helper(s, "v2", "e.txt")
    s.write(s.proj, "e.txt", "чужая правка\n")
    mq.write_request(s, "заявки", branch, where, отказов_помехой=1)
    duty(s)
    mq.check("в2: предел исчерпан — итог 4, ветка нигде не лежит", (4, [], []),
             ((mq.results_by_branch(s).get(branch) or {}).get("код"),
              mq.mq_names(s, "держатся"), mq.mq_names(s, "заявки")))
    for name, rel, text, want in (("v2r", "GATE_RED", "1\n", 3), ("v2c", "c.txt", "спор\n", 1)):
        s = stand(tmp, name)
        branch, where = s.tree(name)
        s.change(where, rel, text)
        s.change(s.proj, "c.txt", "master\n", "master ушёл")
        code, _, _ = s.queue(branch)
        rounds = len(s.gate_blocks())
        duty(s)
        mq.check(f"в2: код {want} — не возвращена", (want, rounds, [], []),
                 (code, len(s.gate_blocks()), mq.mq_names(s, "держатся"), mq.mq_names(s, "заявки")))


def case_orphan_returns(tmp: Path) -> None:
    print("в3) слиятель умер на заявке")
    s = stand(tmp, "v3")
    lone, where, _ = helper(s, "v3a", "a.txt")
    mq.write_request(s, "взяты", lone, where, сирота=1)
    other, other_tree, _ = helper(s, "v3b", "b.txt")
    mq.write_request(s, "заявки", other, other_tree)
    duty(s)
    found = mq.results_by_branch(s)
    mq.check("в3: вторая смерть — не отказ: слиты обе", (0, 0),
             tuple((found.get(b) or {}).get("код") for b in (lone, other)))
    mq.check("в3: пострадавшая судилась одна", [lone], ((found.get(lone) or {}).get("пачка") or {}).get("ветки"))
    dead, where, _ = helper(s, "v3c", "c.txt")
    mq.write_request(s, "взяты", dead, where, сирота=2, одна=True)
    duty(s)
    row = mq.results_by_branch(s).get(dead) or {}
    mq.check("в3: третья смерть, уже в одиночку, — итог 6 «слиятель умер»", (6, "слиятель умер"), (row.get("код"), row.get("причина")))


def journal(s: mq.Stand, *rows: tuple) -> None:
    """Строки журнала очереди: (минут назад, итог, пачка, красные)."""
    now = dt.datetime.now().astimezone()
    with (s.logs / "merge-queue.jsonl").open("a", encoding="utf-8") as out:
        for ago, outcome, pack, red in rows:
            out.write(json.dumps({
                "ts": (now - dt.timedelta(minutes=ago)).isoformat(timespec="seconds"), "event": f"mq.{outcome}",
                "data": {"ветка": f"ветка-{pack}", "итог": outcome, "красные": red, "пачка": {"id": pack}}},
                ensure_ascii=False) + "\n")


def waiting(s: mq.Stand, minutes: float) -> None:
    where = mq.mq_dir(s, "заявки")
    where.mkdir(parents=True, exist_ok=True)
    name = f"{time.time_ns() - int(minutes * 60e9)}-1.json"
    (where / name).write_text(json.dumps({"ветка": "ждёт", "дерево": ""}), encoding="utf-8")


def drought(s: mq.Stand) -> tuple:
    """Ход дежурного под чужим замком очереди: (тревог, гашений, вестей) за всё время стенда."""
    with mq.HeldLock(s):
        duty(s)
    return len(alerts(s, STALL_KEY)), len(alerts(s, STALL_GONE)), len(news(s))


def case_drought(tmp: Path) -> None:
    print("п1) 40 минут без слияния")
    s = stand(tmp, "p1")
    journal(s, (120, "слито", "п0", []), (30, "ворота", "п1", ["журналы: диск"]))
    waiting(s, 45)
    mq.check("п1: тревога и одна весть", (1, 0, 1), drought(s))
    said = " ".join(news(s))
    mq.check("п1: в вести минуты и причина", (True, True), ("45 мин" in said, "журналы: диск" in said))
    mq.check("п1: второй ход — новой вести нет", 1, drought(s)[2])
    journal(s, (0, "слито", "п2", []))
    mq.check("п1: слияние прошло — погашена", (1, 1), drought(s)[1:])
    mq.check("п1: гасится один раз", (1, 1), drought(s)[1:])


def case_drought_packs(tmp: Path) -> None:
    print("п2) три пачки подряд")
    s = stand(tmp, "p2")
    journal(s, (20, "слито", "п0", []), (15, "ворота", "п1", ["а"]), (10, "мешают-правки", "п2", []))
    waiting(s, 18)
    mq.check("п2: две пачки — молчит", (0, 0, 0), drought(s))
    journal(s, (1, "мешают-правки", "п3", []))
    mq.check("п2: третья — весть", (1, 0, 1), drought(s))


def case_no_drought(tmp: Path) -> None:
    print("п3) не простой")
    rows = {"долгая пачка без отказов": ([(300, "слито", "п0", [])], 200),
            "отказ соседа по слившейся пачке": ([(90, "слито", "п0", []), (90, "грязное-дерево", "п0", [])], 80),
            "заявка пришла недавно": ([(300, "слито", "п0", []), (5, "ворота", "п1", ["а"])], 6),
            "очередь пуста": ([(300, "слито", "п0", []), (200, "ворота", "п1", ["а"])], None)}
    for number, (label, (history, since)) in enumerate(rows.items()):
        s = stand(tmp, f"p3-{number}")
        journal(s, *history)
        if since is not None:
            waiting(s, since)
        mq.check(f"п3: {label} — вести нет", (0, 0, 0), drought(s))
    s = stand(tmp, "p3-off", MERGE_QUEUE_DROUGHT_MIN="0")
    journal(s, (300, "слито", "п0", []), (60, "ворота", "п1", ["а"]))
    waiting(s, 200)
    mq.check("п3: порог 0 — выключено", (0, 0, 0), drought(s))


def case_duty_free_while_merging(tmp: Path) -> None:
    print("п4) дежурный сливает — следующий ход работает")
    s = stand(tmp, "p4")
    branch, where, _ = helper(s, "p4", "a.txt")
    mq.write_request(s, "заявки", branch, where)
    slow = subprocess.Popen(s.argv("--дослужить"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            cwd=s.base, env=s.env(HEARTBEAT_DIR=str(s.base / "beats"), MQ_STUB_SLEEP="15"))
    mq.check("п4: первый дежурный дошёл до ворот", True, mq.wait_for(lambda: s.gate_blocks(), 60, (slow,)))
    second, _, _ = helper(s, "p4b", "b.txt")
    s.queue(second, "--готова")
    _, _, out = s.queue("--дослужить", HEARTBEAT_DIR=str(s.base / "beats"))
    mq.check("п4: второй ход подал отмеченную, пока первый сливает", (False, [], None),
             ("уже идёт" in out, marks(s), slow.poll()))
    slow.wait(timeout=120)
    mq.check("п4: первый слил обе", ("a.txt-p4\n", "b.txt-p4b\n"), (s.read("a.txt"), s.read("b.txt")))


GATE_SECONDS = "15"   # столько стоят ворота стенда: срочная успевает встать посреди них


def slow_duty(s: mq.Stand, **extra: str) -> subprocess.Popen:
    return subprocess.Popen(s.argv("--дослужить"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=s.base,
                            env=s.env(HEARTBEAT_DIR=str(s.base / "beats"), **{"MQ_STUB_SLEEP": GATE_SECONDS, **extra}))


def urgent(s: mq.Stand, branch: str) -> tuple[int, str]:
    code, _, out = s.queue(branch, "--готова", "--первой", HEARTBEAT_DIR=str(s.base / "beats"))
    return code, out


def cuts(s: mq.Stand) -> list:
    return [row["data"]["ради"] for row in s.rows() if row["event"] == "mq.прервана"]


def merged_packs(s: mq.Stand) -> list:
    """Пачки слитых веток по порядку слияния, без повторов."""
    packs = [row["data"]["пачка"]["ветки"] for row in s.rows() if row["event"] == "mq.слито"]
    return [pack for number, pack in enumerate(packs) if pack not in packs[:number]]


def busy_queue(tmp: Path, name: str, extra: dict | None = None, **keys: str) -> tuple:
    """(стенд, ветка в пачке, дежурный, чьи ворота уже идут)."""
    s = stand(tmp, name, **keys)
    branch, where, _ = helper(s, f"{name}a", "a.txt")
    mq.write_request(s, "заявки", branch, where, сирота=1, возвратов_хвостом=1, падений=1)
    slow = slow_duty(s, **(extra or {}))
    mq.check(f"{name}: стенд — ворота пачки идут", True, mq.wait_for(lambda: bool(s.gate_blocks()), 60, (slow,)))
    return s, branch, slow


def case_urgent_at_once(tmp: Path) -> None:
    print("у1) срочная подаётся зовом, а не ходом дежурного")
    s = stand(tmp, "u1", MERGE_QUEUE_PRESUBMIT="1")
    branch, _, _ = helper(s, "u1", "a.txt")
    code, _ = urgent(s, branch)
    mq.check("у1: код 0, слита без хода дежурного", (0, True),
             (code, mq.wait_for(lambda: s.read("a.txt") == "a.txt-u1\n", 30)))
    mq.wait_for(lambda: mq.lock_free(s), 30)
    red, _, _ = helper(s, "u1r", "c.txt")
    s.change(s.proj, "c.txt", "master\n", "спорная правка")
    code, out = urgent(s, red)
    left = [mark for mark in marks(s) if mark["ветка"] == red]
    mq.check("у1: красная предпроверка — код 3, причина сказана, отметка с ней", (3, True, True),
             (code, "c.txt" in out, "c.txt" in str((left or [{}])[0].get("причина"))))


def case_urgent_cuts_young(tmp: Path) -> None:
    print("у2) срочная прерывает молодую пачку — один раз")
    s, plain, slow = busy_queue(tmp, "u2")
    fix, _, _ = helper(s, "u2b", "b.txt")
    code, _ = urgent(s, fix)
    mq.check("у2: прервана ради срочной, ворота не доведены", (0, True),
             (code, mq.wait_for(lambda: cuts(s) == [fix], 10, (slow,))))
    mq.check("у2: ворота срочной идут", True, mq.wait_for(lambda: len(s.gate_blocks()) == 2, 60, (slow,)))
    row = (mq.rows_of(s, plain, "mq.возврат") or [{"data": {}}])[0]["data"]
    mq.check("у2: невиновная возвращена с причиной «срочная», прочие счётчики прежние", ("срочная", 1, 1, 1),
             tuple(row.get(key) for key in ("причина_возврата", "уступок_срочной", "возвратов_хвостом", "падений")))
    held = {sub: {r["ветка"]: r["сирота"] for name in mq.mq_names(s, sub)
                  for r in [mq.read_json(mq.mq_dir(s, sub) / name)]} for sub in ("взяты", "заявки")}
    mq.check("у2: срочная взята одна, прерванная ждёт, счётчик «сирота» не вырос",
             {"взяты": {fix: 0}, "заявки": {plain: 1}}, held)
    mq.check("у2: дерево прерванных ворот убрано", 1, len(s.mq_trees()))
    late, _, _ = helper(s, "u2c", "c.txt")
    urgent(s, late)
    slow.wait(timeout=180)
    mq.check("у2: вторая срочная первую не прервала", [fix], cuts(s))
    mq.check("у2: срочные по одной в порядке подачи, прерванная — после них", [[fix], [late], [plain]], merged_packs(s))
    mq.check("у2: ворот четверо — прерванные и по одним на пачку", 4, len(s.gate_blocks()))


def case_urgent_cuts_selection(tmp: Path) -> None:
    print("у2в) прерваны ворота выбора — их дети погашены")
    s = stand(tmp, "u2v")
    branch, where = s.tree("u2v")
    s.change(where, "scripts/node_lib.py", "def verdict():\n    return 0  # u2v\n")
    mq.write_request(s, "заявки", branch, where)
    slow = slow_duty(s, MQ_STUB_SLEEP="", MQ_STUB_GATES_SLEEP=GATE_SECONDS)
    pid_file = s.logs / "stub-gates-sleep.pid"
    mq.check("у2в: выбор идёт", True,
             mq.wait_for(lambda: pid_file.exists() and bool(pid_file.read_text().strip()), 60, (slow,)))
    child = int(pid_file.read_text())
    fix, _, _ = helper(s, "u2w", "b.txt")
    urgent(s, fix)
    mq.check("у2в: прервана, дитя ворот погашено", (True, False),
             (mq.wait_for(lambda: cuts(s) == [fix], 10, (slow,)), mq.alive(child)))
    slow.wait(timeout=180)
    mq.check("у2в: срочная слита одна, прерванная — следующей", [[fix], [branch]], merged_packs(s))


def case_urgent_spares_old(tmp: Path) -> None:
    print("у3) пачка старше порога или порог 0 — не прерывается")
    for name, limit in (("u3", "0.001"), ("u3off", "0")):
        s, plain, slow = busy_queue(tmp, name, MERGE_QUEUE_URGENT_CUT_MIN=limit)
        fix, _, _ = helper(s, f"{name}b", "b.txt")
        urgent(s, fix)
        slow.wait(timeout=180)
        mq.check(f"{name}: пачка доведена, срочная — следующей", ([], [[plain], [fix]], 2),
                 (cuts(s), merged_packs(s), len(s.gate_blocks())))


def case_urgent_spares_transfer(tmp: Path) -> None:
    print("у4) перенос в master и пакет не прерываются")
    s, plain, slow = busy_queue(tmp, "u4", {"MQ_STUB_SLEEP": "", "MQ_TEST_PAUSE": "после_ff:12"})
    mq.check("у4: master сдвинут, пакет ещё нет", True, mq.wait_for(mq.pause_mark(s, "после_ff").exists, 60, (slow,)))
    fix, _, _ = helper(s, "u4b", "b.txt")
    urgent(s, fix)
    mq.check("у4: срочная встала, пока пачка переносится", (1, 1),
             (len(mq.mq_names(s, "заявки")), len(mq.mq_names(s, "взяты"))))
    slow.wait(timeout=180)
    mq.check("у4: пачка доведена, срочная — следующей", ([], [[plain], [fix]]), (cuts(s), merged_packs(s)))


def case_urgent_from_queue(tmp: Path) -> None:
    print("у5) ждущая заявка становится срочной")
    s, plain, slow = busy_queue(tmp, "u5")
    fix, where, _ = helper(s, "u5b", "b.txt")
    mq.write_request(s, "заявки", fix, where)
    urgent(s, fix)
    mq.check("у5: пачка прервана ради неё", True, mq.wait_for(lambda: cuts(s) == [fix], 10, (slow,)))
    slow.wait(timeout=180)
    mq.check("у5: срочная слита одна, её заявка не двоилась", ([[fix], [plain]], 1),
             (merged_packs(s), len(mq.rows_of(s, fix, "mq.слито"))))


def case_urgent_slow_preparation(tmp: Path) -> None:
    # Поломка: срок прерывания идёт со сборки пачки — долгая подготовка съедает его до ворот.
    print("у8) подготовка дольше срока прерывания — срочная прерывает и ворота, и саму подготовку")
    keys = {"MERGE_QUEUE_URGENT_CUT_MIN": "0.2"}
    s, _, slow = busy_queue(tmp, "u8", {"MQ_TEST_PAUSE": "на_подготовке:15"}, **keys)
    fix, _, _ = helper(s, "u8b", "b.txt")
    urgent(s, fix)
    mq.check("у8: ворота моложе срока — прерваны", True, mq.wait_for(lambda: cuts(s) == [fix], 10, (slow,)))
    slow.wait(timeout=240)
    s = stand(tmp, "u8p", **keys)
    plain, where, _ = helper(s, "u8pa", "a.txt")
    mq.write_request(s, "заявки", plain, where)
    slow = slow_duty(s, MQ_STUB_SLEEP="", MQ_TEST_PAUSE="на_подготовке:30")
    mq.wait_for(mq.pause_mark(s, "на_подготовке").exists, 60, (slow,))
    fix, _, _ = helper(s, "u8pb", "b.txt")
    urgent(s, fix)
    mq.check("у8: прервана на подготовке, ворота не начаты", (True, 0),
             (mq.wait_for(lambda: cuts(s) == [fix], 45, (slow,)), len(s.gate_blocks())))
    late, _, _ = helper(s, "u8pc", "c.txt")
    urgent(s, late)
    slow.wait(timeout=240)
    mq.check("у8: второй раз на подготовке не прервана", ([fix], [[fix], [late], [plain]]), (cuts(s), merged_packs(s)))


def cut_pack_of_three(tmp: Path, name: str) -> tuple:
    """(стенд, ветки прерываемой пачки по порядку подачи, дежурный, чьи ворота идут); размер пачки — ровно три."""
    s = stand(tmp, name, MERGE_QUEUE_BATCH_MIN="1")
    mq.put_batch_size(s, 3)
    plain = []
    for letter, rel in zip("abc", ("a.txt", "b.txt", "d.txt")):
        branch, where, _ = helper(s, name + letter, rel)
        mq.write_request(s, "заявки", branch, where)
        plain.append(branch)
    slow = slow_duty(s)
    mq.check(f"{name}: стенд — ворота пачки идут", True, mq.wait_for(lambda: bool(s.gate_blocks()), 60, (slow,)))
    return s, plain, slow


def case_urgent_refused(tmp: Path) -> None:
    # Поломка: отказ срочной режет размер пачки, и прерванная ради неё возвращается по частям.
    print("у10) срочная красна или в конфликте — остальные едут прежней пачкой")
    s, plain, slow = cut_pack_of_three(tmp, "u10")
    red, _, _ = helper(s, "u10r", "GATE_RED")
    clash, _, _ = helper(s, "u10k", "c.txt")
    s.change(s.proj, "c.txt", "master\n", "спорная правка")
    urgent(s, red)
    mq.check("у10: пачка прервана", True, mq.wait_for(lambda: cuts(s) == [red], 10, (slow,)))
    urgent(s, clash)
    slow.wait(timeout=240)
    found = mq.results_by_branch(s)
    mq.check("у10: отказаны только срочные — красная 3, конфликт 1", (3, 1, [0, 0, 0]),
             (found[red]["код"], found[clash]["код"], [found[branch]["код"] for branch in plain]))
    mq.check("у10: прерванная слита целиком в прежнем порядке", [plain], merged_packs(s))


def case_urgent_merger_killed(tmp: Path) -> None:
    print("у11) слиятель убит посреди срочной")
    s, plain, slow = cut_pack_of_three(tmp, "u11")
    fix, _, _ = helper(s, "u11f", "c.txt")
    urgent(s, fix)
    mq.check("у11: ворота срочной идут", True, mq.wait_for(lambda: len(s.gate_blocks()) == 2, 60, (slow,)))
    mq.kill_hard(slow)
    slow = slow_duty(s)
    mq.check("у11: срочная снова взята одна", True, mq.wait_for(lambda: len(s.gate_blocks()) == 3, 60, (slow,)))
    held = {sub: [(r["ветка"], r["сирота"]) for name in mq.mq_names(s, sub)
                  for r in [mq.read_json(mq.mq_dir(s, sub) / name)]] for sub in ("взяты", "заявки")}
    mq.check("у11: «сирота» выросла только у неё", {"взяты": [(fix, 1)], "заявки": [(b, 0) for b in plain]}, held)
    slow.wait(timeout=180)
    mq.check("у11: слиты срочная, затем прерванная целиком", [[fix], plain], merged_packs(s))


def case_rebuild_keeps_green(tmp: Path) -> None:
    # Поломка: сборка на повторе уступает выпуску, и круг уже зелёных ворот идёт заново.
    print("у9) ворота зелёные, master сдвинут картой, выпуск ждёт — пачка слита без второго круга")
    s = stand(tmp, "u9")
    s.change(s.proj, "dev-map.yaml", mq.MAP_TEXT, "карта")
    plain, where, _ = helper(s, "u9a", "a.txt")
    mq.write_request(s, "заявки", plain, where)
    slow = slow_duty(s, MQ_STUB_SLEEP="", MQ_STUB_MOVE_ONCE=f"{s.proj}:dev-map.yaml", MQ_TEST_PAUSE="после_отказа_ff:10")
    mq.check("у9: стенд — ff отказан, идёт повтор", True,
             mq.wait_for(mq.pause_mark(s, "после_отказа_ff").exists, 90, (slow,)))
    release = subprocess.Popen(["sleep", "300"])
    try:
        (mq.mq_dir(s) / "выпуск-ждёт").write_text(f"{release.pid} {int(time.time())}\n", encoding="utf-8")
        merged = lands(s, plain, slow)
    finally:
        release.kill()
        release.wait()
    slow.wait(timeout=240)
    mq.check("у9: слита, возвратов нет, ворота одни", (True, 0, 1),
             (merged, len(mq.rows_of(s, plain, "mq.возврат")), len(s.gate_blocks())))


def lands(s: mq.Stand, branch: str, *procs: subprocess.Popen) -> bool:
    """Ветка слита — по журналу: файл в дереве git на миг снимает, и чтение в этот миг роняет пробу."""
    return mq.wait_for(lambda: bool(mq.rows_of(s, branch, "mq.слито")), 150, procs)


def case_urgent_after_submitter(tmp: Path) -> None:
    # Поломка: слиятель — чья-то подача; её итог готов, замок отпущен, а срочная лежит до хода крона.
    print("у6) слиятель вышел со своим итогом — срочная не ждёт крона")
    s = stand(tmp, "u6", MERGE_QUEUE_URGENT_CUT_MIN="0")
    branch, _, _ = helper(s, "u6a", "a.txt")
    beats = str(s.base / "beats")
    slow = subprocess.Popen(s.argv(branch), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=s.base,
                            env=s.env(HEARTBEAT_DIR=beats, MQ_STUB_SLEEP="8"))
    mq.check("у6: стенд — ворота подачи идут", True, mq.wait_for(lambda: bool(s.gate_blocks()), 60, (slow,)))
    fix, _, _ = helper(s, "u6b", "b.txt")
    urgent(s, fix)
    slow.wait(timeout=120)
    mq.check("у6: срочная слита", True, lands(s, fix))
    mq.wait_for(lambda: mq.lock_free(s), 30)


def case_urgent_duty_busy(tmp: Path) -> None:
    # Поломка: замок дежурного держит долгая предпроверка чужой отметки, и слить поданное некому.
    print("у7) дежурный подаёт отметки — поданное сливается рядом")
    s = stand(tmp, "u7")
    first, _, _ = helper(s, "u7a", "a.txt")
    second, where, _ = helper(s, "u7b", "b.txt")
    for branch in (first, second):
        s.queue(branch, "--готова")
        time.sleep(1.1)   # порядок подачи — по секундам отметки
    # Вторая — без дерева: его заводит дежурный, и хук держит его на ней, как долгая предпроверка.
    mq.git(s.proj, "worktree", "remove", "--force", str(where))
    mq.git(s.proj, "config", "core.hooksPath", str(s.base / "hooks"))
    hold = s.base / "держать"
    hold.touch()
    mq.Stand.write(s.base, "hooks/post-checkout", '#!/bin/sh\ncase "$PWD" in */q-u7b) n=0\n'
                   f'while [ -e "{hold}" ] && [ $n -lt 400 ]; do sleep 1; n=$((n + 1)); done;; esac\n')
    (s.base / "hooks/post-checkout").chmod(0o755)
    busy = slow_duty(s, MQ_STUB_SLEEP="")
    merged = lands(s, first, busy)
    mq.check("у7: первая слита, пока дежурный на второй", (True, None, [second]),
             (merged, busy.poll(), [mark["ветка"] for mark in marks(s)]))
    mq.wait_for(lambda: mq.lock_free(s), 30)
    fix, _, _ = helper(s, "u7c", "c.txt")
    urgent(s, fix)
    merged = lands(s, fix, busy)
    mq.check("у7: срочная слита при занятом дежурном", (True, None), (merged, busy.poll()))
    hold.unlink()
    busy.wait(timeout=180)
    mq.check("у7: вторая слита следом", "b.txt-u7b\n", s.read("b.txt"))


CASES = (case_ready_submitted, case_ready_after, case_ready_moved, case_ready_red, case_ready_refusal_told,
         case_ready_refusals_one_kick, case_ready_idle,
         case_ready_refused, case_ready_queued_waits, case_ready_new_tip_in_pack, case_ready_after_returned,
         case_ready_amended_in_pack, case_ready_while_rebased, case_ready_takes_manual, case_ready_poisoned, case_ready_deadlock,
         case_blocked_returns, case_blocked_limits, case_orphan_returns,
         case_drought, case_drought_packs, case_no_drought, case_duty_free_while_merging,
         case_urgent_at_once, case_urgent_cuts_young, case_urgent_cuts_selection, case_urgent_spares_old,
         case_urgent_spares_transfer, case_urgent_from_queue, case_urgent_after_submitter,
         case_urgent_duty_busy, case_urgent_slow_preparation,
         case_urgent_refused, case_urgent_merger_killed,
         case_rebuild_keeps_green)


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
