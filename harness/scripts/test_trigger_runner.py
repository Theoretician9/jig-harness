#!/usr/bin/env python3
"""Проба исполнителя поводов scripts/trigger-runner.py (спека «поводы вместо часа» §2.2, §2.7, §3.1).

Исполнитель этой ночью — тень: судит строки раздела `поводы:` библиотеки процессов и пишет
решение «механизм, повод, мерило, пошёл бы / отложен почему», но ничего не запускает.
Проба создаёт свой повод сама: свой каталог mktemp, своя библиотека с таблицей, свой
LOG_DIR/process-runs.jsonl, свой HEARTBEAT_DIR, временный git-репозиторий с коммитами на
заданных датах (GIT_COMMITTER_DATE), подменный файл uptime, подменные systemctl, sudo и
run-background.sh в PATH, которые пишут факт вызова. Живые журналы, метки и systemd не
трогаются. Р1 и Р20 судят ЖИВЫЕ данные дерева разбором: пустой список — провал.

Двери исполнителя: TRIGGER_RUNNER_UNDER_TEST (копия для мутаций), HARNESS_PROCESS_LIBRARY,
HARNESS_CONF, LOG_DIR, HEARTBEAT_DIR, TRIGGER_GIT_DIR, TRIGGER_UPTIME_FILE, TRIGGER_STATE_DIR,
TRIGGER_MEASURE_TIMEOUT_S; ключи --на <ISO> и --проверить.

Прогон (только фоном, через пул тяжёлых):
    bash scripts/heavy-slot.sh -- python3 scripts/test_trigger_runner.py
"""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "lib"))
import config  # noqa: E402

RUNNER = Path(os.environ.get("TRIGGER_RUNNER_UNDER_TEST") or ROOT / "scripts" / "trigger-runner.py")
LIVE_LIBRARY = ROOT / "harness" / "config" / "process-library.yaml"
LIVE_CONF = ROOT / "harness" / "config" / "harness.conf"
HOUR = 3600
DECISIONS = {"пошёл_бы", "отложен", "ошибка"}
DECISION_FIELDS = ("механизм", "повод", "мерило", "решение", "почему", "владелец")
# 16 строк таблицы — из плана пачки B1; heartbeat-watch нарочно вне таблицы (спека §2.7, M7).
LIVE_IDS = {"disk-cleanup", "server-hygiene", "backup", "devmap-selfheal", "claude-mem-fix",
            "nightly-gates", "nightly-mutations", "acceptance-watch", "ton-watch", "update-watch",
            "stack-watch", "extensions-watch", "memory-revision", "memory-revision-порог",
            "project-revision", "restore-probe"}
BASE = Path(tempfile.mkdtemp(prefix="test-trigger-runner-"))


def iso(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch).astimezone().isoformat(timespec="seconds")


def json_id(ident: str) -> str:
    """Id так, как его пишет run-background.sh:38 (не-ASCII → «_»)."""
    return "".join(ch if (ch.isascii() and (ch.isalnum() or ch in "._-")) else "_" for ch in ident)


def stub(path: Path, body: str) -> None:
    path.write_text("#!/bin/bash\n" + body, encoding="utf-8")
    path.chmod(0o755)


