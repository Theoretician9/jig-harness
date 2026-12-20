#!/usr/bin/env python3
"""Дорабатывающая смена ротации — не вторая смена ни для одного судьи.

При ротации с преемником старая смена законно живёт в tmux `agent-old-<метка>`
с флагом «дорабатывает» (scripts/lib/rotation_flag.py): владелец велел её
помощников не гасить. Сторож смены её уже исключал, а ворота выката и
one-shift.sh считали голый список основных агентов: 01.12 23:01–23:40 законная
дорабатывающая заперла git push, а one-shift.sh предложил kill руками
(находка sample-34 2026-11-24-rotation-left-old-shift-alive).

Контракт — один судья в scripts/lib/agent_processes.py:
  finishing_agents()  основные агенты, чей pid — потомок панели tmux-сессии из
                      поля `tmux` ЖИВОГО флага с этапом «дорабатывает» (любой роли);
  shift_agents()      main_agents() без них;
  CLI two-agents      судит по shift_agents (код 1 при двух и более);
  CLI finishing-agents  печатает pid дорабатывающих.
Протухший флаг, флаг другого этапа и claude вне сессии флага не исключаются.
deploy_guard.две_смены() и one-shift.sh судят тем же судьёй.

Проба СОЗДАЁТ условие сама: поддельный /proc (AGENT_PROC_ROOT), MainPID
(AGENT_MAINPID), каталог флагов (HARNESS_PANEL_STATE), заглушки tmux/kill/
systemctl первыми в PATH. Заглушка tmux отвечает pid панели по имени сессии
`=<имя>` в доводах; заглушка kill только пишет журнал. Поддельные pid выше
kernel.pid_max — сигнал по ошибке не дотянется ни до кого живого.
"""
import getpass
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path(__file__).resolve().parent.parent
LIB = ROOT / "scripts" / "lib" / "agent_processes.py"
ONE_SHIFT = ROOT / "scripts" / "one-shift.sh"
GUARD = ROOT / "scripts" / "deploy_guard.py"

PID_MAX = int(pathlib.Path("/proc/sys/kernel/pid_max").read_text().strip())
BASE = PID_MAX + 1000
UID = os.getuid()
CLAUDE_EXE = "/usr/lib/node_modules/@anthropic-ai/claude-code/bin/claude.exe"
EXE_BY_COMM = {"claude": CLAUDE_EXE, "tmux: server": "/usr/bin/tmux", "systemd": "/usr/lib/systemd/systemd"}

INIT = BASE + 1
MAINPID = BASE + 400
SERVER = BASE + 500
PANE_NEW = BASE + 510
NEW = BASE + 520
PANE_OLD = BASE + 610
OLD = BASE + 620
OLD_SUB = BASE + 630
PANE_STRAY = BASE + 710
STRAY = BASE + 720
OTHER_SERVER = BASE + 800
OTHER = BASE + 820

OLD_TMUX = "agent-old-1764619260"
PANES = {"agent": PANE_NEW, OLD_TMUX: PANE_OLD, "agent-stray": PANE_STRAY}
CLAUDE_ARGV = ["claude", "--dangerously-skip-permissions"]


def shared_server(parent: int) -> list:
    """Живая форма ротации: ОДИН сервер tmux, панели новой и старой смены под ним
    (старая сессия переименована, сервер тот же). (pid, ppid, comm, argv)."""
    return [
        (SERVER, parent, "tmux: server", ["tmux", "new-session", "-d"]),
        (PANE_NEW, SERVER, "bash", ["-bash"]),
        (NEW, PANE_NEW, "claude", CLAUDE_ARGV),
        (PANE_OLD, SERVER, "bash", ["-bash"]),
        (OLD, PANE_OLD, "claude", CLAUDE_ARGV),
        (OLD_SUB, OLD, "claude", ["claude", "-p", "--strict-mcp-config"]),
    ]


