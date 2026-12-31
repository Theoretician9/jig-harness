#!/usr/bin/env python3
"""test_heavy_slot_remote.py — пул тяжёлых прогонов сам занимает второй сервер.

Стенд: своё дерево git с настоящими heavy-slot.sh, lib/, gates.sh и runner.yaml и подставным клиентом
remote-run.py, который пишет свои вызовы и отвечает по сценарию. Настоящий клиент судит
test_remote_run.py. Двери мутаций: HEAVY_SLOT_SH — обёртка, HEAVY_SLOT_PROBE_DOOR — судья переноса.

    python3 scripts/test_heavy_slot_remote.py [judge_cases …]   # без имён — все группы
"""
import importlib.util
import json
import os
import pwd
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS / "lib"))
from selftest_cases import Cases  # noqa: E402

DOOR = Path(os.environ.get("HEAVY_SLOT_PROBE_DOOR") or SCRIPTS / "lib/remote_probe.py")
SLOT = Path(os.environ.get("HEAVY_SLOT_SH") or SCRIPTS / "heavy-slot.sh")
# Только от вечного зависания: каждый случай ждёт события (выход, слово обёртки, билет, вызов клиента),
# и мутант узнаётся по нему, а не по сроку. На занятой машине под nice 19 одна обёртка идёт минутами.
HANG_SEC = 1800
WAITS = "жду своей очереди"
# Свои переменные стенда: в его копии runner.yaml они названы средой сессии, иначе оставили бы здесь всё.
STAND_ENV = ("STAND_DIR", "LOG_DIR", "HARNESS_INSTALL_CONF", "HARNESS_CONF", "HARNESS_RELEASE_MARK", "HARNESS_TASK",
             "HARNESS_CHECKS_SLICE_CGROUP_FILE")

# Ответы клиента — по одному на вызов, последний повторяется: {код, код_пробы, место, спать, до_знака}.
CLIENT = r'''
import json, os, signal, sys, time
from pathlib import Path
stand = Path(os.environ["STAND_DIR"])
args = dict(zip(sys.argv[2::2], sys.argv[3::2]))
def note(**row):
    with open(stand / "calls", "a") as log: log.write(json.dumps(row, ensure_ascii=False) + "\n")
def stop(number, frame):
    note(сигнал=number); sys.exit(128 + number)
for number in (signal.SIGTERM, signal.SIGINT): signal.signal(number, stop)
plan = json.loads((stand / "plan").read_text())
done = sum("команда" in json.loads(l) for l in open(stand / "calls")) if (stand / "calls").exists() else 0
step = plan[min(done, len(plan) - 1)]
stage = json.loads(args["--ступени"])[0]
attached = [Path(args["--вложить"])] if "--вложить" in args else []
note(вложено={path.name: path.read_text() for path in attached}, переменная=os.environ.get("THING_UNDER_TEST"), команда=stage["команда"], потолок=stage["потолок_с"], ждать=args["--ждать-места"],
     билет=args.get("--билет", ""), вне=args.get("--вне-очереди", ""))
# Как настоящий: отказ оставляет билет назвавшегося в очереди клиента, взятое место его снимает.
line = stand / "state/runner/очередь"; line.mkdir(parents=True, exist_ok=True)
ticket = line / f"{0 if args.get('--вне-очереди') else 1}-{args['--билет']}"
if step["код"] in (10, 12) and not step.get("место"): ticket.touch()
else: ticket.unlink(missing_ok=True)
if step.get("место", step["код"] in (0, 11)): Path(args["--знак-места"]).write_text("место")
if step.get("спать"):
    time.sleep(step["спать"]); note(конец=1)  # не снятый досыпает и признаётся
while step.get("до_знака") and not (stand / "go").exists(): time.sleep(0.1)
if step["код"] in (0, 11):
    out = Path(args["--итог-в"]); out.mkdir()
    (out / "вывод-пробы.log").write_text("вывод оттуда\n")
    (out / "ступени.jsonl").write_text(json.dumps({"имя": "пробы", "код": step.get("код_пробы", 0), "секунд": 7.5}) + "\n")
sys.exit(step["код"])
'''
# Проба стенда: строка в here, если она шла на этой машине.
FRESH = "import os, sys\nopen(os.environ['STAND_DIR'] + '/here', 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"