class Stand:
    """Свой стенд на путь: библиотека, журналы, метки, git, uptime, подменные программы."""

    def __init__(self, name: str):
        self.root = Path(tempfile.mkdtemp(prefix=f"{name}-", dir=BASE))
        self.now = int(time.time())
        for sub in ("log", "hb", "state", "trigger", "git", "bin", "hangbin", "home"):
            (self.root / sub).mkdir()
        self.log, self.hb, self.git = self.root / "log", self.root / "hb", self.root / "git"
        self.trigger_state = self.root / "trigger"
        self.calls = self.root / "calls.log"
        self.calls.touch()
        self.uptime = self.root / "uptime"
        self.uptime.write_text("9999999.00 1.00\n", encoding="utf-8")
        self.conf = self.root / "harness.conf"
        self.conf.write_text('NIGHTLY_GATES_MAX_MIN=1200\nNIGHTLY_MUTATIONS_MAX_MIN=2580\n', encoding="utf-8")
        (self.root / "install.conf").write_text(
            f'LOG_DIR="{self.log}"\nSTATE_DIR="{self.root / "state"}"\nHEARTBEAT_DIR="{self.hb}"\n',
            encoding="utf-8")
        self.library = self.root / "process-library.yaml"
        self.marks: dict = {}
        self.margins: dict = {}
        self.rows: dict = {}
        self._pid = 41000
        self._stubs()
        self._git_init()

    def _stubs(self) -> None:
        record = f'echo "$(basename "$0") $*" >> "{self.calls}"\n'
        stub(self.root / "bin" / "systemctl", record
             + f'[ -e "{self.root}/systemctl-hang" ] && exec sleep 30\n'
             + f'if [ "$1" = is-active ] && [ -e "{self.root}/active-$2" ]; then echo active; exit 0; fi\n'
             + 'echo inactive; exit 3\n')
        stub(self.root / "bin" / "sudo", record + "exit 0\n")
        stub(self.root / "bin" / "run-background.sh", record + "exit 0\n")
        (self.git / "scripts").mkdir()
        stub(self.git / "scripts" / "run-background.sh", record + "exit 0\n")
        # exec, а не дочерний sleep: убитый по пределу процесс должен закрыть трубу вывода.
        stub(self.root / "hangbin" / "git", record + "exec sleep 30\n")

    def _git(self, *args, at=None) -> None:
        env = dict(os.environ)
        if at is not None:
            env["GIT_COMMITTER_DATE"] = env["GIT_AUTHOR_DATE"] = f"{int(at)} +0000"
        subprocess.run(["git", "-C", str(self.git), "-c", "user.name=probe", "-c", "user.email=probe@local",
                        *args], env=env, check=True, capture_output=True)

    def _git_init(self) -> None:
        self._git("init", "-q", "-b", "master")
        self._git("commit", "-q", "--allow-empty", "-m", "начало", at=self.now - 400 * HOUR)

    def commits(self, count: int, ago_h: float) -> None:
        """count коммитов в master, начиная с момента now − ago_h, шагом минута (по возрастанию)."""
        start = self.now - ago_h * HOUR
        for i in range(count):
            self._git("commit", "-q", "--allow-empty", "-m", f"слияние {i}", at=start + 60 * i)

    def mark(self, name: str, age_h: float) -> None:
        path = self.hb / name
        path.touch()
        moment = self.now - age_h * HOUR
        os.utime(path, (moment, moment))

    def file(self, relative: str, age_h: float) -> None:
        path = self.git / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        moment = self.now - age_h * HOUR
        os.utime(path, (moment, moment))

    def _event(self, event: str, outcome: str, ts: float, data: dict) -> None:
        row = {"v": 1, "ts": iso(ts), "src": "scripts/run-background.sh", "event": event,
               "outcome": outcome, "task": "-", "task_from": "env", "session": None, "data": data}
        with open(self.log / "process-runs.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    def run_done(self, ident: str, start_ago_h: float, end_ago_h: float, rc: int = 0) -> None:
        self._pid += 1
        start, end = self.now - start_ago_h * HOUR, self.now - end_ago_h * HOUR
        self._event("process.start", "ok", start, {"id": json_id(ident), "pid": self._pid, "sid": 0})
        self._event("process.end", "ok" if rc == 0 else "error", end,
                    {"id": json_id(ident), "pid": self._pid, "rc": rc, "с": end - start, "cpu_с": 0.1})

    def run_open(self, ident: str, pid: int) -> None:
        """Открытый прогон с живым pid: ts — настоящее «сейчас», иначе process_alive не признает pid."""
        self._event("process.start", "ok", time.time(), {"id": json_id(ident), "pid": pid, "sid": 0})

    def write_library(self) -> None:
        doc = {"версия": 1, "процессы": {}, "метки": self.marks, "запас-порога": self.margins,
               "поводы": self.rows}
        self.library.write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False), encoding="utf-8")

    def env(self, library=None, conf=None, state_door=True, hang_git=False, extra=None) -> dict:
        env = {k: v for k, v in os.environ.items()
               if k not in ("HARNESS_LOG_DIR", "HARNESS_RUNS_DIR", "HARNESS_EVENTS_STATE", "TRIGGER_STATE_DIR")}
        path = [str(self.root / "hangbin")] if hang_git else []
        env.update({
            "PATH": ":".join(path + [str(self.root / "bin"), os.environ.get("PATH", "/usr/bin:/bin")]),
            "PYTHONPATH": str(ROOT / "scripts" / "lib"),
            "HARNESS_HOME": str(self.root / "home"),
            "HARNESS_INSTALL_CONF": str(self.root / "install.conf"),
            "HARNESS_CONF": str(conf or self.conf),
            "HARNESS_PROCESS_LIBRARY": str(library or self.library),
            "HARNESS_PROCESS_LIBRARY_LOCAL": str(self.root / "local-layer-absent.yaml"),
            "HARNESS_DEVMAP": str(self.root / "dev-map-absent.yaml"),
            "HARNESS_TASK": "-",
            "LOG_DIR": str(self.log),
            "STATE_DIR": str(self.root / "state"),
            "HEARTBEAT_DIR": str(self.hb),
            "TRIGGER_GIT_DIR": str(self.git),
            "TRIGGER_UPTIME_FILE": str(self.uptime),
        })
        if state_door:
            env["TRIGGER_STATE_DIR"] = str(self.trigger_state)
        env.update(extra or {})
        return env

    def tick(self, at=None, args=(), **env_kw):
        """(rc, вывод, решения {механизм: data}, все решения списком, секунд)."""
        if not env_kw.get("library"):
            self.write_library()
        journal = self.log / "trigger-runner.jsonl"
        before = len(journal.read_text(encoding="utf-8").splitlines()) if journal.exists() else 0
        moment = self.now if at is None else at
        command = [sys.executable, str(RUNNER), *(["--на", iso(moment)] if "--проверить" not in args else []), *args]
        started = time.time()
        try:
            done = subprocess.run(command, env=self.env(**env_kw), capture_output=True, text=True, timeout=90)
            rc, out = done.returncode, done.stdout + done.stderr
        except subprocess.TimeoutExpired as exc:
            rc, out = -9, f"висит дольше 90 с: {exc}"
        elapsed = time.time() - started
        rows = []
        if journal.exists():
            for line in journal.read_text(encoding="utf-8").splitlines()[before:]:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("event") == "trigger.decision":
                    rows.append(row.get("data") or {})
        return rc, out, {str(r.get("механизм")): r for r in rows}, rows, elapsed