ROOTS = [(INIT, 0, "systemd", ["/sbin/init"])]
CRON = ROOTS + shared_server(INIT)  # MainPID=0: подняты сторожем через cron
UNIT = ROOTS + [(MAINPID, INIT, "bash", ["bash", "scripts/start-agent.sh"])] + shared_server(MAINPID)
STRAY_TREE = [(PANE_STRAY, SERVER, "bash", ["-bash"]), (STRAY, PANE_STRAY, "claude", CLAUDE_ARGV)]
UNRELATED = [  # вторая смена на своём сервере без всякого флага
    (OTHER_SERVER, INIT, "tmux: server", ["tmux", "new-session", "-d"]),
    (OTHER_SERVER + 10, OTHER_SERVER, "bash", ["-bash"]),
    (OTHER, OTHER_SERVER + 10, "claude", CLAUDE_ARGV),
]

STALE_MIN = 30
FLAG_LIVE = {"сессия": "sid-old", "этап": "дорабатывает", "tmux": OLD_TMUX, "роль": "оркестратор",
             "преемник": "sid-new", "помощников": 2}

bad = 0


def judge(why: str, got, want) -> None:
    global bad
    if got == want:
        print(f"  ок    {why}")
    else:
        bad += 1
        print(f"  ПЛОХО {why}: вышло {got!r}, ждали {want!r}")


