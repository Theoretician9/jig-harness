#!/usr/bin/env python3
"""Проба: очередь слияния перезапускает службы харнеса, чей код задела влитая ветка.

Служба держит код, с которым её запустили: без перезапуска панель и бот живут на прежнем сутками,
а гейт «внешние вызовы» отказывает из-за них поезду и чужим пачкам. Кто на старом коде, считает сам
гейт (stale_code), второго списка служб нет.

Стенд — свой временный каталог: проект со службами, подставные systemctl и sudo первыми в PATH
пишут свои доводы в файл. Настоящие службы и sudo не зовутся.
Дверь мутаций: MERGE_QUEUE_PY — merge-queue.py под пробой.
Прогон: python3 scripts/test_merge_queue_panel_restart.py   Код: 0 — все прошли.
"""
import importlib.util
import inspect
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from selftest_cases import Cases  # noqa: E402

QUEUE = Path(os.environ.get("MERGE_QUEUE_PY") or HERE / "merge-queue.py")
PANEL, BOT, WALL = "harness-panel.service", "harness-dispatcher.service", "harness-firewall.service"
AGENT, ALIEN = "harness-agent.service", "harness-alien.service"
STARTED, EDITED = 1_000_000, 2_000_000   # служба запущена раньше, чем правлен слитый файл

stand = Path(tempfile.mkdtemp(prefix="harness-run-mq-panel-"))
project, units, calls, bins = stand / "app", stand / "units", stand / "calls", stand / "bin"
bins.mkdir()
(bins / "systemctl").write_text(f'''#!/usr/bin/env bash
cd "{units}" || exit 9
unit="${{*: -1}}"
case "$1" in
  list-units) for u in *; do echo "$u loaded active running стенд"; done ;;
  show) if [ "$3" = ControlGroup ]; then cat "$unit/cgroup" 2>/dev/null; else unit=$2
          echo "ActiveEnterTimestamp=@$(cat "$unit/start")"; echo "ActiveState=$(cat "$unit/state")"
          p=$(cat "$unit/exec"); echo "ExecStart={{ path=$p ; argv[]=$p ; ignore_errors=no }}"; fi ;;
  is-active) cat "$unit/state" ;;
  restart) echo "restart $unit" >> "{calls}"
    [ ! -e "$unit/refuses" ] || {{ echo "отказ стенда" >&2; exit 1; }}
    [ ! -e "$unit/crashes" ] || echo activating > "$unit/state"
    date +%s > "$unit/start" ;;
esac
''', encoding="utf-8")
(bins / "sudo").write_text(f'''#!/usr/bin/env bash
[ "$1" = -n ] || exit 9
shift
if [ "$1" = -l ]; then [ ! -e "{units}/${{*: -1}}/no-right" ]; exit; fi
[ ! -e "{units}/${{*: -1}}/no-right" ] || echo "sudo без права" >> "{calls}"
exec "$@"
''', encoding="utf-8")
for tool in bins.iterdir():
    tool.chmod(0o755)
os.environ["PATH"] = f"{bins}:{os.environ['PATH']}"

spec = importlib.util.spec_from_file_location("merge_queue_under_probe", QUEUE)
queue = importlib.util.module_from_spec(spec)
spec.loader.exec_module(queue)
queue.SERVICE_SETTLE_SECONDS = queue.MESSAGE_WAIT_SECONDS = 0
queue.CGROUP_ROOT = stand / "cgroup"

FILES = {
    "harness/panel/server.py": "import state\n", "harness/panel/state.py": "def f():\n    import modes\n",
    "harness/panel/test_state.py": "", "scripts/lib/modes.py": "", "scripts/lib/unused.py": "",
    "scripts/tg-dispatcher.sh": 'source "$HARNESS_SCRIPTS/lib/dispatcher_words.sh"\nsource "$X/lib/common.sh"\n',
    "scripts/lib/dispatcher_words.sh": "", "scripts/lib/common.sh": "",
    "scripts/firewall-docker-ports.sh": "", "scripts/start-agent.sh": "", "../app2/scripts/alien.sh": "",
}
ENTRIES = {PANEL: "harness/panel/server.py", BOT: "scripts/tg-dispatcher.sh", WALL: "scripts/firewall-docker-ports.sh",
           AGENT: "scripts/start-agent.sh", ALIEN: "../app2/scripts/alien.sh"}