class Fail(Exception):
    pass


def need(condition, why: str) -> None:
    if not condition:
        raise Fail(why)


def decided(decisions: dict, ident: str, decision: str, reason: str, out: str) -> None:
    got = decisions.get(ident)
    need(got is not None, f"нет решения для {ident}; вывод: {out[-400:]!r}")
    need(got.get("решение") == decision and reason in str(got.get("почему", "")),
         f"{ident}: ждали «{decision}: …{reason}…», получили «{got.get('решение')}: {got.get('почему')}»")


def row(**fields) -> dict:
    return {"владелец": "расписание", "запуск": "фон", "потолок_ч": 24, "предел_мин": 5, **fields}


# ───────────────────────── пути ─────────────────────────

def p01_live_table():
    table = (yaml.safe_load(LIVE_LIBRARY.read_text(encoding="utf-8")) or {}).get("поводы") or {}
    need(table, "в живой библиотеке нет раздела «поводы» (или он пуст)")
    need(set(table) == LIVE_IDS, f"строки таблицы ≠ плану: лишние {sorted(set(table) - LIVE_IDS)}, "
                                 f"недостающие {sorted(LIVE_IDS - set(table))}")
    bad_owner = sorted(i for i, r in table.items() if (r or {}).get("владелец") != "расписание")
    need(not bad_owner, f"владелец не «расписание»: {bad_owner}")
    no_ceiling = sorted(i for i, r in table.items()
                        if not isinstance((r or {}).get("потолок_ч"), (int, float)) or r["потолок_ч"] <= 0)
    need(not no_ceiling, f"без числа потолок_ч: {no_ceiling}")


def p02_floor():
    s = Stand("p02")
    s.marks["a"] = 1440
    s.rows["a"] = row(повод={"изменён": "watched.yaml"}, пол_ч=8)
    s.mark("a", 0.5)
    s.run_done("a", 1.1, 1)
    s.file("watched.yaml", 0.5)
    rc, out, dec, _, _ = s.tick()
    decided(dec, "a", "отложен", "пол", out)


def p03_floor_from_end():
    # Старт 10 ч назад, конец 1 ч назад, пол 8 ч: от конца — 1 ч < 8 ч (отложен); от старта было бы 10 ч.
    s = Stand("p03")
    s.marks["a"] = 1440
    s.rows["a"] = row(повод={"изменён": "watched.yaml"}, пол_ч=8)
    s.mark("a", 0.5)
    s.run_done("a", 10, 1)
    s.file("watched.yaml", 0.5)
    rc, out, dec, _, _ = s.tick()
    decided(dec, "a", "отложен", "пол", out)


def live_child():
    return subprocess.Popen(["sleep", "120"])


def p04_running():
    s = Stand("p04")
    s.marks["a"] = 1440
    s.rows["a"] = row(повод={"изменён": "watched.yaml"})
    s.mark("a", 30)
    s.run_done("a", 40, 39)
    s.file("watched.yaml", 0.5)
    child = live_child()
    try:
        s.run_open("a", child.pid)
        s.now = int(time.time())
        rc, out, dec, _, _ = s.tick()
    finally:
        child.kill()
        child.wait()
    decided(dec, "a", "отложен", "идёт", out)


def p05_ceiling():
    s = Stand("p05")
    s.marks.update({"a": 1440, "b": 1440, "memory-revision": 44640})
    s.rows["a"] = row()
    s.rows["b"] = row()
    # Поле «метка»: имя метки ≠ id; судится метка memory-revision, а не файл с именем строки.
    s.rows["memory-revision-порог"] = row(метка="memory-revision")
    s.mark("a", 30)
    s.mark("b", 1)
    s.mark("memory-revision", 1)
    rc, out, dec, _, _ = s.tick()
    decided(dec, "a", "пошёл_бы", "потолок", out)
    decided(dec, "b", "отложен", "", out)
    decided(dec, "memory-revision-порог", "отложен", "", out)


def merges_stand(name: str, after_start: int, before_start: int = 0, green_before: bool = False, rc: int = 0):
    """Последний законченный прогон: старт 5 ч назад, конец 1 ч назад; коммиты после его НАЧАЛА — 3 ч назад."""
    s = Stand(name)
    s.marks["g"] = 1440
    s.rows["g"] = row(запуск="юнит", повод={"слияний_с_прогона": 12})
    s.mark("g", 0.5)
    if green_before:
        s.run_done("g", 31, 30, rc=0)
    if before_start:
        s.commits(before_start, 20)
    s.run_done("g", 5, 1, rc=rc)
    if after_start:
        s.commits(after_start, 3)
    return s


def p06_merges():
    rc, out, dec, _, _ = merges_stand("p06a", 12).tick()
    decided(dec, "g", "пошёл_бы", "слияни", out)
    rc, out, dec, _, _ = merges_stand("p06b", 11).tick()
    decided(dec, "g", "отложен", "", out)


def p07_merges_after_red():
    # Счёт — от начала последнего законченного прогона ЛЮБОГО итога. «С зелёного» дал бы:
    # (а) нет зелёного → «нет прогона» → отложен; (б) с давнего зелёного 20+3 ≥ 12 → пошёл бы.
    rc, out, dec, _, _ = merges_stand("p07a", 12, rc=1).tick()
    decided(dec, "g", "пошёл_бы", "слияни", out)
    rc, out, dec, _, _ = merges_stand("p07b", 3, before_start=20, green_before=True, rc=1).tick()
    decided(dec, "g", "отложен", "", out)