def build_proc(root: pathlib.Path, procs: list) -> None:
    for pid, ppid, comm, argv in procs:
        d = root / str(pid)
        d.mkdir(parents=True)
        (d / "exe").symlink_to(EXE_BY_COMM.get(comm, "/bin/bash"))
        (d / "comm").write_text(comm + "\n")
        (d / "status").write_text(f"Name:\t{comm}\nPid:\t{pid}\nPPid:\t{ppid}\n"
                                  f"Uid:\t{UID}\t{UID}\t{UID}\t{UID}\n")
        (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")


# Заглушка tmux: pid панели по имени сессии «=<имя>» в любом доводе
# (list-panes и display-message); has-session — код по наличию сессии;
# list-panes -a — все панели.
TMUX_STUB = r"""#!/usr/bin/env python3
import json, os, sys
with open(os.path.join(os.environ["STUB_LOG_DIR"], "tmux.log"), "a") as f:
    f.write(" ".join(sys.argv[1:]) + "\n")
panes = json.loads(os.environ["FAKE_TMUX_PANES"])
if "-a" in sys.argv:  # list-panes -a: «pid имя» всех панелей
    for name, pane in panes.items():
        print(pane, name)
    sys.exit(0)
target = next((a for a in sys.argv[1:] if a.startswith("=")), "")
name = target[1:].split(":")[0]
if name not in panes:
    sys.exit(1)
if "has-session" not in sys.argv:
    print(panes[name])
"""
KILL_STUB = r"""#!/usr/bin/env python3
import os, sys
with open(os.path.join(os.environ["STUB_LOG_DIR"], "kill.log"), "a") as f:
    f.write(" ".join(sys.argv[1:]) + "\n")
"""
SYSTEMCTL_STUB = r"""#!/usr/bin/env python3
import os, sys
with open(os.path.join(os.environ["STUB_LOG_DIR"], "systemctl.log"), "a") as f:
    f.write(" ".join(sys.argv[1:]) + "\n")
if "MainPID" in " ".join(sys.argv):
    print(os.environ.get("AGENT_MAINPID", "0"))
"""


def put_flag(state_dir: pathlib.Path, flag: dict | None, age_min: float, file_name: str) -> None:
    if flag is None:
        return
    path = state_dir / file_name
    path.write_text(json.dumps(flag, ensure_ascii=False), encoding="utf-8")
    then = time.time() - age_min * 60
    os.utime(path, (then, then))


class Yard:
    """Временный двор: /proc, каталог флагов, заглушки, окружение."""

    def __init__(self, tmp: str, procs: list, mainpid: int, flag: dict | None, age_min: float = 1,
                 file_name: str = "rotation-waits-helpers.json"):
        self.root = pathlib.Path(tmp)
        build_proc(self.root / "proc", procs)
        state = self.root / "panel-state"
        state.mkdir()
        put_flag(state, flag, age_min, file_name)
        for d in ("log/locks", "stublog", "bin"):
            (self.root / d).mkdir(parents=True)
        for name, body in (("tmux", TMUX_STUB), ("kill", KILL_STUB), ("systemctl", SYSTEMCTL_STUB)):
            p = self.root / "bin" / name
            p.write_text(body)
            p.chmod(0o755)
        self.env = dict(os.environ,
                        PATH=f"{self.root / 'bin'}:{os.environ.get('PATH', '/usr/bin:/bin')}",
                        AGENT_PROC_ROOT=str(self.root / "proc"), AGENT_MAINPID=str(mainpid),
                        AGENT_UNIT="harness-agent-probe", AGENT_USER=getpass.getuser(),
                        TMUX_SESSION="agent", FAKE_TMUX_PANES=json.dumps(PANES),
                        STUB_LOG_DIR=str(self.root / "stublog"),
                        HARNESS_PANEL_STATE=str(state), ROTATE_FLAG_STALE_MIN=str(STALE_MIN),
                        ROTATE_SUCCESSOR="1",
                        HARNESS_LOG_DIR=str(self.root / "log"), LOG_DIR=str(self.root / "log"))

    def run(self, argv: list) -> tuple[int, str]:
        done = subprocess.run(argv, capture_output=True, text=True, env=self.env, check=False, timeout=120)
        return done.returncode, done.stdout + done.stderr

    def stub_log(self, name: str) -> list:
        p = self.root / "stublog" / f"{name}.log"
        return p.read_text().splitlines() if p.is_file() else []


def pids_of(out: str) -> set:
    return {int(w) for w in out.split() if w.isdigit()}


judge("поддельные pid выше pid_max и в настоящем /proc их нет",
      any(pathlib.Path(f"/proc/{BASE + k}").exists() for k in range(0, 1000)), False)


# ---------- 1. Судья в agent_processes ----------
print("1. agent_processes: two-agents и finishing-agents")


def lib_case(why: str, procs: list, flag: dict | None, want_rc: int, want_shift: set,
             want_finishing: set, age_min: float = 1, file_name: str = "rotation-waits-helpers.json") -> None:
    with tempfile.TemporaryDirectory() as tmp:
        yard = Yard(tmp, procs, 0, flag, age_min, file_name)
        rc, out = yard.run([sys.executable, str(LIB), "two-agents"])
        judge(f"{why}: two-agents код {want_rc}", rc, want_rc)
        judge(f"{why}: two-agents печатает сменных", pids_of(out), want_shift)
        rc_f, out_f = yard.run([sys.executable, str(LIB), "finishing-agents"])
        judge(f"{why}: finishing-agents код 0", rc_f, 0)
        judge(f"{why}: finishing-agents печатает дорабатывающих", pids_of(out_f) if rc_f == 0 else None,
              want_finishing)


lib_case("живой флаг «дорабатывает»: старая смена исключена", CRON, FLAG_LIVE, 0, {NEW}, {OLD})
lib_case("флаг другой роли (файл с именем tmux роли) тоже исключает", CRON,
         dict(FLAG_LIVE, роль="ревьюер", tmux_роли="agent-reviewer"), 0, {NEW}, {OLD},
         file_name="rotation-waits-helpers.agent-reviewer.json")
lib_case("протухший флаг не исключает", CRON, FLAG_LIVE, 1, {NEW, OLD}, set(), age_min=STALE_MIN + 5)
lib_case("этап «идёт» не исключает", CRON, dict(FLAG_LIVE, этап="идёт"), 1, {NEW, OLD}, set())
lib_case("флага нет: две смены", CRON, None, 1, {NEW, OLD}, set())
lib_case("claude вне сессии флага не исключён", CRON + STRAY_TREE, FLAG_LIVE, 1, {NEW, STRAY}, {OLD})

with tempfile.TemporaryDirectory() as tmp:
    yard = Yard(tmp, CRON, 0, FLAG_LIVE)
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import agent_processes as a; "
            "print(sorted(a.finishing_agents()), sorted(a.shift_agents()))")
    rc, out = yard.run([sys.executable, "-c", code, str(LIB.parent)])
    judge("импорт: finishing_agents() и shift_agents() судят так же, как CLI",
          (rc, out.strip()), (0, f"[{OLD}] [{NEW}]"))