def deliver(ctx, entry) -> None:
    """Перезапуск служб после слияния; падение очереди — провал своего случая, а не обрыв пробы."""
    try:
        queue.restart_touched_services(ctx, entry)
    except ValueError as error:
        entry.report.fields["оставлено"].append(f"упала: {error}")


def run(*changes: str, marks: dict | None = None, texts: dict | None = None) -> types.SimpleNamespace:
    """Слитая ветка правила changes: перезапуски, «оставлено» и тревоги. marks — метки стенда на юните."""
    for old in (project, units, stand / "app2", stand / "queue"):
        shutil.rmtree(old, ignore_errors=True)
    calls.write_text("", encoding="utf-8")
    for name, text in FILES.items():
        path = Path(os.path.normpath(project / name))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text((texts or {}).get(name, text), encoding="utf-8")
        when = EDITED if name in changes else STARTED - 100
        os.utime(path, (when, when))
    for unit, entry in ENTRIES.items():
        (units / unit).mkdir(parents=True)
        for name, text in (("start", STARTED), ("state", "active"), ("exec", os.path.normpath(project / entry))):
            (units / unit / name).write_text(f"{text}\n", encoding="utf-8")
    for unit, (mark, text) in (marks or {}).items():
        (units / unit / mark).write_text(text, encoding="utf-8")
    entry = types.SimpleNamespace(changes=[("M", name) for name in changes],
                                  report=types.SimpleNamespace(fields={"оставлено": []}))
    ctx = types.SimpleNamespace(project=project, log_dir=stand, queue_dir=stand / "queue")
    deliver(ctx, entry)
    alarms = [json.loads(path.read_text(encoding="utf-8")) for path in (stand / "queue").glob("тревоги/*")]
    return types.SimpleNamespace(calls=calls.read_text(encoding="utf-8").splitlines(),
                                 left=entry.report.fields["оставлено"], alarms=alarms, ctx=ctx, entry=entry)


def named(done, unit: str, words: str) -> bool:
    return len(done.left) == 1 and unit in done.left[0] and words in done.left[0]


c = Cases()
for unit, path, why in ((PANEL, "harness/panel/server.py", "панель: её файл запуска"),
                        (PANEL, "harness/panel/state.py", "панель: модуль рядом"),
                        (PANEL, "scripts/lib/modes.py", "панель: библиотека через модуль"),
                        (BOT, "scripts/tg-dispatcher.sh", "диспетчер: его файл запуска"),
                        (BOT, "scripts/lib/dispatcher_words.sh", "диспетчер: его часть"),
                        (BOT, "scripts/lib/common.sh", "диспетчер: библиотека через source"),
                        (WALL, "scripts/firewall-docker-ports.sh", "файрвол: отработавшая служба")):
    done = run(path)
    c.check(f"{why} — один перезапуск только её", ([f"restart {unit}"], [], []), (done.calls, done.left, done.alarms))
done = run("harness/panel/server.py", "scripts/tg-dispatcher.sh")
c.check("задеты две службы — перезапущены обе", [f"restart {BOT}", f"restart {PANEL}"], sorted(done.calls))
deliver(done.ctx, done.entry)
c.check("вторая ветка пачки с тем же кодом — без второго перезапуска", 2,
        len(calls.read_text(encoding="utf-8").splitlines()))
done = run("scripts/lib/unused.py", "harness/panel/test_state.py", "docs/x.md")
c.check("код, которого службы не берут, — никого", ([], []), (done.calls, done.left))
done = run("scripts/start-agent.sh")
c.check("сессия смены не перезапускается", ([], []), (done.calls, done.left))
done = run("../app2/scripts/alien.sh")
c.check("служба соседнего проекта с похожим именем каталога не затронута", ([], []), (done.calls, done.left))
os.utime(project / "scripts/firewall-docker-ports.sh", (EDITED, EDITED))
os.utime(project / "scripts/tg-dispatcher.sh", (STARTED - 100,) * 2)
calls.write_text("", encoding="utf-8")
done.entry.changes = [("M", "scripts/tg-dispatcher.sh")]
deliver(done.ctx, done.entry)
c.check("старый код не от этой ветки — служба не её", "", calls.read_text(encoding="utf-8"))

