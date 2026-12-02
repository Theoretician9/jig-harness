#!/usr/bin/env python3
"""Проба выключателя и включателя харнеса.

Слово владельца 07.11.2026: «выключатель харнеса, который полностью останавливает
вообще все процессы целиком и отключает сессию. А также включатель … через меню
чтоб работал. Единственное что должно оставаться после выключения это в меню пункт
включение»; «не тронув ничего что рядом». Спека — в каталоге задачи выключателя
(.tasks/…/спека.md: §3 устройство, §4 контракт, §5 пробы).

Стенд — свой временный каталог. В нём свой проект и соседний проект с тем же
началом пути (`<проект>2` — ловушка границы по префиксу), каталог юнитов, crontab,
tmux-сессии и таблица процессов. Каждая внешняя команда выключателя подменена
дверью (HARNESS_SWITCH_*) на заглушку стенда: заглушка пишет вызов в calls.log и
ведёт своё состояние в файлах стенда. Боевые systemctl, crontab, tmux и kill проба
не зовёт ни разу.

Прогон:
    python3 scripts/test_harness_switch.py [--скрипт <путь к harness-switch.py>]
Код возврата: 0 — все случаи прошли, 1 — есть упавший.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SWITCH = HERE / "harness-switch.py"
if "--скрипт" in sys.argv:
    SWITCH = Path(sys.argv[sys.argv.index("--скрипт") + 1]).resolve()
BOT_COMMANDS = HERE / "bot-commands.py"
RUN_BACKGROUND = HERE / "run-background.sh"
STATE_NAME = "harness-off.json"

cases = 0
failed = 0


def verdict(ok: bool, text: str) -> None:
    global cases, failed
    cases += 1
    if not ok:
        failed += 1
    print(("  ок    " if ok else "  ПЛОХО ") + text)


# ── заглушки внешних команд ────────────────────────────────────────────────
# Одна программа на все двери: имя двери — первый довод. Состояние — JSON-файлы
# стенда, вызовы — строки calls.log «<дверь> <доводы…>».
STUB = textwrap.dedent(r'''
    #!/usr/bin/env python3
    import json, os, sys
    from pathlib import Path
    T = Path(os.environ["SWITCH_STAND"])
    door, args = sys.argv[1], sys.argv[2:]
    with open(T / "calls.log", "a", encoding="utf-8") as log:
        log.write(" ".join([door] + args) + "\n")

    def load(name):
        return json.loads((T / name).read_text(encoding="utf-8"))

    def save(name, data):
        (T / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def target(sessions, raw):
        # Как настоящий tmux: «=имя» — точное; без «=» — точное, иначе по началу имени.
        if raw.startswith("="):
            return raw[1:] if raw[1:] in sessions else None
        if raw in sessions:
            return raw
        hits = sorted(s for s in sessions if s.startswith(raw))
        return hits[0] if hits else None

    if door in ("systemctl", "systemctl-query"):
        units = load("units-state.json")
        verb = args[0] if args else ""
        unit = args[-1] if args else ""
        if verb == "is-active":
            state = units.get(unit, "inactive")
            print(state)
            sys.exit(0 if state == "active" else 3)
        if verb == "show":
            print(load("mainpid.json").get(unit, 0))
            sys.exit(0)
        if verb in ("stop", "start"):
            if unit not in units:
                sys.exit(5)
            fails = (T / "fail-start").read_text().split() if (T / "fail-start").exists() else []
            if verb == "start" and unit in fails:
                sys.exit(1)
            was = units[unit]
            units[unit] = "active" if verb == "start" else "inactive"
            save("units-state.json", units)
            if unit == "harness-agent.service":
                sessions = load("tmux.json")
                if verb == "stop":
                    if was == "active":                  # ExecStop идёт только у живого юнита
                        sessions.pop("agent", None)
                elif not (T / "no-session").exists():
                    sessions["agent"] = os.environ["SWITCH_PROJECT"]
                save("tmux.json", sessions)
            sys.exit(0)
        sys.exit(1)

    if door == "crontab":
        if args == ["-l"]:
            sys.stdout.write((T / "crontab").read_text(encoding="utf-8"))
        sys.exit(0)

    if door == "tmux":
        sessions = load("tmux.json")
        verb = args[0] if args else ""
        if verb in ("list-sessions", "list-panes") and "-F" in args:
            # Одна панель на сессию; pane_pid — из tmux-pids.json (нет — 0).
            fmt = args[args.index("-F") + 1]
            pids = load("tmux-pids.json") if (T / "tmux-pids.json").exists() else {}
            if not sessions:
                print("no server running", file=sys.stderr)
                sys.exit(1)
            for name, path in sessions.items():
                print(fmt.replace("#{session_name}", name).replace("#{pane_current_path}", path)
                         .replace("#{session_path}", path).replace("#{pane_pid}", str(pids.get(name, 0))))
            sys.exit(0)
        if verb == "list-sessions":
            for name in sessions:
                print(name)
            sys.exit(0)
        raw = args[args.index("-t") + 1] if "-t" in args else ""
        name = target(sessions, raw)
        if name is None:
            sys.exit(1)
        if verb == "has-session":
            sys.exit(0)
        if verb == "display-message":
            print(sessions[name])
            sys.exit(0)
        if verb == "kill-session":
            sessions.pop(name)
            save("tmux.json", sessions)
            sys.exit(0)
        sys.exit(1)

    if door == "kill":
        sig, pid = args[0], args[-1]
        stubborn = (T / "stubborn").read_text().split() if (T / "stubborn").exists() else []
        if sig == "-KILL" or pid not in stubborn:
            rows = [r for r in (T / "procs.tsv").read_text(encoding="utf-8").splitlines()
                    if r.split("\t")[0] != pid]
            (T / "procs.tsv").write_text("".join(r + "\n" for r in rows), encoding="utf-8")
        sys.exit(0)

    if door == "procs":
        sys.stdout.write((T / "procs.tsv").read_text(encoding="utf-8"))
        if (T / "self-rows").exists():
            # Сам выключатель (наш родитель) и его родитель — с cwd в проекте: так
            # выглядит вызов из диспетчера, и щадить их обязан сам выключатель.
            me = os.getppid()
            up = int(Path(f"/proc/{me}/stat").read_text().rsplit(")", 1)[1].split()[1])
            P = os.environ["SWITCH_PROJECT"]
            (T / "self-pids").write_text(f"{me} {up}", encoding="utf-8")
            sys.stdout.write(f"{me}\t{up}\t-\t{P}\tpython3 {P}/scripts/harness-switch.py --выключить\n"
                             f"{up}\t1\t-\t{P}\tbash {P}/scripts/tg-dispatcher.sh\n")
        sys.exit(0)

    if door == "menu":
        seen = "off" if (Path(os.environ["HARNESS_SWITCH_STATE_DIR"]) / "harness-off.json").exists() else "on"
        with open(T / "calls.log", "a", encoding="utf-8") as log:
            log.write(f"menu-state {seen}\n")
        sys.exit(0)
    sys.exit(9)
''').lstrip()


OWN_UNITS_ACTIVE = ["harness-agent.service", "harness-panel.service",
                    "harness-sentinel.timer", "harness-checks-stream.timer"]
OWN_UNITS_INACTIVE = ["harness-sentinel.service", "harness-checks-stream.service"]
OWN_UNITS = OWN_UNITS_ACTIVE + OWN_UNITS_INACTIVE
KEPT_UNITS = ["harness-dispatcher.service", "harness-firewall.service"]
NEIGHBOUR_UNITS = ["harness2-agent.service", "harness2-sentinel.service",
                   "harness2-sentinel.timer", "mail-sink.service", "nginx.service"]
OWN_PIDS = ["101", "102", "104", "105"]
NEIGHBOUR_PIDS = ["103", "201", "202", "203"]   # 103 — главный процесс диспетчера
OWN_CRON = ["session-warden", "backup"]


class Stand:
    """Свой проект P, сосед P2 = P + «2», заглушки на каждой двери."""

    def __init__(self, own: bool = True):
        self.tmp = tempfile.TemporaryDirectory(prefix="proba-harness-switch-")
        self.t = Path(self.tmp.name)
        self.p = self.t / "proj"
        self.p2 = Path(str(self.p) + "2")
        for d in (self.p, self.p2, self.t / "units", self.t / "state", self.t / "home",
                  self.t / "log", self.t / "bin"):
            d.mkdir(parents=True, exist_ok=True)
        stub = self.t / "bin" / "stub.py"
        stub.write_text(STUB, encoding="utf-8")
        stub.chmod(0o755)
        self.stub = stub
        self._units(own)
        self._cron(own)
        self._tmux()
        self._procs(own)
        (self.t / "calls.log").write_text("", encoding="utf-8")
        (self.t / "stubborn").write_text("102\n", encoding="utf-8")   # TERM не берёт
        (self.t / "install.conf").write_text(
            f'PROJECT_NAME="stand"\nPROJECT_DIR="{self.p}"\nAGENT_USER="agent"\n', encoding="utf-8")
        (self.t / "harness.conf").write_text(
            'TMUX_SESSION="agent"\n'
            f'SWITCH_KEEP_UNITS="{" ".join(KEPT_UNITS)}"\n'
            'SWITCH_GRACE_S=0\nSWITCH_SESSION_WAIT_S=2\nBACKGROUND_PROCESSES=on\n'
            f'PANEL_STATE_DIR="{self.t / "state"}"\nLOG_DIR="{self.t / "log"}"\n',
            encoding="utf-8")

    def _unit(self, name: str, body: str) -> None:
        (self.t / "units" / name).write_text(textwrap.dedent(body).lstrip(), encoding="utf-8")

    def _units(self, own: bool) -> None:
        p, p2 = self.p, self.p2
        states, mainpid = {}, {}
        if own:
            self._unit("harness-agent.service", f"""
                [Service]
                Type=forking
                WorkingDirectory={p}
                ExecStart={p}/scripts/start-agent.sh
                ExecStop=/usr/bin/tmux kill-session -t agent
                """)
            self._unit("harness-panel.service", f"""
                [Service]
                WorkingDirectory={p}
                ExecStart=/usr/bin/python3 {p}/harness/panel/server.py --порт 8787
                """)
            self._unit("harness-dispatcher.service", f"""
                [Service]
                ExecStart={p}/scripts/tg-dispatcher.sh
                """)
            self._unit("harness-firewall.service", f"""
                [Service]
                Type=oneshot
                RemainAfterExit=yes
                ExecStart={p}/scripts/firewall-docker-ports.sh
                """)
            self._unit("harness-sentinel.service", f"""
                [Service]
                Type=oneshot
                ExecStart={p}/scripts/run-background.sh sentinel -- {p}/harness/demons/sentinel.sh
                """)
            self._unit("harness-sentinel.timer", """
                [Timer]
                OnCalendar=*:0/5
                """)
            self._unit("harness-checks-stream.service", f"""
                [Service]
                Type=oneshot
                ExecStart={p}/scripts/run-background.sh checks-stream -- {p}/harness/demons/checks-stream.sh
                """)
            self._unit("harness-checks-stream.timer", """
                [Timer]
                OnCalendar=*:0/20
                Unit=harness-checks-stream.service
                """)
            states.update({u: "active" for u in OWN_UNITS_ACTIVE + KEPT_UNITS})
            states.update({u: "inactive" for u in OWN_UNITS_INACTIVE})
            mainpid["harness-dispatcher.service"] = 103
        self._unit("harness2-agent.service", f"""
            [Service]
            WorkingDirectory={p2}
            ExecStart={p2}/scripts/start-agent.sh
            """)
        self._unit("harness2-sentinel.service", f"""
            [Service]
            ExecStart={p2}/scripts/run-background.sh sentinel -- {p2}/harness/demons/sentinel.sh
            """)
        self._unit("harness2-sentinel.timer", """
            [Timer]
            OnCalendar=*:0/5
            """)
        self._unit("mail-sink.service", """
            [Service]
            ExecStart=/usr/bin/python3 /srv/mail-sink/mail_sink.py
            """)
        self._unit("nginx.service", """
            [Service]
            ExecStart=/usr/sbin/nginx
            """)
        states.update({u: "active" for u in NEIGHBOUR_UNITS})
        self.save("units-state.json", states)
        self.save("mainpid.json", mainpid)

    def _cron(self, own: bool) -> None:
        p, p2 = self.p, self.p2
        lines = ["# расписание стенда"]
        if own:
            lines += [f"*/10 * * * * {p}/scripts/run-background.sh session-warden -- "
                      f"{p}/harness/demons/session-warden.sh >>/tmp/x.log 2>&1",
                      f"0 4 * * * {p}/scripts/run-background.sh backup -- "
                      f"{p}/harness/demons/backup.sh >>/tmp/x.log 2>&1"]
        lines += [f"*/10 * * * * {p2}/scripts/run-background.sh session-warden -- "
                  f"{p2}/harness/demons/session-warden.sh",
                  "0 3 * * * /usr/bin/certbot renew"]
        (self.t / "crontab").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def _tmux(self) -> None:
        # Сосед под другим uid держит свой сервер tmux — нашей двери он не виден.
        # Сосед на НАШЕМ сервере — отказ кодом 6 (спека §2.1), его судит Ф0-6.
        self.save("tmux.json", {"agent": str(self.p)})

    def _procs(self, own: bool) -> None:
        p, p2 = self.p, self.p2
        rows = []
        if own:
            rows += [
                f"101\t1\tcron.service\t{p}\tbash {p}/scripts/run-background.sh session-warden -- x",
                f"102\t50\tharness-agent.service\t{p}/.claude/worktrees/w1\tpython3 {p}/scripts/test_x.py",
                f"103\t1\tharness-dispatcher.service\t{p}\tbash {p}/scripts/tg-dispatcher.sh",
                f"104\t103\tharness-dispatcher.service\t{p}\tpython3 {p}/scripts/map-from-message.py --сообщение x",
                f"105\t1\trun-u1.service\t/\t/usr/bin/bash {p}/scripts/mutation-probe.sh --механизм y",
            ]
        rows += [
            f"201\t1\tcron.service\t{p2}\tbash {p2}/scripts/run-background.sh session-warden -- x",
            "202\t1\tnginx.service\t/\t/usr/sbin/nginx",
            f"203\t1\tharness2-agent.service\t{p2}\tclaude --dangerously-skip-permissions",
        ]
        (self.t / "procs.tsv").write_text("".join(r + "\n" for r in rows), encoding="utf-8")

    def save(self, name: str, data) -> None:
        (self.t / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def load(self, name: str):
        return json.loads((self.t / name).read_text(encoding="utf-8"))

    def env(self) -> dict:
        s = str(self.stub)
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("HARNESS_", "PROJECT_", "TMUX")) and k not in ("LOG_DIR", "INSTALL_CONF")}
        env.update({
            "SWITCH_STAND": str(self.t), "SWITCH_PROJECT": str(self.p),
            "HARNESS_HOME": str(self.t / "home"),
            "HARNESS_INSTALL_CONF": str(self.t / "install.conf"),
            "HARNESS_CONF": str(self.t / "harness.conf"),
            "HARNESS_SWITCH_STATE_DIR": str(self.t / "state"),
            "HARNESS_SWITCH_UNIT_DIR": str(self.t / "units"),
            "HARNESS_SWITCH_SYSTEMCTL": f"{s} systemctl",
            "HARNESS_SWITCH_SYSTEMCTL_QUERY": f"{s} systemctl-query",
            "HARNESS_SWITCH_CRONTAB": f"{s} crontab",
            "HARNESS_SWITCH_TMUX": f"{s} tmux",
            "HARNESS_SWITCH_KILL": f"{s} kill",
            "HARNESS_SWITCH_PROCS": f"{s} procs",
            "HARNESS_SWITCH_MENU": f"{s} menu",
            "HARNESS_SWITCH_GRACE_S": "0",
            "HARNESS_SWITCH_SESSION_WAIT_S": "2",
            "LOG_DIR": str(self.t / "log"),
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        return env

    def switch(self, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
        if not SWITCH.exists():
            return subprocess.CompletedProcess([str(SWITCH)], 127, "",
                                               f"нет {SWITCH.relative_to(HERE.parent) if SWITCH.is_relative_to(HERE.parent) else SWITCH}")
        return subprocess.run([sys.executable, str(SWITCH), *args], env=env or self.env(),
                              capture_output=True, text=True, timeout=60)

    def calls(self) -> list[str]:
        return (self.t / "calls.log").read_text(encoding="utf-8").splitlines()

    def state_file(self) -> Path:
        return self.t / "state" / STATE_NAME

    def close(self) -> None:
        self.tmp.cleanup()


def why(r: subprocess.CompletedProcess) -> str:
    """Короткая причина для строки ПЛОХО: код и последняя строка вывода."""
    tail = (r.stderr or r.stdout or "").strip().splitlines()
    return f"код {r.returncode}, «{tail[-1] if tail else ''}»"


def stops(calls: list[str]) -> list[str]:
    return [c.split()[-1] for c in calls if c.startswith("systemctl stop ")]


def starts(calls: list[str]) -> list[str]:
    return [c.split()[-1] for c in calls if c.startswith("systemctl start ")]


def signalled(calls: list[str]) -> set[str]:
    return {c.split()[-1] for c in calls if c.startswith("kill ")}


# ── случаи ─────────────────────────────────────────────────────────────────
def case_list(st: Stand) -> None:
    print("— П1. разбор своего: --список")
    r = st.switch("--список")
    out = r.stdout.splitlines()
    units = {l.split()[1] for l in out if l.startswith("юнит ")}
    kept = {l.split()[1] for l in out if l.startswith("оставлен ")}
    cron = {l.split()[1] for l in out if l.startswith("cron ")}
    sessions = {l.split()[1] for l in out if l.startswith("сессия ")}
    pids = {l.split()[1] for l in out if l.startswith("процесс ")}
    verdict(r.returncode == 0 and bool(units), f"--список отвечает и находит юниты ({why(r)})")
    verdict(units == set(OWN_UNITS),
            f"свои юниты поимённо: ждали {sorted(OWN_UNITS)}, вышло {sorted(units)}")
    verdict(kept == set(KEPT_UNITS), f"оставляемые — диспетчер и firewall: вышло {sorted(kept)}")
    verdict(cron == set(OWN_CRON), f"свои строки cron по id: ждали {OWN_CRON}, вышло {sorted(cron)}")
    verdict(sessions == {"agent"}, f"своя сессия одна — agent: вышло {sorted(sessions)}")
    verdict(pids == set(OWN_PIDS),
            f"свои процессы {OWN_PIDS} (главный процесс диспетчера 103 — нет): вышло {sorted(pids)}")
    verdict(any(l.startswith("итого:") for l in out), "последняя строка — «итого: …»")


def case_empty() -> None:
    print("— П2. пустой разбор — провал, а не «нечего гасить»")
    st = Stand(own=False)
    try:
        r = st.switch("--выключить")
        verdict(r.returncode == 4, f"своих нет — код 4 ({why(r)})")
        verdict(not stops(st.calls()), "ни одного systemctl stop")
        verdict(not st.state_file().exists(), "файл состояния не записан")
    finally:
        st.close()


def case_off(st: Stand) -> None:
    print("— П3. выключить: всё своё встаёт")
    r = st.switch("--выключить", "--кто", "владелец")
    verdict(r.returncode == 0, f"--выключить — код 0 ({why(r)})")
    verdict(st.state_file().exists(), f"файл состояния {STATE_NAME} записан")
    try:
        rec = json.loads(st.state_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rec = {}
    verdict(rec.get("состояние") == "выключен", f"в файле «состояние: выключен»: {rec.get('состояние')!r}")
    verdict(rec.get("кто") == "владелец", f"подпись «владелец» по --кто: {rec.get('кто')!r}")
    verdict(set(rec.get("было_активно") or []) == set(OWN_UNITS_ACTIVE),
            f"было_активно — ровно свои активные: {sorted(rec.get('было_активно') or [])}")
    calls = st.calls()
    stopped = set(stops(calls))
    verdict(set(OWN_UNITS_ACTIVE) <= stopped, f"каждый свой активный юнит получил stop: {sorted(stopped)}")
    units = st.load("units-state.json")
    verdict(all(units[u] == "inactive" for u in OWN_UNITS),
            "все свои юниты inactive: " + ", ".join(u for u in OWN_UNITS if units[u] != "inactive"))
    verdict("agent" not in st.load("tmux.json"), "своя сессия agent закрыта")
    sig = signalled(calls)
    verdict(set(OWN_PIDS) <= sig, f"свои процессы получили сигнал: {sorted(sig)}")
    alive = {row.split("\t")[0] for row in (st.t / "procs.tsv").read_text().splitlines()}
    verdict("102" not in alive, "упрямый 102 (TERM не взял) добит KILL")
    verdict("menu-state off" in calls, "меню поставлено, когда файл уже лежал (выключенное меню)")


def case_neighbours(st: Stand) -> None:
    print("— П4. соседи не тронуты")
    calls = st.calls()
    # Без состоявшегося выключения «соседи целы» зелено даром: нечего было и трогать.
    verdict(st.state_file().exists() and bool(stops(calls)),
            "выключение состоялось — проверка соседей не пустая")
    touched = [c for c in calls if any(u in c for u in NEIGHBOUR_UNITS)
               and not c.startswith(("systemctl-query", "systemctl is-active"))]
    verdict(not touched, f"ни одного действия с юнитом соседа: {touched}")
    units = st.load("units-state.json")
    verdict(all(units[u] == "active" for u in NEIGHBOUR_UNITS), "юниты соседей active")
    verdict(not set(stops(calls)) & set(KEPT_UNITS), "диспетчер и firewall не остановлены")
    verdict(units["harness-dispatcher.service"] == "active", "диспетчер жив — меню слышит «включить»")
    sig = signalled(calls)
    verdict(not sig & set(NEIGHBOUR_PIDS), f"процессы соседей и главный процесс диспетчера без сигнала: {sorted(sig & set(NEIGHBOUR_PIDS))}")
    cron_calls = [c for c in calls if c.startswith("crontab")]
    verdict(all(c == "crontab -l" for c in cron_calls), f"crontab только читался: {cron_calls}")
    # Повтор и проверка пути прячут голое «-t agent» (своей сессии уже нет, а
    # agent2 отсеивает путь), поэтому форма цели судится по самому вызову.
    targets = [c.split()[c.split().index("-t") + 1] for c in calls if c.startswith("tmux ") and " -t " in c]
    verdict(bool(targets) and all(t == "=agent" for t in targets),
            f"tmux зовётся с точным именем «-t =agent»: {sorted(set(targets))}")


def case_foreign_session_same_name() -> None:
    print("— П4б (Ф0-6). сессия с тем же именем, но с путём соседа — отказ кодом 6")
    st = Stand()
    try:
        # Своей сессии нет (агент уже стоит), а на нашем сервере tmux чужая зовётся
        # так же. Спека §2.1: «тот же uid у соседа не поддерживается» — код 6.
        st.save("tmux.json", {"agent": str(st.p2)})
        units = st.load("units-state.json")
        units["harness-agent.service"] = "inactive"
        st.save("units-state.json", units)
        r = st.switch("--выключить")
        verdict(r.returncode == 6 and "agent" in r.stdout + r.stderr,
                f"чужая сессия на нашем сервере — код 6 и вывод её называет ({why(r)})")
        verdict(not stops(st.calls()) and not signalled(st.calls()) and not st.state_file().exists(),
                "отказ до действий: ни stop, ни kill, файл состояния не записан")
        verdict("agent" in st.load("tmux.json"),
                "чужая сессия «agent» с путём соседа жива: сессия судится по pane_current_path")
    finally:
        st.close()


def case_menu() -> None:
    print("— П5. меню по состоянию (настоящий bot-commands.py, настоящие данные)")
    # Свой стенд и файл состояния своей рукой: судится отбор меню, а не выключатель.
    st = Stand()
    try:
        menu_cases(st)
    finally:
        st.close()


def menu_cases(st: Stand) -> None:
    st.state_file().write_text(json.dumps({"состояние": "выключен", "кто": "смена", "ts": 1}),
                               encoding="utf-8")
    env = st.env()
    off = subprocess.run([sys.executable, str(BOT_COMMANDS), "--показать"], env=env,
                         capture_output=True, text=True, timeout=60)
    names_off = [l.split()[0] for l in off.stdout.splitlines() if l.startswith("/")]
    verdict(st.state_file().exists() and names_off == ["/harness_on"],
            f"выключен — в меню ровно /harness_on: вышло {names_off[:6]}{'…' if len(names_off) > 6 else ''}")
    hidden = st.state_file().with_suffix(".bak")
    st.state_file().rename(hidden)
    try:
        on = subprocess.run([sys.executable, str(BOT_COMMANDS), "--показать"], env=env,
                            capture_output=True, text=True, timeout=60)
    finally:
        hidden.rename(st.state_file())
    names_on = [l.split()[0] for l in on.stdout.splitlines() if l.startswith("/")]
    verdict("/harness_off" in names_on and "/harness_on" not in names_on,
            f"включён — /harness_off есть, /harness_on нет: off={'/harness_off' in names_on}, on={'/harness_on' in names_on}")
    word = subprocess.run([sys.executable, str(BOT_COMMANDS), "--какая", "включи харнес"], env=env,
                          capture_output=True, text=True, timeout=60)
    verdict(word.stdout.splitlines()[:1] == ["harness_on"], f"слово «включи харнес» → harness_on: {word.stdout.split()[:1]}")


def case_off_again(st: Stand) -> None:
    print("— П6. повторное выключение безопасно")
    before = len(st.calls())
    r = st.switch("--выключить", "--кто", "владелец")
    verdict(r.returncode == 0, f"повтор --выключить — код 0 ({why(r)})")
    try:
        rec = json.loads(st.state_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rec = {}
    verdict(set(rec.get("было_активно") or []) == set(OWN_UNITS_ACTIVE),
            f"было_активно после повтора не опустел: {sorted(rec.get('было_активно') or [])}")
    later = st.calls()[before:]
    verdict(not [c for c in later if c.startswith("crontab") and c != "crontab -l"], "crontab не писался")


def case_on(st: Stand) -> None:
    print("— П7. включить: поднимается бывшее активным и сессия")
    before = len(st.calls())
    r = st.switch("--включить", "--кто", "владелец")
    verdict(r.returncode == 0, f"--включить — код 0 ({why(r)})")
    verdict(not st.state_file().exists(), "файла состояния нет")
    later = st.calls()[before:]
    started = set(starts(later))
    verdict(set(OWN_UNITS_ACTIVE) <= started, f"бывшие активными стартовали: {sorted(started)}")
    verdict(not started & set(OWN_UNITS_INACTIVE),
            f"бывшие неактивными (oneshot таймеров) не стартовали: {sorted(started & set(OWN_UNITS_INACTIVE))}")
    verdict(not started & set(NEIGHBOUR_UNITS), "соседи не стартовали")
    verdict(st.load("tmux.json").get("agent") == str(st.p), "сессия agent поднялась")
    verdict("menu-state on" in later, "меню поставлено, когда файла уже нет (полное меню)")


def case_on_again(st: Stand) -> None:
    print("— П9. повторное включение безопасно")
    r = st.switch("--включить")
    verdict(r.returncode == 0, f"повтор --включить — код 0 ({why(r)})")
    s = st.switch("--состояние")
    verdict(s.returncode == 0 and s.stdout.startswith("включён"), f"--состояние — «включён», код 0 ({why(s)})")


def case_no_session() -> None:
    print("— П8. сессия не поднялась — частично, а не «включён»")
    st = Stand()
    try:
        st.switch("--выключить")
        (st.t / "no-session").write_text("", encoding="utf-8")
        r = st.switch("--включить")
        verdict(r.returncode == 1, f"сессии нет — код 1 ({why(r)})")
        verdict("сесси" in (r.stdout + r.stderr), "вывод называет сессию")
    finally:
        st.close()


def case_broken() -> None:
    print("— П10. битый файл состояния — внятный ответ, не молчаливое «включён»")
    st = Stand()
    try:
        for kind, text in (("пустой", ""), ("не JSON", "{не json"), ("JSON-список", "[]")):
            st.state_file().write_text(text, encoding="utf-8")
            s = st.switch("--состояние")
            verdict(s.returncode == 3 and "битый" in s.stdout + s.stderr
                    and not s.stdout.startswith("включён"),
                    f"{kind}: --состояние — код 3 и «битый» ({why(s)})")
            g = st.switch("--работает")
            verdict(g.returncode == 1, f"{kind}: --работает — код 1, ворота закрыты ({why(g)})")
        st.state_file().unlink()
        g = st.switch("--работает")
        verdict(g.returncode == 0, f"файла нет — --работает код 0 ({why(g)})")
    finally:
        st.close()


def case_who_default() -> None:
    print("— П12. подпись по умолчанию — смена")
    st = Stand()
    try:
        r = st.switch("--выключить")
        try:
            rec = json.loads(st.state_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            rec = {}
        verdict(r.returncode == 0 and rec.get("кто") == "смена",
                f"без --кто подпись «смена»: {rec.get('кто')!r} ({why(r)})")
        j = st.switch("--состояние", "--json")
        try:
            got = json.loads(j.stdout)
        except ValueError:
            got = {}
        verdict(j.returncode == 1 and got.get("состояние") == "выключен",
                f"--состояние --json — код 1 и «выключен» ({why(j)})")
    finally:
        st.close()


def case_spares_itself() -> None:
    print("— П13. выключатель не гасит себя и своих предков")
    st = Stand()
    try:
        (st.t / "self-rows").write_text("", encoding="utf-8")
        r = st.switch("--выключить", "--кто", "владелец")
        mine = (st.t / "self-pids").read_text(encoding="utf-8").split() if (st.t / "self-pids").exists() else []
        verdict(r.returncode == 0 and len(mine) == 2,
                f"выключение состоялось, таблица процессов несла себя и предка ({why(r)}, pid {mine})")
        sig = signalled(st.calls())
        verdict(bool(mine) and not sig & set(mine), f"ни себе, ни предку сигнала нет: {sorted(sig & set(mine))}")
        verdict(set(OWN_PIDS) <= sig, f"прочие свои процессы сигнал получили: {sorted(sig)}")
    finally:
        st.close()


def case_repeat_when_on() -> None:
    print("— П14. --повтор на включённом харнесе ничего не делает")
    st = Stand()
    try:
        r = st.switch("--выключить", "--повтор")
        acts = [c for c in st.calls() if c.startswith(("systemctl stop", "kill ", "tmux kill-session"))]
        verdict(r.returncode == 0, f"--повтор на включённом — код 0 ({why(r)})")
        verdict(not st.state_file().exists(), "файл состояния не появился: повтор не выключает")
        verdict(not acts, f"ни stop, ни kill, ни kill-session: {acts}")
    finally:
        st.close()


def case_run_background() -> None:
    print("— П11. ворота cron: run-background.sh не пускает при выключенном харнесе")
    st = Stand()
    try:
        library = st.t / "library.yaml"
        library.write_text(textwrap.dedent("""
            версия: 1
            выключатель:
              ключ: BACKGROUND_PROCESSES
              исключения:
                - id: probe-exempt
                  основание: "исключение стенда пробы"
            процессы: {}
            """).lstrip(), encoding="utf-8")
        env = st.env()
        env["HARNESS_PROCESS_LIBRARY"] = str(library)

        def run(job_id: str, mark: str) -> tuple[subprocess.CompletedProcess, bool]:
            trace = st.t / mark
            r = subprocess.run(["bash", str(RUN_BACKGROUND), job_id, "--", "touch", str(trace)],
                               env=env, capture_output=True, text=True, timeout=60)
            return r, trace.exists()

        st.state_file().write_text(json.dumps({"состояние": "выключен", "кто": "смена", "ts": 1}),
                                   encoding="utf-8")
        r, ran = run("probe-job", "ran-1")
        verdict(not ran and r.returncode == 0 and "харнес выключен" in r.stdout,
                f"выключен — задание не исполнилось, код 0, «харнес выключен» (исполнилось={ran}, {why(r)})")
        r, ran = run("probe-exempt", "ran-2")
        verdict(not ran, f"исключение выключателя фоновых при выключенном харнесе тоже стоит (исполнилось={ran})")
        st.state_file().write_text("{не json", encoding="utf-8")
        r, ran = run("probe-job", "ran-3")
        verdict(not ran, f"битый файл — ворота закрыты (исполнилось={ran})")
        st.state_file().unlink()
        r, ran = run("probe-job", "ran-4")
        verdict(ran and r.returncode == 0, f"файла нет — задание исполнилось ({why(r)})")
    finally:
        st.close()


# ── Ф0: свой процесс, тишина, коды 5 и 6 (спека итерации 3: §1, §2.1–2.2) ──
# Два мира. Дерево вида /proc (дверь HARNESS_SWITCH_PROC_ROOT): чужое пространство
# имён агенту без root не построить (unshare -Urm запрещён apparmor), а cgroup и sid
# оставляемого юнита нельзя подложить живым процессом. Живой мир: настоящий /proc,
# свои sleep с cwd в стенде и свой сервер tmux (`tmux -L <имя>`) — так судятся
# окно новых pid, потомки по ppid и панели сессий без подмены.
OUR_MNT, OUR_PIDNS = "mnt:[4026531841]", "pid:[4026531836]"
ALIEN_MNT, ALIEN_PIDNS = "mnt:[4026532999]", "pid:[4026532998]"
SILENCE_RE = re.compile(r"^тишина: юнитов (\d+), процессов (\d+), сессий (\d+), "
                        r"новых за (\d+) с (\d+), запусков (\d+); оставлены: ?(.*)$")
CRON_CG = "/system.slice/cron.service"
DISP_CG = "/system.slice/harness-dispatcher.service"


class FakeProc:
    """Каталог вида /proc: <pid>/{stat,cmdline,cgroup,cwd,exe,ns/mnt,ns/pid} и self/ns."""

    def __init__(self, root: Path):
        self.root = root
        ns = root / "self" / "ns"
        ns.mkdir(parents=True)
        os.symlink(OUR_MNT, ns / "mnt")
        os.symlink(OUR_PIDNS, ns / "pid")

    def add(self, pid: int, ppid: int, sid: int, cwd: str, cmdline: str, exe: str = "/usr/bin/true",
            cgroup: str = "/user.slice/user-1004.slice/session-1.scope",
            mnt: str = OUR_MNT, pidns: str = OUR_PIDNS) -> None:
        d = self.root / str(pid)
        (d / "ns").mkdir(parents=True)
        comm = Path(cmdline.split()[0]).name[:15]
        # Поля после «)»: состояние, ppid, pgrp, sid (поле 6 всей строки).
        (d / "stat").write_text(f"{pid} ({comm}) S {ppid} {sid} {sid} 0 -1 4194560 0 0 0 0 0 0 0 0 20 0 1 0 100 0 0\n",
                                encoding="utf-8")
        (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in cmdline.split(" ")) + b"\0")
        (d / "cgroup").write_text(f"0::{cgroup}\n", encoding="utf-8")
        os.symlink(cwd, d / "cwd")
        os.symlink(exe, d / "exe")
        os.symlink(mnt, d / "ns" / "mnt")
        os.symlink(pidns, d / "ns" / "pid")


def fake_world(st: Stand, foreign_session: bool, violators: bool = True) -> dict[int, str | None]:
    """Строит дерево процессов; ответ — pid → ожидаемое множество (None — не свой).

    Старшинство меток, когда подходят несколько: юнит → sid → сессия → путь → потомок.
    """
    p, p2 = str(st.p), str(st.p2)
    fp = FakeProc(st.t / "proc")
    rows = [
        # pid, ppid, sid, cwd, cmdline, доп. поля, ожидаемое
        (300, 1, 300, p, f"bash {p}/scripts/tg-dispatcher.sh", {"cgroup": DISP_CG}, None),     # MainPID оставляемого
        (301, 300, 300, p, "curl -s https://api.telegram.org/x", {"cgroup": DISP_CG}, None),  # его ребёнок, тот же sid
        (302, 300, 302, p, f"python3 {p}/scripts/update.py", {"cgroup": DISP_CG}, "sid"),     # setsid nohup из диспетчера
        (303, 302, 302, "/", "claude -p x", {"cgroup": DISP_CG}, "sid"),
        (310, 1, 310, p, "bash run-background.sh x -- bash -c cd-root", {"cgroup": CRON_CG}, "путь"),
        (311, 310, 310, "/", "sleep 300", {"cgroup": CRON_CG}, "потомок"),                    # ребёнок cron с cwd «/»
        (312, 311, 310, "/", "sleep 301", {"cgroup": CRON_CG}, "потомок"),                    # внук — транзитивно
        (313, 310, 310, p, f"python3 {p}/scripts/z.py", {"mnt": ALIEN_MNT}, None),             # ребёнок своего, но иной mnt
        (314, 1, 314, "/", "worker --loop", {"exe": f"{p}/bin/worker"}, "путь"),               # только exe в корне
        (320, 1, 320, p, f"python3 {p}/scripts/x.py", {"mnt": ALIEN_MNT}, None),               # LXD: тот же путь, иной mnt
        (321, 1, 321, p, f"python3 {p}/scripts/y.py", {"pidns": ALIEN_PIDNS}, None),           # иной pid ns
        (322, 320, 320, "/", "sleep 302", {"mnt": ALIEN_MNT}, None),
        (330, 1, 330, "/", "/usr/bin/sleep 100", {"cgroup": "/harness-checks.slice/run-u7.service"}, "юнит"),
        (331, 1, 331, "/", "node server.js", {"cgroup": "/system.slice/harness-panel.service"}, "юнит"),
        (340, 1, 340, p2, "claude --dangerously-skip-permissions",
         {"cgroup": "/system.slice/harness2-agent.service"}, None),                            # сосед <проект>2
        (341, 340, 340, "/", "sleep 303", {"cgroup": "/system.slice/harness2-agent.service"}, None),
        (350, 1, 350, "/", "/usr/sbin/nginx", {"cgroup": "/system.slice/nginx.service"}, None),
        # Граница по «/», а не по символу имени: `<проект>~` и `<проект>+old` — чужие каталоги.
        (342, 1, 342, p + "~", "sleep 306", {}, None),
        (343, 1, 343, "/", f"python3 {p}+old/x.py", {"exe": p + "+old/bin/python3"}, None),
        (370, 1, 370, "/", "tmux new-session -d", {}, None),                                   # сервер tmux — общий на uid
        (360, 370, 360, p, "bash", {}, "сессия"),                                              # pane_pid своей сессии
        (361, 360, 360, "/tmp", "sleep 304", {}, "сессия"),
    ]
    sessions = {"agent-old-1": p}
    pane_pids = {"agent-old-1": 360}
    if foreign_session:
        rows += [(380, 370, 380, p2, "bash", {}, None),                                        # панель соседа на нашем сервере
                 (381, 380, 380, "/tmp", "sleep 305", {}, None)]
        sessions["sosed"] = p2
        pane_pids["sosed"] = 380
    if not violators:                                     # мир тишины: только законное и чужое
        rows = [row for row in rows if row[-1] is None]
        sessions, pane_pids = {}, {}
    for pid, ppid, sid, cwd, cmd, extra, _ in rows:
        fp.add(pid, ppid, sid, cwd, cmd, **extra)
    st.save("tmux.json", sessions)
    st.save("tmux-pids.json", pane_pids)
    units = st.load("units-state.json")
    for u in OWN_UNITS:
        units[u] = "inactive"
    st.save("units-state.json", units)
    st.save("mainpid.json", {"harness-dispatcher.service": 300})
    return {pid: want for pid, _, _, _, _, _, want in rows}


def fake_env(st: Stand) -> dict:
    env = st.env()
    env.pop("HARNESS_SWITCH_PROCS")
    env["HARNESS_SWITCH_PROC_ROOT"] = str(st.t / "proc")
    env["HARNESS_SWITCH_SILENCE_STEP_S"] = "0.2"
    return env


def silence_report(r: subprocess.CompletedProcess) -> tuple[re.Match | None, dict, dict, list[str]]:
    """Разбор вывода --тишина: итог, нарушители и новые (pid → (множество, cmdline)), юниты."""
    lines = r.stdout.splitlines()
    summary = next((m for m in map(SILENCE_RE.match, lines) if m), None)

    def rows(tag: str) -> dict:
        found = {}
        for line in lines:
            parts = line.split(" ", 3)
            if parts[0] == tag and len(parts) >= 3 and parts[1].isdecimal():
                found[int(parts[1])] = (parts[2], parts[3] if len(parts) > 3 else "")
        return found

    active = [l.split()[1] for l in lines if l.startswith("активен ") and len(l.split()) > 1]
    return summary, rows("нарушитель"), rows("новый"), active


def case_f0_fake_silence() -> None:
    print("— Ф0-1. --тишина по дереву /proc: пространства имён, множества 1–4, sid оставляемого")
    st = Stand()
    try:
        want = fake_world(st, foreign_session=True)
        expected = {pid: label for pid, label in want.items() if label}
        r = st.switch("--тишина", "1", env=fake_env(st))
        summary, viol, _, _ = silence_report(r)
        got = {pid: v[0] for pid, v in viol.items()}
        verdict(r.returncode == 1 and bool(viol), f"есть нарушители — код 1, строки «нарушитель …» ({why(r)})")
        verdict(got == expected, f"нарушители ровно ожидаемые: ждали {sorted(expected.items())}, "
                                 f"вышло {sorted(got.items())}")
        alien = {313, 320, 321, 322}
        verdict(bool(viol) and not alien & set(viol),
                f"иной ns/mnt или ns/pid — не наш, даже с путём в корне и предком-своим: {sorted(alien & set(viol))}")
        verdict(got.get(302) == "sid" and got.get(303) == "sid" and not {300, 301} & set(viol),
                f"оставляемый: MainPID 300 и ребёнок того же sid 301 законны, иной sid 302/303 — «sid»: "
                f"300={got.get(300)}, 301={got.get(301)}, 302={got.get(302)}, 303={got.get(303)}")
        verdict(got.get(311) == "потомок" and got.get(312) == "потомок",
                f"ребёнок и внук своего процесса с cwd «/» — «потомок»: 311={got.get(311)}, 312={got.get(312)}")
        verdict(got.get(310) == "путь" and got.get(314) == "путь",
                f"cwd и exe в корне — «путь»: 310={got.get(310)}, 314={got.get(314)}")
        verdict(got.get(330) == "юнит" and got.get(331) == "юнит",
                f"cgroup своего юнита и harness-checks.slice — «юнит»: 330={got.get(330)}, 331={got.get(331)}")
        verdict(got.get(360) == "сессия" and got.get(361) == "сессия" and not {370, 380, 381} & set(viol),
                f"панель своей сессии — «сессия»; сервер tmux и панель соседа не свои: "
                f"360={got.get(360)}, 361={got.get(361)}, чужие={sorted({370, 380, 381} & set(viol))}")
        verdict(bool(viol) and not {340, 341, 342, 343, 350} & set(viol),
                f"сосед <проект>2, <проект>~, <проект>+old и nginx не тронуты: {sorted({340, 341, 342, 343, 350} & set(viol))}")
        bad_cmd = [pid for pid, (_, cmd) in viol.items() if pid in want and not cmd]
        verdict(bool(viol) and not bad_cmd, f"у каждого нарушителя в строке cmdline: пусто у {bad_cmd}")
        ok_sum = bool(summary) and summary.group(1, 2, 3, 5) == ("0", str(len(expected)), "1", "0")
        verdict(ok_sum, f"итог «тишина: юнитов 0, процессов {len(expected)}, сессий 1, новых … 0»: "
                        f"{summary.group(0) if summary else 'строки итога нет'}")
    finally:
        st.close()


def case_f0_fake_quiet() -> None:
    print("— Ф0-2. --тишина: тишина — код 0; оставлены диспетчер с детьми и firewall; активный юнит — код 1")
    st = Stand()
    try:
        fake_world(st, foreign_session=False, violators=False)
        left = [d.name for d in (st.t / "proc").iterdir() if d.name.isdecimal()]
        r = st.switch("--тишина", "1", env=fake_env(st))
        summary, viol, new, active = silence_report(r)
        verdict(len(left) >= 8 and r.returncode == 0,
                f"в дереве {len(left)} процессов (законные и чужие) — код 0 ({why(r)})")
        verdict(bool(summary) and summary.group(1, 2, 3, 5) == ("0", "0", "0", "0") and not viol,
                f"итог «юнитов 0, процессов 0, сессий 0, новых 0»: {summary.group(0) if summary else 'строки итога нет'}")
        kept = summary.group(7) if summary else ""
        verdict("harness-dispatcher (pid 300, своих детей 1)" in kept and "harness-firewall" in kept,
                f"«оставлены: harness-dispatcher (pid 300, своих детей 1), harness-firewall»: «{kept}»")
        units = st.load("units-state.json")
        units["harness-panel.service"] = "active"
        st.save("units-state.json", units)
        r = st.switch("--тишина", "1", env=fake_env(st))
        summary, viol, new, active = silence_report(r)
        verdict(r.returncode == 1 and active == ["harness-panel.service"]
                and bool(summary) and summary.group(1) == "1",
                f"свой активный юнит — код 1, «активен harness-panel.service», «юнитов 1» ({why(r)}, {active})")
    finally:
        st.close()


def case_f0_fake_off() -> None:
    print("— Ф0-3. --выключить по дереву /proc: сигнал только своим из своего ns; все свои сессии закрыты")
    st = Stand()
    try:
        want = fake_world(st, foreign_session=False)
        sessions = st.load("tmux.json")
        sessions["agent"] = str(st.p)
        st.save("tmux.json", sessions)
        r = st.switch("--выключить", env=fake_env(st))
        sig = {int(x) for x in signalled(st.calls()) if x.isdecimal()}
        own = {pid for pid, label in want.items() if label}
        verdict(r.returncode in (0, 1) and st.state_file().exists(), f"выключение состоялось ({why(r)})")
        verdict(bool(own) and own <= sig, f"свои получили сигнал: не получили {sorted(own - sig)}")
        alien = {313, 320, 321, 322}
        verdict(bool(sig) and not alien & sig, f"иной ns — без сигнала: {sorted(alien & sig)}")
        verdict(bool(sig) and not {300, 301} & sig, f"MainPID оставляемого и его ребёнок того же sid — без сигнала: {sorted({300, 301} & sig)}")
        verdict(bool(sig) and not {340, 341, 342, 343, 350, 370} & sig,
                f"сосед, <проект>~, <проект>+old, nginx, сервер tmux — без сигнала: {sorted({340, 341, 342, 343, 350, 370} & sig)}")
        verdict("agent-old-1" not in st.load("tmux.json")
                and any(c.startswith("tmux kill-session") and c.split()[-1] == "=agent-old-1" for c in st.calls()),
                f"своя сессия agent-old-1 закрыта по точному имени: {[c for c in st.calls() if 'kill-session' in c]}")
    finally:
        st.close()


class RealWorld:
    """Настоящий /proc, свои sleep и свой сервер tmux. Юниты — пустой каталог,
    срез проверок — несуществующее имя: на машине живут одноимённые cgroup
    харнеса, и мир пробы не должен их видеть."""

    counter = 0

    def __init__(self, st: Stand):
        RealWorld.counter += 1
        self.st = st
        self.sock = f"proba-switch-{os.getpid()}-{RealWorld.counter}"
        self.spawned: list[subprocess.Popen] = []
        self.extra: list[int] = []
        (st.t / "units-real").mkdir(exist_ok=True)
        with open(st.t / "harness.conf", "a", encoding="utf-8") as f:
            f.write(f'SWITCH_CHECKS_SLICE="proba-none-{self.sock}.slice"\n')

    def tmux_argv(self) -> list[str]:
        return ["tmux", "-L", self.sock, "-f", "/dev/null"]

    def env(self) -> dict:
        env = self.st.env()
        env.pop("HARNESS_SWITCH_PROCS")
        env["HARNESS_SWITCH_TMUX"] = " ".join(self.tmux_argv())
        env["HARNESS_SWITCH_UNIT_DIR"] = str(self.st.t / "units-real")
        env["HARNESS_SWITCH_SILENCE_STEP_S"] = "0.2"
        return env

    def spawn(self, argv: list[str], cwd: Path) -> subprocess.Popen:
        proc = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True)
        self.spawned.append(proc)
        return proc

    def session(self, name: str, path: Path, script: str) -> None:
        # Путь не в cmdline сервера (иначе сервер — «путь», а все панели — его потомки):
        # первый клиент отдаёт P окружением, и оно становится общим окружением сервера;
        # следующим сессиям P — своим «-e», их клиент живёт миг.
        env = {k: v for k, v in os.environ.items() if not k.startswith("TMUX")}
        env["P"] = str(path)
        own_env = ["-e", f"P={path}"] if self.panes() else []
        subprocess.run(self.tmux_argv() + ["new-session", "-d", *own_env, "-s", name, script],
                       cwd=self.st.t, env=env, capture_output=True, text=True, timeout=30)

    def panes(self) -> dict[str, tuple[int, str]]:
        out = subprocess.run(self.tmux_argv() + ["list-panes", "-a", "-F",
                                                 "#{session_name}\t#{pane_pid}\t#{pane_current_path}"],
                             capture_output=True, text=True, timeout=30).stdout
        rows = (l.split("\t") for l in out.splitlines())
        return {r[0]: (int(r[1]), r[2]) for r in rows if len(r) == 3}

    def has(self, name: str) -> bool:
        return subprocess.run(self.tmux_argv() + ["has-session", "-t", "=" + name],
                              capture_output=True, timeout=30).returncode == 0

    def close(self) -> None:
        subprocess.run(self.tmux_argv() + ["kill-server"], capture_output=True, timeout=30)
        for pid in self.extra:                            # дети своих процессов, их pid записан пробой
            try:
                os.kill(pid, 9)
            except OSError:
                pass
        for proc in self.spawned:
            proc.kill()
            proc.wait()


def children(pid: int, timeout: float = 5.0) -> list[int]:
    """Дети pid по /proc/<n>/stat, ждём появления (форк идёт не мгновенно)."""
    deadline = time.monotonic() + timeout
    while True:
        found = []
        for entry in Path("/proc").iterdir():
            if not entry.name.isdecimal():
                continue
            try:
                if int((entry / "stat").read_text().rsplit(")", 1)[1].split()[1]) == pid:
                    found.append(int(entry.name))
            except (OSError, ValueError, IndexError):
                continue
        if found or time.monotonic() >= deadline:
            return found
        time.sleep(0.1)


def cwd_of(pid: int) -> str:
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        return ""


def wait_cwd(pid: int, want: str, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while cwd_of(pid) != want and time.monotonic() < deadline:
        time.sleep(0.1)
    return cwd_of(pid) == want


def case_f0_real_quiet() -> None:
    print("— Ф0-4. --тишина на живом /proc: своих нет — код 0")
    st = Stand()
    world = RealWorld(st)
    try:
        r = st.switch("--тишина", "2", env=world.env())
        summary, viol, new, _ = silence_report(r)
        verdict(r.returncode == 0 and bool(summary)
                and summary.group(1, 2, 3, 4, 5) == ("0", "0", "0", "2", "0") and not viol and not new,
                f"«тишина: юнитов 0, процессов 0, сессий 0, новых за 2 с 0», код 0 ({why(r)})")
    finally:
        world.close()
        st.close()


def case_f0_real_violators() -> None:
    print("— Ф0-5. --тишина на живом /proc: свои sleep, ребёнок с cwd «/», панель своей сессии")
    st = Stand()
    world = RealWorld(st)
    try:
        plain = world.spawn(["sleep", "60"], st.p)
        parent = world.spawn(["sh", "-c", "(cd / && exec sleep 61) & exec sleep 62"], st.p)
        kids = children(parent.pid)
        world.extra += kids
        world.session("agent-old-1", st.p, 'cd "$P" && { (cd /tmp && exec sleep 63) & exec sleep 64; }')
        # pane_current_path становится корнем лишь после «cd» в панели: читать до него — гонка стенда.
        deadline = time.monotonic() + 5
        while world.panes().get("agent-old-1", (0, ""))[1] != str(st.p) and time.monotonic() < deadline:
            time.sleep(0.1)
        panes = world.panes()
        pane = panes.get("agent-old-1", (0, ""))[0]
        pane_kids = children(pane) if pane else []
        world.extra += pane_kids
        ready = (len(kids) == 1 and wait_cwd(kids[0], "/") and len(pane_kids) == 1
                 and wait_cwd(pane_kids[0], "/tmp") and panes.get("agent-old-1", (0, ""))[1] == str(st.p))
        verdict(ready, f"стенд собран: ребёнок sh {kids} с cwd «/», панель {pane} в корне, её ребёнок {pane_kids} в /tmp")
        expected = {plain.pid: "путь", parent.pid: "путь", pane: "сессия"}
        expected.update({k: "потомок" for k in kids})
        expected.update({k: "сессия" for k in pane_kids})
        r = st.switch("--тишина", "1", env=world.env())
        summary, viol, _, _ = silence_report(r)
        got = {pid: v[0] for pid, v in viol.items()}
        verdict(r.returncode == 1 and got == expected,
                f"нарушители ровно свои: ждали {sorted(expected.items())}, вышло {sorted(got.items())} ({why(r)})")
        verdict(viol.get(plain.pid, ("", ""))[1].startswith("sleep 60"),
                f"строка нарушителя несёт cmdline: «{viol.get(plain.pid, ('', ''))[1]}»")
        verdict(bool(summary) and summary.group(2, 3) == (str(len(expected)), "1"),
                f"итог: процессов {len(expected)}, сессий 1: {summary.group(0) if summary else 'строки итога нет'}")
    finally:
        world.close()
        st.close()


def case_f0_real_new() -> None:
    print("— Ф0-6. --тишина: свой pid, родившийся и умерший внутри окна, — «новый», код 1")
    st = Stand()
    world = RealWorld(st)
    born: list[int] = []

    def late() -> None:
        time.sleep(1.5)                                   # после первого снимка выключателя
        born.append(world.spawn(["sleep", "1.5"], st.p).pid)

    try:
        timer = threading.Thread(target=late)
        timer.start()
        r = st.switch("--тишина", "4", env=world.env())
        timer.join()
        summary, viol, new, _ = silence_report(r)
        verdict(r.returncode == 1 and bool(born) and set(new) == set(born),
                f"новый pid {born} назван строкой «новый …», код 1: новые {sorted(new)} ({why(r)})")
        verdict(bool(born) and new.get(born[0], ("", ""))[0] == "путь",
                f"у нового — множество «путь»: {new.get(born[0]) if born else None}")
        verdict(bool(summary) and summary.group(2, 4, 5) == ("0", "4", "1") and not viol,
                f"итог «процессов 0, новых за 4 с 1»: {summary.group(0) if summary else 'строки итога нет'}")
    finally:
        world.close()
        st.close()


def case_f0_window_key() -> None:
    print("— Ф0-7. окно без довода — ключ SWITCH_SILENCE_S; умолчание в образце — 120")
    sample = HERE.parent / "harness" / "config" / "harness.conf"
    text = sample.read_text(encoding="utf-8") if sample.exists() else ""
    verdict("SWITCH_SILENCE_S=120" in text.splitlines(),
            f"в {sample.relative_to(HERE.parent)} строка SWITCH_SILENCE_S=120")
    st = Stand()
    world = RealWorld(st)
    try:
        with open(st.t / "harness.conf", "a", encoding="utf-8") as f:
            f.write("SWITCH_SILENCE_S=1\n")
        began = time.monotonic()
        r = st.switch("--тишина", env=world.env())
        spent = time.monotonic() - began
        summary, _, _, _ = silence_report(r)
        verdict(r.returncode == 0 and bool(summary) and summary.group(4) == "1" and 1 <= spent < 30,
                f"без довода окно из ключа — «новых за 1 с», шло {spent:.1f} с ({why(r)})")
    finally:
        world.close()
        st.close()


def case_f0_same_uid_session() -> None:
    print("— Ф0-8. код 6: на нашем сервере tmux сессия вне своего корня (живой tmux -L)")
    st = Stand()
    world = RealWorld(st)
    try:
        world.session("agent", st.p, 'cd "$P" && exec sleep 65')
        world.session("sosed", st.p2, 'cd "$P" && exec sleep 66')
        panes = world.panes()
        verdict(panes.get("sosed", (0, ""))[1] == str(st.p2) and panes.get("agent", (0, ""))[1] == str(st.p),
                f"стенд: agent в корне, sosed в <проект>2: {panes}")
        env = st.env()
        env["HARNESS_SWITCH_TMUX"] = " ".join(world.tmux_argv())
        r = st.switch("--выключить", env=env)
        verdict(r.returncode == 6 and "sosed" in r.stdout + r.stderr,
                f"код 6, вывод называет сессию sosed ({why(r)})")
        # Ответа «гаси» нет ни у выключателя, ни у диспетчера: обещать его — ложь владельцу.
        verdict("гаси" not in r.stdout + r.stderr and "закройте её и выключите снова" in r.stdout,
                f"вывод не обещает ответ «гаси», а велит закрыть сессию и выключить снова ({why(r)})")
        verdict(not stops(st.calls()) and not signalled(st.calls()) and not st.state_file().exists(),
                "отказ до действий: ни stop, ни kill, файла состояния нет")
        verdict(world.has("sosed") and world.has("agent"), "обе сессии живы: отказ ничего не закрыл")
        subprocess.run(world.tmux_argv() + ["kill-session", "-t", "=sosed"], capture_output=True, timeout=30)
        r = st.switch("--выключить", env=env)
        verdict(r.returncode in (0, 1) and st.state_file().exists() and not world.has("agent"),
                f"чужой сессии нет — выключение идёт, своя agent закрыта (контроль) ({why(r)})")
    finally:
        world.close()
        st.close()


def case_f0_purge_running() -> None:
    print("— Ф0-9. код 5: --включить при каталоге сноса своей установки")
    st = Stand()
    try:
        with open(st.t / "install.conf", "a", encoding="utf-8") as f:
            f.write('INSTALL_ID="ab12cd34"\n')
        env = st.env()
        env["HARNESS_SWITCH_PURGE_ROOT"] = str(st.t / "purge")
        st.switch("--выключить", env=env)
        own = st.t / "purge" / "ab12cd34"
        own.mkdir(parents=True, mode=0o700)
        before = len(st.calls())
        r = st.switch("--включить", env=env)
        later = st.calls()[before:]
        verdict(st.state_file().exists() and r.returncode == 5 and "идёт снос" in r.stdout + r.stderr,
                f"каталог сноса есть — код 5, «идёт снос» ({why(r)})")
        verdict(not starts(later) and st.state_file().exists() and not [c for c in later if c.startswith("menu")],
                f"ничего не поднято, файл состояния на месте, меню не ставилось: {starts(later)}")
        own.rmdir()
        (st.t / "purge" / "zz999999").mkdir(mode=0o700)
        r = st.switch("--включить", env=env)
        verdict(r.returncode == 0 and not st.state_file().exists(),
                f"каталог сноса чужой установки — включение идёт (контроль) ({why(r)})")
    finally:
        st.close()


def runs_line(event: str, run_id: str, ts: float, src: str = "scripts/run-background.sh") -> str:
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(ts))
    stamp = stamp[:-2] + ":" + stamp[-2:]
    return json.dumps({"v": 1, "ts": stamp, "src": src, "event": event, "outcome": "ok",
                       "data": {"id": run_id}}, ensure_ascii=False) + "\n"


def case_f0_runs_only_skip() -> None:
    print("— Ф0-10. --тишина: run-background.sh за окно писал только process.skip (спека §2.2)")
    st = Stand()
    world = RealWorld(st)
    runs = st.t / "log" / "process-runs.jsonl"
    try:
        old = time.time() - 600
        runs.write_text(runs_line("process.start", "before-window", old)
                        + runs_line("process.end", "before-window", old), encoding="utf-8")

        def write_late(lines: list[tuple[str, str, str]]) -> threading.Thread:
            def late() -> None:
                time.sleep(0.7)                           # внутри окна выключателя
                with open(runs, "a", encoding="utf-8") as fh:
                    for event, run_id, src in lines:
                        fh.write(runs_line(event, run_id, time.time(), src))
            thread = threading.Thread(target=late)
            thread.start()
            return thread

        thread = write_late([("process.skip", "sentinel", "scripts/run-background.sh"),
                             ("process.start", "other-src", "scripts/other.sh")])
        r = st.switch("--тишина", "2", env=world.env())
        thread.join()
        summary, _, _, _ = silence_report(r)
        verdict(r.returncode == 0 and bool(summary) and summary.group(6) == "0",
                f"за окно только process.skip (и чужой src), до окна — старт: код 0, «запусков 0» ({why(r)})")
        thread = write_late([("process.skip", "backup", "scripts/run-background.sh"),
                             ("process.start", "session-warden", "scripts/run-background.sh")])
        r = st.switch("--тишина", "2", env=world.env())
        thread.join()
        summary, _, _, _ = silence_report(r)
        named = any(l.startswith("запуск session-warden process.start") for l in r.stdout.splitlines())
        verdict(r.returncode == 1 and bool(summary) and summary.group(6) == "1" and named,
                f"process.start за окно — код 1, «запусков 1», строка «запуск session-warden process.start» ({why(r)})")
        verdict("before-window" not in r.stdout, f"запуск до окна не судится: {why(r)}")
    finally:
        world.close()
        st.close()


def main() -> int:
    if not SWITCH.exists():
        print(f"ВНИМАНИЕ: нет {SWITCH} — случаи ниже красные своим словом")
    case_empty()
    st = Stand()
    try:
        case_list(st)
        case_off(st)
        case_neighbours(st)
        case_off_again(st)
        case_on(st)
        case_on_again(st)
    finally:
        st.close()
    case_foreign_session_same_name()
    case_menu()
    case_no_session()
    case_broken()
    case_who_default()
    case_spares_itself()
    case_repeat_when_on()
    case_run_background()
    case_f0_fake_silence()
    case_f0_fake_quiet()
    case_f0_fake_off()
    case_f0_real_quiet()
    case_f0_real_violators()
    case_f0_real_new()
    case_f0_window_key()
    case_f0_same_uid_session()
    case_f0_purge_running()
    case_f0_runs_only_skip()
    print(f"ИТОГ: случаев {cases}, упало {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