# ---------- 2. Ворота выката ----------
print("2. deploy_guard.две_смены()")

CARRIER_RUNNER = r"""
import json, pathlib, runpy, sys
spec = json.loads(sys.argv[1])
sys.path.insert(0, spec["lib"])
import owner_word
carrier = owner_word.Носитель(папка=pathlib.Path(spec["папка"]), uid=None, паспорт=spec["паспорт"],
                              граница=pathlib.Path(spec["граница"]), окно_мин=spec["окно_мин"],
                              срок_кнопки_мин=spec["срок_кнопки_мин"], ручки=spec["ручки"])
owner_word.носитель = lambda: carrier
sys.argv = spec["argv"]
runpy.run_path(spec["argv"][0], run_name="__main__")
"""


def ask_guard(procs: list, flag: dict | None, age_min: float = 1) -> tuple[int, str]:
    """Ворота «--силой» на своём дереве: занятость снята, остаётся только запрет двух смен."""
    sys.path.insert(0, str(ROOT / "scripts" / "lib"))
    import config as conf
    with tempfile.TemporaryDirectory() as tmp:
        yard = Yard(tmp, procs, 0, flag, age_min)
        live = pathlib.Path(conf.путь_harness_conf())
        own = yard.root / "harness.conf"
        own.write_text((live.read_text(encoding="utf-8") if live.is_file() else "")
                       + "\nDEPLOY_NEEDS_OWNER=0\nPUSH_NEEDS_OWNER=0\n", encoding="utf-8")
        yard.env["HARNESS_CONF"] = str(own)
        log = str(yard.root / "log")
        carrier = {"lib": str(ROOT / "scripts" / "lib"), "папка": log, "граница": str(yard.root),
                   "паспорт": {"AUTONOMY": "semi", "LOG_DIR": log}, "окно_мин": 60,
                   "срок_кнопки_мин": None, "ручки": conf.из_файла(str(own)),
                   "argv": [str(GUARD), "--силой"]}
        return yard.run([sys.executable, "-c", CARRIER_RUNNER, json.dumps(carrier, ensure_ascii=False)])


def banned(out: str) -> bool:
    return "два агента" in out


for why, procs, flag, age, want_banned in (
        ("дорабатывающая по флагу не запирает выкат", CRON, FLAG_LIVE, 1, False),
        ("две несвязанные смены без флага запирают", CRON[:4] + UNRELATED, None, 1, True),
        ("дорабатывающая + несвязанная вторая смена запирают", CRON + UNRELATED, FLAG_LIVE, 1, True),
        ("протухший флаг: запирает", CRON, FLAG_LIVE, STALE_MIN + 5, True),
        ("этап «идёт»: запирает", CRON, dict(FLAG_LIVE, этап="идёт"), 1, True),
):
    rc, out = ask_guard(procs, flag, age)
    judge(f"{why}: запрет двух смен {'есть' if want_banned else 'нет'}", banned(out), want_banned)
    if want_banned:
        judge(f"{why}: rc 1", rc, 1)
    else:
        judge(f"{why}: «--силой» пропускает (rc 0)", rc, 0)
        judge(f"{why}: pid дорабатывающей не назван как вторая смена", str(OLD) in out, False)
    if banned(out) != want_banned:
        print("    ответ ворот: " + out.strip().replace("\n", "\n    ")[-500:])


