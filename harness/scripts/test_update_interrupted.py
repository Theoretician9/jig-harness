#!/usr/bin/env python3
"""Обновлятор переживает перезапуск службы-родителя, а оборванная постановка видна и откатывается.

Откуда. Находка копии сети 23.12.2026: владелец ответил «обновить», диспетчер запустил
update.py фоном, тот после раскладки перезапустил диспетчер — и systemd (KillMode=control-group)
убил его вместе со службой: `setsid` из cgroup не выводит. Остались 316 разложенных файлов без
ворот «после», без коммита укладки, без постановка.json; `--сверить` отвечал «стоит последняя
версия», откат — «записи нет».

Диспетчер перезапускает и сам раскладчик — циклом в конце раскладки, до возврата в update.py.
Поэтому пакет стенда несёт НАСТОЯЩИЙ хвост раскладчика: новая версия — нынешний, прежняя —
цикл прошлых выпусков.

Договор:
  * раскладчик свою службу не перезапускает, а называет с командой;
  * служба, в cgroup которой идёт обновлятор, перезапускается последним действием процесса —
    после ворот, коммита укладки, записи и вести владельцу; прочие — до ворот, как прежде;
  * постановка.json ложится до первого изменения пакета с меткой «не закончена»;
  * `--сверить`: незаконченная без живого обновлятора — код 4, с живым — код 5;
  * update-watch по коду 4 откатывает и владелец узнаёт итог; по коду 5 не трогает ничего;
  * сбой итоговой записи не делает вставшую версию оборванной; команда сторожа не откатывает
    законченную; весть об откате — до перезапуска; отказ своего перезапуска узнаёт владелец;
  * незаконченная запись, которую не прочесть, — код 6, слова владельцу и отложенный файл;
  * диспетчер при старте зовёт тот же ход фоном: канал не ждёт отката, сеть и новая версия не
    трогаются, неудачный откат не заводит петлю «перезапуск — старт — откат».

Стенд: обновлятор — отдельный процесс, `sudo` подставной: на перезапуск диспетчера убивает
процессы «его cgroup» (список pid в файле), как systemd. Живые службы не зовутся.
Хук коммита стенда зовёт настоящий check-external-callers.py с подставным `systemctl`: диспетчер
«на старом коде» с каждой раскладки до своего перезапуска.

Дверь. RAZLOZHIT_UNDER_TEST — судимый раскладчик (умолчание — пакетный). Правки раскладчика в
нём нет — проба красная: выпуск с новым update.py и прежним раскладчиком из канала не встаёт.

    python3 scripts/test_update_interrupted.py      # 0 — падений 0, 1 — красная
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


def installer_path() -> Path:
    """Раскладчик живёт только в пакете. Спрашивается до стенда: тот снимает HARNESS_STARTER."""
    named = os.environ.get("RAZLOZHIT_UNDER_TEST")
    if named:
        return Path(named)
    beside = HERE.parent / "razlozhit-harnes.sh"
    if beside.is_file():
        return beside
    asked = subprocess.run([sys.executable, "-c", "import config; print(config.katalog_paketa())"],
                           env={**os.environ, "PYTHONPATH": str(HERE / "lib")}, capture_output=True, text=True)
    return Path(asked.stdout.strip()) / "harness" / "razlozhit-harnes.sh"


INSTALLER = installer_path()
import test_update_layout_commit as lc  # noqa: E402
sys.path.insert(0, str(HERE / "lib"))
import demon_parts  # noqa: E402

CHILD = "--обновлятор"
DOOR = "--дверь"
DISPATCHER = "harness-dispatcher.service"
QUIET = "harness/тихий.txt"        # правка копии в пакете: обновление этого файла не меняло
QUIET_EDIT = "правка копии\n"
DISPATCHER_SH = HERE / "tg-dispatcher.sh"
WATCHER = HERE.parent / "harness" / "demons" / "update-watch.sh"
check = lc.check
# Цикл раскладчика прошлых выпусков, дословно: его исполняет откат на прежний пакет.
OLD_TAIL = r"""while read -r unit; do
  if sudo -n systemctl restart "$unit" 2>/dev/null; then
    echo "перезапущена служба на старом коде: $unit"
  else
    echo "ВНИМАНИЕ: $unit работает на старом коде, прав на рестарт нет — выполните: sudo systemctl restart $unit"
  fi
done < <(python3 "$PROJECT_DIR/scripts/check-external-callers.py" 2>/dev/null \
  | sed -n 's/.*Перезапустить: sudo systemctl restart \([^ ]*\).*/\1/p' | sort -u)