def p08_changed():
    # Id с кириллицей: run-background.sh пишет его как «…-_____»; поиск прогона — тем же правилом.
    for name, age, decision, reason in (("p08a", 0.5, "пошёл_бы", "изменён"), ("p08b", 2, "отложен", "")):
        s = Stand(name)
        s.marks["acceptance-порог"] = 1440
        s.rows["acceptance-порог"] = row(повод={"изменён": "dev-map.yaml"})
        s.mark("acceptance-порог", 0.5)
        s.run_done("acceptance-порог", 1.2, 1)
        s.file("dev-map.yaml", age)
        rc, out, dec, _, _ = s.tick()
        decided(dec, "acceptance-порог", decision, reason, out)


def p09_reboot():
    for name, uptime_h, decision, reason in (("p09a", 1, "пошёл_бы", "перезагрузка"), ("p09b", 10, "отложен", "")):
        s = Stand(name)
        s.marks["r"] = 10080
        s.rows["r"] = row(потолок_ч=166, повод={"перезагрузка": True})
        s.mark("r", 5)
        s.run_done("r", 5.1, 5)
        s.uptime.write_text(f"{uptime_h * HOUR:.2f} 1.00\n", encoding="utf-8")
        rc, out, dec, _, _ = s.tick()
        decided(dec, "r", decision, reason, out)


def exclusive_stand(name: str, exclusive: list) -> Stand:
    s = Stand(name)
    s.marks.update({"nightly-gates": 1440, "nightly-mutations": 5760})
    s.rows["nightly-gates"] = row(запуск="юнит", несовместимо_с=exclusive)
    s.rows["nightly-mutations"] = row(запуск="юнит", потолок_ч=148)
    s.mark("nightly-gates", 30)
    s.mark("nightly-mutations", 1)
    s.run_done("nightly-gates", 31, 30)
    return s


def p10_exclusive_running():
    s = exclusive_stand("p10a", ["nightly-mutations"])
    child = live_child()
    try:
        s.run_open("nightly-mutations", child.pid)
        rc, out, dec, _, _ = s.tick()
    finally:
        child.kill()
        child.wait()
    decided(dec, "nightly-gates", "отложен", "несовместимо nightly-mutations", out)
    rc, out, dec, _, _ = exclusive_stand("p10b", ["nightly-mutations"]).tick()
    decided(dec, "nightly-gates", "пошёл_бы", "потолок", out)


def p11_exclusive_apt():
    s = exclusive_stand("p11a", ["apt-daily-upgrade"])
    (s.root / "active-apt-daily-upgrade.service").touch()
    rc, out, dec, _, _ = s.tick()
    decided(dec, "nightly-gates", "отложен", "несовместимо apt-daily-upgrade", out)
    need("systemctl is-active apt-daily-upgrade.service" in s.calls.read_text(encoding="utf-8"),
         "подменный systemctl не спрошен «is-active apt-daily-upgrade.service»")
    rc, out, dec, _, _ = exclusive_stand("p11b", ["apt-daily-upgrade"]).tick()
    decided(dec, "nightly-gates", "пошёл_бы", "потолок", out)


def p12_broken_row():
    # Кривые строки стоят ПЕРВЫМИ: без try на строку тик падает на них и до нормальной не доходит.
    s = Stand("p12")
    s.marks.update({"crooked-kind": 1440, "crooked-number": 1440, "fine": 1440})
    s.rows["crooked-kind"] = row(повод={"вид_которого_нет": 1})
    s.rows["crooked-number"] = row(повод={"слияний_с_прогона": "много"})
    s.rows["fine"] = row()
    for ident, age in (("crooked-kind", 0.5), ("crooked-number", 0.5), ("fine", 30)):
        s.mark(ident, age)
    s.run_done("crooked-number", 5, 1)
    s.commits(3, 0.5)
    rc, out, dec, _, _ = s.tick()
    need(rc == 0, f"тик с кривой строкой: rc {rc}, ждали 0; вывод: {out[-400:]!r}")
    decided(dec, "crooked-kind", "ошибка", "", out)
    decided(dec, "crooked-number", "ошибка", "", out)
    decided(dec, "fine", "пошёл_бы", "потолок", out)


def p13_measure_timeout():
    # git и systemctl висят 30 с, предел 2 с: каждое мерило обязано оборваться, тик — короче 10 с.
    s = Stand("p13")
    s.marks.update({"merges": 1440, "apt": 1440})
    s.rows["merges"] = row(повод={"слияний_с_прогона": 12})
    s.rows["apt"] = row(несовместимо_с=["apt-daily-upgrade"])
    s.mark("merges", 0.5)
    s.mark("apt", 30)
    s.run_done("merges", 5, 1)
    (s.root / "systemctl-hang").touch()
    rc, out, dec, _, elapsed = s.tick(hang_git=True, extra={"TRIGGER_MEASURE_TIMEOUT_S": "2"})
    need(elapsed < 10, f"тик длился {elapsed:.1f} с при пределе мерила 2 с (ждали < 10)")
    decided(dec, "merges", "ошибка", "не уложилось", out)
    decided(dec, "apt", "ошибка", "не уложилось", out)