class Stand:
    def __init__(self, root: Path, kinds: str):
        self.root, self.tree, self.log = root, root / "tree", root / "log"
        self.started, self.words = 0, {}
        for folder in ("scripts", "harness/config", "sub"):
            (self.tree / folder).mkdir(parents=True)
        self.log.mkdir()
        shutil.copytree(SCRIPTS / "lib", self.tree / "scripts/lib", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy2(DOOR, self.tree / "scripts/lib/remote_probe.py")
        shutil.copy2(SLOT, self.tree / "scripts/heavy-slot.sh")
        for name in ("scripts/gates.sh", "scripts/select-checks.py", "scripts/check-secrets.sh", "harness/config/runner.yaml",
                     "harness/config/gates-live.yaml"):
            shutil.copy2(SCRIPTS.parent / name, self.tree / name)
        rules = self.tree / "harness/config/runner.yaml"
        text = rules.read_text(encoding="utf-8").replace("  сессии: [", f"  сессии: [{', '.join(STAND_ENV)}, ")
        rules.write_text(text.replace("\nздесь:\n", "\nздесь:\n  - scripts/test_named.sh\n"), encoding="utf-8")
        for name, text in {"scripts/remote-run.py": CLIENT, "scripts/test_fresh.py": FRESH, "scripts/build-thing.py": "",
                           "scripts/check-own-thing.py": "", "scripts/test_named.sh": "", "scripts/lib/doors.sh": "echo ${THING_UNDER_TEST:-} ${THING_KEY:-} ${HARNESS_HOME:-}\n",
                           "scripts/check-secrets-perms.py": "", "sub/test_inner.py": ""}.items():
            (self.tree / name).write_text(text, encoding="utf-8")
        self.env = {"PATH": os.environ["PATH"], "HOME": pwd.getpwuid(os.getuid()).pw_dir, "LC_ALL": "C.UTF-8"}
        subprocess.run(["git", "init", "-q", str(self.tree)], check=True, env=self.env)
        subprocess.run(["git", "-C", str(self.tree), "add", "-A"], check=True, env=self.env)
        (self.tree / "scripts/test_untracked.py").write_text("", encoding="utf-8")
        (root / "install.conf").write_text(f'LOG_DIR="{self.log}"\nSTATE_DIR="{root}/state"\n', encoding="utf-8")
        (root / "harness.conf").write_text(
            f'HEAVY_SLOTS=1\nHEAVY_SLOT_RELEASE_SHARE=0\nREMOTE_RUNNER="r@stand.example"\nRUNNER_KINDS="{kinds}"\n',
            encoding="utf-8")
        (root / "cgroup").write_text("0::/system.slice/proba.service\n", encoding="utf-8")
        self.env.update(STAND_DIR=str(root), HARNESS_INSTALL_CONF=str(root / "install.conf"),
                        HARNESS_CONF=str(root / "harness.conf"), LOG_DIR=str(self.log),
                        HARNESS_RELEASE_MARK=str(root / "release.mark"), HARNESS_TASK="hr.proba-slot-remote",
                        HARNESS_CHECKS_SLICE_CGROUP_FILE=str(root / "cgroup"))
        self.plan({"код": 0})

    def plan(self, *steps: dict) -> None:
        for name in ("calls", "here"):
            (self.root / name).unlink(missing_ok=True)
        (self.root / "plan").write_text(json.dumps(steps), encoding="utf-8")

    def start(self, *command: str, keys: tuple = ()) -> subprocess.Popen:
        self.started += 1
        words = self.root / f"слова-{self.started}"
        with open(words, "w", encoding="utf-8") as stderr:
            proc = subprocess.Popen(["bash", "scripts/heavy-slot.sh", *keys, "--", *command], cwd=self.tree, env=self.env,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=stderr, text=True)
        self.words[proc.pid] = words
        return proc

    def said(self, proc: subprocess.Popen, phrase: str) -> bool:
        return phrase in self.words[proc.pid].read_text(encoding="utf-8")

    def run(self, *command: str, keys: tuple = (), stuck: str = "") -> tuple[int, str]:
        """Код и вывод обёртки. stuck — слова, после которых ясно, что она встала там, где должна пройти."""
        proc = self.start(*command, keys=keys)
        if stuck and self.until(lambda: proc.poll() is not None or self.said(proc, stuck)) and proc.poll() is None:
            proc.terminate()
            proc.communicate()
            return -1, "встала"
        out, _ = proc.communicate(timeout=HANG_SEC)
        return proc.returncode, out

    def verdict(self, *command: str, cwd: str = ".", stdin=subprocess.DEVNULL, **env: str) -> str:
        done = subprocess.run([sys.executable, "-I", str(self.tree / "scripts/lib/remote_probe.py"), "можно", "--", *command],
                              cwd=self.tree / cwd, env={**self.env, **env}, stdin=stdin, capture_output=True, text=True)
        return "едет" if done.returncode == 0 else done.stdout.strip() or done.stderr[-300:]

    def lines(self, name: str) -> list[str]:
        path = self.root / name
        return path.read_text(encoding="utf-8").splitlines() if path.is_file() else []

    def calls(self) -> list[dict]:
        return [json.loads(line) for line in self.lines("calls")]

    def events(self, name: str) -> list[dict]:
        path = self.log / "heavy-slots.jsonl"
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.is_file() else []
        return [row["data"] for row in rows if row["event"] == name]

    def until(self, ready) -> bool:
        deadline = time.monotonic() + HANG_SEC
        while not ready() and time.monotonic() < deadline:
            time.sleep(0.1)
        return bool(ready())

    def hold(self) -> subprocess.Popen:
        """Занять единственное здешнее место непереносимой командой."""
        proc = self.start("sleep", "300")
        self.until(lambda: any(self.log.glob("heavy-slots/1.who")))
        return proc

    def asked(self) -> list[str]:
        """Билеты, оставшиеся в очереди клиента второго сервера."""
        return [path.name for path in (self.root / "state/runner/очередь").glob("*")]

    def tickets(self) -> int:
        return len(list((self.log / "heavy-slots/queue").glob("[0-9]*")))


PROBE = ("python3", "scripts/test_fresh.py")


def judge_cases(check, st: Stand) -> None:
    verdict = st.verdict
    tree = str(st.tree)
    git_programs = subprocess.run(["git", "--exec-path"], capture_output=True, text=True, check=True).stdout.strip()
    for name, command in {
            "новая проба": PROBE,
            "под timeout, env и python3 -B": ("timeout", "-k", "5", "60s", "env", "A=1", "python3", "-B", PROBE[1], "--случай", "К1"),
            "самотест": ("bash", "scripts/heavy-slot.sh", "--selftest"),
            "файл пробы полным путём": ("python3", f"{tree}/scripts/test_fresh.py"),
            "ворота по имени": ("bash", "scripts/gates.sh", "--только", "секреты", "--всё")}.items():
        check(f"(едет) {name}", "едет", verdict(*command))
    check("(едет) из подкаталога", "едет", verdict("python3", "test_inner.py", cwd="sub"))
    for name, word, command in (
            ("проверка из «здесь»", "права секретов", ("python3", "scripts/check-secrets-perms.py")),
            ("ворота с именем из «здесь»", "живая проверка", ("bash", "scripts/gates.sh", "--только", "секреты|живая проверка")),
            ("проба вне ворот, названная путём", "scripts/test_named.sh", ("bash", "scripts/test_named.sh")),
            ("ворота целиком", "целиком", ("bash", "scripts/gates.sh")),
            ("сборщик", "не проба", ("python3", "scripts/build-thing.py")),
            ("довод вне дерева", "путь вне дерева", (*PROBE, "--журнал=/var/log/harness/x")),
            ("сосед дерева с тем же началом имени", "путь вне дерева", (*PROBE, f"{tree}-2/x")),
            ("файл не в git", "git add", ("python3", "scripts/test_untracked.py")),
            ("команда без файла", "нет файла", ("timeout", "60"))):
        said = verdict(*command)
        check(f"(здесь) {name}", word, word if word in said else said)
    for name, env, said in (
            ("переменную, которую читает код дерева, туда не везут", {"THING_UNDER_TEST": "3"}, "THING_UNDER_TEST"),
            ("переменная с путём этой машины", {"HARNESS_THING": "/tmp/мутант"}, "HARNESS_THING"),
            ("чужой HOME", {"HOME": "/tmp/дом"}, "HOME"),
            ("подставные программы в PATH", {"PATH": f"/tmp/подставные:{st.env['PATH']}"}, "PATH подменён"),
            ("программы дерева в PATH", {"PATH": f"{st.env['PATH']}:{tree}/bin"}, "PATH подменён"),
            ("BASH_ENV", {"BASH_ENV": "/dev/null"}, "BASH_ENV"),
            ("LD_PRELOAD", {"LD_PRELOAD": "libc.so.6"}, "LD_PRELOAD"),
            ("LD_AUDIT", {"LD_AUDIT": "нет.so"}, "LD_AUDIT"),
            ("GIT_EXEC_PATH", {"GIT_EXEC_PATH": git_programs}, "GIT_EXEC_PATH"),
            ("PYTHONHOME", {"PYTHONHOME": sys.prefix}, "PYTHONHOME"),
            ("подменённая функцией оболочки программа", {"BASH_FUNC_git%%": "() { command git \"$@\"; }"}, "BASH_FUNC_git")):
        got = verdict(*PROBE, **env)
        check(f"(среда) {name} — остаётся, имя названо", said, said if said in got else got)
    check("(среда) переменная, которой код не знает, и та, что едет сама, не держат", "едет",
          verdict(*PROBE, ZZ_NOBODY_READS="1", HARNESS_THING="1"))
    check("(здесь) check-* вне ворот", "не из ворот", "не из ворот" if "не из ворот" in (
        got := verdict("python3", "scripts/check-own-thing.py")) else got)
    spec = importlib.util.spec_from_file_location("remote_probe", st.tree / "scripts/lib/remote_probe.py")
    judge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(judge)
    config = SCRIPTS.parent / "harness/config"
    here = yaml.safe_load((config / "runner.yaml").read_text(encoding="utf-8"))["здесь"]
    live = [row["проверка"] for row in yaml.safe_load((config / "gates-live.yaml").read_text(encoding="utf-8"))["живое"]]
    files = judge.gate_files((SCRIPTS / "gates.sh").read_text(encoding="utf-8"))
    check("(список) у каждого имени «здесь» и «живое» есть файл проверки", (True, True, []),
          (len(here) > 5, len(live) > 5, [name for name in here + live if not (SCRIPTS.parent / files.get(name, name)).is_file()]))
    # Каждое имя — отдельно: одно потерянное не спрячется за соседом.
    check("(список) ворота с любым из этих имён остаются", [],
          [name for name in dict.fromkeys(here + live) if verdict("bash", "scripts/gates.sh", "--только", name) == "едет"])


def input_cases(check, st: Stand) -> None:
    verdict = st.verdict
    line = ("bash", "-c", "python3 scripts/test_fresh.py")
    ours, theirs = socket.socketpair()
    reader, writer = os.pipe()
    with ours, theirs, open(st.tree / "scripts/gates.sh", encoding="utf-8") as full, open(os.devnull) as empty:
        check("(вход) пробе он не нужен: файл и труба её не держат", ["едет", "едет"],
              [verdict(*PROBE, stdin=full), verdict(*PROBE, stdin=reader)])
        check("(вход) строка с пустым сокетом сессии и с /dev/null едет", ["едет", "едет"],
              [verdict(*line, stdin=theirs), verdict(*line, stdin=empty)])
        ours.send(b"x")
        for name, source in (("файл", full), ("труба", reader), ("сокет с данными", theirs)):
            said = verdict(*line, stdin=source)
            check(f"(вход) строка, которой есть что прочесть, остаётся: {name}", "на входе", "на входе" if "на входе" in said else said)
    os.close(reader)
    os.close(writer)


def text_cases(check, st: Stand) -> None:
    verdict = st.verdict
    tree, probe = str(st.tree), "python3 scripts/test_fresh.py"
    outer = st.root / "outer"
    outer.mkdir()

    def script(text: str, name: str) -> tuple[str, str]:
        (outer / name).write_text(text, encoding="utf-8")
        return "python3" if name.endswith(".py") else "bash", str(outer / name)

    for name, command in {
            "строка": ("bash", "-c", f"{probe}; echo КОД $?"),
            "строка с путём своего дерева": ("bash", "-c", f"cd {tree} && {probe} 2>&1 | tail -3 > /dev/null"),
            "сценарий вне дерева": script(f"# журнал был в /tmp/x\nfor i in 1 2; do {probe} $i; done\n", "a.sh"),
            "ключи, env, timeout и /dev/null": ("bash", "-c", f"set -u\nA=1 timeout 60 env B=2 python3 -B scripts/test_fresh.py >/dev/null 2>&1 || true"),
            "самотест": ("bash", "-c", "bash scripts/heavy-slot.sh --selftest | grep -E 'a|b'")}.items():
        check(f"(текст едет) {name}", "едет", verdict(*command))
    for name, word, command in (
            ("путь этой машины", "/tmp/мутант.py", ("bash", "-c", f"HARNESS_X=/tmp/мутант.py {probe}")),
            ("журнал на этой машине", "пишет файл", script(f"{probe} >/tmp/x.log\n", "b.sh")),
            ("путь после ключа без пробела", "/tmp/x", ("bash", "-c", f"{probe}; grep -f/tmp/x y")),
            ("дом", "$HOME", ("bash", "-c", f"{probe} $HOME/x")),
            ("чужое дерево", f"{tree}-2/x", ("bash", "-c", f"{probe} {tree}-2/x")),
            ("файл дерева не в git", "git add", ("bash", "-c", f"HARNESS_X={tree}/scripts/test_untracked.py {probe}")),
            ("файл на выходе", "пишет файл", ("bash", "-c", f"{probe} > итог.txt")),
            ("файл на выходе через переменную", "пишет файл", ("bash", "-c", f"L=итог.txt; {probe} > $L")),
            ("подстановка команды", "не разобран", ("bash", "-c", f"{probe} $(touch x)")),
            ("команда в фоне", "не разобран", ("bash", "-c", f"{probe} & {probe}")),
            ("heredoc", "не разобран", ("bash", "-c", f"{probe} <<X\nX")),
            ("проверка из «здесь»", "судит эту машину", ("bash", "-c", f"{probe}; python3 scripts/check-secrets-perms.py --selftest")),
            ("ни одной пробы", "ни одной пробы", ("bash", "-c", "echo 1")),
            ("довод вне дерева", "путь", (*script(f"{probe} $1\n", "c.sh"), str(outer))),
            ("код python", "не для оболочки", script("import subprocess\n", "b.py")),
            ("код пробы со входа", "ключ python3", ("bash", "-c", "echo x | python3 - scripts/test_fresh.py")),
            ("код в ключе env", "ключ env", ("env", "-S", "rm x", *PROBE))):
        said = verdict(*command)
        check(f"(текст здесь) {name}", word, word if word in said else said)
    refused = "не из перечня"
    for command in ("sed -i s/a/b/ harness/config/runner.yaml && PROBE", "PROBE && cp README.md scripts/y.py", "PROBE && rm README.md",
                    "PROBE && touch flag", "PROBE; kill 12345", "PROBE && npm run build", "PROBE; git diff", "docker ps; PROBE",
                    "A=1 scripts/deploy.sh; PROBE", "for i in 1; do scripts/deploy.sh; PROBE; done", "exec scripts/deploy.sh; PROBE",
                    "PROBE; python3 scripts/build-thing.py", 'PROBE; bash "$x"', "PROBE; $x", "PROBE; timeout 5 rm x", "PROBE; env A=1 rm x",
                    "PROBE; cd sub", "bash scripts/gates.sh; PROBE", "echo 'a\n# '; rm x; PROBE"):
        said = verdict("bash", "-c", command.replace("PROBE", probe))
        check(f"(текст здесь) программа не из перечня: {command!r}", refused, refused if refused in said else said)
    said = verdict("bash", "-c", f"{probe} $ZZ_ONLY_TEXT", ZZ_ONLY_TEXT="1")
    check("(текст здесь) переменная, которую читает только он", "ZZ_ONLY_TEXT", "ZZ_ONLY_TEXT" if "ZZ_ONLY_TEXT" in said else said)


def secret_cases(check, st: Stand) -> None:
    token = "api" + "_key=" + "Zx81qLm" + "42pR9"
    folder, probe = "/home/user/" + "secrets/x", " ".join(PROBE)
    alike, place = "похожий на секрет", "путь каталога секретов"
    for name, word, command, env in (
            ("токен в доводе пробы", alike, (*PROBE, token), {}),
            ("токен в доводе строки", alike, ("bash", "-c", f"{probe} $1", "_", token), {}),
            ("токен в env", alike, ("env", token, *PROBE), {}),
            ("токен в тексте", alike, ("bash", "-c", f"{token}; {probe}"), {}),
            ("токен в комментарии", alike, ("bash", "-c", f"# {token}\n{probe}"), {}),
            ("токен в среде", "в среде секрет", PROBE, {"HARNESS_ZZ": f"{st.tree}/scripts:{token}"}),
            ("каталог секретов внутри довода", place, (*PROBE, f"файл {folder}"), {}),
            ("каталог секретов после ключа", place, (*PROBE, f"-C{folder}"), {}),
            ("каталог секретов в комментарии", place, ("bash", "-c", f"# {folder}\n{probe}"), {}),
            ("каталог секретов из паспорта", place, (*PROBE, f"x{st.root}/state/secrets/y"), {}),
            ("каталог секретов через ..", place, ("bash", "-c", f"{probe} ../../..{folder}"), {})):
        said = st.verdict(*command, **env)
        check(f"(секрет) {name}: здесь, значение не названо", (word, False), (word if word in said else said, "Zx81" in said or folder in said))
    for name, word in (("путь внутри слова", "файл /home/user/x"), ("путь после ключа", "-C/home/user/x"), ("выход из дерева", "../../x")):
        said = st.verdict(*PROBE, word)
        check(f"(довод) {name}", "путь", "путь" if "путь" in said else said)


def variable_cases(check, st: Stand) -> None:
    verdict = st.verdict
    tree = str(st.tree)
    for name, env, word in (
            ("путь дерева в своей переменной", {"HARNESS_THING": f"{tree}/scripts/test_fresh.py"}, "едет"),
            ("два пути дерева через двоеточие", {"HARNESS_THING": f"{tree}/scripts:{tree}/sub"}, "едет"),
            ("путь дерева в переменной кода", {"THING_UNDER_TEST": tree}, "едет"),
            ("файл дерева не в git", {"THING_UNDER_TEST": f"{tree}/scripts/test_untracked.py"}, "git add"),
            ("путь дерева с довеском — не чистый путь", {"THING_UNDER_TEST": f"{tree}/x токен"}, "THING_UNDER_TEST"),
            ("вычеркнутое паспортом", {"THING_KEY": tree}, "THING_KEY"),
            ("запрещённая", {"HARNESS_HOME": tree}, "HARNESS_HOME")):
        said = verdict(*PROBE, **env)
        check(f"(переменная) {name}", word, word if word in said else said)


def run_cases(check, st: Stand) -> None:
    st.plan({"код": 0, "код_пробы": 7})
    check("(итог) код и вывод пробы — вызывающему", (7, "вывод оттуда\n"), st.run(*PROBE))
    check("(итог) секунды пробы там — в замере пула, без дороги туда и обратно", [("runner", "7.5", "7")],
          [(row["где"], row["секунд"], row["код"]) for row in st.events("heavy.slot-done")])
    check("(итог) здесь проба не шла", [], st.lines("here"))
    check("(итог) событие: где=runner", ["runner"], [row["где"] for row in st.events("heavy.slot-place")])
    st.plan({"код": 0})
    st.run("python3", f"{st.tree}/scripts/test_fresh.py")
    check("(путь) путь дерева заменён путём коробки, ждать места клиент не станет",
          [(["python3", "/w/project/scripts/test_fresh.py"], "0", 7200)],
          [(row["команда"], row["ждать"], row["потолок"]) for row in st.calls()])
    st.plan({"код": 0})
    st.env["THING_UNDER_TEST"] = f"{st.tree}/scripts"
    st.run("bash", "-c", f"cd {st.tree} && python3 scripts/test_fresh.py $1", "имя", "довод")
    del st.env["THING_UNDER_TEST"]
    check("(строка) едет файлом снимка: путь дерева переписан, доводы на месте, переменная — в команде и не у клиента",
          [(["env", "THING_UNDER_TEST=/w/project/scripts", "bash", "/w/project/.heavy-slot-command.sh", "довод"],
            {".heavy-slot-command.sh": "cd /w/project && python3 scripts/test_fresh.py $1"}, None)],
          [(row["команда"], row["вложено"], row["переменная"]) for row in st.calls()])
    st.plan({"код": 11, "код_пробы": 1})
    check("(предел) потолок — 124 с выводом, здесь не перегоняется", ((124, "вывод оттуда\n"), []),
          (st.run(*PROBE), st.lines("here")))
    st.plan({"код": 10})
    check("(отказ) сервер недоступен — проба идёт здесь, клиент спрошен раз", (0, [""], 1),
          (st.run(*PROBE)[0], st.lines("here"), len(st.calls())))
    st.plan({"код": 10, "место": True})
    check("(связь) пропала на прогоне — проба идёт здесь", (0, [""]), (st.run(*PROBE)[0], st.lines("here")))
    st.plan({"код": 12})
    check("(занято) там мест нет, здесь есть — идёт здесь", (0, [""]), (st.run(*PROBE)[0], st.lines("here")))
    check("(ушёл) место нашлось здесь — билета в очереди второго сервера нет", [], st.asked())
    st.plan({"код": 0})
    st.run("python3", "scripts/build-thing.py")
    st.run(*PROBE, keys=("--не-дольше", "5"))
    check("(мимо) сборщик и срочная заявка клиента не зовут", [], st.calls())
    check("(причина) оставшийся назвал её в событии", True,
          any("не проба" in row["причина"] for row in st.events("heavy.slot-place")))
    check("(ключ) чужой ключ — отказ, а не место в очереди", 2,
          subprocess.run(["bash", "scripts/heavy-slot.sh", "--help"], cwd=st.tree, env=st.env,
                         capture_output=True, timeout=HANG_SEC).returncode)


def queue_cases(check, st: Stand) -> None:
    holder = st.hold()
    stuck = st.start("sleep", "0")
    st.until(lambda: st.tickets() == 1)
    st.plan({"код": 0})
    passed = st.run(*PROBE, stuck=WAITS)[0]
    check("(очередь) непереносимая впереди и занятое место здесь едущую не держат", 0, passed)
    if passed != 0:  # следующие едущие встали бы там же, и ждать их вызовов незачем
        for proc in (holder, stuck):
            proc.terminate()
        return
    st.plan({"код": 12}, {"код": 0})
    check("(очередь) там освободилось — ждущий уезжает", (0, [], 2),
          (st.run(*PROBE, stuck="не дал итога")[0], st.lines("here"), len(st.calls())))
    st.plan({"код": 10, "место": True, "до_знака": True}, {"код": 10})
    first = st.start(*PROBE, "первая")
    st.until(lambda: len(st.calls()) == 1)
    second = st.start(*PROBE, "вторая")
    # Обрыв первой — только когда вторая уже встала сюда: иначе порядок решила бы нагрузка машины.
    st.until(lambda: st.tickets() == 2 and not list((st.log / "heavy-slots/queue").glob("*.r.*")))
    check("(ушёл) ждущий остался здесь насовсем — его билета там уже нет", [], st.asked())
    (st.root / "go").touch()
    returned = st.until(lambda: st.tickets() == 3)
    holder.terminate()
    for proc in (holder, stuck, first, second):
        proc.communicate(timeout=HANG_SEC)
    check("(очередь) вернувшаяся после обрыва стоит по прежнему времени прихода", (True, ["первая", "вторая"]),
          (returned, st.lines("here")))
    check("(очередь) билетов не осталось", 0, st.tickets())


def first_cases(check, st: Stand) -> None:
    holder = st.hold()
    st.plan({"код": 12})
    ordinary = st.start(*PROBE, "первая")
    st.until(st.calls)
    urgent = st.start(*PROBE, "вне", keys=("--вне-очереди", "выпуск стоит"))
    st.until(lambda: st.said(urgent, WAITS))  # спрашивает там раньше, чем говорит это
    calls = st.calls()
    holder.terminate()
    for proc in (holder, ordinary, urgent):
        proc.communicate(timeout=HANG_SEC)
    check("(вне) первоочередная впереди и здесь, и там; причина ушла клиенту", (["вне", "первая"], "выпуск стоит"),
          (st.lines("here"), calls[-1]["вне"] if calls else None))
    check("(вне) билет клиенту — время прихода и pid обёртки", [str(ordinary.pid)],
          list({row["билет"].rsplit("-", 1)[-1] for row in calls if not row["вне"]}))
    check("(вне) причина в журнале", ["выпуск стоит"],
          [row["вне_очереди"] for row in st.events("heavy.slot-place") if row.get("вне_очереди")])
    check("(вне) без причины — отказ", 2, st.run(*PROBE, keys=("--вне-очереди", ""))[0])


def signal_cases(check, st: Stand) -> None:
    for name, number, code in (("TERM обёртке", signal.SIGTERM, 143), ("KILL обёртке", signal.SIGKILL, -9)):
        st.plan({"код": 0, "спать": 100})
        proc = st.start(*PROBE)
        st.until(st.calls)
        time.sleep(1)
        proc.send_signal(number)
        told = st.until(lambda: len(st.calls()) == 2)
        proc.wait(HANG_SEC)
        check(f"(сигнал) {name} — клиент получил TERM, здесь проба не шла", (True, {"сигнал": 15}, code, []),
              (told, st.calls()[-1], proc.returncode, st.lines("here")))


def closed_cases(check, st: Stand) -> None:
    check("(выключено) слова «пробы» в RUNNER_KINDS нет — клиент не зван, проба здесь", (0, [], [""]),
          (st.run(*PROBE)[0], st.calls(), st.lines("here")))


def main() -> int:
    cases = Cases()
    wanted = sys.argv[1:]
    for group, kinds in ((judge_cases, "пробы"), (input_cases, "пробы"), (text_cases, "пробы"), (variable_cases, "пробы"),
                         (secret_cases, "пробы"), (run_cases, "ворота пробы"), (queue_cases, "пробы"), (first_cases, "пробы"),
                         (signal_cases, "пробы"), (closed_cases, "ворота")):
        if wanted and group.__name__ not in wanted:
            continue
        with tempfile.TemporaryDirectory(prefix="proba-slot-remote-") as tmp:
            group(cases.check, Stand(Path(tmp), kinds))
    print(f"test_heavy_slot_remote: путей {cases.paths}, неудач {cases.failures}")
    return 1 if cases.failures or not cases.paths else 0


if __name__ == "__main__":
    sys.exit(main())