for name in ("scripts/tg-dispatcher.sh", "scripts/lib/dispatcher_words.sh"):
    done = run(name, texts={name: "if then\n"})
    c.check(f"битый синтаксис {name} — тревога без перезапуска", ([], True, 1),
            (done.calls, named(done, BOT, name), len(done.alarms)))
done = run("harness/panel/state.py", texts={"harness/panel/state.py": "def (\n"})
c.check("битый модуль панели — тревога без перезапуска", ([], True, 1),
        (done.calls, named(done, PANEL, "state.py"), len(done.alarms)))
done = run("scripts/firewall-docker-ports.sh", marks={WALL: ("no-right", "")})
c.check("права sudo нет — команда не звана, служба и команда названы", ([], True, []),
        (done.calls, named(done, WALL, f"sudo systemctl restart {WALL}"), done.alarms))
done = run("harness/panel/server.py", marks={PANEL: ("refuses", "")})
c.check("перезапуск отказан — тревога с причиной", ([f"restart {PANEL}"], True, 1),
        (done.calls, named(done, PANEL, "отказ стенда"), len(done.alarms)))
done = run("harness/panel/server.py", marks={PANEL: ("crashes", "")})
c.check("служба не поднялась — тревога", (True, 1), (named(done, PANEL, "не поднялась"), len(done.alarms)))
(units / PANEL / "state").write_text("active\n", encoding="utf-8")
(units / PANEL / "crashes").unlink(missing_ok=True)
(units / PANEL / "start").write_text(f"{STARTED}\n", encoding="utf-8")
deliver(done.ctx, done.entry)
c.check("поднялась следующим слиянием — тревога снята", [], list((stand / "queue").glob("тревоги/*")))

nested = stand / "cgroup" / "bot" / "child"
nested.mkdir(parents=True)
(nested.parent / "cgroup.procs").write_text(f"{os.getpid()}\n", encoding="utf-8")
for keeper in ("merge-queue.py", "release-train.py", "update.py", "tmux", "session-warden.sh", "panel-expose.sh"):
    (stand / keeper).write_text("import time\ntime.sleep(600)\n", encoding="utf-8")
    process = subprocess.Popen([sys.executable, str(stand / keeper)])
    (nested / "cgroup.procs").write_text(f"{process.pid}\n", encoding="utf-8")
    done = run("scripts/tg-dispatcher.sh", marks={BOT: ("cgroup", "/bot\n")})
    c.check(f"в cgroup службы идёт {keeper} — тревога без перезапуска", ([], True, 1),
            (done.calls, named(done, BOT, keeper), len(done.alarms)))
    process.kill()
    process.wait()
(nested / "cgroup.procs").write_text("", encoding="utf-8")
done = run("scripts/tg-dispatcher.sh", marks={BOT: ("cgroup", "/bot\n")})
c.check("в cgroup только свои процессы службы — перезапуск", [f"restart {BOT}"], done.calls)
done = run("scripts/tg-dispatcher.sh", marks={BOT: ("cgroup", "/missing\n")})
c.check("cgroup не читается — тревога, слияние не упало", ([], 1), (done.calls, len(done.alarms)))
(stand / "tg_processing").write_text("77 1\n", encoding="utf-8")
for offset, why, want in ((77, "диспетчер посреди сообщения — тревога без перезапуска", ([], 1)),
                          (78, "диспетчер сообщение разобрал — перезапуск", ([f"restart {BOT}"], 0))):
    (stand / "tg_offset").write_text(f"{offset}\n", encoding="utf-8")
    done = run("scripts/tg-dispatcher.sh")
    c.check(why, want, (done.calls, len(done.alarms)))
(stand / "tg_offset").write_text("77\n", encoding="utf-8")
c.check("диспетчер посреди сообщения — панель перезапущена", [f"restart {PANEL}"], run("harness/panel/server.py").calls)
c.check("deliver_merged зовёт перезапуск служб", True,
        "restart_touched_services(ctx, entry)" in inspect.getsource(queue.deliver_merged))

shutil.rmtree(stand, ignore_errors=True)
c.recall()
print(f"{'ВСЁ ЗЕЛЁНОЕ' if c.ok else 'ЕСТЬ КРАСНЫЕ'}: путей {c.paths}, провалов {c.failures}")
sys.exit(0 if c.ok else 1)
