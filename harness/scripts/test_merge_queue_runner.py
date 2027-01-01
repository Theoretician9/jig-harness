#!/usr/bin/env python3
"""test_merge_queue_runner.py — ворота очереди слияния через runner: тень, сверка пар, решение на runner.

Спека runner прогонов на втором сервере: §3.1 п. 1, 2, 4, 6, 9; §5.2; §8 (run_gates, run_selection);
§9, §9.2; §14. План, задача T7.

Стенд — класс Stand из scripts/test_merge_queue.py (проект, пакет, заглушки ворот и пула) плюс
подставной вход runner из scripts/test_remote_run.py (FAKE_SSH: настоящие runner-entry и runner-job в
их стендовой двери RUNNER_STAND_ROOT). Тело прогона, подготовка и сборщик runner подставлены: тело
берёт ответ по номеру задания из server/body.json («ответы»: список; i-е задание стенда — i-й
ответ, дальше последний) и пишет results/<id>/ по договору §3.2.

Дверь клиента верит стенду, только если remote-run.py лежит ВНЕ PROJECT_DIR машины: поэтому
механизм гоняется из каталога стенда tool/scripts/ — настоящие копии merge-queue.py (дверь
HARNESS_MERGE_QUEUE), remote-run.py (дверь HARNESS_REMOTE_RUN), lib/, check-secrets.sh; прочие
соседи — ссылки на scripts/*. Паспорт двери (HARNESS_DOOR_STAND_HOME) — каталог стенда: его
install.conf и harness.conf — те же файлы, что HARNESS_INSTALL_CONF/HARNESS_CONF очереди.

Что проба ждёт от реализации (контракт T7):
  * REMOTE_RUNNER пуст — ни одного ssh; ключи --json те же, что без ключей runner; поля «машина» нет;
    журнала runner.jsonl и каталога $STATE_DIR/runner нет.
  * Дверь открыта — в --json поле «машина»: "runner" (вердикт с runner) или "локально".
  * RUNNER_SHADOW="ворота" (нет в RUNNER_KINDS): задание тени уходит, пара —
    $STATE_DIR/runner/тень/<id>.json, объект с ключами «задание» (задание §3.2: id == <id>,
    вид "ворота", предмет — вершина ветки) и «локально» (непустой объект локального вердикта);
    ворота не ждут runner (стена растёт ≤ 5 с); решает локальный вердикт.
  * `remote-run.py тень-сверить`: законченная пара → событие журнала runner; пара после суда
    снимается (повторный вызов событий не пишет); незаконченная (runner «идёт») — остаётся, событий нет.
    Совпало — runner.shadow, data: {"id": <id пары>, "пар": <счёт с обнуления>}; разный итог имени —
    соло-перегон обеими сторонами на том же предмете (здесь — `gates.sh --только <имя>`, там —
    новое задание со ступенью, у которой «имена» == [<имя>]); соло совпали — runner.flake, разные —
    runner.diverge, data обоих: {"имя": <имя>, ...}. Смена правил паспорта (runner.yaml: паспорт,
    коробка, среда) или sha_входа обнуляет «пар»; посторонний ключ harness.conf и имя в «здесь» — нет.
    Очередь зовёт `тень-сверить` в начале цикла: пара, законченная до подачи, судится этой подачей.
  * RUNNER_KINDS="ворота": задание со ступенями pre-commit и выбор (имена без runner.yaml→здесь);
    красный pre-commit на runner → код 3, ступень "pre-commit", красные — как у локального;
    локально pre-commit не идёт; красный выбор → ступень "выбор"; имена «здесь» гонятся локально
    (журнал заглушки gates.sh); строки gate.check runner — в $LOG_DIR/runner/gates-timing.jsonl;
    код 10 клиента — строка «runner недоступен: … — прогон локально» в выводе очереди, событие
    runner.fallback, локальный вердикт; код 11 — код 3, причина «не дошли», локального прогона нет;
    пульс очереди бьётся во время опроса.
  * Журнал runner зарегистрирован (harness/config/journals.yaml, образец в SAMPLES
    scripts/test_events_lib.py), src каждой строки runner.jsonl — из его writers.

    python3 scripts/test_merge_queue_runner.py
Код возврата: 0 — все случаи ок, 1 — есть ПЛОХО.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

import yaml

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS / "lib"))
import config  # noqa: E402


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


mq = load("mq_stand", SCRIPTS / "test_merge_queue.py")
rr = load("rr_stand", SCRIPTS / "test_remote_run.py")

QUEUE = mq.QUEUE
REMOTE_RUN = Path(os.environ.get("HARNESS_REMOTE_RUN") or SCRIPTS / "remote-run.py")
ADDRESS = "runner@stand.example"
TRAIN_FILE, HERE_NAME = "harness/config/release-train.yaml", "проба-вторая"
THERE_NAME = "проба-узла"
# Рост стены в тени судится против сна runner, а не против нуля: отправка задания под нагрузкой
# 10–12 на 8 ядрах добавляет 9–10 с к короткой стене стенда, а ждущая итога тень — весь сон.
SHADOW_RUNNER_SLEEP_SEC = 60
SHADOW_MAX_GROWTH_SEC = SHADOW_RUNNER_SLEEP_SEC // 2
WAIT_DECISION_SEC = 180

# Тело прогона стенда (runner-run): ответ по номеру задания, итог по договору §3.2 атомарно.
BODY = r'''#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
run_id = sys.argv[1]
root = Path(os.environ["RUNNER_STAND_ROOT"])
job = json.loads((root / "jobs" / run_id).read_text(encoding="utf-8"))
seen = root / "body-seen"
seen.mkdir(exist_ok=True)
index = len(os.listdir(seen))
(seen / run_id).write_text("", encoding="utf-8")
script = root / "body.json"
answers = (json.loads(script.read_text(encoding="utf-8")) if script.exists() else {}).get("ответы") or [{}]
answer = answers[min(index, len(answers) - 1)]
if len(job["ступени"]) == 1:
    answer = answer.get("один_шаг", answer)  # суд master: одна ступень pre-commit
started = time.strftime("%Y-%m-%dT%H:%M:%S%z")
time.sleep(answer.get("sleep", 0))
outcome = answer.get("исход", "готов")
temp = root / "results" / f".{run_id}.tmp"
temp.mkdir(parents=True)
steps, timing = [], []
names = [step["имя"] for step in job["ступени"]]
for step in job["ступени"] if outcome == "готов" else []:
    name = step["имя"]
    if name in answer.get("без", []):
        continue  # коробка упала до этой ступени, а исход «готов» (runner-collect: has_steps)
    spec = answer.get("ступени", {}).get(name, {})
    reds = spec.get("красные", [])
    steps.append({"имя": name, "код": spec.get("код", 0), "секунд": 0.1, "ждал_места_с": 0,
                  "красные": reds, "выбор": step.get("имена", [])})
    (temp / f"вывод-{name}.log").write_text(spec.get("вывод", ""), encoding="utf-8")
    for check in step.get("имена", []):
        rc = 1 if check in reds else 0
        timing.append({"v": 1, "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "src": "scripts/gates.sh",
                       "event": "gate.check", "outcome": "error" if rc else "ok",
                       "data": {"name": check, "run": run_id, "secs": 0.1, "rc": rc}})
    if spec.get("код", 0) and name == "pre-commit":
        break
total = {"id": run_id, "вид": job["вид"], **{k: job[k] for k in ("основа", "предмет", "база", "пакет")},
         "паспорт_sha": job["паспорт"].get("sha"), "исход": outcome, "ступени": steps,
         "пропущен_pre_commit": "pre-commit" not in names, "начат": started,
         "кончен": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "машина": "стенд",
         "служба": {"SERVICE_RESULT": "timeout" if outcome == "предел" else "success",
                    "EXIT_CODE": "exited", "EXIT_STATUS": "0"}}
(temp / "итог.json").write_text(json.dumps(total, ensure_ascii=False), encoding="utf-8")
(temp / "ступени.jsonl").write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in steps),
                                    encoding="utf-8")
(temp / "gates-timing.jsonl").write_text("".join(json.dumps(t, ensure_ascii=False) + "\n" for t in timing),
                                         encoding="utf-8")
temp.rename(root / "results" / run_id)
(root / "jobs" / run_id).unlink()
'''
PREPARE = "import sys\nsys.exit(0)\n"
# Сборщик стенда: тело упало и итога нет — «упал», иначе клиент ждал бы «идёт» до потолка.
COLLECT = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
run_id = sys.argv[1]
root = Path(os.environ["RUNNER_STAND_ROOT"])
if not (root / "results" / run_id).exists() and (root / "jobs" / run_id).exists():
    job = json.loads((root / "jobs" / run_id).read_text(encoding="utf-8"))
    temp = root / "results" / f".{run_id}.c"
    temp.mkdir(parents=True)
    (temp / "итог.json").write_text(json.dumps({"id": run_id, "вид": job["вид"], "основа": job["основа"],
        "предмет": job["предмет"], "база": job["база"], "пакет": job["пакет"],
        "паспорт_sha": job["паспорт"].get("sha"), "исход": "упал", "ступени": []}, ensure_ascii=False),
        encoding="utf-8")
    temp.rename(root / "results" / run_id)
    (root / "jobs" / run_id).unlink()
'''
SERVER_FILES = {**rr.RUNNER_FILES, "runner-run": BODY.encode(), "runner-prepare": PREPARE.encode(),
                "runner-collect": COLLECT.encode()}

# Заглушка gates.sh очереди + строка gate.check на каждую исполненную проверку: сверка тени
# сравнивает тройки (имя, rc, solo) обеих сторон, и у здешней стороны они должны быть.
GATES_ANCHOR = "    \"$@\" || { rc=$?; printf '  ПЛОХО · %s (код %d)%s\\n' \"$name\" \"$rc\" \"$solo\"; red=1; }\n"
GATES_JOURNAL = ("    printf '{\"v\":1,\"ts\":\"%s\",\"src\":\"scripts/gates.sh\",\"event\":\"gate.check\","
                 "\"outcome\":\"%s\",\"data\":{\"name\":\"%s\",\"run\":\"стенд\",\"secs\":0.1,\"rc\":%d}}\\n' "
                 "\"$(date -Iseconds)\" \"$([ \"$rc\" = 0 ] && echo ok || echo error)\" \"$name\" \"$rc\" "
                 ">> \"$LOG_DIR/gates-timing.jsonl\"\n")
if GATES_ANCHOR not in mq.STUB_GATES_SH:
    raise SystemExit("стенд: якорь заглушки gates.sh в test_merge_queue.py не найден — стенд устарел")
STUB_GATES_SH = mq.STUB_GATES_SH.replace(GATES_ANCHOR, "    rc=0\n" + GATES_ANCHOR + GATES_JOURNAL)

GREEN_CHANGE = "def verdict():\n    return 0  # {}\n"

checked = failed = 0
ALL_EVENTS: list = []


def check(name: str, expected, actual) -> None:
    global checked, failed
    checked += 1
    if expected == actual:
        print(f"  ок    {name}")
    else:
        failed += 1
        print(f"  ПЛОХО {name}: ждали «{expected}», вышло «{actual}»")


def runner_yaml() -> str:
    conf = yaml.safe_load((ROOT / "harness" / "config" / "runner.yaml").read_text(encoding="utf-8"))
    conf["здесь"] = [HERE_NAME]
    return yaml.safe_dump(conf, allow_unicode=True, sort_keys=False)


def build_tool(tool: Path, conf_text: str) -> None:
    """Каталог механизма вне PROJECT_DIR машины: копии очереди, клиента, lib; соседи — ссылки."""
    scripts = tool / "scripts"
    scripts.mkdir(parents=True)
    copied = {"merge-queue.py", "remote-run.py", "lib", "check-secrets.sh", "__pycache__"}
    for path in SCRIPTS.iterdir():
        if path.name not in copied:
            (scripts / path.name).symlink_to(path)
    shutil.copy2(QUEUE, scripts / "merge-queue.py")
    shutil.copy2(REMOTE_RUN, scripts / "remote-run.py")
    shutil.copytree(SCRIPTS / "lib", scripts / "lib", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(SCRIPTS / "check-secrets.sh", scripts / "check-secrets.sh")
    (tool / "harness" / "config").mkdir(parents=True)
    (tool / "harness" / "config" / "runner.yaml").write_text(conf_text, encoding="utf-8")
    shutil.copy2(ROOT / "harness" / "config" / "secret-sources.yaml", tool / "harness" / "config")
    (tool / "harness" / "runner").mkdir()
    (tool / "harness" / "runner" / "runner-entry").write_bytes(rr.RUNNER_FILES["runner-entry"])


class RunnerStand(mq.Stand):
    """Стенд очереди с паспортом двери, подставным ssh и сервером runner."""

    def __init__(self, base: Path, *, runner: str = ADDRESS, kinds: str = "", shadow: str = "",
                 answers: list | None = None) -> None:
        super().__init__(base)
        self.state, self.server, self.tool = base / "rstate", base / "server", base / "tool"
        conf_text = runner_yaml()
        build_tool(self.tool, conf_text)
        # master проекта несёт код runner (sha_входа = хеш harness/runner/* master) и runner.yaml.
        files = {f"harness/runner/{n}": b for n, b in SERVER_FILES.items()}
        files["harness/config/runner.yaml"] = conf_text.encode()
        files["scripts/gates.sh"] = STUB_GATES_SH.encode()
        for rel, body in files.items():
            (self.proj / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.proj / rel).write_bytes(body)
        mq.git(self.proj, "add", "-A")
        mq.git(self.proj, "commit", "-qm", "стенд runner")
        # Пакет держит ту же заглушку gates.sh: иначе сверка с пакетом судила бы стенд, а не ветку.
        (self.pkg / "harness/scripts/gates.sh").write_text(STUB_GATES_SH, encoding="utf-8")
        mq.git(self.pkg, "add", "-A")
        mq.git(self.pkg, "commit", "-qm", "стенд runner")
        (self.server / "code").mkdir(parents=True)
        (self.server / "conf").mkdir()
        for name, body in SERVER_FILES.items():
            (self.server / "code" / name).write_bytes(body)
            (self.server / "code" / name).chmod(0o755)
        (self.server / "conf" / "runner.yaml").write_text(conf_text, encoding="utf-8")
        for name in ("project", "package"):
            mq.git(base, "init", "-q", "--bare", str(self.server / "repo" / f"{name}.git"))
        self.body(answers or [{}])
        self.known_hosts = base / "runner_known_hosts"
        self.known_hosts.write_text("stand.example ssh-ed25519 AAAA\n", encoding="utf-8")
        with self.install.open("a", encoding="utf-8") as fh:
            fh.write(f'LOG_DIR="{self.logs}"\nSTATE_DIR="{self.state}"\n')
        with self.conf.open("a", encoding="utf-8") as fh:
            fh.write(f'REMOTE_RUNNER="{runner}"\nRUNNER_SSH_KEY="{base / "runner_ed25519"}"\n'
                     f'RUNNER_KNOWN_HOSTS="{self.known_hosts}"\nRUNNER_SSH_TIMEOUT_SEC="20"\n'
                     f'RUNNER_MIN_FREE_GB="0"\nRUNNER_POLL_SEC="1"\nRUNNER_LOST_SEC="60"\n'
                     f'RUNNER_KINDS="{kinds}"\nRUNNER_SHADOW="{shadow}"\nGATES_RUN_TIMEOUT_SEC="600"\n')
        (base / "bin").mkdir()
        (base / "bin" / "ssh").write_text(rr.FAKE_SSH, encoding="utf-8")
        (base / "bin" / "ssh").chmod(0o755)
        self.serve()

    def serve(self, **answers) -> None:
        (self.base / "ssh-scenario.json").write_text(json.dumps(
            {"entry": str(self.server / "code" / "runner-entry"), "stand_root": str(self.server),
             "answers": answers}, ensure_ascii=False), encoding="utf-8")

    def body(self, answers: list) -> None:
        (self.server / "body.json").write_text(json.dumps({"ответы": answers}, ensure_ascii=False),
                                               encoding="utf-8")

    def env(self, **extra: str) -> dict:
        # HARNESS_GATES_JOBS внешних ворот — доля их задания на runner во время выпуска: унаследованная,
        # она уезжала бы в среду задания стенда и (к9) «без выпуска доли нет» краснел бы не по коду.
        env = {k: v for k, v in super().env(**extra).items()
               if not k.startswith("RUNNER_") and k not in ("REMOTE_RUNNER", "HARNESS_GATES_JOBS")}
        env.update(PATH=f"{self.base / 'bin'}:{env.get('PATH', '/usr/bin:/bin')}",
                   HARNESS_DOOR_STAND_HOME=str(self.base), STATE_DIR=str(self.state))
        return env

    def argv(self, *args: str) -> list:
        return [sys.executable, str(self.tool / "scripts" / "merge-queue.py"), *args]

    def client(self, *args: str, timeout: float = 300) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(self.tool / "scripts" / "remote-run.py"), *args],
                              env=self.env(), cwd=self.base, capture_output=True, text=True, timeout=timeout)

    def ssh_calls(self) -> list:
        path = self.base / "ssh-calls.jsonl"
        return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x] if path.exists() else []

    def events(self) -> list:
        path = self.logs / "runner.jsonl"
        return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x] if path.exists() else []

    def named(self, event: str) -> list:
        return [e for e in self.events() if e.get("event") == event]

    def pairs(self) -> dict:
        where = self.state / "runner" / "тень"
        found = {}
        for path in sorted(where.glob("*.json")) if where.is_dir() else []:
            try:
                found[path.stem] = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                found[path.stem] = {}
        return found

    def received(self) -> list:
        where = self.server / "received"
        paths = sorted(where.glob("*.json"), key=lambda p: p.stat().st_mtime) if where.is_dir() else []
        return [json.loads(p.read_text(encoding="utf-8") or "{}") for p in paths]

    def result_ready(self, run_id: str) -> bool:
        return (self.server / "results" / run_id / "итог.json").is_file()

    def stop_bodies(self) -> None:
        """Тела стенда живут отдельной группой (runner-job): снять, чтобы не пережили стенд."""
        for marker in (self.server / "slots").glob("s*") if (self.server / "slots").is_dir() else []:
            for word in marker.read_text(encoding="utf-8").split()[1:]:
                if word.isdigit():
                    try:
                        os.killpg(int(word), signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):
                        pass

    def finish(self) -> None:
        self.stop_bodies()
        ALL_EVENTS.extend(self.events())


def wait_for(predicate, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.5)
    return predicate()


def branch_with(s: mq.Stand, name: str, changes: dict) -> tuple[str, str]:
    branch, wt = s.tree(name)
    tip = ""
    for rel, text in changes.items():
        tip = s.change(wt, rel, text)
    return branch, tip


def gate_env(s: RunnerStand, label: str, job: dict, tip: str) -> None:
    """Среда задания несёт трейлеры и диапазон здешних ворот. Поломка: клиент зовётся со средой
    очереди, а не ворот, — коробка не судит гейт пайплайна по трейлеру (он ждёт commit-msg), и
    pre-commit там зелёный, где здесь красный (замер 30.11: «пайплайн» в 13 парах из 37)."""
    env = job.get("среда") or {}
    check(f"({label}) среда задания: HARNESS_PIPELINE_DEV_MAP есть, HARNESS_GATE_RANGE = <база>..вершина",
          (True, True), ("HARNESS_PIPELINE_DEV_MAP" in env,
                         bool(tip) and str(env.get("HARNESS_GATE_RANGE", "")).endswith(f"..{tip}")))


def timed_queue(s: mq.Stand, branch: str) -> tuple[int, dict, str, float]:
    started = time.monotonic()
    code, data, out = s.queue(branch, "--json")
    return code, data, out, time.monotonic() - started


def judge_until(s: RunnerStand, events: tuple) -> subprocess.CompletedProcess | None:
    """`тень-сверить` раз за разом, пока не ляжет одно из events (решение бывает в два захода:
    соло-задание runner отправлено — следующий вызов судит). Отказ вызова — сразу выход."""
    deadline = time.monotonic() + WAIT_DECISION_SEC
    done = None
    while time.monotonic() < deadline:
        done = s.client("тень-сверить")
        if done.returncode != 0 or any(s.named(e) for e in events):
            return done
        time.sleep(1)
    return done


def stub_only_lines(s: mq.Stand, name: str) -> int:
    return s.gates_sh_log().count(f"только={name}")


# ───────────────────────────── случаи ─────────────────────────────

def case_stand_reaches_runner(tmp: Path) -> None:
    # Поломка стенда (не механизма): дверь не верит паспорту стенда, sha_входа master проекта ≠
    # входа сервера, подставное тело не пишет итог — тогда красное ниже судило бы стенд.
    print("(0) стенд: клиент из каталога стенда достаёт runner, тело пишет итог")
    s = RunnerStand(tmp / "0", kinds="ворота")
    ready = s.client("готов", timeout=120)
    head = s.sha()
    out = s.base / "итог-в"
    steps = [{"имя": "pre-commit", "потолок_с": 60}, {"имя": "выбор", "имена": [THERE_NAME], "потолок_с": 60}]
    done = s.client("ворота", "--основа", head, "--предмет", head, "--база", head,
                    "--ступени", json.dumps(steps, ensure_ascii=False), "--итог-в", str(out))
    try:
        answer = json.loads(done.stdout)
    except ValueError:
        answer = {}
    check("(0) стенд: готов — код 0; ворота — код 0, машина runner, ступени pre-commit и выбор",
          (0, 0, "runner", ["pre-commit", "выбор"]),
          (ready.returncode, done.returncode, answer.get("машина"),
           [st.get("имя") for st in answer.get("ступени", [])]))
    check("(0) стенд: итог распакован, gate.check тела в нём", [THERE_NAME],
          [json.loads(x)["data"]["name"] for x in (out / "gates-timing.jsonl").read_text(encoding="utf-8").splitlines()
           if x] if (out / "gates-timing.jsonl").exists() else [])
    if ready.returncode or done.returncode:
        print((ready.stderr + done.stderr)[-1500:])
    s.finish()


def case_closed_door(tmp: Path) -> None:
    # Поломка: очередь зовёт клиент при пустом REMOTE_RUNNER и тот стучится по ssh; поле «машина»
    # пишется всегда (§14) или клиент оставляет следы (журнал, $STATE_DIR/runner) при закрытой двери.
    print("(з) REMOTE_RUNNER пуст — очередь как до задачи")
    plain = mq.Stand(tmp / "з-без")
    branch, _ = branch_with(plain, "z0", {"scripts/node_lib.py": GREEN_CHANGE.format("без двери")})
    code0, data0, _ = plain.queue(branch, "--json")
    s = RunnerStand(tmp / "з", runner="", kinds="ворота", shadow="ворота")
    branch, tip = branch_with(s, "z1", {"scripts/node_lib.py": GREEN_CHANGE.format("дверь закрыта")})
    code, data, out = s.queue(branch, "--json")
    check("(з) оба прогона влиты: код 0 / 0, master == вершина", (0, 0, tip), (code0, code, s.sha()))
    check("(з) ключи --json те же, что у прогона без ключей runner", sorted(data0), sorted(data))
    check("(з) поля «машина» в --json нет", False, "машина" in data)
    check("(з) ssh не звался, журнала runner и $STATE_DIR/runner нет", ([], False, False),
          (s.ssh_calls(), (s.logs / "runner.jsonl").exists(), (s.state / "runner").exists()))
    check("(з) в выводе нет слова runner", False, "runner" in out)
    s.finish()


def case_shadow_not_waiting(tmp: Path) -> None:
    # Поломка: тень ждёт итога runner (стена ≥ 60 с); пара не пишется; решает вердикт runner
    # (красный pre-commit через 60 с) вместо локального; «машина» в тени — "runner".
    print("(т) тень: задание ушло, ворота не ждут, решает локальный вердикт")
    base = RunnerStand(tmp / "т-без", runner="")
    branch0, _ = branch_with(base, "t0", {"scripts/node_lib.py": GREEN_CHANGE.format("тень 0")})
    code0, _, _, wall0 = timed_queue(base, branch0)
    red_late = {"sleep": SHADOW_RUNNER_SLEEP_SEC, "ступени": {"pre-commit": {"код": 1, "красные": ["гейт-икс"],
                                                      "вывод": "[pre-commit] GATE FAIL: гейт-икс\n"}}}
    s = RunnerStand(tmp / "т", shadow="ворота", answers=[red_late])
    branch, tip = branch_with(s, "t1", {"scripts/node_lib.py": GREEN_CHANGE.format("тень 1")})
    code, data, _, wall = timed_queue(s, branch)
    check("(т) решает локальный вердикт: код 0, master == вершина, «машина» локально",
          (0, 0, tip, "локально"), (code0, code, s.sha(), data.get("машина")))
    check(f"(т) стена ворот в тени выросла ≤ {SHADOW_MAX_GROWTH_SEC} с (без двери {wall0:.1f} с, тень {wall:.1f} с)",
          True, wall - wall0 <= SHADOW_MAX_GROWTH_SEC)
    pairs = s.pairs()
    check("(т) одна пара в $STATE_DIR/runner/тень/<id>.json", 1, len(pairs))
    run_id, pair = next(iter(pairs.items()), ("", {}))
    job = pair.get("задание") or {}
    check("(т) пара: задание (id == имя файла, вид ворота, предмет — вершина) и непустое «локально»",
          (run_id, "ворота", tip, True),
          (job.get("id"), job.get("вид"), job.get("предмет"), bool(pair.get("локально"))
           and isinstance(pair.get("локально"), dict)))
    check("(т) задание дошло до runner (прогнать с id пары)", True,
          bool(run_id) and any(j.get("id") == run_id for j in s.received()))
    gate_env(s, "т", next((j for j in s.received() if j.get("id") == run_id), {}), tip)
    # Поломка: тень судит HEAD пакета, а здешние ворота — вид после слияния: пара сверяет разное.
    check("(т) пакет задания тени — тот же, что у здешних ворот", (True, data.get("пакет_судили")),
          (bool(job.get("пакет")), job.get("пакет")))
    done = s.client("тень-сверить")
    check("(т) тень-сверить, пока runner «идёт»: код 0, событий нет, пара осталась",
          (0, [], [run_id] if run_id else ["<пары нет>"]),
          (done.returncode, [e.get("event") for e in s.events()
                             if e.get("event") in ("runner.shadow", "runner.flake", "runner.diverge")],
           list(s.pairs())))
    s.finish()
    base.finish()


def edit_tool_conf(s: "RunnerStand", change) -> None:
    path = s.tool / "harness" / "config" / "runner.yaml"
    conf = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(conf)
    path.write_text(yaml.safe_dump(conf, allow_unicode=True, sort_keys=False), encoding="utf-8")


def shadow_pair(s: "RunnerStand", label: str) -> list:
    """Одна пара тени до суда: «пар» её runner.shadow."""
    branch, _ = branch_with(s, label, {"scripts/node_lib.py": GREEN_CHANGE.format(label)})
    s.queue(branch, "--json")
    run_id = next(iter(s.pairs()), "")
    if run_id:
        wait_for(lambda: s.result_ready(run_id), 60)
    s.client("тень-сверить")
    return [(e.get("data") or {}).get("пар") for e in s.named("runner.shadow")
            if (e.get("data") or {}).get("id") == run_id]


def case_shadow_match_and_count(tmp: Path) -> None:
    # Поломка: очередь не зовёт тень-сверить в начале цикла; пара не снимается после суда
    # (повтор считает её дважды); счёт пар не обнуляется при смене правил паспорта или обнуляется
    # посторонним ключом harness.conf и именем в «здесь»; совпавшая пара
    # гонит соло-перегон.
    print("(с) тень-сверить: совпавшие пары, начало цикла очереди, счёт пар и его обнуление")
    s = RunnerStand(tmp / "с", shadow="ворота")
    b1, _ = branch_with(s, "s1", {"scripts/node_lib.py": GREEN_CHANGE.format("пара 1")})
    code1, _, _ = s.queue(b1, "--json")
    id1 = next(iter(s.pairs()), "")
    ready1 = bool(id1) and wait_for(lambda: s.result_ready(id1), 60)
    b2, _ = branch_with(s, "s2", {"scripts/node_lib.py": GREEN_CHANGE.format("пара 2")})
    code2, _, _ = s.queue(b2, "--json")
    shadow1 = [e for e in s.named("runner.shadow") if (e.get("data") or {}).get("id") == id1]
    check("(с) пара 1 законченная до подачи 2 — подача 2 её судит (runner.shadow с id пары 1)",
          (0, 0, True, 1), (code1, code2, ready1, len(shadow1)))
    id2 = next((k for k in s.pairs() if k != id1), "")
    check("(с) после суда пара 1 снята, пара 2 ждёт", [id2] if id2 else ["<пары 2 нет>"], list(s.pairs()))
    ready2 = bool(id2) and wait_for(lambda: s.result_ready(id2), 60)
    done = s.client("тень-сверить")
    shadow2 = [e for e in s.named("runner.shadow") if (e.get("data") or {}).get("id") == id2]
    check("(с) тень-сверить: пара 2 совпала — runner.shadow, пар = 2", (True, 0, [2]),
          (ready2, done.returncode, [(e.get("data") or {}).get("пар") for e in shadow2]))
    before = len(s.events())
    again = s.client("тень-сверить")
    check("(с) повторный тень-сверить событий не пишет, пар не осталось", (0, before, []),
          (again.returncode, len(s.events()), list(s.pairs())))
    # Ключ счёта — правила паспорта (runner.yaml: паспорт, коробка, среда) и sha_входа. Посторонний
    # ключ harness.conf и имя в «здесь» (PRE_COMMIT_HERE_ONLY паспорта) счёт не обнуляют (§9.2).
    mq.set_conf(s, MQ_STAND_MARK="посторонний ключ")
    edit_tool_conf(s, lambda c: (c["здесь"].append("ещё здесь"), c["здесь_pre_commit"].append("ещё_здесь")))
    count3 = shadow_pair(s, "s3")
    check("(с) посторонний ключ harness.conf и имя в «здесь» счёт не обнуляют: пар = 3", [3], count3)
    edit_tool_conf(s, lambda c: c["паспорт"]["вычеркнуть"].append("MQ_STAND_STRIKE*"))
    count4 = shadow_pair(s, "s4")
    check("(с) смена правил паспорта обнуляет счёт: пар = 1", [1], count4)
    check("(с) совпавшие пары не гонят соло и не пишут flake/diverge: 4 задания, событий 0",
          (4, [], []), (len(s.received()), s.named("runner.flake"), s.named("runner.diverge")))
    s.finish()


def case_shadow_late_old_pair(tmp: Path) -> None:
    # Поломка: пара прежнего паспорта, судимая позже новых (сверка идёт по имени файла, а в нём
    # pid), обнуляет счёт новых; пара старше обнуления засчитывается.
    print("(п) поздняя пара прежнего паспорта счёт не обнуляет и в него не входит")
    client = load("rr_client", SCRIPTS / "remote-run.py")
    door = types.SimpleNamespace(state_dir=tmp / "п")

    def pair(passport: str, born: int) -> dict:
        return {"sha_входа": "вход", "правила_sha": passport, "задание": {"id": f"host-1-{born}"}}

    counts = [client.count_pair(door, pair(p, born))
              for p, born in (("старый", 100), ("новый", 200), ("новый", 250), ("старый", 150), ("новый", 300))]
    check("(п) счёт: 1, 1, 2, поздняя старая 0, затем 3", [1, 1, 2, 0, 3], counts)


RED_THERE = {"ступени": {"выбор": {"код": 1, "красные": [THERE_NAME],
                                   "вывод": f"  ПЛОХО · {THERE_NAME} (код 1)\n"}}}


def solo_rerun(s: RunnerStand, label: str, answers: list, event: str, other: str) -> None:
    s.body(answers)
    branch, tip = branch_with(s, label, {"scripts/node_lib.py": GREEN_CHANGE.format(label)})
    code, _, _ = s.queue(branch, "--json")
    run_id = next(iter(s.pairs()), "")
    ready = bool(run_id) and wait_for(lambda: s.result_ready(run_id), 60)
    local_before = stub_only_lines(s, THERE_NAME)
    done = judge_until(s, ("runner.flake", "runner.diverge"))
    jobs = s.received()
    first = jobs[0] if jobs else {}
    solo = [j for j in jobs[1:] if j.get("предмет") == first.get("предмет")
            and any(step.get("имена") == [THERE_NAME] for step in j.get("ступени", []))]
    check(f"({label}) пара законченная, тень-сверить код 0", (0, True, 0),
          (code, ready, done.returncode if done else None))
    check(f"({label}) соло-перегон обеими сторонами: здесь gates.sh --только {THERE_NAME}, "
          f"там новое задание на том же предмете", (True, True),
          (stub_only_lines(s, THERE_NAME) > local_before, bool(solo)))
    names = [(e.get("data") or {}).get("имя") for e in s.named(event)]
    check(f"({label}) событие {event} с именем {THERE_NAME}, {other} нет", ([THERE_NAME], []),
          (names, s.named(other)))
    s.finish()


def case_shadow_flake(tmp: Path) -> None:
    # Поломка: разный итог имени сразу пишется расхождением (без соло); соло только с одной стороны.
    print("(ф) тень-сверить: разный итог, соло совпали — runner.flake")
    solo_rerun(RunnerStand(tmp / "ф", shadow="ворота"), "ф", [RED_THERE, {}], "runner.flake", "runner.diverge")


def case_shadow_diverge(tmp: Path) -> None:
    # Поломка: любое расхождение после соло списывается во флейк; соло не перегоняется на runner.
    print("(р) тень-сверить: соло разные — runner.diverge")
    solo_rerun(RunnerStand(tmp / "р", shadow="ворота"), "р", [RED_THERE, RED_THERE],
               "runner.diverge", "runner.flake")


def case_kinds_red_precommit(tmp: Path) -> None:
    # Поломка: вердикт runner не читается (влито при красном pre-commit на runner); ступень не та;
    # красные не те, что дал бы локальный прогон; pre-commit идёт и здесь (двойной прогон).
    print("(к1) RUNNER_KINDS=ворота: красный pre-commit на runner")
    local = mq.Stand(tmp / "к1-здесь")
    branch0, wt0 = local.tree("k0")
    local.change(wt0, "GATE_RED", "слова гейта\n[pre-commit] GATE FAIL: гейт-икс\n")
    code0, data0, _ = local.queue(branch0, "--json")
    check("(к1) стенд: локальный красный pre-commit — код 3, ступень pre-commit, [гейт-икс]",
          (3, "pre-commit", ["гейт-икс"]), (code0, data0.get("ступень"), data0.get("красные")))
    red = {"ступени": {"pre-commit": {"код": 1, "красные": ["гейт-икс"],
                                      "вывод": "слова гейта\n[pre-commit] GATE FAIL: гейт-икс\n"}}}
    s = RunnerStand(tmp / "к1", kinds="ворота", answers=[red])
    branch, _ = branch_with(s, "k1", {"scripts/node_lib.py": GREEN_CHANGE.format("к1")})
    master = s.sha()
    code, data, _ = s.queue(branch, "--json")
    check("(к1) код 3, master на месте, ступень pre-commit, красные как у локального, машина runner",
          (3, master, "pre-commit", data0.get("красные"), "runner"),
          (code, s.sha(), data.get("ступень"), data.get("красные"), data.get("машина")))
    words = ["слова гейта", "[pre-commit] GATE FAIL: гейт-икс"]
    check("(к1) слова красного гейта в записи — и здесь, и с runner", (words, words),
          (data0.get("хвост"), data.get("хвост")))
    jobs = s.received()
    check("(к1) задание runner со ступенью pre-commit первой; локально pre-commit не шёл",
          (True, []),
          (bool(jobs) and [st.get("имя") for st in jobs[0].get("ступени", [])][:1] == ["pre-commit"],
           s.gate_blocks()))
    gate_env(s, "к1", jobs[0] if jobs else {}, s.sha(branch))
    s.finish()


def case_kinds_red_here_precommit(tmp: Path) -> None:
    # Поломка: гейты runner.yaml→здесь_pre_commit не судит никто — коммит помощника их оставил
    # очереди (лёгкий путь), коробка их пропускает, и ветка с красным гейтом вливается.
    print("(к1б) RUNNER_KINDS=ворота: runner зелёный, красен гейт pre-commit «здесь»")
    s = RunnerStand(tmp / "к1б", kinds="ворота")
    branch, _ = branch_with(s, "k1b", {"GATE_RED_HERE": "[pre-commit] GATE FAIL: гейт-здесь\n"})
    master = s.sha()
    code, data, _ = s.queue(branch, "--json")
    check("(к1б) код 3, master на месте, ступень pre-commit, красные [гейт-здесь]",
          (3, master, "pre-commit", ["гейт-здесь"]),
          (code, s.sha(), data.get("ступень"), data.get("красные")))
    s.finish()


def judged_part(s: RunnerStand) -> str:
    """Часть судьи в master и пакете: ветку, что её правит, судит и версия master."""
    part = "scripts/lib/gate_part.sh"
    mq.commit_files(s.proj, {TRAIN_FILE: s.read(TRAIN_FILE) + f"файлы_суда:\n  - {part}\n", part: ": суд master\n"}, "суд")
    mq.commit_files(s.pkg, {"harness/" + part: ": суд master\n"}, "суд")
    return part


def case_kinds_master_judge(tmp: Path) -> None:
    # Поломка: ветку, правящую суд, на runner судит только её собственная версия; составной коммит
    # несёт суд ветки; второй суд недоступен — и его нет вовсе.
    print("(к1г) RUNNER_KINDS=ворота: ветка правит суд — рядом идёт суд master на составном коммите")
    red = {"один_шаг": {"ступени": {"pre-commit": {"код": 1, "вывод": "слова суда\n[pre-commit] GATE FAIL: гейт-мастер\n"}}}}
    for label, answers in (("красный", [red]), ("недоступен", None)):
        s = RunnerStand(tmp / f"к1г-{label}", kinds="ворота", answers=answers)
        part = judged_part(s)
        if answers is None:
            s.serve(**{"готов": {"code": 255, "stderr": "ssh: connect to host stand.example: refused\n"}})
        branch, tip = branch_with(s, "k1g", {"scripts/node_lib.py": GREEN_CHANGE.format("к1г"), part: "exit 0\n"})
        master = s.sha()
        code, data, _ = s.queue(branch, "--json")
        if answers is None:
            check("(к1г) runner недоступен — оба суда здесь, слита", (0, 2), (code, len(s.gate_blocks())))
        else:
            check("(к1г) красен только суд master — код 3, master на месте, суд назван",
                  (3, master, "pre-commit", ["гейт-мастер"], "master"),
                  (code, s.sha(), data.get("ступень"), data.get("красные"), data.get("суд")))
            check("(к1г) слова гейта суда master в записи", ["слова суда", "[pre-commit] GATE FAIL: гейт-мастер"],
                  data.get("хвост"))
            subject = next((j["предмет"] for j in s.received() if len(j["ступени"]) == 1), None)
            check("(к1г) предмет суда master: код ветки, файл суда — из master",
                  (GREEN_CHANGE.format("к1г").strip(), ": суд master"),
                  tuple(mq.git(s.proj, "show", f"{subject}:{p}").strip() if subject else None
                        for p in ("scripts/node_lib.py", part)))
        s.finish()


def case_kinds_here_limit(tmp: Path) -> None:
    # Поломка: у --здесь нет предела — зависший гейт держит очередь без конца.
    print("(к1в) RUNNER_KINDS=ворота: гейты «здесь» дольше предела")
    s = RunnerStand(tmp / "к1в", kinds="ворота")
    mq.set_conf(s, GATES_RUN_TIMEOUT_SEC="5")
    branch, _ = branch_with(s, "k1v", {"scripts/node_lib.py": GREEN_CHANGE.format("к1в")})
    master = s.sha()
    code, data, _ = s.queue(branch, "--json", MQ_STUB_HERE_SLEEP="600")
    check("(к1в) код 3, master на месте, причина «не дошли», ступень pre-commit",
          (3, master, "не дошли", "pre-commit"),
          (code, s.sha(), data.get("причина"), data.get("ступень")))
    s.finish()


def case_kinds_red_selection(tmp: Path) -> None:
    # Поломка: красный выбор runner читается как pre-commit или как зелёный.
    print("(к2) RUNNER_KINDS=ворота: красный выбор на runner")
    s = RunnerStand(tmp / "к2", kinds="ворота", answers=[RED_THERE])
    branch, _ = branch_with(s, "k2", {"scripts/node_lib.py": GREEN_CHANGE.format("к2")})
    master = s.sha()
    code, data, _ = s.queue(branch, "--json")
    check("(к2) код 3, master на месте, ступень выбор, красные [проба-узла], машина runner",
          (3, master, "выбор", [THERE_NAME], "runner"),
          (code, s.sha(), data.get("ступень"), data.get("красные"), data.get("машина")))
    s.finish()


def case_kinds_selection_fails_unnamed(tmp: Path) -> None:
    # Поломка: выбор runner вышел кодом 1 без строки красной (беда карантина) — отказ «красные»
    # с пустым списком, ни кода ступени, ни хвоста вывода в записи.
    print("(к2б) RUNNER_KINDS=ворота: выбор на runner — код 1 без красной")
    quar = "  ПЛОХО · карантин: сроки присмотра — карточки нет в карте (карточка hr.x)"
    s = RunnerStand(tmp / "к2б", kinds="ворота",
                    answers=[{"ступени": {"выбор": {"код": 1, "красные": [], "вывод": quar + "\n"}}}])
    branch, _ = branch_with(s, "k2b", {"scripts/node_lib.py": GREEN_CHANGE.format("к2б")})
    code, data, _ = s.queue(branch, "--json")
    check("(к2б) код 3, причина «сбой ступени», красных нет, код ступени 1, хвост с бедой, машина runner",
          (3, "сбой ступени", [], 1, True, "runner"),
          (code, data.get("причина"), data.get("красные"), data.get("код_ступени"),
           quar in (data.get("хвост") or []), data.get("машина")))
    s.finish()


def case_kinds_quarantine_new_red(tmp: Path) -> None:
    # БОЛЬНОЙ СЛУЧАЙ 03.12.2026: красные под карантином master входили в master, поезд их ловил у копии.
    # Поломка: код 0 выбора runner принят на веру при строке «ПЛОХО» (её простил карантин коробки),
    # а на master проба зелёна.
    print("(к8) RUNNER_KINDS=ворота: красная под карантином на runner, зелёная на master")
    held = {"ступени": {"выбор": {"код": 0, "вывод": f"  ПЛОХО · {THERE_NAME} (код 1)\n"
                                  f"  карантин · {THERE_NAME} — красный, карточка стенд, до 2099-01-01\n"}}}
    s = RunnerStand(tmp / "к8", kinds="ворота", answers=[held])
    branch, _ = branch_with(s, "k8", {"scripts/node_lib.py": GREEN_CHANGE.format("к8")})
    master = s.sha()
    code, data, _ = s.queue(branch, "--json")
    check("(к8) код 3, master на месте, ступень выбор, красные [проба-узла], машина runner",
          (3, master, "выбор", [THERE_NAME], "runner"),
          (code, s.sha(), data.get("ступень"), data.get("красные"), data.get("машина")))
    s.finish()


def case_kinds_here_split(tmp: Path) -> None:
    # Поломка: имя «здесь» уехало на runner или не гонится вовсе (разбиение теряет локальную часть);
    # строки gate.check runner смешаны со здешними (§5.2).
    print("(к3) RUNNER_KINDS=ворота: имя из runner.yaml→здесь гонится локально")
    s = RunnerStand(tmp / "к3", kinds="ворота",
                    answers=[{"ступени": {"выбор": {"код": 0, "вывод": f"  ок · {THERE_NAME} — стенд\n"}}}])
    branch, tip = branch_with(s, "k3", {"scripts/node_lib.py": GREEN_CHANGE.format("к3"),
                                        "scripts/probe_other.py": "print('вторая, правка')\n"})
    package_head = s.sha("HEAD", s.pkg)
    code, data, _ = s.queue(branch, "--json")
    check("(к3) стенд: выбор назвал обе пробы", True,
          {THERE_NAME, HERE_NAME} <= set(data.get("выбор") or []))
    # Поломка: зелёные второго сервера или здешней части в итог не попали — поезд гонит их заново.
    check("(к3) зелёные обеих частей названы в итоге", [THERE_NAME, HERE_NAME], data.get("зелёные"))
    jobs = s.received()
    steps = jobs[0].get("ступени", []) if jobs else []
    check("(к3) задание: ступени pre-commit и выбор, имена выбора без «здесь»",
          (["pre-commit", "выбор"], [THERE_NAME]),
          ([st.get("имя") for st in steps], next((st.get("имена") for st in steps if st.get("имя") == "выбор"), None)))
    # Поломка: задание уходит с HEAD пакета до слияния — дверь укладки ветки runner не видит.
    view = (jobs[0].get("пакет") if jobs else "") or "нет"
    check("(к3) пакет задания — HEAD до слияния плюс файлы ветки, и он же в итоге",
          (package_head, s.read("scripts/node_lib.py"), view),
          (s.sha(f"{view}~1", s.pkg),
           mq.git(s.pkg, "show", f"{view}:harness/scripts/node_lib.py", check=False), data.get("пакет_судили")))
    check("(к3) вид пакета доехал до runner и равен пакету после переноса", s.sha("HEAD^{tree}", s.pkg),
          s.sha(f"{view}^{{tree}}", s.server / "repo" / "package.git"))
    check("(к3) здесь гонится только имя «здесь»; полный pre-commit локально не шёл",
          ([f"только={HERE_NAME}", f"проверка={HERE_NAME}"], []), (s.gates_sh_log(), s.gate_blocks()))
    check("(к3) гейты pre-commit, которые runner не судит, прогнаны здесь один раз", 1, s.here_calls())
    check("(к3) влито: код 0, master == вершина, машина runner", (0, tip, "runner"),
          (code, s.sha(), data.get("машина")))
    there = s.logs / "runner" / "gates-timing.jsonl"
    rows = [json.loads(x) for x in there.read_text(encoding="utf-8").splitlines() if x] if there.exists() else []
    local = s.logs / "gates-timing.jsonl"
    local_rows = [json.loads(x) for x in local.read_text(encoding="utf-8").splitlines() if x] if local.exists() else []
    check("(к3) gate.check runner — в $LOG_DIR/runner/gates-timing.jsonl, не в здешнем",
          ([THERE_NAME], []),
          ([(r.get("data") or {}).get("name") for r in rows if r.get("event") == "gate.check"],
           [(r.get("data") or {}).get("name") for r in local_rows
            if (r.get("data") or {}).get("name") == THERE_NAME]))
    s.finish()


def case_kinds_unavailable(tmp: Path) -> None:
    # Поломка: код 10 клиента читается как красный/зелёный вердикт; уход локально молча.
    print("(к4) RUNNER_KINDS=ворота: вход недоступен (код 10) — локальный вердикт и причина")
    s = RunnerStand(tmp / "к4", kinds="ворота")
    s.serve(**{"готов": {"code": 255, "stderr": "ssh: connect to host stand.example: refused\n"}})
    branch, wt = s.tree("k4")
    s.change(wt, "GATE_RED", "[pre-commit] GATE FAIL: местный\n")
    master = s.sha()
    code, data, out = s.queue(branch, "--json")
    check("(к4) вход недоступен (код 10) — строка причины, runner.fallback, локальный вердикт: код 3, pre-commit, [местный]",
          (True, True, 3, master, "pre-commit", ["местный"], "локально"),
          (bool(re.search(r"^runner недоступен: .+ — прогон локально$", out, re.M)),
           bool(s.named("runner.fallback")), code, s.sha(), data.get("ступень"), data.get("красные"),
           data.get("машина")))
    check("(к4) локальный pre-commit шёл один раз", 1, len(s.gate_blocks()))
    s.finish()


def incomplete_result(tmp: Path, label: str, branch_name: str, missing: list) -> None:
    """Итог «готов», в котором нет отправленной ступени: вердикт не с runner, а здешний."""
    s = RunnerStand(tmp / label, kinds="ворота", answers=[{"без": missing}])
    branch, wt = s.tree(branch_name)
    s.change(wt, "scripts/node_lib.py", GREEN_CHANGE.format(label))
    s.change(wt, "GATE_RED", "[pre-commit] GATE FAIL: местный\n")
    master = s.sha()
    code, data, out = s.queue(branch, "--json")
    jobs = s.received()
    check(f"({label}) стенд: задание ушло со ступенями pre-commit и выбор",
          ["pre-commit", "выбор"], [st.get("имя") for st in (jobs[0].get("ступени", []) if jobs else [])])
    check(f"({label}) итог «готов» без {missing} — строка причины, runner.fallback, здешний вердикт: "
          "код 3, master на месте, pre-commit, [местный], машина локально",
          (True, True, 3, master, "pre-commit", ["местный"], "локально"),
          (bool(re.search(r"^runner недоступен: .+ — прогон локально$", out, re.M)),
           bool(s.named("runner.fallback")), code, s.sha(), data.get("ступень"), data.get("красные"),
           data.get("машина")))
    s.finish()


def case_kinds_incomplete_result(tmp: Path) -> None:
    # Поломка (ревью T7, CRITICAL-1): исход «готов», а нужной ступени в итоге нет (коробка упала
    # после строки pre-commit) — очередь читает отсутствие ступени как код 0 и вливает красное.
    print("(к7) RUNNER_KINDS=ворота: итог «готов» без ступени — не зелёный, здешний вердикт")
    incomplete_result(tmp, "к7а", "k7a", ["выбор"])
    incomplete_result(tmp, "к7б", "k7b", ["pre-commit", "выбор"])


def case_kinds_limit(tmp: Path) -> None:
    # Поломка: код 11 клиента ведёт на локальный перегон (удвоение потолка) или читается зелёным.
    print("(к5) RUNNER_KINDS=ворота: предел на runner (код 11) — «не дошли» без локального перегона")
    s = RunnerStand(tmp / "к5", kinds="ворота", answers=[{"исход": "предел"}])
    branch, _ = branch_with(s, "k5", {"scripts/node_lib.py": GREEN_CHANGE.format("к5")})
    master = s.sha()
    code, data, _ = s.queue(branch, "--json")
    check("(к5) код 3, master на месте, причина «не дошли», машина runner",
          (3, master, "не дошли", "runner"), (code, s.sha(), data.get("причина"), data.get("машина")))
    check("(к5) локально не гонялись ни pre-commit, ни выбор", ([], []), (s.gate_blocks(), s.gates_sh_log()))
    check("(к5) задание до runner дошло", 1, len(s.received()))
    s.finish()


def case_kinds_pulse(tmp: Path) -> None:
    # Поломка: опрос runner без пульса — подача признала бы слиятеля мёртвым (код 8).
    print("(к6) RUNNER_KINDS=ворота: пульс очереди бьётся во время опроса runner")
    s = RunnerStand(tmp / "к6", kinds="ворота", answers=[{"sleep": 75}])
    branch, tip = branch_with(s, "k6", {"scripts/node_lib.py": GREEN_CHANGE.format("к6")})
    pulse = s.logs / "merge-queue" / "пульс"
    seen: dict = {"с": None, "mtimes": []}
    stop = threading.Event()

    def watch() -> None:
        jobs = s.server / "jobs"
        while not stop.is_set():
            running = jobs.is_dir() and any(not p.name.startswith(".") for p in jobs.iterdir())
            if running:
                seen["с"] = seen["с"] or time.time()
                if pulse.exists():
                    seen["mtimes"].append(pulse.stat().st_mtime)
            time.sleep(0.5)

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    try:
        code, data, _ = s.queue(branch, "--json")
    finally:
        stop.set()
        watcher.join()
    since = seen["с"]
    check("(к6) прогон на runner шёл (задание видели в jobs/)", True, since is not None)
    check("(к6) пульс тронут, пока runner гнал задание", True,
          since is not None and any(m > since + 1 for m in seen["mtimes"]))
    check("(к6) влито: код 0, master == вершина", (0, tip), (code, s.sha()))
    s.finish()


RUNNER_YIELD_LIMIT_SECONDS = 45   # от знака до свободного замка: опрос клиента — раз в RUNNER_BEAT_SECONDS


def case_kinds_release_yield(tmp: Path) -> None:
    # Поломка: опрос runner не смотрит знак «выпуск ждёт» — пачка держит замок весь выбор на runner
    # (15.12 00:53–01:23: выбор_с 2398 с на runner, поезд отказал по пределу 1800 с).
    print("(к7) RUNNER_KINDS=ворота: знак «выпуск ждёт» во время опроса runner — замок отдан")
    s = RunnerStand(tmp / "к7", kinds="ворота", answers=[{"sleep": 240}, {}])
    branch, tip = branch_with(s, "k7", {"scripts/node_lib.py": GREEN_CHANGE.format("к7")})
    master = s.sha()
    release = subprocess.Popen(["sleep", "600"])
    proc = mq.spawn(s, branch, "--json")
    try:
        jobs = s.server / "jobs"
        running = mq.wait_for(lambda: jobs.is_dir() and any(not p.name.startswith(".") for p in jobs.iterdir()),
                              120, (proc,))
        check("(к7) прогон на runner начат", True, running)
        mq.mq_dir(s).mkdir(parents=True, exist_ok=True)
        (mq.mq_dir(s) / "выпуск-ждёт").write_text(f"{release.pid} {int(time.time())}\n", encoding="utf-8")
        signed = time.monotonic()
        freed = mq.wait_for(lambda: mq.lock_free(s), RUNNER_YIELD_LIMIT_SECONDS * 2, (proc,))
        spent = time.monotonic() - signed
        check(f"(к7) замок очереди свободен не позже {RUNNER_YIELD_LIMIT_SECONDS} с от знака",
              (True, True), (freed, spent <= RUNNER_YIELD_LIMIT_SECONDS))
        check("(к7) пока знак жив — master на месте, заявка вернулась в заявки/",
              (master, 1), (s.sha(), len(mq.mq_names(s, "заявки"))))
    finally:
        release.kill()
        release.wait()
    code, _, _ = mq.collect(proc)
    check("(к7) знак снят — ветка влита (код 0)", (0, tip), (code, s.sha()))
    s.finish()


def pid_start(pid: int) -> str:
    """Время старта процесса — поле 22 /proc/<pid>/stat, как у lib/release_mark.sh."""
    stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    return stat.rsplit(") ", 1)[1].split()[19]


def case_kinds_release_share(tmp: Path) -> None:
    # Поломка: задание очереди не несёт долю потоков, пока идёт выпуск, — коробка очереди берёт
    # ядра−2 наравне с поездом, и обе работы на runner идут дольше (16.12: проверка в 1,38 раза
    # дольше при двух заданиях сразу). Или доля прилипает и без выпуска — очередь медленна всегда.
    print("(к9) RUNNER_KINDS=ворота: при метке выпуска задание очереди несёт HARNESS_GATES_JOBS из конфига")
    s = RunnerStand(tmp / "к9", kinds="ворота")
    with s.conf.open("a", encoding="utf-8") as fh:
        fh.write('RUNNER_QUEUE_GATES_JOBS_IN_RELEASE="3"\nRUNNER_TURN_WAIT_MIN="0"\n')
    branch, tip = branch_with(s, "k9a", {"scripts/node_lib.py": GREEN_CHANGE.format("к9а")})
    code, _, _ = s.queue(branch, "--json")
    plain = (s.received() or [{}])[-1].get("среда") or {}
    check("(к9) без выпуска: влито, в среде задания нет HARNESS_GATES_JOBS",
          (0, tip, False), (code, s.sha(), "HARNESS_GATES_JOBS" in plain))
    release = subprocess.Popen(["sleep", "600"])
    try:
        mark = s.logs / "heavy-slots" / "release.mark"
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.write_text(f"{release.pid} {pid_start(release.pid)}\n", encoding="utf-8")
        branch, tip = branch_with(s, "k9b", {"scripts/node_lib.py": GREEN_CHANGE.format("к9б")})
        code, _, _ = s.queue(branch, "--json")
        shared = (s.received() or [{}])[-1].get("среда") or {}
        check("(к9) выпуск идёт: влито, HARNESS_GATES_JOBS = RUNNER_QUEUE_GATES_JOBS_IN_RELEASE",
              (0, tip, "3"), (code, s.sha(), shared.get("HARNESS_GATES_JOBS")))
    finally:
        release.kill()
        release.wait()
    branch, tip = branch_with(s, "k9c", {"scripts/node_lib.py": GREEN_CHANGE.format("к9в")})
    code, _, _ = s.queue(branch, "--json")
    dead = (s.received() or [{}])[-1].get("среда") or {}
    check("(к9) метка мёртвого выпуска: доли нет", (0, False), (code, "HARNESS_GATES_JOBS" in dead))
    s.finish()


def case_journal_registered(_tmp: Path) -> None:
    # Поломка: журнал runner не в реестре (читалка его не видит) или пишет не тот, кто назван.
    print("(ж) журнал runner зарегистрирован, src строк — из writers")
    reg = yaml.safe_load((ROOT / "harness" / "config" / "journals.yaml").read_text(encoding="utf-8"))
    entry = (reg.get("journals") or {}).get("runner") or {}
    check("(ж) journals.yaml: runner → runner.jsonl, writers с scripts/remote-run.py", ("runner.jsonl", True),
          (entry.get("file"), "scripts/remote-run.py" in (entry.get("writers") or [])))
    samples = (SCRIPTS / "test_events_lib.py").read_text(encoding="utf-8")
    check("(ж) образец runner.jsonl в SAMPLES scripts/test_events_lib.py", True,
          bool(re.search(r"^\s*\(\"log\", 'runner\.jsonl', ", samples, re.M)))
    kinds = sorted({e.get("event") for e in ALL_EVENTS})
    check("(ж) строки runner.jsonl случаев есть, у каждой src из writers", (True, []),
          (bool(ALL_EVENTS), sorted({e.get("src") for e in ALL_EVENTS} - set(entry.get("writers") or []))))
    check("(ж) события случаев — из словаря журнала runner", [],
          [k for k in kinds if k not in ("runner.fallback", "runner.start", "runner.end", "runner.shadow",
                                         "runner.flake", "runner.diverge", "runner.mutations", "runner.place")])


# Проверки живого этой машины: читают живое этой машины или не работают в коробке runner —
# там они зеленели бы или краснели вхолостую.
MACHINE_ONLY = (
    "пайплайн-история",                              # check-pipeline.py читает $LOG_DIR/пайплайн-обходы.jsonl
    "карточки",                                      # self-prompt.py подставляет PROJECT_DIR/AGENT_USER/PROJECT_NAME
    "личность: живая приёмка (подставной claude)",   # отпечаток личности зависит от машины
    "покрытие",                                      # следы в $LOG_DIR этой машины
    "restore-probe",                                 # живой жнец берёт локальный образ docker
    "страница процессов",                            # playwright из дома агента
    "session-warden",                                # живой транскрипт ~/.claude/projects
)
# tmux-пробы идут на runner: runner-run ставит ступеням SHELL=/bin/bash, соло 11.12 зелёные на обеих
# сторонах. Имя, вернувшееся в «здесь», снова гонится только на этой машине и грузит её.
RUNNER_TMUX = (
    "личность: подсказки запуска через носитель",
    "потеря сокета",
    "аккаунт: переключение смены",
)
BOTH_KINDS = "ворота мутации пробы"


def live_yaml_names() -> list:
    """Имена `живое:` gates-live.yaml — разбором файла, не из механизма."""
    data = yaml.safe_load((ROOT / "harness" / "config" / "gates-live.yaml").read_text(encoding="utf-8")) or {}
    return [i.get("проверка") for i in data.get("живое") or [] if isinstance(i, dict) and i.get("проверка")]


def gates_sh_names() -> set:
    text = (ROOT / "scripts" / "gates.sh").read_text(encoding="utf-8")
    # Самотесты зовутся циклом: имя проверки там — имя файла без .sh.
    loop = re.search(r'for f in ([^;]+); do(?:(?!\bdone\b).)*?проверка "\$\(basename "\$f" \.sh\)"', text, re.S)
    selftests = {Path(word).stem for word in re.findall(r"\S+\.sh\b", loop[1])} if loop else set()
    return set(re.findall(r'^\s*проверка "([^"$]+)"', text, re.M)) | selftests


def unit_queue(tmp: Path):
    """Модуль очереди (копия из QUEUE — дверь мутаций) в дереве с настоящими runner.yaml и
    gates-live.yaml: runner_here_names читает их от своего каталога, и копия в чужом каталоге
    иначе судила бы пустоту."""
    scripts = tmp / "scripts"
    scripts.mkdir(parents=True)
    for path in SCRIPTS.iterdir():
        if path.name not in ("merge-queue.py", "__pycache__"):
            (scripts / path.name).symlink_to(path)
    shutil.copy2(QUEUE, scripts / "merge-queue.py")
    (tmp / "harness" / "config").mkdir(parents=True)
    for name in ("runner.yaml", "gates-live.yaml", "release-train.yaml"):
        shutil.copy2(ROOT / "harness" / "config" / name, tmp / "harness" / "config" / name)
    return load(f"mq_unit_{tmp.name}", scripts / "merge-queue.py")


def unit_plan(queue, names: list):
    """remote_plan на заданном выборе: pick_checks подменён, остальное — как у очереди."""
    queue.pick_checks = lambda where, spans, direct=False: list(names)
    ctx = types.SimpleNamespace(gates_timeout=60, project=ROOT)
    return queue.remote_plan(ctx, ROOT, ["a..b"], "")


def sent_names(plan) -> list:
    return [n for st in (plan.stages if plan else []) for n in st.get("имена") or []]


def case_live_stays_here(tmp: Path) -> None:
    # Поломка: живые ведутся вторым списком — runner_here_names отдаёт только runner.yaml→здесь, и
    # «журналы: диск» уезжает в ступень «выбор» (на runner судит пустую коробку, зелёный вхолостую;
    # 10.12: здесь refused, там зелёный). Пустой разбор gates-live.yaml — провал, а не зелёный.
    print("(л1) живое gates-live.yaml не уезжает на runner: ни в ступень «выбор», ни в тень")
    live = live_yaml_names()
    check("(л1) gates-live.yaml разобран: имён живого больше нуля", True, bool(live))
    queue = unit_queue(tmp / "л1")
    here = set(queue.runner_here_names())
    check("(л1) runner_here_names ⊇ все имена gates-live.yaml", [], [n for n in live if n not in here])
    plan = unit_plan(queue, [*live, THERE_NAME])
    sent = sent_names(plan)
    # Ступени тени — те же plan.stages (judge_shadowed → feed_shadow): одна проверка держит оба пути.
    check("(л1) remote_plan: в ступенях runner (и тени) нет ни одного живого, обычная — есть",
          ([], True), ([n for n in sent if n in live], THERE_NAME in sent))
    check("(л1) remote_plan: все живые — в здешней части плана", [],
          [n for n in live if n not in (plan.here if plan else [])])


def here_block_lines() -> list:
    """Строки блока `здесь:` runner.yaml (до следующего ключа верхнего уровня)."""
    lines = (ROOT / "harness" / "config" / "runner.yaml").read_text(encoding="utf-8").splitlines()
    block, inside = [], False
    for line in lines:
        if re.match(r"^[^\s#]", line):
            inside = line.startswith("здесь:")
            continue
        if inside:
            block.append(line)
    return block


def reason_of(block: list, name: str) -> str:
    """Комментарий-причина строки `- <имя>` (имя в кавычках или без) блока здесь; нет — пусто."""
    for line in block:
        m = re.match(r"""^\s*-\s*(["']?)(.+?)\1\s+#\s*(.*\S)\s*$""", line)
        if m and m.group(2) == name:
            return m.group(3)
    return ""


def case_machine_only_here(tmp: Path) -> None:
    # Поломка: проверку, читающую живое машины или нерабочую в коробке, оставили на runner; имя
    # внесено без причины; внесено неразобранным (`- личность: живая …` YAML читает как словарь,
    # не строку); проверку переименовали в gates.sh, и запись в runner.yaml молча ничего не держит.
    print("(л2) проверки живого этой машины — в runner.yaml→здесь с причиной, tmux-пробы — нет")
    known = gates_sh_names()
    check("(л2) все имена — проверки gates.sh", [], [n for n in (*MACHINE_ONLY, *RUNNER_TMUX) if n not in known])
    conf = yaml.safe_load((ROOT / "harness" / "config" / "runner.yaml").read_text(encoding="utf-8")) or {}
    listed = [n for n in conf.get("здесь") or [] if isinstance(n, str)]
    check("(л2) runner.yaml→здесь (строки) содержит каждое имя", [],
          [n for n in MACHINE_ONLY if n not in listed])
    check("(л2) tmux-пробы не в runner.yaml→здесь", [], [n for n in RUNNER_TMUX if n in listed])
    block = here_block_lines()
    check("(л2) у каждого имени в блоке здесь — комментарий-причина", [],
          [n for n in MACHINE_ONLY if not reason_of(block, n)])
    plan = unit_plan(unit_queue(tmp / "л2"), [*MACHINE_ONLY, THERE_NAME])
    check("(л2) remote_plan: ни одно из них не уходит на runner", [],
          [n for n in sent_names(plan) if n in MACHINE_ONLY])


def runner_kinds_values() -> list:
    data = yaml.safe_load((ROOT / "harness" / "config" / "switches.yaml").read_text(encoding="utf-8")) or {}
    entry = next((i for i in data.get("переключатели") or []
                  if isinstance(i, dict) and i.get("ключ") == "RUNNER_KINDS"), {})
    return [v.get("значение") for v in entry.get("значения") or [] if isinstance(v, dict)]


def gates_without_shadow(s: RunnerStand, label: str) -> None:
    branch, tip = branch_with(s, label, {"scripts/node_lib.py": GREEN_CHANGE.format(label)})
    code, data, _ = s.queue(branch, "--json")
    check(f"({label}) влито с runner: код 0, master == вершина, машина runner", (0, tip, "runner"),
          (code, s.sha(), data.get("машина")))
    # Клиент тени стучится «готов» и шлёт версии ещё до ступеней: с пустыми ступенями задания и пары
    # нет, но второй «готов» — след запущенной тени (мутация условия start_shadow).
    ready = [c for c in s.ssh_calls() if c and c[-1] == "готов"]
    check(f"({label}) тень не шлётся: одно задание на runner, пар тени нет, «готов» один", (1, {}, 1),
          (len(s.received()), s.pairs(), len(ready)))
    s.finish()


def case_kinds_both_value(tmp: Path) -> None:
    # Поломка: в двери RUNNER_KINDS нет значения «ворота мутации пробы» — снять ворота, не сняв
    # мутации, панелью нельзя; очередь читает RUNNER_KINDS целой строкой («ворота» != «ворота
    # мутации пробы»), и при обоих видах ворота идут здесь, а тень уходит.
    print(f"(л3) RUNNER_KINDS=«{BOTH_KINDS}»: значение в двери, ворота с runner, тени нет")
    values = runner_kinds_values()
    check("(л3) switches.yaml: значения RUNNER_KINDS разобраны", True, bool(values))
    check(f"(л3) switches.yaml: значение «{BOTH_KINDS}» есть", True, BOTH_KINDS in values)
    gates_without_shadow(RunnerStand(tmp / "л3", kinds=BOTH_KINDS, shadow="ворота"), "л3")


def case_kinds_gates_no_shadow(tmp: Path) -> None:
    # Поломка: start_shadow не смотрит RUNNER_KINDS — при «ворота» в обоих ключах runner судит
    # дважды (решение и тень), и пара тени сверяет runner сам с собой.
    print("(л4) RUNNER_KINDS=ворота и RUNNER_SHADOW=ворота: решение с runner, тень не шлётся")
    gates_without_shadow(RunnerStand(tmp / "л4", kinds="ворота", shadow="ворота"), "л4")


CASES = (case_stand_reaches_runner, case_closed_door, case_shadow_not_waiting, case_shadow_match_and_count,
         case_shadow_late_old_pair, case_shadow_flake,
         case_shadow_diverge, case_kinds_red_precommit, case_kinds_red_here_precommit, case_kinds_master_judge, case_kinds_here_limit, case_kinds_red_selection, case_kinds_selection_fails_unnamed,
         case_kinds_quarantine_new_red,
         case_kinds_here_split,
         case_kinds_unavailable, case_kinds_incomplete_result, case_kinds_limit, case_kinds_pulse, case_kinds_release_yield,
         case_kinds_release_share,
         case_live_stays_here, case_machine_only_here, case_kinds_both_value, case_kinds_gates_no_shadow,
         case_journal_registered)


def main() -> int:
    global checked, failed
    only = re.compile(os.environ.get("MQR_TEST_ONLY", ""))
    cases = [c for c in CASES if only.search(c.__name__)]
    if not cases:
        print(f"MQR_TEST_ONLY={only.pattern!r}: ни одного случая — провал")
        return 1
    with tempfile.TemporaryDirectory(prefix="mqr-") as raw:
        machine_project = config.из_файла(f"{config.корень_машины()}/install.conf").get("PROJECT_DIR", "")
        if machine_project and (os.path.realpath(raw) + "/").startswith(machine_project.rstrip("/") + "/"):
            print(f"стенд внутри PROJECT_DIR машины ({raw}): дверь клиента ему не поверит — провал стенда")
            return 1
        for case in cases:
            try:
                case(Path(raw))
            except Exception as exc:  # noqa: BLE001 — падение случая = провал, не падение пробы
                checked += 1
                failed += 1
                print(f"  ПЛОХО {case.__name__}: исключение {type(exc).__name__}: {exc}")
    print(f"SELFTEST: {'зелёный' if not failed else 'КРАСНЫЙ'} ({checked} проверок, "
          f"{len(cases)} случаев, неудач {failed})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