def p14_journal_fields():
    s = Stand("p14")
    s.marks.update({"a": 1440, "b": 1440, "c": 10080})
    s.rows["a"] = row()
    s.rows["b"] = row(повод={"изменён": "watched.yaml"}, пол_ч=1)
    s.rows["c"] = row(владелец="поводы", потолок_ч=166, повод={"перезагрузка": True})
    s.mark("a", 30)
    s.mark("b", 0.5)
    s.mark("c", 1)
    s.run_done("b", 5, 4)
    s.file("watched.yaml", 0.5)
    rc, out, dec, rows, _ = s.tick()
    need(len(rows) == 3 and set(dec) == {"a", "b", "c"},
         f"решений {len(rows)} по {sorted(dec)}, ждали по одному на a, b, c")
    for ident, data in dec.items():
        missing = [f for f in DECISION_FIELDS if f not in data]
        need(not missing, f"{ident}: в решении нет полей {missing}")
        need(data["решение"] in DECISIONS, f"{ident}: решение «{data['решение']}» вне {sorted(DECISIONS)}")
        need(isinstance(data["почему"], str) and data["почему"].strip(), f"{ident}: пустое «почему»")
        need(data["владелец"] == s.rows[ident]["владелец"], f"{ident}: владелец «{data['владелец']}»")
        need(ident in out, f"{ident}: строки решения нет в stdout")


def p15_clock():
    s = Stand("p15")
    s.marks["a"] = 1440
    s.rows["a"] = row()
    s.mark("a", 0)
    rc, out, dec, _, _ = s.tick(at=s.now + 1 * HOUR)
    decided(dec, "a", "отложен", "", out)
    rc, out, dec, _, _ = s.tick(at=s.now + 25 * HOUR)
    decided(dec, "a", "пошёл_бы", "потолок", out)


def p16_heartbeat():
    s = Stand("p16")
    s.marks["a"] = 1440
    s.rows["a"] = row()
    s.mark("a", 1)
    started = time.time()
    rc, out, _, _, _ = s.tick()
    mark = s.hb / "trigger-runner"
    need(rc == 0, f"тик rc {rc}; вывод: {out[-400:]!r}")
    need(mark.exists() and mark.stat().st_mtime >= started - 1, "метки trigger-runner в HEARTBEAT_DIR нет или она старая")


def p17_shadow():
    s = Stand("p17")
    s.marks.update({"unit": 1440, "bg": 1440, "sched": 1440})
    s.rows["unit"] = row(владелец="поводы", запуск="юнит")
    s.rows["bg"] = row(владелец="поводы", запуск="фон")
    s.rows["sched"] = row()
    for ident in s.rows:
        s.mark(ident, 30)
    rc, out, dec, _, _ = s.tick()
    decided(dec, "unit", "отложен", "запуск не включён", out)
    decided(dec, "bg", "отложен", "запуск не включён", out)
    decided(dec, "sched", "пошёл_бы", "потолок", out)
    calls = s.calls.read_text(encoding="utf-8").splitlines()
    launches = [c for c in calls if not c.startswith("systemctl is-active")]
    need(not launches, f"тень звала запуск: {launches}")
    tickets = s.trigger_state / "tickets"
    need(not (tickets.exists() and any(tickets.iterdir())), "тень выписала билет запуска")


def p18_owned():
    s = Stand("p18live")
    rc, out, _, _, _ = s.tick(library=LIVE_LIBRARY, conf=LIVE_CONF, state_door=False)
    owned = s.log / "trigger-runner" / "owned"
    need(owned.exists(), f"после тика по живой таблице нет {owned}; rc {rc}; вывод: {out[-300:]!r}")
    need(not owned.read_text(encoding="utf-8").split(), f"owned живой таблицы не пуст: {owned.read_text()!r}")
    s = Stand("p18")
    s.marks.update({"mine": 1440, "doubled": 1440, "sched": 1440})
    s.rows["mine"] = row(владелец="поводы")
    s.rows["doubled"] = row(владелец="поводы", дубль=True)
    s.rows["sched"] = row()
    for ident in s.rows:
        s.mark(ident, 1)
    s.tick()
    owned = s.trigger_state / "owned"
    need(owned.exists(), f"нет {owned} (дверь TRIGGER_STATE_DIR)")
    got = owned.read_text(encoding="utf-8").split()
    need(got == ["mine"], f"owned = {got}, ждали ['mine'] (без «дубль: да» и без «расписание»)")


def check_stand(name: str, rows: dict, marks: dict, margins: dict, conf_text: str | None = None):
    s = Stand(name)
    s.rows.update(rows)
    s.marks.update(marks)
    s.margins.update(margins)
    if conf_text is not None:
        s.conf.write_text(conf_text, encoding="utf-8")
    rc, out, _, _, _ = s.tick(args=("--проверить",))
    return rc, out


def last_line(out: str) -> str:
    lines = [line for line in out.splitlines() if line.strip()]
    return lines[-1] if lines else ""


