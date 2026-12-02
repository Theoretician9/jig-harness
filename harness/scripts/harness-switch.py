#!/usr/bin/env python3
"""Выключатель и включатель харнеса этой установки.

Слово владельца 07.11.2026: выключатель, который останавливает все процессы
харнеса и закрывает сессию, и включатель, который поднимает всё обратно; в меню
после выключения остаётся один пункт «включить». Соседей на сервере не трогать.
Спека лежит в каталоге задачи выключателя (.tasks/…/спека.md).

Свой — всё, что лежит внутри PROJECT_DIR (граница по «/»: соседний `<проект>2`
чужой). Один источник истины — файл <PANEL_STATE_DIR>/harness-off.json: нет файла —
включён, есть — выключен, нечитаемый — битый (ворота и тогда не работают).
crontab не пишется: строки гасит ворота в run-background.sh.

    harness-switch.py --выключить [--кто владелец|смена] [--повтор]
    harness-switch.py --включить  [--кто владелец|смена]
    harness-switch.py --состояние [--json]
    harness-switch.py --работает      # 0 — включён, 1 — выключен или битый
    harness-switch.py --список        # что было бы остановлено, без действий
    harness-switch.py --тишина [СЕК]  # только чтение: что ещё живёт за окно СЕК секунд
    harness-switch.py --selftest

Коды: 0 состояние достигнуто · 1 частично · 2 неверный довод · 3 файл битый
(--состояние) · 4 разбор пуст, ничего не тронуто · 5 идёт снос (--включить) ·
6 на сервере tmux сессия вне своего корня (--выключить).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import config as cfg                                      # noqa: E402

STATE_NAME = "harness-off.json"
AGENT_UNIT = "harness-agent.service"
DEFAULT_KEEP = "harness-dispatcher.service harness-firewall.service"
OK, PARTIAL, BAD_ARGS, BROKEN, EMPTY, PURGING, FOREIGN_SESSION = 0, 1, 2, 3, 4, 5, 6
PANE_FORMAT = "#{session_name}\t#{pane_pid}\t#{pane_current_path}"
RUNS_SRC = "scripts/run-background.sh"


@dataclass(frozen=True)
class Proc:
    pid: int
    ppid: int
    sid: int
    cwd: str
    exe: str
    cmdline: str
    cgroup: tuple[str, ...]     # части пути cgroup: юнит — любая часть, равная его имени


class Setup:
    """Всё, что берётся из конфига и дверей, — в одном месте."""

    def __init__(self) -> None:
        install = cfg.из_файла(cfg.путь_install_conf())
        conf = cfg.из_файла(cfg.путь_harness_conf())
        self.project = (install.get("PROJECT_DIR") or "").rstrip("/")
        if not self.project:
            raise SystemExit("harness-switch: PROJECT_DIR не задан в install.conf")
        self.install_id = install.get("INSTALL_ID") or ""
        self.session = conf.get("TMUX_SESSION") or "agent"
        self.keep = (conf.get("SWITCH_KEEP_UNITS") or DEFAULT_KEEP).split()
        self.grace = float(os.environ.get("HARNESS_SWITCH_GRACE_S") or conf.get("SWITCH_GRACE_S") or 5)
        self.session_wait = float(os.environ.get("HARNESS_SWITCH_SESSION_WAIT_S")
                                  or conf.get("SWITCH_SESSION_WAIT_S") or 60)
        self.checks_slice = conf.get("SWITCH_CHECKS_SLICE") or "harness-checks.slice"
        self.silence_s = float(conf.get("SWITCH_SILENCE_S") or 120)
        self.silence_step = float(os.environ.get("HARNESS_SWITCH_SILENCE_STEP_S")
                                  or conf.get("SWITCH_SILENCE_STEP_S") or 5)
        self.proc_root = Path(os.environ.get("HARNESS_SWITCH_PROC_ROOT") or "/proc")
        self.purge_root = Path(os.environ.get("HARNESS_SWITCH_PURGE_ROOT") or "/var/lib/harness-purge")
        state_dir = os.environ.get("HARNESS_SWITCH_STATE_DIR") or cfg.panel_state_dir()
        self.state_file = Path(state_dir) / STATE_NAME
        self.unit_dir = Path(os.environ.get("HARNESS_SWITCH_UNIT_DIR") or "/etc/systemd/system")
        self.runs_log = Path(cfg.log_dir()) / "process-runs.jsonl"
        # В тексте (cmdline, ExecStart) за корнем — «/» или разделитель слова оболочки:
        # `<проект>2`, `<проект>~`, `<проект>+old` — чужие каталоги.
        self.own = re.compile(r"(?<![\w.-])" + re.escape(self.project) + r"(?=[/\s;:'\"&|)<>,]|$)")

    def inside(self, path: str) -> bool:
        """Путь внутри корня: граница только по «/» — любой иной символ продолжает имя."""
        return path == self.project or path.startswith(self.project + "/")


def door(name: str, default: str) -> list[str]:
    return shlex.split(os.environ.get(name) or default)


def call(prefix: list[str], *args: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run([*prefix, *args], capture_output=True, text=True, timeout=120)
    except FileNotFoundError as err:
        return subprocess.CompletedProcess([*prefix, *args], 127, "", str(err))


def systemctl(*args: str) -> subprocess.CompletedProcess:
    return call(door("HARNESS_SWITCH_SYSTEMCTL", "sudo -n /usr/bin/systemctl"), *args)


def query(*args: str) -> subprocess.CompletedProcess:
    return call(door("HARNESS_SWITCH_SYSTEMCTL_QUERY", "systemctl"), *args)


def tmux(*args: str) -> subprocess.CompletedProcess:
    return call(door("HARNESS_SWITCH_TMUX", "tmux"), *args)


# ── файл состояния ─────────────────────────────────────────────────────────
def read_state(path: Path) -> tuple[str, dict]:
    """("on", {}) | ("off", запись) | ("broken", {"почему": …})."""
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return "on", {}
    except OSError as err:
        return "broken", {"почему": f"файл состояния не прочитан: {err}"}
    try:
        record = json.loads(raw)
    except ValueError:
        return "broken", {"почему": "файл состояния не разбирается как JSON"}
    if not isinstance(record, dict):
        return "broken", {"почему": f"в файле состояния не запись, а {type(record).__name__}"}
    return "off", record


def write_state(path: Path, record: dict) -> None:
    # Атомарно: ворота читают файл на каждом запуске cron и не должны видеть половину.
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


# ── разбор своего ──────────────────────────────────────────────────────────
def unit_values(path: Path, keys: tuple[str, ...]) -> list[str]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    pairs = (line.partition("=") for line in lines)
    return [value for key, _, value in pairs if key.strip() in keys]


def own_units(s: Setup) -> list[str]:
    """Свои службы по ExecStart/WorkingDirectory, таймеры — по своей службе."""
    services = {p.name for p in s.unit_dir.glob("*.service")
                if any(s.own.search(v) for v in unit_values(p, ("ExecStart", "WorkingDirectory")))}
    timers = set()
    for p in s.unit_dir.glob("*.timer"):
        target = (unit_values(p, ("Unit",)) or [p.stem + ".service"])[0].strip()
        if target in services:
            timers.add(p.name)
    return sorted(services | timers)


def own_cron(s: Setup) -> list[str]:
    out = call(door("HARNESS_SWITCH_CRONTAB", "crontab"), "-l").stdout
    pattern = re.compile(r"(?<![\w.-])" + re.escape(s.project) + r"/scripts/run-background\.sh\s+(\S+)")
    ids = (pattern.search(line) for line in out.splitlines() if not line.lstrip().startswith("#"))
    return sorted({m.group(1) for m in ids if m})


@dataclass(frozen=True)
class Sessions:
    own: dict[str, list[int]]       # имя → pane_pid панелей; все панели внутри корня
    foreign: list[str]              # хоть одна панель вне корня


def read_sessions(s: Setup) -> Sessions:
    """Сессии судятся по pane_current_path каждой панели, а не по имени."""
    out = tmux("list-panes", "-a", "-F", PANE_FORMAT)
    panes: dict[str, list[tuple[int, str]]] = {}
    if out.returncode == 0:                               # сервера нет — сессий нет
        for row in (line.split("\t") for line in out.stdout.splitlines()):
            if len(row) == 3 and row[1].isdigit():
                panes.setdefault(row[0], []).append((int(row[1]), row[2]))
    own = {name: [pid for pid, _ in rows] for name, rows in panes.items()
           if all(s.inside(path) for _, path in rows)}
    return Sessions(own=own, foreign=sorted(set(panes) - set(own)))


def parse_stat(text: str) -> tuple[str, int, int]:
    """comm, ppid, sid из /proc/<pid>/stat: имя в скобках может содержать пробелы."""
    rest = text.rsplit(")", 1)[1].split()
    return text[text.index("(") + 1:text.rindex(")")], int(rest[1]), int(rest[3])


def readlink_or_empty(path: Path) -> str:
    try:
        return os.readlink(path)
    except OSError:
        return ""


def namespaces(entry: Path) -> tuple[str, str]:
    return os.readlink(entry / "ns" / "mnt"), os.readlink(entry / "ns" / "pid")


def read_cgroup(entry: Path) -> tuple[str, ...]:
    try:
        lines = (entry / "cgroup").read_text(errors="replace").splitlines()
    except OSError:
        return ()
    return tuple(part for line in lines for part in line.rpartition("::")[2].split("/") if part)


def read_proc(entry: Path, ours: tuple[str, str]) -> Proc | None:
    """Процесс из своего пространства имён; чужой (или без доступа) — не наш, None."""
    try:
        if namespaces(entry) != ours:
            return None
        comm, ppid, sid = parse_stat((entry / "stat").read_text())
        raw = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
    except (OSError, ValueError, IndexError):
        return None                                       # процесс ушёл между листингом и чтением
    return Proc(int(entry.name), ppid, sid, readlink_or_empty(entry / "cwd"),
                readlink_or_empty(entry / "exe"), " ".join(raw.split()) or f"[{comm}]", read_cgroup(entry))


def read_procs(s: Setup) -> list[Proc]:
    custom = os.environ.get("HARNESS_SWITCH_PROCS")
    if custom:                                            # таблица заглушки: pid, ppid, cgroup, cwd, cmdline
        rows = (line.split("\t", 4) for line in call(shlex.split(custom)).stdout.splitlines())
        return [Proc(int(r[0]), int(r[1]), int(r[0]), r[3], "", r[4], (r[2],)) for r in rows if len(r) == 5]
    ours = namespaces(s.proc_root / "self")
    found = (read_proc(entry, ours) for entry in s.proc_root.iterdir() if entry.name.isdigit())
    return [p for p in found if p]


def kept_main_pids(s: Setup, units: list[str]) -> dict[str, int]:
    pids = {}
    for unit in (u for u in s.keep if u in units):
        out = query("show", "-p", "MainPID", "--value", unit).stdout.strip()
        if out.isdigit() and int(out) > 0:
            pids[unit] = int(out)
    return pids


def children_of(procs: list[Proc]) -> dict[int, list[Proc]]:
    tree: dict[int, list[Proc]] = {}
    for p in procs:
        tree.setdefault(p.ppid, []).append(p)
    return tree


def descendants(tree: dict[int, list[Proc]], roots: set[int], same_sid: int | None = None) -> set[int]:
    """Потомки roots по ppid, транзитивно; same_sid — идти только по процессам этого sid."""
    found: set[int] = set()
    frontier = set(roots)
    while frontier:
        frontier = {c.pid for pid in frontier for c in tree.get(pid, ())
                    if c.pid not in found and (same_sid is None or c.sid == same_sid)}
        found |= frontier
    return found


def legit_of_kept(procs: list[Proc], mains: dict[str, int]) -> dict[str, tuple[int, set[int]]]:
    """Законное в оставляемом юните: MainPID и его потомки с тем же sid (curl, jq, sleep цикла)."""
    by_pid = {p.pid: p for p in procs}
    tree = children_of(procs)
    legit = {}
    for unit, pid in mains.items():
        sid = by_pid[pid].sid if pid in by_pid else None
        legit[unit] = (pid, descendants(tree, {pid}, sid) if sid is not None else set())
    return legit


def spared_pids(procs: list[Proc]) -> set[int]:
    """Не трогаются: мы сами, наши предки и потомки."""
    parent = {p.pid: p.ppid for p in procs}
    spared = {os.getpid()}
    pid = parent.get(os.getpid())
    while pid and pid not in spared:
        spared.add(pid)
        pid = parent.get(pid)
    return spared | descendants(children_of(procs), {os.getpid()})


@dataclass(frozen=True)
class Census:
    marked: dict[int, tuple[str, Proc]]     # pid → (метка, процесс): нарушители
    kept: dict[str, tuple[int, set[int]]]   # оставляемый юнит → (MainPID, его законные дети)


def mark_of(s: Setup, p: Proc, units: list[str], kept: list[str], pane_set: set[int]) -> str | None:
    """Первая подходящая метка: юнит → sid → сессия → путь (потомок ставится отдельно)."""
    if any(u in p.cgroup for u in [*units, s.checks_slice]):
        return "юнит"
    if any(u in p.cgroup for u in kept):
        return "sid"
    if p.pid in pane_set:
        return "сессия"
    if any(s.inside(x) for x in (p.cwd, p.exe)) or s.own.search(p.cmdline):
        return "путь"
    return None


def take_census(s: Setup, units: list[str], kept: list[str], sessions: Sessions) -> Census:
    procs = read_procs(s)
    tree = children_of(procs)
    legit = legit_of_kept(procs, kept_main_pids(s, kept))
    exempt = {p for main, kids in legit.values() for p in (main, *kids)} | spared_pids(procs)
    panes = {pid for pids in sessions.own.values() for pid in pids if pid > 1}
    pane_set = panes | descendants(tree, panes)
    marks = {p.pid: m for p in procs if p.pid not in exempt and p.pid > 1
             and (m := mark_of(s, p, units, kept, pane_set))}
    seeds = {pid for pid, m in marks.items() if m in ("сессия", "путь")}
    for pid in descendants(tree, seeds) - set(marks) - exempt:
        marks[pid] = "потомок"
    by_pid = {p.pid: p for p in procs}
    return Census(marked={pid: (m, by_pid[pid]) for pid, m in sorted(marks.items())}, kept=legit)


@dataclass
class Survey:
    units: list[str]        # свои, кроме оставляемых
    kept: list[str]
    cron: list[str]
    sessions: Sessions
    census: Census


def survey(s: Setup) -> Survey:
    every = own_units(s)
    units, kept = [u for u in every if u not in s.keep], [u for u in every if u in s.keep]
    sessions = read_sessions(s)
    return Survey(units=units, kept=kept, cron=own_cron(s), sessions=sessions,
                  census=take_census(s, units, kept, sessions))


def is_active(unit: str) -> bool:
    return query("is-active", unit).stdout.strip() == "active"


def timers_first(units: list[str]) -> list[str]:
    return sorted(units, key=lambda u: (not u.endswith(".timer"), u))


# ── команды ────────────────────────────────────────────────────────────────
def cmd_list(s: Setup) -> int:
    found = survey(s)
    for name in found.units:
        print(f"юнит {name}")
    for name in found.kept:
        print(f"оставлен {name}")
    for job in found.cron:
        print(f"cron {job}")
    for name in found.sessions.own:
        print(f"сессия {name}")
    for pid, (_, p) in found.census.marked.items():
        print(f"процесс {pid} {p.cmdline}")
    print(f"итого: юнитов {len(found.units)}, cron {len(found.cron)}, "
          f"сессий {len(found.sessions.own)}, процессов {len(found.census.marked)}")
    return OK


def living_own(s: Setup, found: Survey) -> list[int]:
    # Карта панелей — до закрытия сессий: после него pane_pid уже не спросить,
    # а выжившая панель должна остаться в счёте.
    return list(take_census(s, found.units, found.kept, found.sessions).marked)


def stop_processes(s: Setup, found: Survey) -> None:
    for pid in living_own(s, found):
        call(door("HARNESS_SWITCH_KILL", "kill"), "-TERM", str(pid))
    if s.grace > 0:
        time.sleep(s.grace)
    for pid in living_own(s, found):
        call(door("HARNESS_SWITCH_KILL", "kill"), "-KILL", str(pid))


def set_menu() -> bool:
    default = f"{sys.executable} {HERE / 'bot-commands.py'} --поставить"
    return call(door("HARNESS_SWITCH_MENU", default)).returncode == 0


def cmd_off(s: Setup, who: str, repeat: bool) -> int:
    kind, old = read_state(s.state_file)
    if repeat and kind == "on":
        print("харнес включён — повторять нечего")
        return OK
    found = survey(s)
    if found.sessions.foreign:
        print("на сервере tmux есть сессия вне корня харнеса: "
              + ", ".join(found.sessions.foreign) + " — ничего не тронуто: закройте её и выключите снова")
        return FOREIGN_SESSION
    if not found.units:
        print("своих юнитов не найдено — ничего не тронуто (разбор пуст)", file=sys.stderr)
        return EMPTY
    if kind == "off":                                     # повтор: список «было активно» не затирать
        record = old
    else:
        record = {"состояние": "выключен", "кто": who, "ts": int(time.time()), "проект": s.project,
                  "было_активно": [u for u in found.units if is_active(u)], "сессия": s.session}
    write_state(s.state_file, record)                     # первым: сторожа не поднимут останавливаемое
    for unit in timers_first(found.units):
        systemctl("stop", unit)
    for name in found.sessions.own:
        tmux("kill-session", "-t", "=" + name)
    stop_processes(s, found)

    still_active = [u for u in found.units if is_active(u)]
    left = list(still_active)
    left += [f"сессия {name}" for name in read_sessions(s).own]
    left += [f"процесс {pid}" for pid in living_own(s, found)]
    if not set_menu():
        left.append("меню")
    record.update({"остановлено": {"юнитов": len(found.units) - len(still_active),
                                   "процессов": len(found.census.marked)},
                   "не_остановлено": left})
    write_state(s.state_file, record)
    print(f"харнес выключен: юнитов {len(found.units)}, процессов {len(found.census.marked)}")
    if left:
        print("не остановлено: " + ", ".join(left))
    return PARTIAL if left else OK


def start_plan(s: Setup, kind: str, record: dict, units: list[str]) -> list[str]:
    """Что запускать: записанное при выключении, иначе разбор без служб, которые гонит таймер."""
    planned = record.get("было_активно") if kind == "off" else None
    if not planned:
        driven = {u[:-6] + ".service" for u in units if u.endswith(".timer")}
        planned = [u for u in units if u not in driven]
    plan = list(planned)
    if AGENT_UNIT in units and AGENT_UNIT not in plan:
        plan.append(AGENT_UNIT)                           # включение обязано поднять сессию
    return sorted(plan, key=lambda u: (u.endswith(".timer"), u != AGENT_UNIT, u))


def wait_session(s: Setup) -> bool:
    deadline = time.monotonic() + s.session_wait
    while True:
        if tmux("has-session", "-t", "=" + s.session).returncode == 0:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.5)


def cmd_on(s: Setup) -> int:
    if s.install_id and (s.purge_root / s.install_id).exists():
        print(f"идёт снос ({s.purge_root / s.install_id}) — включать нечего, ничего не тронуто")
        return PURGING
    kind, record = read_state(s.state_file)
    if kind == "broken":
        print(f"файл состояния был битым: {record['почему']}")
    units = [u for u in own_units(s) if u not in s.keep]
    if not units:
        print("своих юнитов не найдено — ничего не тронуто (разбор пуст)", file=sys.stderr)
        return EMPTY
    s.state_file.unlink(missing_ok=True)                  # ворота открываются до старта
    failed = []
    for unit in start_plan(s, kind, record, units):
        if not is_active(unit) and systemctl("start", unit).returncode != 0:
            failed.append(unit)
    if not wait_session(s):
        failed.append(f"сессия {s.session} не поднялась")
    if not set_menu():
        failed.append("меню")
    print("харнес включён" if not failed else "харнес включён не целиком")
    if failed:
        print("не поднялось: " + ", ".join(failed))
    return PARTIAL if failed else OK


def silence_snapshots(s: Setup, window: float) -> tuple[Survey, dict[int, tuple[str, Proc]]]:
    """Снимки каждые шаг секунд, последний — в конце окна. Ответ: последний разбор и
    все pid, которых не было в первом снимке (даже умершие до конца окна)."""
    deadline = time.monotonic() + window
    first = latest = survey(s)
    fresh: dict[int, tuple[str, Proc]] = {}
    while time.monotonic() < deadline:
        time.sleep(max(0.0, min(s.silence_step, deadline - time.monotonic())))
        latest = survey(s)
        fresh.update({pid: v for pid, v in latest.census.marked.items()
                      if pid not in first.census.marked and pid not in fresh})
    return latest, fresh


def runs_since(s: Setup, since: float) -> list[str]:
    """Записи run-background.sh с начала окна, кроме process.skip: при выключенном
    обёртка обязана только пропускать. Журнала нет — обёртка не писала вовсе."""
    try:
        lines = s.runs_log.read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return []
    found = []
    for line in reversed(lines):                          # журнал растёт по времени
        try:
            record = json.loads(line)
            when = datetime.fromisoformat(record["ts"]).timestamp()
        except (ValueError, KeyError, TypeError):
            continue
        if when < int(since):
            break
        if record.get("src") == RUNS_SRC and record.get("event") != "process.skip":
            found.append(f"{(record.get('data') or {}).get('id', '?')} {record.get('event')}")
    return found[::-1]


def kept_summary(found: Survey) -> str:
    parts = []
    for unit in found.kept:
        legit = found.census.kept.get(unit)
        name = unit.removesuffix(".service")
        parts.append(f"{name} (pid {legit[0]}, своих детей {len(legit[1])})" if legit else name)
    return ", ".join(parts) or "нет"


def cmd_silence(s: Setup, window: float) -> int:
    began = time.time()
    found, fresh = silence_snapshots(s, window)
    runs = runs_since(s, began)
    active = [u for u in found.units if is_active(u)]
    for pid, (mark, p) in found.census.marked.items():
        print(f"нарушитель {pid} {mark} {p.cmdline}")
    for pid, (mark, p) in fresh.items():
        print(f"новый {pid} {mark} {p.cmdline}")
    for unit in active:
        print(f"активен {unit}")
    for run in runs:
        print(f"запуск {run}")
    print(f"тишина: юнитов {len(active)}, процессов {len(found.census.marked)}, "
          f"сессий {len(found.sessions.own)}, новых за {window:g} с {len(fresh)}, "
          f"запусков {len(runs)}; оставлены: {kept_summary(found)}")
    quiet = not (active or found.census.marked or found.sessions.own or fresh or runs)
    return OK if quiet else PARTIAL


def cmd_status(s: Setup, as_json: bool) -> int:
    kind, record = read_state(s.state_file)
    if kind == "on":
        line, code, data = "включён", OK, {"состояние": "включён"}
    elif kind == "broken":
        line, code, data = f"битый: {record['почему']}", BROKEN, {"состояние": "битый", **record}
    else:
        when = time.strftime("%d.%m %H:%M", time.localtime(int(record.get("ts") or 0)))
        line, code, data = f"выключен {when} ({record.get('кто', '?')})", PARTIAL, record
    print(json.dumps(data, ensure_ascii=False) if as_json else line)
    return code


def parse(argv: list[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="harness-switch.py", description=__doc__.split("\n")[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    for flag, dest in (("--выключить", "off"), ("--включить", "on"), ("--состояние", "status"),
                       ("--работает", "running"), ("--список", "list"), ("--selftest", "selftest")):
        mode.add_argument(flag, dest=dest, action="store_true")
    mode.add_argument("--тишина", dest="silence", nargs="?", const=-1.0, default=None, metavar="СЕК", type=float)
    ap.add_argument("--кто", dest="who", choices=("владелец", "смена"), default="смена")
    ap.add_argument("--повтор", dest="repeat", action="store_true")
    ap.add_argument("--json", dest="as_json", action="store_true")
    return ap.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse(argv)
    if args.selftest:
        probe = HERE / "test_harness_switch.py"
        return subprocess.run([sys.executable, str(probe), "--скрипт", str(Path(__file__).resolve())]).returncode
    s = Setup()
    if args.silence is not None:
        return cmd_silence(s, s.silence_s if args.silence < 0 else args.silence)
    if args.running:
        return OK if read_state(s.state_file)[0] == "on" else PARTIAL
    if args.status:
        return cmd_status(s, args.as_json)
    if args.list:
        return cmd_list(s)
    if args.off:
        return cmd_off(s, args.who, args.repeat)
    return cmd_on(s)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
