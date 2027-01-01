#!/usr/bin/env python3
"""Проба недельного полного прогона ворот (scripts/weekly-gates.py).

Стенд: свой git-проект с маленьким gates.sh на настоящей обёртке lib/gates_check.sh, подставной клиент
второго сервера и подставной писатель карточек. Судится: повод — семь суток и свободный сервер; прогон
уступает поезду и продолжает с места; убитый заход — тоже; без итога, из кэша и по пределу — не зелёное;
одна карточка на прогон с именами; просрочка — карточка смене; перечень настоящих ворот разложен целиком.

    python3 scripts/test_weekly_gates.py [--случай <имя>]
Код: 0 — все случаи ок, 1 — есть ПЛОХО.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE / "lib"))
from stand import git_with, wait_until  # noqa: E402

DOOR = Path(os.environ.get("WEEKLY_GATES_UNDER_TEST") or HERE / "weekly-gates.py")
NIGHTLY = ROOT / "harness/demons/nightly-gates.sh"
CONFIG = ROOT / "harness/config"
DAY = 86400
PATIENCE = 900  # под нагрузкой 40 и nice 19 один заход стенда идёт минуты
git = git_with(config=("user.name=стенд", "user.email=stand@localhost"))
checked = failed = 0

GATES = """#!/usr/bin/env bash
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$ROOT/scripts/lib/config.sh"
konf_zagruzit
. "$ROOT/scripts/lib/gates_check.sh"
ONLY_CHECKS="" EXCEPT_CHECKS=""
[ "${1:-}" = --только ] && { ONLY_CHECKS="$2"; shift 2; }
gates_join_or_lead "$@"
cd "$ROOT"
проверка "живая" bash -c 'echo "кэш=${GATES_NO_CACHE:-да}" >> "$STAND_TRACE"
    echo "дорожек=${HARNESS_GATES_JOBS:-нет}/${GATES_JOBS:-нет}" >> "$STAND_DIR/дорожки"
    [ ! -e "$STAND_DIR/живая-долгая" ] || { echo $$ >> "$STAND_DIR/живая.pid"; sleep 1800; }'
проверка "первая" true
проверка "вторая" true
проверка "третья" true
gates_wait_all
echo "=== итог: зелёных $GREEN, красных $RED ==="
exit "$RED"
"""

CLIENT = """
import json, os, signal, sys, time
from pathlib import Path
from types import SimpleNamespace
STAND = Path(os.environ["STAND_DIR"])
def door():
    return SimpleNamespace(project=STAND / "проект", package=STAND / "нет-пакета", state_dir=STAND, values={})
def running_jobs(_door):
    return tuple(json.loads((STAND / "чужие.json").read_text()))
def main(argv):
    stage = json.loads(argv[argv.index("--ступени") + 1])[0]
    out = Path(argv[argv.index("--итог-в") + 1])
    orders = json.loads((STAND / "приказы.json").read_text())
    def note(word):
        with open(STAND / "зовы.jsonl", "a") as log:
            log.write(json.dumps({"слово": word, "имена": stage["имена"], "дорожек": os.environ.get("HARNESS_GATES_JOBS"), "фоном": "--фоном" in argv, "sha": argv[argv.index("--предмет") + 1]}) + "\\n")
    def stop(*_):
        note("снято")
        os._exit(143)
    signal.signal(signal.SIGTERM, stop)
    note("начато")
    if any(orders.get(name) == "долго" for name in stage["имена"]):
        time.sleep(1800)
    if orders.get("код"):
        return orders["код"]
    log, rows = [], []
    for name in stage["имена"]:
        word = orders.get(name, "зелёная")
        if word == "молчит":
            continue
        rc = {"красная": 1, "предел": 124, "мерила": 77, "пропуск": 77}.get(word, 0)
        if rc == 77:
            log.append(f"  жёлтый · {name} (обкатка, коммит не валит)")
            log.append("       НЕ ИЗМЕРЕНО\tмедленная\tдольше потолка" if word == "мерила" else "       SKIP: нет сокета")
        else:
            log.append(f"  ПЛОХО · {name} (код {rc}) — красная и соло" if rc else f"  ок · {name} — хорошо")
        rows.append({"event": "gate.check", "data": {"name": name, "run": "r", "secs": 1, "rc": rc,
                                                      **({"cached": True} if word == "кэш" else {})}})
    (out / "вывод-выбор.log").write_text("\\n".join(log) + "\\n")
    (out / "gates-timing.jsonl").write_text("".join(json.dumps(r) + "\\n" for r in rows))
    print(json.dumps({"исход": "готов"}))
    return 0