def p19_invariant():
    s = Stand("p19live")
    rc, out, _, _, _ = s.tick(args=("--проверить",), library=LIVE_LIBRARY, conf=LIVE_CONF)
    need(rc == 0 and last_line(out) == "поводы: инвариант сроков — строк 16, нарушений 0",
         f"живая таблица: rc {rc}, последняя строка «{last_line(out)}»")
    gates = row(запуск="юнит", предел_мин="NIGHTLY_GATES_MAX_MIN")
    rc, out = check_stand("p19a", {"backup": row(потолок_ч=24), "nightly-gates": gates},
                          {"backup": 1440, "nightly-gates": 1440}, {"backup": 1})
    named_gates = [line for line in out.splitlines() if "nightly-gates" in line and ">" in line]
    need(rc == 1 and "backup" in out and not named_gates
         and last_line(out) == "поводы: инвариант сроков — строк 2, нарушений 1",
         f"backup 24 ч при 1440×1: rc {rc}, вывод «{out.strip()[-300:]}»")
    # Граница: 23 ч + 59 + тик 1 = 1440 — законно; 23 ч + 60 + 1 = 1441 — нет. Ловит и «без тика», и «<» вместо «≤».
    rc, out = check_stand("p19b", {"backup": row(потолок_ч=23, предел_мин=59)}, {"backup": 1440}, {"backup": 1})
    need(rc == 0, f"ровно на границе (1440 ≤ 1440): rc {rc}, вывод «{out.strip()[-200:]}»")
    rc, out = check_stand("p19c", {"backup": row(потолок_ч=23, предел_мин=60)}, {"backup": 1440}, {"backup": 1})
    need(rc == 1 and "backup" in out, f"на минуту за границей (1441 > 1440): rc {rc}")
    rc, out = check_stand("p19d", {"без-метки": row(потолок_ч=1)}, {}, {})
    need(rc == 1 and "без-метки" in out, f"строка без периода метки: rc {rc}, вывод «{out.strip()[-200:]}»")
    rc, out = check_stand("p19e", {"nightly-gates": gates}, {"nightly-gates": 1440}, {},
                          conf_text="NIGHTLY_GATES_MAX_MIN=1500\n")
    need(rc == 1 and "nightly-gates" in out, f"предел из ключа HARNESS_CONF 1500 (2941 > 2880): rc {rc}")


def p20_carriers():
    library = yaml.safe_load(LIVE_LIBRARY.read_text(encoding="utf-8")) or {}
    marks = library.get("метки") or {}
    need(marks, "в живой библиотеке нет раздела «метки»")
    need(marks.get("trigger-runner") == 2, f"метки.trigger-runner = {marks.get('trigger-runner')!r}, ждали 2")
    need(marks.get("restore-probe") == 10140, f"метки.restore-probe = {marks.get('restore-probe')!r}, ждали 10140")
    raw = config.из_файла(str(LIVE_CONF)).get("HEARTBEAT_PERIODS", "")
    periods = dict(item.split(":", 1) for item in raw.split() if ":" in item)
    need(periods, "HEARTBEAT_PERIODS образца harness.conf пуст или не разобран")
    # Срок trigger-runner в образце был бы ложной тревогой: задание выключено пустым
    # TRIGGER_RUNNER_ON (если_задан, Р25), и сверка по образцу краснела «в реестре нет».
    need(periods.get("trigger-runner") is None,
         f"HEARTBEAT_PERIODS образца: trigger-runner={periods.get('trigger-runner')}, ждали отсутствия — "
         "срок ставит установка, когда задан TRIGGER_RUNNER_ON")
    need(periods.get("restore-probe") == "10140",
         f"HEARTBEAT_PERIODS: restore-probe={periods.get('restore-probe')}, ждали 10140")
    passports = (yaml.safe_load((ROOT / "harness/config/mechanisms.yaml").read_text(encoding="utf-8")) or {}).get("механизмы") or []
    need(passports, "mechanisms.yaml: список механизмов пуст")
    silence = [m.get("молчание_считать_поломкой") for p in passports if p.get("файл") == "scripts/restore-probe.sh"
               for m in ((p.get("повод") or {}).get("метки") or []) if m.get("имя") == "restore-probe"]
    need(silence == [10140], f"mechanisms.yaml restore-probe молчание = {silence}, ждали [10140]")
    jobs_doc = yaml.safe_load((ROOT / "harness/config/system-jobs.yaml").read_text(encoding="utf-8")) or {}
    jobs = [j for j in jobs_doc.get("задания") or [] if j.get("имя") == "trigger-runner"]
    need(len(jobs) == 1 and jobs[0].get("расписание") == "* * * * *",
         f"system-jobs.yaml задание trigger-runner: {jobs}")
    job_marks = jobs_doc.get("метки") or {}
    need(job_marks.get("trigger-runner") == 2 and job_marks.get("restore-probe") == 10140,
         f"system-jobs.yaml метки: trigger-runner={job_marks.get('trigger-runner')}, restore-probe={job_marks.get('restore-probe')}")


FILLER_LINE_BYTES = 260


def filler(path: Path, megabytes: float, start: float, end: float) -> None:
    """Законченные прогоны чужого id ровным шагом от start до end, общим объёмом megabytes."""
    count = int(megabytes * 1048576 / FILLER_LINE_BYTES)
    step = (end - start) / count
    rows = []
    for i in range(count):
        rows.append(json.dumps({"v": 1, "ts": iso(start + step * i), "src": "scripts/run-background.sh",
                                "event": "process.end", "outcome": "ok", "task": "-", "task_from": "env",
                                "session": None, "data": {"id": "filler", "pid": 90000 + i % 1000, "rc": 0,
                                                          "с": 1, "cpu_с": 0.1, "хвост": "x" * 60}},
                               ensure_ascii=False))
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("\n".join(rows) + "\n")