# ---------- 3. one-shift.sh ----------
print("3. one-shift.sh")


def one_shift(procs: list, mainpid: int, flag: dict | None, args: list, age_min: float = 1):
    with tempfile.TemporaryDirectory() as tmp:
        yard = Yard(tmp, procs, mainpid, flag, age_min)
        # Главную tmux-сессию one-shift берёт из ключа TMUX_SESSION харнеса, не из окружения.
        conf = yard.root / "harness.conf"
        conf.write_text('TMUX_SESSION="agent"\n', encoding="utf-8")
        yard.env["HARNESS_CONF"] = str(conf)
        rc, out = yard.run(["bash", str(ONE_SHIFT), *args])
        return rc, out, yard.stub_log("kill")


for args in ([], ["--dry-run"], ["--grace", "1"]):
    rc, out, kills = one_shift(CRON, 0, FLAG_LIVE, args)
    why = f"MainPID=0, сменная + дорабатывающая, доводы {args or 'нет'}"
    judge(f"{why}: код 0", rc, 0)
    judge(f"{why}: «уже одна смена»", "уже одна смена" in out, True)
    judge(f"{why}: сказано, что дорабатывает по флагу и законна",
          ("дорабатывает" in out, str(OLD) in out, "законн" in out), (True, True, True))
    judge(f"{why}: kill не вызывался ни разу", kills, [])
    judge(f"{why}: ручной «kill -TERM» не предложен", "kill -TERM" in out, False)
    if rc != 0:
        print("    вывод: " + out.strip()[-400:])

rc, out, kills = one_shift(UNIT, MAINPID, FLAG_LIVE, ["--grace", "1"])
judge("юнит, обе смены под его сервером, старая дорабатывает: код 0, «уже одна смена», kill не звался",
      (rc, "уже одна смена" in out, kills), (0, True, []))

rc, out, kills = one_shift(UNIT + UNRELATED, MAINPID, FLAG_LIVE, ["--grace", "1"])
judge("юнит + дорабатывающая под ним + посторонняя смена: закрыта только посторонняя, агент юнита один",
      (rc, [k for k in kills if k.startswith("-TERM")]), (0, [f"-TERM {OTHER}"]))
if rc != 0:
    print("    вывод: " + out.strip()[-400:])

# MainPID=0: смену держит агент панели главной tmux-сессии (agent), прочие сменные лишние;
# законная дорабатывающая (живой флаг) не трогается.
rc, out, kills = one_shift(CRON + STRAY_TREE, 0, FLAG_LIVE, ["--grace", "1"])
judge("MainPID=0, две сменные + дорабатывающая: оставлен агент главной панели, TERM только посторонней",
      (rc, [k for k in kills if k.startswith("-TERM")]), (0, [f"-TERM {STRAY}"]))
judge("MainPID=0, две сменные + дорабатывающая: агент главной панели и дорабатывающая не тронуты",
      [k for k in kills if k.split()[-1] in (str(NEW), str(OLD))], [])

# Протухший флаг — старая смена лишняя (как в ветке юнита), причина видна в выводе.
rc, out, kills = one_shift(CRON, 0, FLAG_LIVE, ["--grace", "1"], age_min=STALE_MIN + 5)
judge("протухший флаг, MainPID=0: старая смена закрыта, агент главной панели не тронут",
      (rc, [k for k in kills if k.startswith("-TERM")]), (0, [f"-TERM {OLD}"]))
judge("протухший флаг, MainPID=0: названы tmux-сессия жертвы и протухший флаг",
      f"{OLD}: tmux {OLD_TMUX}, флаг «дорабатывает» протух" in out, True)

print(f"ИТОГ: плохих {bad}")
sys.exit(1 if bad else 0)