"""


TAIL = ""   # нынешний хвост раскладчика, main берёт его из пакета


def current_tail() -> str:
    """Абзац судимого раскладчика с перезапуском служб."""
    text = demon_parts.text_at(INSTALLER)
    found = [part for part in text.split("\n\n")
             if 'systemctl restart "$unit"' in part]
    if len(found) != 1:
        raise SystemExit(f"ПРОБА КРАСНАЯ: абзацев с перезапуском служб в {INSTALLER} — {len(found)}, ждали 1")
    if "/proc/self/cgroup" not in found[0]:
        raise SystemExit(f"ПРОБА КРАСНАЯ: в {INSTALLER} нет правки «раскладка не перезапускает свою службу» — "
                         f"обновление из канала убьёт само себя. Правка идёт в пакет раньше update.py")
    # Абзац читает `derived`, заданную выше, в другом абзаце: определение берётся из самого раскладчика.
    defined = re.findall(r"(?m)^derived=\S+$", text)
    if len(defined) != 1:
        raise SystemExit(f"ПРОБА КРАСНАЯ: определений derived в {INSTALLER} — {len(defined)}, ждали 1")
    return f"{defined[0]}\n{found[0]}\n"


def stale_units(project: Path, *units: str) -> None:
    """Ответ судьи свежести: эти службы на старом коде."""
    (project / "scripts" / "check-external-callers.py").write_text(
        "".join(f"print('    {unit}: работает на старом коде. Перезапустить: sudo systemctl restart {unit}')\n"
                for unit in units), encoding="utf-8")


def door(root: str, project: str, forward: str = "") -> int:
    """Дверь укладки стенда: её зовёт раскладчик пакета."""
    shutil.rmtree(lc.STAND, ignore_errors=True)
    archive = Path(os.environ["HARNESS_LAYOUT_ARCHIVE"])
    if forward:
        lc.lay_rollback(Path(project), archive, Path(forward))
    else:
        lc.lay_forward(Path(project), archive)
    # Код диспетчера переписан: старше порога судьи свежести (5 с), пока службу не перезапустят.
    newer = (Path(root) / "служба-запущена").stat().st_mtime + 60
    os.utime(Path(project) / "scripts" / DISPATCHER_SH.name, (newer, newer))
    with open(Path(root) / "ход", "a", encoding="utf-8") as steps:
        steps.write("откат разложен\n" if forward else "разложено\n")
    return 0


# ---- процесс обновлятора --------------------------------------------------

def child(plan_file: str, argv: list) -> int:
    """update.main стенда: раскладка, ворота и канал подменены, остальное настоящее."""
    shutil.rmtree(lc.STAND, ignore_errors=True)
    plan = json.loads(Path(plan_file).read_text(encoding="utf-8"))
    os.environ.update(plan["env"])
    root, project, update = Path(plan["root"]), Path(plan["project"]), lc.update
    die = plan.get("die", "")
    with open(root / "cgroup.procs", "a", encoding="utf-8") as procs:
        procs.write(f"{os.getpid()}\n")

    def note(name: str, text: str) -> None:
        with open(root / name, "a", encoding="utf-8") as handle:
            handle.write(text + "\n")
    note("зовы", " ".join(argv))

    def lay(archive=None, rollback_of=None):
        if rollback_of is not None:
            if die == "откат ждёт канала":
                wait_until((root / "канал-слушает").exists)
            if die == "откат падает":
                note("ход", "откат упал")
                return False, []
            laid = bool(update._launch_layout(archive, rollback_of))
            if die == "откат убит":
                os.kill(os.getpid(), signal.SIGKILL)
            if die == "откат с исключением":
                raise subprocess.TimeoutExpired("install-new.py", 300)
            return laid, []
        if die == "до раскладки":
            os.kill(os.getpid(), signal.SIGKILL)
        return bool(update._launch_layout(archive)), []

    def gates(только=None):
        laid = "разложено" in read(root / "ход")
        note("ход", "ворота после" if laid else "ворота до")
        if laid and die == "ворота после":
            os.kill(os.getpid(), signal.SIGKILL)
        if laid and die == "ждать":
            time.sleep(WAIT_LIMIT)
        if laid and die == "итог не пишется":   # каталог на месте файла: запись не ляжет и под root
            next((root / "копии" / "раскладка").glob("*/journal.tsv")).with_name("постановка.json").mkdir()
        return Counter({"сторож на деле": 1}) if laid and die == "красная" else Counter()

    def ask_updates() -> dict:
        note("сеть", "спрошено")
        head = lc.git(Path(plan["package"]), "rev-parse", "HEAD").stdout.strip()
        return {"есть новое": head != plan["new"], "коммит": plan["new"], "дата": "сегодня"}

    def record(archive, entry):
        if die == "до путей укладки" and "уложено" in entry:
            os.kill(os.getpid(), signal.SIGKILL)
        return write_record(archive, entry)

    def broken_copy(_folder):
        raise OSError("стенд: копия не снимается")

    def synced(descriptor):
        note("диск", "fsync")
        real_sync(descriptor)

    def replaced(source, target):
        name = Path(target).name.rpartition(".не-")[1]
        if name:   # журнал событий кладёт заменой и свой кэш — запись постановки это не он
            note("диск", f"replace {name}")
        real_replace(source, target)
    write_record, update._записать_постановку = update._записать_постановку, record
    real_sync, os.fsync = os.fsync, synced
    real_replace, os.replace = os.replace, replaced
    if die == "копия с исключением":
        update._снять_копию = broken_copy
    update.RESTART_TIMEOUT_SEC = 2
    real_kill = subprocess.Popen.kill

    def kill(process):   # sudo — процесс root: агенту ядро его убить не даёт
        if process.args[0] == "sudo":
            raise PermissionError(1, "Operation not permitted")
        real_kill(process)
    subprocess.Popen.kill = kill
    update.CGROUP_FILE = root / "cgroup"
    update.спросить_обновления = ask_updates
    update._разложить_пакет = lay
    # Обёртка `_lay_out_and_sweep` настоящая: откат мимо неё не гасит тревоги снятых сторожей.
    update._sweep_orphan_alerts = lambda: note("сироты", "погашены")
    update._ВоротаЭтапов = type("StandGates", (update._ВоротаЭтапов,), {"__call__": staticmethod(gates)})
    update._сказать_владельцу = lambda text: note("канал", text)
    update._спросить_владельца = lambda *_a, **_k: 1
    update.root_part_left = lambda: []
    update.select_tail = lambda files: []
    update._перезапуститься_новой_версией = lambda argv: None
    update._дописать_номер_бота = lambda: None
    update._report_install = lambda *_a, **_k: ""
    update.config_backfill.after_install = lambda *_a, **_k: []
    update.cold_paths_check = lambda *_: ""
    update.clear_rotation_request = lambda: None
    update._ask_about_seed = lambda *_: None
    update._занят_выкат = lambda: False
    update.замок_раскладки = lambda: ""
    update.записать_версию = lambda sha: note("версия", sha)
    return update.main(argv)


# ---- стенд ----------------------------------------------------------------

def read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def make_package(root: Path, stand: Path, project: Path, tail: str) -> tuple:
    def installer(text: str) -> None:
        lc.write(root, "harness/razlozhit-harnes.sh",
                 f'set -euo pipefail\nPROJECT_DIR="{project}"\necho $$ >> "{stand}/cgroup.procs"\n'
                 f'[ "${{1:-}}" != --откат ] || shift\n'
                 f'"{sys.executable}" "{Path(__file__).resolve()}" {DOOR} "{stand}" "{project}" "$@"\n'
                 + text.replace("/proc/self/cgroup", str(stand / "cgroup")))
    root.mkdir(parents=True)
    installer(OLD_TAIL)
    lc.git(root, "init", "-q", "-b", "master", ".")
    lc.git(root, "config", "user.email", "проба@харнес")
    lc.git(root, "config", "user.name", "проба")
    lc.write(root, "harness/правило.txt", "первая\n")
    lc.write(root, QUIET, "как в пакете\n")
    lc.git(root, "add", "-A")
    lc.git(root, "commit", "-q", "-m", "первый")
    old = lc.git(root, "rev-parse", "HEAD").stdout.strip()
    lc.git(root, "checkout", "-q", "-b", "новая")
    lc.write(root, "harness/правило.txt", "вторая\n")
    installer(tail)
    lc.git(root, "commit", "-q", "-am", "второй")
    new = lc.git(root, "rev-parse", "HEAD").stdout.strip()
    lc.git(root, "checkout", "-q", "master")
    lc.write(root, QUIET, QUIET_EDIT)
    return old, new


class Stand:
    def __init__(self, name: str, die: str = "", cgroup: str = f"/system.slice/{DISPATCHER}", kills: bool | None = None):
        self.root = lc.STAND / name
        self.project, self.package = self.root / "проект", self.root / "пакет"
        # Как pre-commit-gate.sh: коммит укладки до гейта внешних вызовов не доходит, коммит отката — да.
        lc.make_project(self.project, '#!/bin/bash\n[ -z "${HARNESS_LAYOUT_COMMIT:-}" ] || exit 0\n'
                                      f'systemctl is-active проба > "{self.root}/хук-systemctl"\n'
                                      f'exec "{sys.executable}" "{HERE / "check-external-callers.py"}" >&2\n')
        stale_units(self.project, DISPATCHER)
        started, script = self.root / "служба-запущена", self.project / "scripts" / DISPATCHER_SH.name
        started.touch()
        script.touch()
        with open(self.project / ".git" / "info" / "exclude", "a", encoding="utf-8") as exclude:
            exclude.write(f"/scripts/check-external-callers.py\n/scripts/{script.name}\n")
        self.old, self.new = make_package(self.package, self.root, self.project, TAIL)
        for part in ("bin", "журналы/locks", "копии", "scripts", "hb"):
            (self.root / part).mkdir(parents=True)
        passport, conf = self.root / "install.conf", self.root / "harness.conf"
        passport.write_text(f'PROJECT_NAME="стенд"\nPROJECT_DIR="{self.project}"\n'
                            f'LOG_DIR="{self.root / "журналы"}"\nHEARTBEAT_DIR="{self.root / "hb"}"\n',
                            encoding="utf-8")
        conf.write_text(f'BACKUP_DIR="{self.root / "копии"}"\nUPDATE_MODE="auto"\n', encoding="utf-8")
        (self.root / "cgroup").write_text(f"0::{cgroup}\n", encoding="utf-8")
        kills = DISPATCHER in cgroup if kills is None else kills
        self.script("bin/crontab", "exit 1\n")
        self.script("bin/systemctl",
                    f'case "$1" in\n'
                    f'  list-units) echo "{DISPATCHER} loaded active running стенд" ;;\n'
                    f'  show) echo ActiveState=active\n'
                    f'        echo "ActiveEnterTimestamp=$(date -r "{started}" "+%F %T %z")"\n'
                    f'        echo "ExecStart={{ path={script} ; argv[]={script} ; }}" ;;\n'
                    f'  *) echo настоящий ;;\nesac\n')
        # Вопрос о праве (`-l`) отвечает сам и перезапуском не считается.
        self.script("bin/sudo", f'case "$*" in *" restart "*) ;; *) exit 1 ;; esac\n'
                                f'[ "$2" != -l ] || {{ [ ! -e "{self.root}/sudo-без-права" ]; exit; }}\n'
                                f'case "$*" in *{DISPATCHER}*)\n'
                                f'  [ ! -e "{self.root}/sudo-отказ" ] || exit 1\n'
                                f'  [ ! -e "{self.root}/sudo-висит" ] || exec sleep 6 ;;\nesac\n'
                                f'echo "перезапуск ${{@: -1}}" >> "{self.root}/ход"\n'
                                f'case "$*" in *{DISPATCHER}*)\n'
                                f'  touch -r "{script}" "{started}"\n'
                                f'  [ {int(kills)} = 1 ] && xargs -r kill -9 < "{self.root}/cgroup.procs" ;;\n'
                                f'esac\nexit 0\n')
        self.env = {"HARNESS_HOME": str(self.root), "HARNESS_INSTALL_CONF": str(passport),
                    "HARNESS_CONF": str(conf), "LOG_DIR": str(self.root / "журналы"),
                    "HARNESS_STARTER": str(self.package), "HARNESS_EVOLUTION_FINDING": str(lc.FINDING_DOOR),
                    "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}"}
        self.plan(die)

    def script(self, rel: str, body: str) -> None:
        path = self.root / rel
        path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
        path.chmod(0o755)

    def plan(self, die: str) -> None:
        (self.root / "план.json").write_text(json.dumps(
            {"env": self.env, "root": str(self.root), "project": str(self.project),
             "package": str(self.package), "new": self.new, "die": die}, ensure_ascii=False), encoding="utf-8")

    def start(self, *argv: str) -> subprocess.Popen:
        (self.root / "cgroup.procs").unlink(missing_ok=True)
        return subprocess.Popen([sys.executable, str(Path(__file__).resolve()), CHILD,
                                 str(self.root / "план.json"), *argv], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)

    def run(self, *argv: str) -> tuple:
        proc = self.start(*argv)
        out, _ = proc.communicate(timeout=WAIT_LIMIT)
        return proc.returncode, out

    def core(self) -> None:
        """scripts/update.py стенда — тот же процесс обновлятора."""
        (self.root / "scripts" / "update.py").write_text(
            "import os, sys\n"
            f"os.execv(sys.executable, [sys.executable, {str(Path(__file__).resolve())!r}, {CHILD!r}, "
            f"{str(self.root / 'план.json')!r}, *sys.argv[1:]])\n", encoding="utf-8")
        self.script("scripts/tg_send.sh", f'printf "%s\\n" "$*" >> "{self.root}/канал"\n')

    def shell_env(self) -> dict:
        return {**os.environ, **self.env, "PROJECT_DIR": str(self.root), "HEARTBEAT_DIR": str(self.root / "hb"),
                "UPDATE_MODE": "auto"}

    def watch(self, *argv: str) -> str:
        """Настоящий update-watch.sh."""
        self.core()
        return self.watch_core(*argv)

    def watch_core(self, *argv: str) -> str:
        done = subprocess.run(["bash", str(WATCHER), *argv], env=self.shell_env(), capture_output=True, text=True, timeout=WAIT_LIMIT,
                              stdin=subprocess.DEVNULL)
        return done.stdout + done.stderr

    def steps(self) -> list:
        return read(self.root / "ход").splitlines()

    def told(self) -> str:
        return read(self.root / "канал")

    def record(self) -> dict:
        root = self.root / "копии" / "раскладка"
        found = [p for p in (*root.glob("*.не-закончена.json"), *root.glob("*/постановка.json")) if p.is_file()]
        return json.loads(read(found[0])) if found else {}

    def package_state(self) -> tuple:
        return (lc.git(self.package, "rev-parse", "HEAD").stdout.strip(), read(self.package / QUIET))

    def laid(self) -> str:
        return read(self.project / "harness/a.txt")


class Dispatcher:
    """Настоящий tg-dispatcher.sh на подставном Bot API: каждый getUpdates — отметка времени."""

    def __init__(self, stand: Stand):
        self.polls: list = []
        polls = self.polls

        class Api(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = b'{"ok": true, "result": {"message_id": 1}}'
                if self.path.endswith("/getUpdates"):
                    polls.append(time.monotonic())
                    time.sleep(0.5)
                    body = b'{"ok": true, "result": []}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Api)
        self.server.handle_error = lambda *_: None   # убитый диспетчер рвёт свой getUpdates
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        root = stand.root
        (root / "panel").mkdir(exist_ok=True)
        (root / "token").write_text("000:СТЕНДОВЫЙ", encoding="utf-8")
        demons = root / "harness" / "demons"
        demons.mkdir(parents=True, exist_ok=True)
        (demons / WATCHER.name).symlink_to(WATCHER)
        stand.script("bin/tmux", "exit 0\n")
        env = {**stand.shell_env(), "TG_CHAT_ID": "777000", "TG_TOKEN_FILE": str(root / "token"),
               "PANEL_STATE_DIR": str(root / "panel"), "HARNESS_PANEL_STATE": str(root / "panel"),
               "HARNESS_SWITCH_STATE_DIR": str(root / "panel"), "TMUX_SESSION": f"proba-upd-{os.getpid()}",
               "TG_API_BASE": f"http://127.0.0.1:{self.server.server_address[1]}"}
        self.out = open(root / "dispatcher.out", "w", encoding="utf-8")
        self.proc = subprocess.Popen(["bash", str(DISPATCHER_SH)], env=env, stdin=subprocess.DEVNULL,
                                     stdout=self.out, stderr=subprocess.STDOUT, start_new_session=True)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.proc.wait()
        self.out.close()
        self.server.shutdown()


# Предел ожидания события, а не его срок: на занятой машине первый опрос канала приходил через 29 с.
WAIT_LIMIT = 300.0


def wait_until(ready, limit: float = WAIT_LIMIT) -> bool:
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if ready():
            return True
        time.sleep(0.2)
    return False


# ---- случаи ---------------------------------------------------------------

def parent_restart_cases() -> None:
    print("— О-а. перезапуск службы-родителя посреди постановки")
    s = Stand("родитель")
    _, out = s.run("--поставить")
    check("О-а) прочие службы — до ворот, служба-родитель — последним шагом",
          ["ворота до", "разложено", "перезапуск harness-panel.service", "перезапуск harness-sentinel.timer",
           "ворота после", f"перезапуск {DISPATCHER}"], s.steps())
    check("О-а) коммит укладки есть", f"Укладка харнеса {s.old[:7]} → {s.new[:7]}", lc.head_subject(s.project))
    check("О-а) владелец узнал итог", True, "Харнес обновлён до" in s.told())
    check("О-а) запись законченная", (s.new, False),
          (s.record().get("коммит"), bool(s.record().get("не закончена"))))
    check("О-а) процесс дошёл до своего итога", True, "[обновление] поставлено:" in out)

    print("— О-б. обновлятор вне служб (крон): диспетчер перезапущен до ворот, как прежде")
    s = Stand("крон", cgroup="/system.slice/cron.service")
    code, _ = s.run("--поставить")
    check("О-б) порядок шагов прежний",
          ["ворота до", "разложено", f"перезапуск {DISPATCHER}", "перезапуск harness-panel.service",
           "перезапуск harness-sentinel.timer", f"перезапуск {DISPATCHER}", "ворота после"], s.steps())
    check("О-б) поставлено", 0, code)


def interrupted_cases() -> None:
    print("— О-в. обрыв после раскладки: состояние видно, сторож откатывает и говорит")
    s = Stand("обрыв", die="ворота после")
    code, _ = s.run("--поставить")
    check("О-в) обновлятор убит", -signal.SIGKILL, code)
    check("О-в) запись есть и не закончена", (s.old, s.new, True),
          (s.record().get("прежний"), s.record().get("коммит"), s.record().get("не закончена")))
    code, out = s.run("--сверить")
    check("О-в) --сверить: код 4, не «стоит последняя версия»", (4, False), (code, "стоит последняя" in out))
    s.plan("")
    log = s.watch()
    check("О-в) сторож откатил: проект и пакет прежние, правка копии в пакете цела",
          ("a v1\n", (s.old, QUIET_EDIT)), (s.laid(), s.package_state()))
    check("О-в) владелец узнал, что постановка оборвалась и откачена", (True, True),
          ("оборвал" in s.told(), "откат на" in s.told()))
    check("О-в) коммит отката поверх укладки", f"Откат укладки {s.new[:7]} → {s.old[:7]}", lc.head_subject(s.project))
    check("О-в) в тот же проход новую не ставит", False, "Харнес обновлён" in s.told())
    code, _ = s.run("--сверить")
    check("О-в) незаконченной больше нет: --сверить снова «есть новое»", ({}, 3), (s.record(), code))
    if lc.cases.failures:
        print(log[-1500:])

    print("— О-г. обрыв до раскладки: проект не тронут, возвращён только пакет")
    s = Stand("до-раскладки", die="до раскладки")
    s.run("--поставить")
    s.plan("")
    code, _ = s.run("--откатить")
    check("О-г) откат прошёл", 0, code)
    check("О-г) пакет прежний, правка копии цела", (s.old, QUIET_EDIT), s.package_state())
    check("О-г) раскладка отката и перезапуск не звались", ["ворота до"], s.steps())

    print("— О-д. «обновить» поверх оборванной: сперва откат, словами")
    s = Stand("повтор", die="ворота после")
    s.run("--поставить")
    s.plan("")
    s.run("--поставить")
    check("О-д) откачено, владельцу сказано", ("a v1\n", True), (s.laid(), "оборвал" in s.told()))
    s.run("--поставить")
    check("О-д) следующая постановка встаёт", ("a v2\n", True), (s.laid(), "Харнес обновлён" in s.told()))

    print("— О-е. обрыв посреди отката: повторный откат доводит")
    s = Stand("обрыв-отката", die="ворота после")
    s.run("--поставить")
    s.plan("откат убит")
    s.watch("--оборвана")
    check("О-е) откат оборван после раскладки: запись на месте", True, s.record().get("не закончена"))
    s.plan("")
    s.watch("--оборвана")
    check("О-е) откат доведён", ("a v1\n", (s.old, QUIET_EDIT), {}), (s.laid(), s.package_state(), s.record()))
    check("О-е) коммит отката есть", f"Откат укладки {s.new[:7]} → {s.old[:7]}", lc.head_subject(s.project))
    # Архив оборванного отката занят: второй ход в него смешал бы копии двух раскладок.
    check("О-е) у второго отката свой архив", 2, len(list((s.root / "копии" / "раскладка").glob("*-откат"))))

    print("— О-к. два отката подряд сорвались: копия до обновления переживает уборку, правки хозяина возвращаются")
    s = Stand("сорванные-откаты", die="ворота после")
    s.run("--поставить")
    s.plan("")
    lock, first = s.package / ".git" / "index.lock", Path(s.record()["копия"])
    lock.touch()    # git reset отказывает: откат снял свою копию и встал до чтения прежней
    codes = [s.run("--откатить")[0] for _ in range(2)]
    lock.unlink()
    judged = subprocess.run([sys.executable, HERE / "lib" / "copy_seal.py", "surplus", first.parent,
                             "обновление-" + "[0-9]" * 8 + "-" + "[0-9]" * 6, "2", "--records", first.parent / "раскладка"],
                            capture_output=True, text=True)
    for name in judged.stdout.split():
        shutil.rmtree(first.parent / name)
    check("О-к) БОЛЬНОЙ: оба отката отказали, копия до обновления на месте", (False, True, 0, 3),
          (0 in codes, first.is_dir(), judged.returncode, len(list(first.parent.glob("обновление-*")))))
    s.run("--откатить")
    check("О-к) третий откат вернул и пакет, и правку хозяина", ("a v1\n", (s.old, QUIET_EDIT), {}),
          (s.laid(), s.package_state(), s.record()))
    s = Stand("копии-нет", die="ворота после")
    s.run("--поставить")
    s.plan("")
    shutil.rmtree(s.record()["копия"])
    s.run("--откатить")
    check("О-к) копии нет — владельцу сказано, что правки не возвращены", True, "не возвращены: копии" in s.told())

    print("— О-л. обновление сменило число хранения копий — владелец узнаёт прежнее и новое")
    s = Stand("число-копий")
    archive = s.root / "снимки"
    archive.mkdir()
    (archive / "harness.conf.до").write_text("BACKUP_KEEP_DAYS=14\nBACKUP_DBS=\"a=pg парольА\"\nULEY=1\n", encoding="utf-8")
    (archive / "harness.conf.после").write_text("BACKUP_KEEP_DAYS=3\nBACKUP_DBS=\"a=pg парольБ\"\nBACKUP_UPDATE_KEEP=2\nULEY=2\n", encoding="utf-8")
    words = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import update; from pathlib import Path; "
                            "print(update._retention_words(Path(sys.argv[2])))", HERE, archive], capture_output=True, text=True).stdout
    check("О-л) БОЛЬНОЙ: в вести было и стало, чужих ключей нет, сказано, как вернуть", (True, False, True),
          ("BACKUP_KEEP_DAYS: было 14, стало 3" in words, any(w in words for w in ("ULEY", "UPDATE_KEEP", "пароль")), "Вернуть своё число" in words))

    print("— О-и. пакет после обрыва увели руками: один отказ, и обновления не заперты")
    s = Stand("увели", die="ворота после")
    s.run("--поставить")
    s.plan("")
    lc.git(s.package, "commit", "-q", "--allow-empty", "-m", "своё поверх")
    s.watch()
    code, _ = s.run("--сверить")
    check("О-и) отказ назван владельцу, запись закрыта, код 4 не держится", (True, {}, 3),
          ("Откат не сделан" in s.told(), s.record(), code))


def neighbour_cases() -> None:
    print("— О-ж. живой обновлятор: сторож его не трогает")
    s = Stand("живой", die="ждать")
    proc = s.start("--поставить")
    try:
        wait_until(lambda: "ворота после" in s.steps() or proc.poll() is not None)
        code, out = s.run("--сверить")
        check("О-ж) --сверить: код 5, не «стоит последняя версия»", (5, False), (code, "стоит последняя" in out))
        s.watch()
        check("О-ж) сторож не откатывал и молчит", ("a v2\n", ""), (s.laid(), s.told()))
    finally:
        proc.kill()
        proc.communicate()

    print("— О-з. штатный откат по красным записи не оставляет")
    s = Stand("красная", die="красная")
    code, _ = s.run("--поставить")
    check("О-з) не поставлено, проект прежний", (-signal.SIGKILL, "a v1\n"), (code, s.laid()))
    check("О-з) незаконченной записи нет", {}, s.record())
    check("О-з) служба-родитель перезапущена последней", f"перезапуск {DISPATCHER}", (s.steps() or ["пусто"])[-1])


def dispatcher_start_cases() -> None:
    print("— О-к. старт диспетчера находит оборванную: откат фоном, канал его не ждёт")
    s = Stand("старт", die="ворота после")
    s.run("--поставить")
    s.plan("откат ждёт канала")
    s.core()
    with Dispatcher(s) as d:
        polled = wait_until(lambda: d.polls)
        check("О-к) канал слушает, пока откат идёт", (True, False), (polled, "откат разложен" in s.steps()))
        (s.root / "канал-слушает").touch()
        wait_until(lambda: "оборвал" in s.told() and not s.record())
        check("О-к) откачено и сказано без суточного сторожа", ("a v1\n", True, {}),
              (s.laid(), "оборвал" in s.told(), s.record()))
        check("О-к) диспетчер жив", None, d.proc.poll())

    print("— О-л. оборванной нет: старт не спрашивает сеть и новую не ставит")
    s = Stand("старт-чисто")
    s.core()
    with Dispatcher(s) as d:
        wait_until(lambda: "--оборвана" in read(s.root / "зовы") and d.polls)
        time.sleep(3)   # лишний зов после ответа «нет» успел бы прийти
        check("О-л) ядро спрошено один раз; ни сети, ни постановки, журнал сторожа пуст",
              ("--оборвана\n", "", [], ""), (read(s.root / "зовы"), read(s.root / "сеть"), s.steps(), read(s.root / "журналы" / "update-watch.log")))

    print("— О-м. ядро обновления сломано: диспетчер всё равно слушает")
    s = Stand("старт-сломан")
    s.script("scripts/update.py", "raise SystemExit(1)\n")
    with Dispatcher(s) as d:
        check("О-м) канал слушает", (True, None), (wait_until(lambda: len(d.polls) > 2), d.proc.poll()))

    print("— О-н. раскладка отката не удалась: сказано, запись закрыта до перезапуска — петли нет")
    s = Stand("петля", die="ворота после")
    s.run("--поставить")
    s.plan("откат падает")
    s.run("--откатить")
    check("О-н) владелец узнал о неудаче", True, "раскладка прежней версии не удалась" in s.told())
    check("О-н) перезапуск — последним, запись закрыта", (f"перезапуск {DISPATCHER}", {}),
          (s.steps()[-1], s.record()))


def installer_tail_cases() -> None:
    print("— К1. хвост раскладчика: свою службу называет, прочие перезапускает")
    for name, cgroup, restarted in (
            ("из-службы", f"/system.slice/{DISPATCHER}", ["перезапуск harness-panel.service"]),
            ("вложенная", f"/system.slice/{DISPATCHER}/ветка", ["перезапуск harness-panel.service"]),
            ("руками", "/user.slice/session-1.scope", [f"перезапуск {DISPATCHER}", "перезапуск harness-panel.service"])):
        s = Stand(f"хвост-{name}", cgroup=cgroup, kills=False)
        stale_units(s.project, DISPATCHER, "harness-panel.service")
        done = subprocess.run(["bash", "-euo", "pipefail", "-c", TAIL.replace("/proc/self/cgroup", str(s.root / "cgroup"))],
                              env={**os.environ, **s.env, "PROJECT_DIR": str(s.project)}, capture_output=True, text=True)
        check(f"К1) {name}: перезапущены", (0, restarted), (done.returncode, s.steps()))
        check(f"К1) {name}: своя названа с командой", len(restarted) == 1,
              f"sudo systemctl restart {DISPATCHER}" in done.stdout)


    s = Stand("хвост-без-права", cgroup="/user.slice/session-1.scope", kills=False)
    stale_units(s.project, "harness-panel.service")
    (s.root / "sudo-без-права").touch()
    done = subprocess.run(["bash", "-euo", "pipefail", "-c", TAIL], env={**os.environ, **s.env, "PROJECT_DIR": str(s.project)},
                          capture_output=True, text=True)
    check("К1) БОЛЬНОЙ: права нет — перезапуск под sudo не зван, команда названа", ([], True),
          (s.steps(), "sudo systemctl restart harness-panel.service" in done.stdout))


def review_cases() -> None:
    print("— К2. итоговая запись не легла: вставшее обновление не откатывается")
    s = Stand("итог", die="итог не пишется")
    s.run("--поставить")
    s.plan("")
    s.watch("--оборвана")
    check("К2) версия стоит, оборванной нет", ("a v2\n", 0), (s.laid(), s.run("--оборвана")[0]))
    check("К2) владелец знает и об обновлении, и о сбое записи", (True, True),
          ("Харнес обновлён до" in s.told(), "апись постановки не легла" in s.told()))

    print("— В1. постановку успели закончить между кодом 4 и откатом сторожа")
    s = Stand("гонка")
    s.run("--поставить")
    s.core()
    real = read(s.root / "scripts/update.py")
    (s.root / "scripts/update.py").write_text(
        f"import sys\nif sys.argv[1:] == ['--оборвана']:\n    sys.exit(4)\n{real}", encoding="utf-8")
    before = s.told()
    s.watch_core("--оборвана")
    check("В1) исправная версия стоит, сторож молчит", ("a v2\n", s.new, before),
          (s.laid(), s.package_state()[0], s.told()))

    print("— В2. исключение в откате: сказано, обновления не заперты")
    s = Stand("исключение", die="ворота после")
    s.run("--поставить")
    s.plan("откат с исключением")
    s.watch("--оборвана")
    check("В2) владелец узнал, запись закрыта", (True, {}),
          ("раскладка отката прервана: TimeoutExpired" in s.told(), s.record()))
    s.plan("")
    s.run("--поставить")
    check("В2) следующая постановка встаёт", True, "Харнес обновлён до" in s.told())
    s = Stand("исключение-копии", die="ворота после")
    s.run("--поставить")
    s.plan("копия с исключением")
    s.watch("--оборвана")
    check("В2) исключение до возврата пакета: сказано, запись ждёт повтора", (True, True),
          ("копия не снимается" in s.told(), s.record().get("не закончена")))

    print("— В3. своя служба по cgroup не узнана: весть уходит до перезапуска")
    s = Stand("без-cgroup", die="ворота после", cgroup="/", kills=True)
    s.run("--поставить")
    s.plan("")
    s.watch("--оборвана")
    check("В3) откачено, сказано, запись закрыта", ("a v1\n", True, {}),
          (s.laid(), "оборвал" in s.told(), s.record()))
    check("В3) владельцу названа причина обрыва", True, "cgroup скрыта" in s.told())

    print("— В4. свой перезапуск не удался или висит: владелец узнал")
    for refusal, words in (("sudo-отказ", "не перезапущена"), ("sudo-висит", "не подтвердила перезапуск")):
        s = Stand(refusal)
        (s.root / refusal).touch()
        _, out = s.run("--поставить")
        check(f"В4) {refusal}: после «Харнес обновлён» правда о службе, трассы нет", (True, True, False),
              ("Харнес обновлён до" in s.told(), f"{DISPATCHER} {words}" in s.told(), "Traceback" in out))
    s = Stand("висит-в-откате", cgroup="/system.slice/cron.service")
    s.run("--поставить")
    (s.root / "sudo-висит").touch()
    code, _ = s.run("--откатить")
    check("В4) предел перезапуска в откате: откачено, ложного отказа нет, служба названа", (0, True, False, True),
          (code, "откачено: откат на" in s.told(), "Откат не сделан" in s.told(),
           f"{DISPATCHER} не подтвердила перезапуск" in s.told()))

    print("— В5. обрыв между коммитом укладки и записью её путей")
    s = Stand("пути", die="до путей укладки")
    s.run("--поставить")
    check("В5) коммит укладки есть, путей в записи нет", (f"Укладка харнеса {s.old[:7]} → {s.new[:7]}", False),
          (lc.head_subject(s.project), "уложено" in s.record()))
    s.plan("")
    s.watch("--оборвана")
    check("В5) коммит отката есть, пути чисты", (f"Откат укладки {s.new[:7]} → {s.old[:7]}", []),
          (lc.head_subject(s.project), lc.dirty(s.project, lc.ROLLBACK_PATHS)))

    print("— В6. незаконченная запись не читается: видна, названа, отложена")
    s = Stand("битая", die="ворота после")
    s.run("--поставить")
    check("В6) запись на диске до замены имени", ["fsync", "replace .не-"], read(s.root / "диск").splitlines()[:2])
    s.plan("")
    broken = next((s.root / "копии" / "раскладка").glob("*.не-закончена.json"))
    broken.write_text('{"прежний": "', encoding="utf-8")
    code, out = s.run("--сверить")
    check("В6) --сверить и --оборвана: код 6, не «стоит последняя версия»", (6, 6, False),
          (code, s.run("--оборвана")[0], "стоит последняя" in out))
    s.watch("--оборвана")
    check("В6) владельцу сказано, файл отложен, обновления не заперты", (True, True, 0),
          ("не читается" in s.told(), broken.with_name(broken.name + ".не-читается").is_file(),
           s.run("--оборвана")[0]))


def rollback_commit_cases() -> None:
    print("— Б1. коммит отката при службах на старом коде: гейт внешних вызовов настоящий")
    for name, die, first, second in (
            ("оборванная", "ворота после", "--поставить", "--откатить-оборванную"),
            ("поверх-оборванной", "ворота после", "--поставить", "--поставить"),
            ("по-слову", "", "--поставить", "--откатить"),
            ("по-красным", "красная", "--поставить", None)):
        s = Stand(f"коммит-{name}", die=die)
        s.run(first)
        if second:
            s.plan("")
            s.run(second)
        # Четыре дороги отката; любая мимо `_lay_out_and_sweep` оставляет тревоги снятых сторожей.
        check(f"Б1) {name}: откат погасил тревоги-сироты, постановка — нет", "погашены\n", read(s.root / "сироты"))
        check(f"Б1) {name}: коммит отката есть, пути чисты, отказа не сказано",
              (f"Откат укладки {s.new[:7]} → {s.old[:7]}", [], False),
              (lc.head_subject(s.project), lc.dirty(s.project, lc.ROLLBACK_PATHS),
               "Коммит отката не удался" in s.told()))
        check(f"Б1) {name}: прочие зовы systemctl в хуке — настоящие", "настоящий\n", read(s.root / "хук-systemctl"))

    print("— Б1. гейт судит расписания и при откате: мёртвый файл в crontab коммит останавливает")
    s = Stand("коммит-мёртвый-вызов")
    s.run("--поставить")
    s.script("bin/crontab", f'echo "0 4 * * * {s.project}/scripts/net-takogo.sh"\n')
    s.run("--откатить")
    check("Б1) мёртвый вызов назван отказом коммита", True, "Коммит отката не удался" in s.told())


def main() -> int:
    global TAIL
    try:
        TAIL = current_tail()
        rollback_commit_cases()
        installer_tail_cases()
        review_cases()
        parent_restart_cases()
        interrupted_cases()
        neighbour_cases()
        dispatcher_start_cases()
    finally:
        shutil.rmtree(lc.STAND, ignore_errors=True)
    if lc.cases.ok:
        print(f"падений 0 из {lc.cases.paths} путей")
        return 0
    print(f"ПРОБА КРАСНАЯ: падений {lc.cases.failures} из {lc.cases.paths} путей")
    return 1


if __name__ == "__main__":
    if sys.argv[1:2] == [DOOR]:
        sys.exit(door(*sys.argv[2:]))
    if sys.argv[1:2] == [CHILD]:
        sys.exit(child(sys.argv[2], sys.argv[3:]))
    sys.exit(main())