def long_run_stand(name: str) -> Stand:
    """nightly-mutations идёт (живой pid), предел — ключ NIGHTLY_MUTATIONS_MAX_MIN=2580 (43 ч)."""
    s = Stand(name)
    s.marks.update({"nightly-gates": 1440, "nightly-mutations": 5760})
    s.rows["nightly-gates"] = row(запуск="юнит", предел_мин="NIGHTLY_GATES_MAX_MIN",
                                  несовместимо_с=["nightly-mutations"])
    s.rows["nightly-mutations"] = row(запуск="юнит", потолок_ч=148, предел_мин="NIGHTLY_MUTATIONS_MAX_MIN")
    s.mark("nightly-gates", 30)
    s.mark("nightly-mutations", 1)
    return s


def judged_long_run(s: Stand, child, at: float) -> None:
    try:
        rc, out, dec, _, _ = s.tick(at=at)
    finally:
        child.kill()
        child.wait()
    decided(dec, "nightly-mutations", "отложен", "идёт", out)
    decided(dec, "nightly-gates", "отложен", "несовместимо nightly-mutations", out)


def p21_window_by_time():
    # Прогон начат 41 ч назад по часам тика, за ним 7 МБ журнала: байтовое окно 6 МБ его теряет,
    # окно по времени (самый долгий предел таблицы, 43 ч) — нет.
    s = long_run_stand("p21")
    child = live_child()
    s.run_open("nightly-mutations", child.pid)
    s.now = int(time.time())
    filler(s.log / "process-runs.jsonl", 7, s.now, s.now + 41 * HOUR)
    judged_long_run(s, child, s.now + 41 * HOUR)


def p22_window_rotated():
    # Ротация process-dispatcher'ом: начало прогона — в process-runs.jsonl.1, живой файл моложе.
    s = long_run_stand("p22")
    child = live_child()
    s.run_open("nightly-mutations", child.pid)
    s.now = int(time.time())
    filler(s.log / "process-runs.jsonl", 1, s.now, s.now + 10 * HOUR)
    (s.log / "process-runs.jsonl").rename(s.log / "process-runs.jsonl.1")
    filler(s.log / "process-runs.jsonl", 1, s.now + 10 * HOUR, s.now + 20 * HOUR)
    judged_long_run(s, child, s.now + 20 * HOUR)


def p23_flags_are_bool():
    # «нет» — непустая строка: по истинности она «да». Флаг не bool — ошибка строки, и в owned он не идёт:
    # cron остаётся живым путём, а не гаснет молча.
    s = Stand("p23")
    s.marks.update({"r": 10080, "d": 1440, "z": 1440})
    s.rows["r"] = row(потолок_ч=166, повод={"перезагрузка": "нет"})
    s.rows["d"] = row(владелец="поводы", дубль="нет")
    # 0 ложен по истинности, но не false: «not дубль» взял бы строку в owned.
    s.rows["z"] = row(владелец="поводы", дубль=0)
    for ident, age in (("r", 5), ("d", 1), ("z", 1)):
        s.mark(ident, age)
    s.uptime.write_text(f"{1 * HOUR:.2f} 1.00\n", encoding="utf-8")
    rc, out, dec, _, _ = s.tick()
    decided(dec, "r", "ошибка", "перезагрузка", out)
    decided(dec, "d", "ошибка", "дубль", out)
    decided(dec, "z", "ошибка", "дубль", out)
    owned = s.trigger_state / "owned"
    got = owned.read_text(encoding="utf-8").split() if owned.exists() else None
    need(got == [], f"owned = {got}: строка с «дубль» не true/false не должна гасить cron")


def p24_window_covers_trigger_ceiling():
    # Повод по прогону судит конец прогона, пока не наступил потолок: прогон кончился 20 ч назад,
    # за ним 2 МБ журнала, предел строки 5 мин. Окно «по пределу» (час) прогон потеряло бы.
    s = Stand("p24")
    s.marks["a"] = 1440
    s.rows["a"] = row(повод={"изменён": "watched.yaml"})
    s.mark("a", 20)
    s.run_done("a", 20.1, 20)
    s.file("watched.yaml", 10)
    filler(s.log / "process-runs.jsonl", 2, s.now - 19 * HOUR, s.now)
    rc, out, dec, _, _ = s.tick()
    decided(dec, "a", "пошёл_бы", "изменён watched.yaml: после", out)