if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
"""

ALERT = """
import json, os, sys
from pathlib import Path
stand = Path(os.environ["STAND_DIR"])
if (stand / "писатель-сломан").exists():
    sys.exit(1)
with open(stand / "карточки.jsonl", "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
"""


def check(name: str, want, got) -> None:
    global checked, failed
    checked += 1
    failed += want != got
    print(f"  ок    {name}" if want == got else f"  ПЛОХО {name}: ждали «{want}», вышло «{got}»", flush=True)


class Stand:
    def __init__(self, tmp: Path):
        self.dir = tmp
        self.project = tmp / "проект"
        self.state = tmp / "состояние"
        self.logs = tmp / "журналы"
        self.running = []
        for folder in (self.logs, tmp / "метки", self.project / "harness/config"):
            folder.mkdir(parents=True)
        shutil.copytree(HERE / "lib", self.project / "scripts/lib", ignore=shutil.ignore_patterns("__pycache__"))
        (self.project / "scripts/gates.sh").write_text(GATES, encoding="utf-8")
        shutil.copy2(HERE / "gates_cache.py", self.project / "scripts/gates_cache.py")
        for name, data in (("gates-live", {"живое": [{"проверка": "живая", "почему": "стенд"}]}),
                           ("runner", {"здесь": []}), ("gates-harness-dev", {"проверки": []}),
                           ("gates-serial", {"группы": {}}), ("mechanisms", {"механизмы": []}),
                           ("check-shards", {"имя": "{проверка} {i}/{n}", "шарды": []})):
            (self.project / f"harness/config/{name}.yaml").write_text(yaml.dump(data, allow_unicode=True), encoding="utf-8")
        git(self.project, "init", "-q", "-b", "master")
        git(self.project, "add", "-A")
        git(self.project, "commit", "-q", "-m", "стенд")
        (tmp / "клиент.py").write_text(CLIENT, encoding="utf-8")
        (tmp / "писатель.py").write_text(ALERT, encoding="utf-8")
        self.switch("1")
        self.others(0, 0)
        self.orders()

    def others(self, probes: int, gates: int) -> None:
        (self.dir / "чужие.json").write_text(json.dumps([probes, gates]))

    def switch(self, value: str) -> None:
        (self.dir / "harness.conf").write_text(f'WEEKLY_GATES_ENABLED="{value}"\n', encoding="utf-8")

    def panel(self, name: str, text: str) -> Path:
        path = self.dir / "panel-state" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def orders(self, **words) -> None:
        (self.dir / "приказы.json").write_text(json.dumps(words))

    def env(self) -> dict:
        drop = ("GATES_", "HARNESS_", "HEAVY_SLOT")
        return {**{k: v for k, v in os.environ.items() if not k.startswith(drop)},
                "STAND_DIR": str(self.dir), "STAND_TRACE": str(self.dir / "след"), "LOG_DIR": str(self.logs),
                "HEARTBEAT_DIR": str(self.dir / "метки"), "STATE_DIR": str(self.dir), "HARNESS_LOG_DIR": str(self.logs),
                "PANEL_STATE_DIR": str(self.dir / "panel-state"), "HARNESS_CONF": str(self.dir / "harness.conf"),
                "HARNESS_INSTALL_CONF": "/dev/null", "HARNESS_STARTER": str(self.dir / "нет-пакета"),
                "HARNESS_EVENTS_STATE": str(self.dir / "events"),
                "WEEKLY_GATES_ROOT": str(self.project), "WEEKLY_GATES_CLIENT": str(self.dir / "клиент.py"),
                "WEEKLY_GATES_ALERT": str(self.dir / "писатель.py"), "WEEKLY_GATES_POLL_SEC": "0.2",
                "WEEKLY_GATES_PART_SEC": "1"}

    def command(self, *args) -> list:
        return [sys.executable, str(DOOR), "--ход", "--состояние", str(self.state), *args]

    def tick(self, *args) -> str:
        done = subprocess.run(self.command(*args), env=self.env(), capture_output=True, text=True, timeout=PATIENCE,
                              stdin=subprocess.DEVNULL)
        return done.stdout + done.stderr if done.returncode == 0 else f"КОД {done.returncode} {done.stdout}{done.stderr}"

    def background(self) -> subprocess.Popen:
        self.running.append(subprocess.Popen(self.command(), env=self.env(), stdin=subprocess.DEVNULL,
                                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        return self.running[-1]

    def lines(self, name: str) -> list:
        path = self.dir / name
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def calls(self, word: str) -> list:
        return [name for row in self.lines("зовы.jsonl") if row["слово"] == word for name in row["имена"]]

    def cards(self) -> list:
        return self.lines("карточки.jsonl")

    def raised(self) -> list:
        return [row[row.index("--key") + 1] for row in self.cards() if "--key" in row]

    def saved(self) -> dict:
        path = self.state / "state.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def rewrite(self, change) -> None:
        state = self.saved()
        change(state)
        (self.state / "state.json").write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")

    def summary(self) -> dict:
        path = Path(self.saved()["last"]["summary"])
        return {line.split("\t")[1]: line.split("\t")[0] for line in path.read_text(encoding="utf-8").splitlines()}

    def wait_for_slot(self) -> subprocess.Popen:
        """Проба помощника ждёт здешнего места пула: живой билет heavy-slot.sh, поставленный минуту назад."""
        queue = self.logs / "heavy-slots/queue"
        queue.mkdir(parents=True, exist_ok=True)
        code = ("import fcntl, os, sys, time; f = open(sys.argv[1] + '/1.' + str(os.getpid()) + '.7', 'w'); "
                "fcntl.flock(f, fcntl.LOCK_EX); os.utime(f.name, (time.time() - 60,) * 2); "
                "print('ждёт', flush=True); sys.stdin.read()")
        proc = subprocess.Popen([sys.executable, "-c", code, str(queue)], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, text=True)
        proc.stdout.readline()
        return proc

    def hold(self, side: str) -> subprocess.Popen:
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import server_turn; "
                "h = server_turn.take(sys.argv[2], getattr(server_turn, sys.argv[3])); print('взят', flush=True); sys.stdin.read()")
        proc = subprocess.Popen([sys.executable, "-c", code, str(HERE / "lib"), str(self.logs), side],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        proc.stdout.readline()
        return proc


def ago(days: float):
    return lambda state: state["last"].update(started=time.time() - days * DAY)


def forget_pause(state: dict) -> None:
    for part in state["run"]["parts"]:
        part["not_before"] = 0


def case_whole_run(s: Stand) -> None:
    """Первый заход: вся работа, итог по каждой проверке, без кэша; зелёный карточки не заводит."""
    out = s.tick()
    last = s.saved().get("last") or {}
    check("целиком: у каждой проверки вердикт", {n: "зелёная" for n in ("живая", "первая", "вторая", "третья")},
          s.summary() if last else out[-600:])
    check("целиком: прогон полон, красных и непроверенных нет", (True, [], []),
          (last.get("complete"), last.get("reds"), last.get("unjudged")))
    check("целиком: живая здесь и без кэша, прочие — на втором сервере", (["кэш=1"], ["вторая", "первая", "третья"]),
          ((s.dir / "след").read_text().split(), sorted(s.calls("начато"))))
    check("целиком: зелёный карточек не заводит", [], s.raised())
    check("целиком: метка жизни стоит", True, (s.dir / "метки/weekly-gates").exists())


def case_due(s: Stand) -> None:
    """Повод — семь суток от начала прошлого прогона, а не время суток."""
    s.tick()
    before = len(s.calls("начато"))
    s.tick()
    check("срок: сразу после прогона второго нет", (3, 3), (before, len(s.calls("начато"))))
    s.rewrite(ago(6.9))
    s.tick()
    check("срок: 6,9 суток — рано", 3, len(s.calls("начато")))
    s.rewrite(ago(7.1))
    s.tick()
    check("срок: 7,1 суток — пошёл", 6, len(s.calls("начато")))


def case_busy_start(s: Stand) -> None:
    """Занятый сервер: прогон не начинается ни рядом с поездом и пачкой, ни рядом с чужими заданиями."""
    for side in ("TRAIN", "PACK"):
        proc = s.hold(side)
        out = s.tick()
        check(f"занято ({side}): ничего не отправлено, причина названа", ([], True), (s.calls("начато"), "жду" in out))
        proc.communicate("")
    s.others(1, 1)
    out = s.tick()
    check("занято (чужие ворота): ничего не отправлено", ([], True), (s.calls("начато"), "жду" in out))
    s.others(3, 0)
    s.tick()
    check("чужие пробы не держат: прогон пошёл и закончен", True, (s.saved().get("last") or {}).get("complete"))
    check("второму серверу назван фоном: место проб не убавляет", {True}, {row["фоном"] for row in s.lines("зовы.jsonl")})
    check("одной дорожкой: и там, и здесь", ({"1"}, ["дорожек=1/1"]),
          ({row["дорожек"] for row in s.lines("зовы.jsonl")}, (s.dir / "дорожки").read_text().split()))


def case_yields(s: Stand) -> None:
    """Поезд пришёл посреди прогона: идущее снято, сделанное цело, дальше — только остаток на том же срезе."""
    s.orders(третья="долго")
    tick = s.background()
    wait_until(lambda: "третья" in s.calls("начато"), PATIENCE, what="долгая часть начата")
    train = s.hold("TRAIN")
    tick.wait(PATIENCE)
    check("уступка: идущая часть снята", ["третья"], s.calls("снято"))
    done = s.saved()["run"]["results"]
    check("уступка: сделанное записано", (True, False), ("живая" in done, "третья" in done))
    s.tick()
    check("уступка: пока поезд едет, новых заданий нет", 1, s.calls("начато").count("третья"))
    train.communicate("")
    sha = s.saved()["run"]["sha"]
    git(s.project, "commit", "-q", "--allow-empty", "-m", "master ушёл")
    s.orders()
    s.tick()
    calls = s.calls("начато")
    check("уступка: после поезда — остаток, сделанное не повторено", [1, 1, 2],
          [calls.count(n) for n in ("первая", "вторая", "третья")])
    check("уступка: срез прежний", {sha}, {row["sha"] for row in s.lines("зовы.jsonl")})
    check("уступка: прогон закончен полным", True, s.saved()["last"]["complete"])


def case_killed(s: Stand) -> None:
    """Заход убит (перезагрузка, KILL): следующий продолжает с места, клиента-сироту не оставляет."""
    s.orders(третья="долго")
    tick = s.background()
    wait_until(lambda: "третья" in s.calls("начато"), PATIENCE, what="долгая часть начата")
    tick.send_signal(signal.SIGKILL)
    tick.wait()
    wait_until(lambda: "третья" in s.calls("снято"), PATIENCE, what="клиент убитого захода снят")
    s.orders()
    s.tick()
    calls = s.calls("начато")
    check("убит: сделанное не повторено, прогон закончен", ([1, 1, 2], True),
          ([calls.count(n) for n in ("первая", "вторая", "третья")], s.saved()["last"]["complete"]))


def case_local_part(s: Stand) -> None:
    """Здешняя часть снимается до последнего процесса: и уступкой, и вместе с убитым заходом."""
    def long_check() -> tuple:
        (s.dir / "живая.pid").unlink(missing_ok=True)
        tick = s.background()
        wait_until(lambda: (s.dir / "живая.pid").exists() and (s.dir / "живая.pid").read_text().endswith("\n"), PATIENCE,
                   what="здешняя проверка начата")
        return tick, Path("/proc", (s.dir / "живая.pid").read_text().strip())

    (s.dir / "живая-долгая").touch()
    tick, running = long_check()
    train = s.hold("TRAIN")
    tick.wait(PATIENCE)
    check("здешняя: уступка сняла и саму проверку", False, running.exists())
    train.communicate("")
    tick, running = long_check()
    tick.send_signal(signal.SIGKILL)
    tick.wait()
    (s.dir / "живая-долгая").unlink()
    s.tick()
    check("здешняя: сироту убитого захода следующий снял", False, running.exists())
    check("здешняя: прогон закончен полным", True, (s.saved().get("last") or {}).get("complete"))


def case_never_fits(s: Stand) -> None:
    """Проверка длиннее любого окна уступает неделю: прогон закрыт неполным с её именем и пускает следующий."""
    s.orders(третья="долго")
    tick = s.background()
    wait_until(lambda: "третья" in s.calls("начато"), PATIENCE, what="долгая часть начата")
    train = s.hold("TRAIN")
    tick.wait(PATIENCE)
    s.rewrite(lambda state: state["run"].update(started=time.time() - 7.1 * DAY))
    s.tick()
    last = s.saved().get("last") or {}
    check("не влезла: через неделю прогон закрыт неполным, имя названо", (False, ["третья"]),
          (last.get("complete"), last.get("unjudged")))
    check("не влезла: одна карточка о прогоне", 1, sum(key != "weekly-gates:overdue" for key in s.raised()))
    train.communicate("")
    s.orders()
    s.tick()
    check("не влезла: следующий прогон начат и полон", True, (s.saved().get("last") or {}).get("complete"))


def case_no_verdict(s: Stand) -> None:
    """Нет итога, итог из кэша, снята пределом — не зелёное: повтор, затем «не проверена» и карточка."""
    s.orders(первая="молчит", вторая="кэш", третья="предел")
    s.tick()
    check("без итога: прогон не закрыт первым же молчанием", True, "run" in s.saved())
    s.rewrite(forget_pause)
    s.tick()
    last = s.saved()["last"]
    check("без итога: прогон не полон, все три названы", (False, ["вторая", "первая", "третья"]),
          (last["complete"], sorted(last["unjudged"])))
    check("без итога: в сводке «не проверена»", {"не проверена"},
          {s.summary()[n] for n in ("первая", "вторая", "третья")})
    text = " ".join(s.cards()[-1])
    check("без итога: одна карточка с именами", (1, True), (len(s.raised()), all(n in text for n in ("первая", "третья"))))


def case_unmeasured(s: Stand) -> None:
    """Неизмеренное и пропустившее себя названо «не измерено»: прогон не полон, но второй раз ради них не идёт."""
    s.orders(первая="мерила", третья="пропуск")
    s.tick()
    last = s.saved().get("last") or {}
    check("не измерено: прогон закрыт неполным, имена названы", (False, [], ["медленная — в «первая»", "третья"]),
          (last.get("complete"), last.get("unjudged"), last.get("unmeasured")))
    check("не измерено: в сводке своим словом, измерившая — зелёная", ("не измерено", "не измерено", "зелёная"),
          tuple(s.summary().get(n) for n in ("медленная — в «первая»", "третья", "первая")) if last else None)
    text = " ".join(s.cards()[-1]) if s.cards() else ""
    check("не измерено: карточка с именами, повторов нет", (True, True, 1),
          ("медленная" in text, "третья" in text, s.calls("начато").count("первая")))
    s.rewrite(lambda state: state.update(since=time.time() - 10 * DAY))
    s.tick()
    check("не измерено: дошедший до конца прогон просрочкой не считается", 1, len(s.raised()))


def ended(tick: subprocess.Popen) -> bool:
    """Заход кончился сам за минуту: опрос стенда — 0,2 с."""
    try:
        tick.wait(60)
    except subprocess.TimeoutExpired:
        return False
    return True


def case_forbidden(s: Stand) -> None:
    """Выключатель, пауза и «Стоп» сильнее любого повода: ни заданий, ни карточек, просрочка тоже молчит."""
    s.state.mkdir()
    (s.state / "state.json").write_text(json.dumps({"since": time.time() - 10 * DAY}), encoding="utf-8")
    inbox = s.logs / "inbox.jsonl"

    def say(days: float) -> None:
        when = datetime.fromtimestamp(time.time() - days * DAY).astimezone().isoformat(timespec="seconds")
        inbox.write_text(json.dumps({"message_id": "7", "ts": when, "текст": "Стоп"}) + "\n", encoding="utf-8")

    for name, close, reopen in (
            ("выключатель пуст", lambda: s.switch(""), lambda: s.switch("1")),
            ("харнес выключен", lambda: s.panel("harness-off.json", "{}"), lambda: s.panel("harness-off.json", "").unlink()),
            ("пауза", lambda: s.panel("пауза.json", '{"ts": 1}'), lambda: s.panel("пауза.json", "").unlink()),
            ("пауза не читается", lambda: s.panel("пауза.json", "{"), lambda: s.panel("пауза.json", "").unlink()),
            ("«Стоп»", lambda: say(0.01), lambda: say(2)),
            ("входящие не читаются", lambda: inbox.write_text("{\n"), lambda: say(2))):
        before = len(s.calls("начато")), len(s.cards())
        close()
        s.tick("--сейчас")
        check(f"запрет ({name}): ни заданий, ни карточек", before, (len(s.calls("начато")), len(s.cards())))
        reopen()
    s.tick()
    check("запрет: «Стоп» старше суток не держит", True, (s.saved().get("last") or {}).get("complete"))


def case_switched_off_midway(s: Stand) -> None:
    """Выключен посреди прогона: идущая часть снята; включённый снова продолжает с места."""
    s.orders(третья="долго")
    tick = s.background()
    wait_until(lambda: "третья" in s.calls("начато"), PATIENCE, what="долгая часть начата")
    s.switch("")
    check("выключен посреди: заход кончен, часть снята", (True, ["третья"]), (ended(tick), s.calls("снято")))
    s.switch("1")
    s.orders()
    s.tick()
    check("выключен посреди: включён — остаток, сделанное не повторено", ([1, 1, 2], True),
          ([s.calls("начато").count(n) for n in ("первая", "вторая", "третья")],
           (s.saved().get("last") or {}).get("complete")))


def case_probe_waits(s: Stand) -> None:
    """Проба помощника ждёт здешнего места: здешняя часть его отдаёт и не берёт, второй сервер идёт дальше."""
    (s.dir / "живая-долгая").touch()
    tick = s.background()
    wait_until(lambda: (s.dir / "живая.pid").exists(), PATIENCE, what="здешняя проверка начата")
    probe = s.wait_for_slot()
    check("место пробе: здешняя часть снята", True, ended(tick))
    (s.dir / "живая-долгая").unlink()
    begun = (s.dir / "след").read_text()
    s.tick()
    check("место пробе: пока ждёт — второй сервер идёт, здешняя нет", (["вторая", "первая", "третья"], begun),
          (sorted(s.calls("начато")), (s.dir / "след").read_text()))
    probe.communicate("")
    s.tick()
    check("место пробе: дождалась — прогон закончен", True, (s.saved().get("last") or {}).get("complete"))


def case_broken_state(s: Stand) -> None:
    """Память прогона повреждена: заход не падает, а срок считает от последнего начатого прогона."""
    s.tick()
    before = len(s.calls("начато"))
    (s.state / "state.json").write_text('{"since": 17', encoding="utf-8")
    out = s.tick()
    check("повреждено: заход цел, второго прогона нет", (False, before), ("КОД" in out, len(s.calls("начато"))))
    old = next((s.state / "прогоны").iterdir())
    old.rename(old.with_name("20200101-000000"))
    (s.state / "state.json").write_text("[]", encoding="utf-8")
    s.tick()
    check("повреждено: последнему прогону больше недели — пошёл", 2 * before, len(s.calls("начато")))


def case_clock(s: Stand) -> None:
    """Часы вернули назад: миг из будущего не откладывает ни следующий прогон, ни отдых части навсегда."""
    s.tick()
    before = len(s.calls("начато"))
    s.rewrite(ago(-400))
    s.tick()
    check("часы: начало в будущем — срок от нынешнего мига, прогон не начат", (True, before),
          (s.saved()["last"]["started"] <= time.time(), len(s.calls("начато"))))
    s.orders(третья="молчит")
    s.rewrite(ago(8))
    s.tick()
    s.rewrite(lambda state: [part.update(not_before=time.time() + 400 * DAY) for part in state["run"]["parts"]])
    s.tick()
    rest = [part["not_before"] - time.time() for part in s.saved()["run"]["parts"]]
    check("часы: отдых части — не дольше обычного", True, bool(rest) and max(rest) <= 600)


def case_live_sha(s: Stand) -> None:
    """Живое судит дерево в миг части, а не срез: сводка называет его коммит."""
    (s.dir / "живая-долгая").touch()
    tick = s.background()
    wait_until(lambda: (s.dir / "живая.pid").exists(), PATIENCE, what="здешняя проверка начата")
    train = s.hold("TRAIN")
    tick.wait(PATIENCE)
    train.communicate("")
    (s.dir / "живая-долгая").unlink()
    git(s.project, "commit", "-q", "--allow-empty", "-m", "master ушёл")
    s.tick()
    head = git(s.project, "rev-parse", "HEAD").strip()
    rows = Path(s.saved()["last"]["summary"]).read_text(encoding="utf-8").splitlines()
    live = next(row for row in rows if "\tживая\t" in row)
    check("коммит: у живой — свой, не срез", (True, False), (head[:12] in live, s.saved()["last"]["sha"] == head))


def case_red_card(s: Stand) -> None:
    """Красные — одной карточкой на прогон; отказ писателя её не теряет; следующий полный гасит прежнюю."""
    s.orders(первая="красная", третья="красная")
    (s.dir / "писатель-сломан").touch()
    s.tick()
    check("красные: писатель отказал — весть отложена, не потеряна", ([], 1), (s.raised(), len(s.saved()["alerts"])))
    (s.dir / "писатель-сломан").unlink()
    s.tick()
    text = " ".join(s.cards()[0]) if s.cards() else ""
    check("красные: одна карточка, оба имени, зелёной нет", (1, True, True, False),
          (len(s.raised()), "первая" in text, "третья" in text, "вторая" in text))
    check("красные: прогон полон", True, s.saved()["last"]["complete"])
    key = s.raised()[0]
    s.orders()
    s.rewrite(ago(8))
    s.tick()
    check("красные: зелёный прогон гасит карточку прежнего", True, ["--resolve", key] in s.cards())


def case_overdue(s: Stand) -> None:
    """Просрочен — карточка смене; полный прогон её гасит."""
    train = s.hold("TRAIN")
    s.tick()
    check("просрочка: только что поставлен — тревоги нет", [], s.raised())
    s.rewrite(lambda state: state.update(since=time.time() - 10 * DAY))
    s.tick()
    s.tick()
    check("просрочка: тревога одна", ["weekly-gates:overdue"], s.raised())
    train.communicate("")
    s.tick()
    check("просрочка: полный прогон гасит", True, ["--resolve", "weekly-gates:overdue"] in s.cards())


def case_runner_away(s: Stand) -> None:
    """Сервер недоступен (код 10): это не попытка проверки, прогон ждёт дальше."""
    s.orders(код=10)
    s.tick()
    check("недоступен: попытки не сожжены, прогон открыт", {0}, {p["tries"] for p in s.saved()["run"]["parts"]})
    s.orders()
    s.rewrite(forget_pause)
    s.tick()
    check("недоступен: вернулся — прогон закончен", True, (s.saved().get("last") or {}).get("complete"))


def case_named(s: Stand) -> None:
    """Короткий набор --имена: только названные, незнакомое имя — отказ."""
    s.tick("--имена", "первая|живая")
    check("имена: только названные", ["живая", "первая"], sorted(s.summary()))
    check("имена: незнакомое — отказ", True, "нет в воротах" in s.tick("--имена", "нет такой", "--сейчас"))


def case_real_list(s: Stand) -> None:
    """Перечень настоящих ворот: каждая проверка — ровно в одной части, живое — на живом дереве."""
    spec = importlib.util.spec_from_file_location("weekly_gates", DOOR)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    tree = s.dir / "срез"
    module.make_tree(ROOT, git(ROOT, "rev-parse", "HEAD"), tree)
    checks = module.list_checks(tree)
    parts = module.plan(tree, checks, s.logs, remote=True)
    placed = [name for part in parts for name in part["names"]]
    names = {c.name for c in checks if c.runs}
    live = {row["проверка"] for row in yaml.safe_load((tree / "harness/config/gates-live.yaml").read_text())["живое"]}
    here = {name for part in parts if part["where"] == module.LIVE for name in part["names"]}
    check("настоящие ворота: проверок сотни, каждая ровно в одной части", (True, sorted(names)),
          (len(names) > 500, sorted(placed)))
    check("настоящие ворота: шард без замера — сам себе часть, а не минута", [module.PART_SEC, module.UNKNOWN_SEC],
          list(module.estimates(["долгая 2/72", "новая"], s.logs)[0].values()))
    check("настоящие ворота: живое — на живом дереве", {c.name for c in checks if c.runs and c.base in live}, here)
    check("настоящие ворота: обёртка в срезе возвращена", "", git(tree, "status", "--porcelain", "--", "scripts"))


def case_schedule(s: Stand) -> None:
    """Задание — строка крона агента со своим ключом: ни юнита, ни прав root; суточный прогон уступает."""
    job = yaml.safe_load((CONFIG / "process-library.yaml").read_text(encoding="utf-8"))["процессы"].get("weekly-gates", {})
    check("расписание: крон, свой ключ, команда --ход", ("крон", "WEEKLY_GATES_ENABLED", "scripts/weekly-gates.py --ход"),
          (job.get("запуск"), job.get("если_задан"), job.get("команда")))
    modes = yaml.safe_load((CONFIG / "modes.yaml").read_text(encoding="utf-8"))["режимы"]
    check("расписание: хакатон недельный не гасит, суточный гасит", (False, True),
          tuple(name in modes["хакатон"]["кроме_заданий"] for name in ("weekly-gates", "nightly-gates")))
    trace = s.dir / "суточный"
    for value, runs in (("1", False), ("", True)):
        s.switch(value)
        env = {**s.env(), "PROJECT_DIR": str(s.project),
               "NIGHTLY_GATES_CMD": f"touch {trace}; echo '=== итог: зелёных 1, красных 0 ==='"}
        subprocess.run(["bash", str(NIGHTLY)], env=env, capture_output=True, stdin=subprocess.DEVNULL, timeout=PATIENCE)
        check(f"расписание: суточный при WEEKLY_GATES_ENABLED=«{value}»", runs, trace.exists())


CASES = {name[5:]: case for name, case in list(globals().items()) if name.startswith("case_")}


def main(argv: list) -> int:
    chosen = [argv[1]] if argv[:1] == ["--случай"] else list(CASES)
    for name in chosen:
        print(f"— {name}", flush=True)
        with tempfile.TemporaryDirectory(prefix="weekly-gates-probe-") as tmp:
            stand = Stand(Path(tmp))
            try:
                CASES[name](stand)
            except Exception as trouble:  # noqa: BLE001 — упавший случай красный, соседи идут
                check(f"{name}: случай дошёл до конца", "", f"{type(trouble).__name__}: {trouble}")
            finally:
                for tick in stand.running:  # сорванный случай не оставляет заход живым
                    tick.kill()
                    tick.wait()
    print(f"НЕДЕЛЬНЫЙ ПРОГОН: проверок {checked}, неудач {failed}")
    return 1 if failed or not checked else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