def p25_switch_off():
    # До слияния trigger-runner.py нет в master: строка крона отдавала бы rc 127 каждую минуту.
    # Выключатель — данные: `если_задан: TRIGGER_RUNNER_ON`, ключ пуст в образце; судья
    # библиотеки при пустом ключе отсутствие строки крона считает законным, при «1» — нет.
    # Дверь TRIGGER_PROBE_ROOT — дерево с мутированными данными.
    root = Path(os.environ.get("TRIGGER_PROBE_ROOT") or ROOT)
    config_dir = root / "harness" / "config"
    record = ((yaml.safe_load((config_dir / "process-library.yaml").read_text(encoding="utf-8")) or {})
              .get("процессы") or {}).get("trigger-runner") or {}
    need(record.get("если_задан") == "TRIGGER_RUNNER_ON",
         f"process-library.yaml trigger-runner: если_задан = {record.get('если_задан')!r}")
    jobs = [j for j in (yaml.safe_load((config_dir / "system-jobs.yaml").read_text(encoding="utf-8")) or {})
            .get("задания") or [] if j.get("имя") == "trigger-runner"]
    need([j.get("если_задан") for j in jobs] == ["TRIGGER_RUNNER_ON"], f"system-jobs.yaml trigger-runner: {jobs}")
    sample = config.из_файла(str(config_dir / "harness.conf"))
    need(sample.get("TRIGGER_RUNNER_ON") == "", f"образец harness.conf: TRIGGER_RUNNER_ON = {sample.get('TRIGGER_RUNNER_ON')!r}")
    s = Stand("p25")
    empty = s.root / "empty.list"
    empty.write_text("", encoding="utf-8")
    for value, wanted in (("", 0), ("1", 1)):
        live = s.root / f"live-{value or 'off'}.conf"
        live.write_text(f'TRIGGER_RUNNER_ON="{value}"\n', encoding="utf-8")
        done = subprocess.run([sys.executable, str(ROOT / "scripts" / "check-process-library.py"), "--root", str(root),
                               "--project-dir", str(root), "--crontab", str(empty), "--units", str(empty)],
                              env=dict(s.env(), HARNESS_CONF=str(live)), capture_output=True, text=True, timeout=120)
        hits = [line for line in (done.stdout + done.stderr).splitlines()
                if "мёртвая запись: trigger-runner :: crontab" in line]
        need(len(hits) == wanted, f"TRIGGER_RUNNER_ON={value!r}: «trigger-runner :: crontab» {len(hits)}, ждали {wanted}; "
                                  f"rc {done.returncode}, хвост {(done.stdout + done.stderr)[-200:]!r}")


PATHS = [
    ("Р1 живая таблица: 16 строк, владелец «расписание», потолок_ч", p01_live_table),
    ("Р2 пол: конец 1 ч назад, пол 8 ч, повод есть → отложен: пол", p02_floor),
    ("Р3 пол от конца: старт 10 ч, конец 1 ч назад → отложен", p03_floor_from_end),
    ("Р4 идёт: start без end, pid живой → отложен: идёт", p04_running),
    ("Р5 потолок: метка старше потолка → пошёл бы: потолок; поле «метка»", p05_ceiling),
    ("Р6 слияния: 12 после начала прогона → пошёл бы, 11 → отложен", p06_merges),
    ("Р7 слияния после красного прогона: счёт от его начала, не «с зелёного»", p07_merges_after_red),
    ("Р8 изменён: mtime после конца → пошёл бы, раньше → отложен; id с кириллицей", p08_changed),
    ("Р9 перезагрузка: uptime меньше возраста метки → пошёл бы", p09_reboot),
    ("Р10 несовместимо: nightly-mutations идёт → nightly-gates отложен", p10_exclusive_running),
    ("Р11 apt-daily-upgrade active → отложен: несовместимо", p11_exclusive_apt),
    ("Р12 кривое мерило → ошибка, остальные строки судятся, rc 0", p12_broken_row),
    ("Р13 мерило висит: предел 2 с → ошибка, тик < 10 с", p13_measure_timeout),
    ("Р14 журнал решений: поля механизм, повод, мерило, решение, почему, владелец", p14_journal_fields),
    ("Р15 --на: одни данные, два времени → два решения", p15_clock),
    ("Р16 метка trigger-runner в своём HEARTBEAT_DIR после rc 0", p16_heartbeat),
    ("Р17 тень: запуск не зван, «владелец: поводы» → запуск не включён", p17_shadow),
    ("Р18 owned: пуст для живой таблицы; поводы — в файле, дубль — нет", p18_owned),
    ("Р19 --проверить: живая rc 0; нарушение, граница, без метки, ключ предела", p19_invariant),
    ("Р20 носители: метки, HEARTBEAT_PERIODS, mechanisms.yaml, system-jobs.yaml", p20_carriers),
    ("Р21 окно по времени: прогон 41 ч назад за 7 МБ журнала — идёт, несовместимый отложен", p21_window_by_time),
    ("Р22 окно и ротация: начало прогона в process-runs.jsonl.1 — идёт", p22_window_rotated),
    ("Р23 флаги — bool: «нет» и 0 у перезагрузки и дубля — ошибка строки, owned пуст", p23_flags_are_bool),
    ("Р24 окно и повод по прогону: конец прогона 20 ч назад за 2 МБ журнала виден", p24_window_covers_trigger_ceiling),
    ("Р25 выключатель TRIGGER_RUNNER_ON: пуст — строки крона нет законно, «1» — мёртвая запись", p25_switch_off),
]


def main() -> int:
    print(f"исполнитель под пробой: {RUNNER}")
    failures = 0
    for title, probe in PATHS:
        try:
            probe()
            print(f"  ok    {title}")
        except Exception as exc:  # noqa: BLE001 — любой отказ пути — его провал, остальные пути идут
            failures += 1
            print(f"  ПРОВАЛ {title}: {exc}")
    shutil.rmtree(BASE, ignore_errors=True)
    print(f"ИСПОЛНИТЕЛЬ ПОВОДОВ: путей {len(PATHS)}, неудач {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
