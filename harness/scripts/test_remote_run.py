#!/usr/bin/env python3
"""test_remote_run.py — стенд клиента runner (scripts/remote-run.py): дверь, `готов`, падение на локальный,
прогон `ворота`/`пробы` целиком — снимок, отправка, задание, опрос, итог, сироты, паспорт, среда.

Спека runner прогонов на втором сервере: §3.1 п. 1, 3–11; §4.2–4.4; §5.1; §6.1, §6.2; план, задачи T3, T4.

Стенд: копия remote-run.py и scripts/lib/ во временном каталоге — ВНЕ PROJECT_DIR машины, иначе
дверь не поверит HARNESS_DOOR_STAND_HOME (config.корень_двери). Паспорт стенда — его install.conf и
harness.conf; подставной `ssh` в PATH пишет доводы в файл и отвечает по сценарию стенда. Код
стороны runner (harness/runner/*) — НАСТОЯЩИЙ, из дерева пробы: ответ «готов» стенда собран по
договору входа, а случай (и) гонит сам вход в его стендовой двери RUNNER_STAND_ROOT — договор
ключей ответа судится живым входом, а не копией его формы в пробе.

Прогон (T4) идёт через настоящие runner-entry и runner-job в их стендовой двери: push — в голые
репозитории стенда, задание — в jobs/<id>, места — по меткам slots/. Тело прогона (runner-run, T2) и
сборщик итога (runner-collect, T2) подставлены одним сценарием FAKE_BODY: он пишет results/<id>/ по
договору §3.2 и сам ставит «предел», если спит дольше суммы потолков задания. Пока T2 нет, стенд
судит клиента, а не сторону runner.

Механизм — из двери HARNESS_REMOTE_RUN (путь копии под мутацией), иначе рядом с пробой.

    python3 scripts/test_remote_run.py
Код возврата: 0 — все случаи ок, 1 — есть ПЛОХО.
"""
from __future__ import annotations

import fcntl
import fnmatch
import importlib.machinery
import importlib.util
import json
import os
import re
import signal
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import yaml

SCRIPTS = Path(__file__).resolve().parent
LIB = SCRIPTS / "lib"
sys.path.insert(0, str(LIB))
from selftest_cases import Cases  # noqa: E402
from stand import git_with  # noqa: E402
import config  # noqa: E402

MECHANISM = Path(os.environ.get("HARNESS_REMOTE_RUN") or SCRIPTS / "remote-run.py")
RUNNER_SRC = SCRIPTS.parent / "harness" / "runner"
RUNNER_CONF = SCRIPTS.parent / "harness" / "config" / "runner.yaml"
ADDRESS = "runner@stand.example"
FOREIGN = "evil@foreign.example"
PROJECT_REPO = "/srv/runner/repo/project.git"
HANG_SEC = 300  # сторож зависания, а не мера: на занятой машине один прогон клиента идёт дольше минуты

# Подставной ssh: доводы — строкой JSON в файл вызовов; ответ — из файла сценария стенда.
# Сценарий с «entry» отвечает настоящим входом runner: последний довод — SSH_ORIGINAL_COMMAND,
# корень — стендовая дверь входа (её слушают только без SUDO_USER). «answers» подменяют ответ
# одной команды (её первое слово): код/вывод/сон, или настоящий архив «итог» с дописанной записью.
# Вход зовёт `sudo -n /usr/local/sbin/runner-job` — в стенде его нет: «прогнать»/«отменить» стенд
# отдаёт runner-job рядом со входом той же стендовой дверью, а задание «прогнать» пишет в received/.
FAKE_SSH = r'''#!/usr/bin/env python3
import io, json, os, subprocess, sys, tarfile, time
stand = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
with open(os.path.join(stand, "ssh-calls.jsonl"), "a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\n")
with open(os.path.join(stand, "ssh-scenario.json"), encoding="utf-8") as fh:
    scenario = json.load(fh)
words = sys.argv[-1].split()
verb = words[0] if words else ""
answer = scenario.get("answers", {}).get(verb)
# Флаг стенда ssh-reads-stdin: как настоящий ssh, вызов читает свой stdin, пока идёт (команды
# входа, не git-* — у push stdin ssh держит сам git). Съеденное — в ssh-stdin-eaten.log.
if os.path.exists(os.path.join(stand, "ssh-reads-stdin")) and verb != "прогнать" and not verb.startswith("git-"):
    import select
    eaten = b""
    while select.select([0], [], [], 0.5)[0]:
        chunk = os.read(0, 65536)
        if not chunk:
            break
        eaten += chunk
    with open(os.path.join(stand, "ssh-stdin-eaten.log"), "ab") as fh:
        fh.write(eaten)


def entry_env():
    env = {k: v for k, v in os.environ.items() if k != "SUDO_USER"}
    env.update(SSH_ORIGINAL_COMMAND=sys.argv[-1], RUNNER_STAND_ROOT=scenario["stand_root"])
    return env


def with_member(real: bytes, spec: dict) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=io.BytesIO(real)) as src, tarfile.open(fileobj=out, mode="w") as dst:
        for member in src.getmembers():
            dst.addfile(member, src.extractfile(member))
        info = tarfile.TarInfo(spec["name"])
        if spec.get("type") == "sym":
            info.type, info.linkname = tarfile.SYMTYPE, spec["link"]
            dst.addfile(info)
        elif spec.get("type") == "hard":
            info.type, info.linkname = tarfile.LNKTYPE, spec["link"]
            dst.addfile(info)
        else:
            info.size = 1
            dst.addfile(info, io.BytesIO(b"x"))
    return out.getvalue()


if scenario.get("entry") and (answer is None or "append" in answer):
    if verb in ("прогнать", "отменить") and len(words) == 2:
        data = sys.stdin.buffer.read() if verb == "прогнать" else b""
        if verb == "прогнать":
            received = os.path.join(scenario["stand_root"], "received")
            os.makedirs(received, exist_ok=True)
            with open(os.path.join(received, os.path.basename(words[1]) + ".json"), "wb") as fh:
                fh.write(data)
        job = os.path.join(os.path.dirname(scenario["entry"]), "runner-job")
        mode = "старт" if verb == "прогнать" else "стоп"
        sys.exit(subprocess.run([sys.executable, job, mode, words[1]], input=data,
                                env=entry_env()).returncode)
    if answer is None:
        sys.exit(subprocess.run([sys.executable, scenario["entry"]], env=entry_env()).returncode)
    real = subprocess.run([sys.executable, scenario["entry"]], env=entry_env(), capture_output=True)
    sys.stdout.buffer.write(with_member(real.stdout, answer["append"]))
    sys.exit(real.returncode)
answer = scenario if answer is None else answer
time.sleep(answer.get("sleep", 0))
sys.stdout.write(answer.get("stdout", ""))
sys.stderr.write(answer.get("stderr", ""))
sys.exit(answer.get("code", 0))
'''

# Подставное тело прогона (runner-run + runner-collect, T2): ждёт `sleep` из body.json стенда, итог
# пишет по договору §3.2 атомарно (временный каталог и rename) и снимает jobs/<id>. Спит дольше суммы
# потолков задания — останавливается на потолке с исходом «предел», как юнит с RuntimeMaxSec.
# «итог» сценария переписывает поля итог.json, «big_mb» кладёт вывод ступени такого размера,
# «как_runner» — ступени пишет run_steps настоящего runner-run (код и вывод ступени — из сценария).
FAKE_BODY = r'''#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
run_id = sys.argv[1]
root = Path(os.environ["RUNNER_STAND_ROOT"])
job = json.loads((root / "jobs" / run_id).read_text(encoding="utf-8"))
scenario = json.loads((root / "body.json").read_text(encoding="utf-8")) if (root / "body.json").exists() else {}
limit = sum(job["потолки_с"].values())
started = time.strftime("%Y-%m-%dT%H:%M:%S%z")
outcome = "готов"
if scenario.get("sleep", 0) > limit:
    time.sleep(limit)
    outcome = "предел"
else:
    time.sleep(scenario.get("sleep", 0))
temp = root / "results" / f".{run_id}.tmp"
temp.mkdir(parents=True)
steps = [] if outcome == "предел" else [
    {"имя": step["имя"], "код": 0, "секунд": 0.1, "ждал_места_с": 0, "красные": [], "выбор": []}
    for step in job["ступени"]]
real = scenario.get("как_runner")
if real and outcome == "готов":
    # Ступени пишет настоящий run_steps runner-run: форма записи — его, не догадка стенда.
    import importlib.machinery, importlib.util, tempfile
    loader = importlib.machinery.SourceFileLoader("runner_run", real["путь"])
    body = importlib.util.module_from_spec(importlib.util.spec_from_loader("runner_run", loader))
    loader.exec_module(body)
    project = Path(tempfile.mkdtemp(dir=root))
    (project / "scripts").mkdir()
    for script, name in (("pre-commit-gate.sh", "pre-commit"), ("gates.sh", "выбор")):
        spec = real["ступени"].get(name, {})
        (project / "scripts" / script).write_text(
            f"cat <<'EOF'\n{spec.get('вывод', '')}EOF\nexit {spec.get('код', 0)}\n", encoding="utf-8")
    body.run_steps(job, project, temp)
    steps = [json.loads(line) for line in (temp / "ступени.jsonl").read_text(encoding="utf-8").splitlines()]
total = {"id": run_id, "вид": job["вид"], **{key: job[key] for key in ("основа", "предмет", "база", "пакет")},
         "паспорт_sha": job["паспорт"].get("sha"), "исход": outcome, "ступени": steps,
         "пропущен_pre_commit": False, "начат": started, "кончен": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
         "машина": "стенд", "служба": {"SERVICE_RESULT": "success", "EXIT_CODE": "exited", "EXIT_STATUS": "0"}}
total.update(scenario.get("итог", {}))
(temp / "итог.json").write_text(json.dumps(total, ensure_ascii=False), encoding="utf-8")
(temp / "ступени.jsonl").write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in steps),
                                    encoding="utf-8")
if scenario.get("big_mb"):
    (temp / "вывод-выбор.log").write_bytes(os.urandom(scenario["big_mb"] * 2**20))
temp.rename(root / "results" / run_id)
(root / "jobs" / run_id).unlink()
'''

RUNNER_FILES = {p.name: p.read_bytes() for p in sorted(RUNNER_SRC.iterdir())
                if p.is_file() and not p.is_symlink()}


def expected_anchor_sha() -> str:
    """sha_якоря настоящей функцией входа: проба не держит своей копии договора."""
    loader = importlib.machinery.SourceFileLoader("runner_entry", str(RUNNER_SRC / "runner-entry"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("runner_entry", loader))
    loader.exec_module(module)
    return module.anchor_sha(RUNNER_FILES)


git = git_with(env={"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_AUTHOR_NAME": "proba", "GIT_AUTHOR_EMAIL": "p@x", "GIT_COMMITTER_NAME": "proba",
                    "GIT_COMMITTER_EMAIL": "p@x"})


class Stand:
    def __init__(self, root: Path, *, runner: str = ADDRESS, entry: bool = True,
                 known_hosts: bool = True, min_free: str = "20",
                 ssh_timeout: str = "20", package: bool = False, conf_extra: str = "",
                 runner_files: dict | None = None) -> None:
        runner_files = runner_files or RUNNER_FILES
        self.root = root
        self.tree = root / "tree"
        (self.tree / "scripts").mkdir(parents=True)
        (self.tree / "harness" / "config").mkdir(parents=True)
        shutil.copy2(MECHANISM, self.tree / "scripts" / "remote-run.py")
        shutil.copytree(LIB, self.tree / "scripts" / "lib",
                        ignore=shutil.ignore_patterns("__pycache__"))
        # Снимок судит check-secrets.sh дерева клиента, паспорт и среду — данные его runner.yaml.
        shutil.copy2(SCRIPTS / "check-secrets.sh", self.tree / "scripts" / "check-secrets.sh")
        # Красные вывода runner тень разбирает разбором очереди: она и её соседи — рядом с клиентом.
        for name in ("merge-queue.py", "select-checks.py", "gates_cache.py"):
            shutil.copy2(SCRIPTS / name, self.tree / "scripts" / name)
        for name in ("runner.yaml", "secret-sources.yaml"):
            shutil.copy2(SCRIPTS.parent / "harness" / "config" / name, self.tree / "harness" / "config" / name)
        if entry:
            (self.tree / "harness" / "runner").mkdir()
            (self.tree / "harness" / "runner" / "runner-entry").write_bytes(RUNNER_FILES["runner-entry"])
        self.home = root / "home"
        self.log = root / "log"
        self.state = root / "state"
        for d in (self.home, self.log, self.state, root / "bin"):
            d.mkdir()
        self.project = root / "project"
        (self.project / "harness" / "runner").mkdir(parents=True)
        git(self.project, "init", "-q", "-b", "master")
        for name, body in runner_files.items():
            (self.project / "harness" / "runner" / name).write_bytes(body)
        (self.project / "README").write_text("стенд\n", encoding="utf-8")
        git(self.project, "add", "-A")
        git(self.project, "commit", "-q", "-m", "стенд")
        self.package = root / ("package" if package else "нет-пакета")
        if package:
            self.package.mkdir()
            git(self.package, "init", "-q", "-b", "master")
            (self.package / "VERSION").write_text("пакет\n", encoding="utf-8")
            git(self.package, "add", "-A")
            git(self.package, "commit", "-q", "-m", "пакет")
        self.known_hosts = self.home / "runner_known_hosts"
        if known_hosts:
            self.known_hosts.write_text("stand.example ssh-ed25519 AAAA\n", encoding="utf-8")
        self.key = self.home / "runner_ed25519"
        (self.home / "install.conf").write_text(
            f'PROJECT_DIR="{self.project}"\nLOG_DIR="{self.log}"\nSTATE_DIR="{self.state}"\n',
            encoding="utf-8")
        (self.home / "harness.conf").write_text(
            f'REMOTE_RUNNER="{runner}"\nRUNNER_SSH_KEY="{self.key}"\n'
            f'RUNNER_KNOWN_HOSTS="{self.known_hosts}"\nRUNNER_SSH_TIMEOUT_SEC="{ssh_timeout}"\n'
            f'RUNNER_MIN_FREE_GB="{min_free}"\nSTARTER_DIR="{self.package}"\n{conf_extra}',
            encoding="utf-8")
        (root / "bin" / "ssh").write_text(FAKE_SSH, encoding="utf-8")
        (root / "bin" / "ssh").chmod(0o755)
        self.scenario(stdout=json.dumps(self.ready()))
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("HARNESS_", "RUNNER_")) and k != "REMOTE_RUNNER"}
        self.env.update(PATH=f"{root / 'bin'}:{os.environ.get('PATH', '/usr/bin:/bin')}",
                        HARNESS_DOOR_STAND_HOME=str(self.home), HARNESS_HOME=str(self.home),
                        LOG_DIR=str(self.log), STATE_DIR=str(self.state))

    @staticmethod
    def ready(**override) -> dict:
        # Форма ответа — договор runner-entry «готов»; случай (и) сверяет её с живым входом.
        answer = {"свободно_гб": 120.5,
                  "версии": {"git": "git version 2.43.0", "python3": "3.12.3",
                             "bash": "GNU bash, version 5.2.21(1)-release"},
                  "мест_свободно": {"всего": 6, "под_ворота": 2}, "sha_якоря": expected_anchor_sha()}
        answer.update(override)
        return answer

    def scenario(self, **fields) -> None:
        (self.root / "ssh-scenario.json").write_text(json.dumps(fields, ensure_ascii=False), encoding="utf-8")

    def run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(self.tree / "scripts" / "remote-run.py"), *args],
                              env=self.env, capture_output=True, text=True, timeout=HANG_SEC)

    def calls(self) -> list[list[str]]:
        path = self.root / "ssh-calls.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]

    def events(self) -> list[dict]:
        path = self.log / "runner.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def answer_sha(stdout: str):
    try:
        return json.loads(stdout).get("sha_якоря")
    except ValueError:
        return f"не JSON: {stdout[:80]!r}"


def fallback_reason(stand: Stand, done: subprocess.CompletedProcess) -> tuple:
    """(строка в выводе есть, причина события, код) — что видит вызывающий и журнал."""
    line = next((s for s in done.stderr.splitlines() if s.startswith("runner недоступен: ")), "")
    reasons = [e.get("data", {}).get("причина", "") for e in stand.events()
               if e.get("event") == "runner.fallback"]
    return (line.endswith(" — прогон локально"), reasons[-1] if reasons else None, done.returncode)


def with_stand(**kw):
    root = Path(tempfile.mkdtemp(prefix="remote-run-stand-"))
    return root, Stand(root, **kw)


SERVER_FILES = {**RUNNER_FILES, "runner-run": FAKE_BODY.encode()}
# Опрос — раз в секунду, потеря связи — 30 с: случаям прогона хватает, (с) и (с2) ставят свои 2 с.
POLL_CONF = 'RUNNER_POLL_SEC="1"\nRUNNER_LOST_SEC="30"\n'
GATE_STEPS = [{"имя": "pre-commit", "потолок_с": 60}, {"имя": "выбор", "имена": ["стенд"], "потолок_с": 60}]
PROBE_STEPS = [{"имя": "пробы", "команда": ["true"], "потолок_с": 60}]


def with_server(conf_extra: str = "", **kw):
    """Стенд с runner целиком: настоящие вход и runner-job, подставное тело, голые репозитории.

    Тело FAKE_BODY лежит и в коде стенда runner, и в harness/runner проекта: sha_якоря равны."""
    root, st = with_stand(min_free="0", package=True, runner_files=SERVER_FILES,
                          conf_extra=POLL_CONF + conf_extra, **kw)
    server = root / "server"
    (server / "code").mkdir(parents=True)
    (server / "conf").mkdir()
    for name, body in SERVER_FILES.items():
        (server / "code" / name).write_bytes(body)
        (server / "code" / name).chmod(0o755)
    shutil.copy2(RUNNER_CONF, server / "conf" / "runner.yaml")
    for name in ("project", "package"):
        git(root, "init", "-q", "--bare", str(server / "repo" / f"{name}.git"))
    st.server = server
    serve(st)
    # ../x из временного каталога клиента лёг бы сюда: TMPDIR — внутри корня стенда.
    (root / "tmp").mkdir()
    st.env["TMPDIR"] = str(root / "tmp")
    st.shas = {"база": git(st.project, "rev-parse", "HEAD")}
    for key in ("основа", "предмет"):
        (st.project / f"{key}.txt").write_text(f"{key}\n", encoding="utf-8")
        git(st.project, "add", f"{key}.txt")
        git(st.project, "commit", "-q", "-m", key)
        st.shas[key] = git(st.project, "rev-parse", "HEAD")
    return root, st


def serve(st: Stand, **answers) -> None:
    st.scenario(entry=str(st.server / "code" / "runner-entry"), stand_root=str(st.server), answers=answers)


def set_body(st: Stand, **scenario) -> None:
    (st.server / "body.json").write_text(json.dumps(scenario, ensure_ascii=False), encoding="utf-8")


def gates(st: Stand, steps=None) -> tuple[subprocess.CompletedProcess, Path]:
    out = Path(tempfile.mkdtemp(dir=st.root, prefix="итог-в-"))
    done = st.run("ворота", "--основа", st.shas["основа"], "--предмет", st.shas["предмет"],
                  "--база", st.shas["база"], "--ступени", json.dumps(steps or GATE_STEPS, ensure_ascii=False),
                  "--итог-в", str(out))
    return done, out


def probes(st: Stand, *keys: str) -> subprocess.CompletedProcess:
    out = Path(tempfile.mkdtemp(dir=st.root, prefix="итог-в-"))
    return st.run("пробы", "--дерево", str(st.project), "--ступени",
                  json.dumps(PROBE_STEPS, ensure_ascii=False), "--итог-в", str(out), *keys)


def verb_ids(st: Stand, verb: str) -> list[str]:
    return [c[-1].split()[1] for c in st.calls() if c and c[-1].startswith(f"{verb} ")]


def received(st: Stand, run_id: str) -> dict:
    path = st.server / "received" / f"{run_id}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def run_refs(st: Stand, repo: str, run_id: str) -> dict:
    """refs/runs/<id>/* голого репозитория стенда: последнее слово ссылки → sha."""
    lines = git(st.server / "repo" / f"{repo}.git", "for-each-ref", "--format=%(refname) %(objectname)", f"refs/runs/{run_id}/").splitlines() if run_id else []
    return {ref.rsplit("/", 1)[1]: sha for ref, sha in (line.split() for line in lines)}


def running(st: Stand) -> list[str]:
    where = st.state / "runner" / "идут"
    return sorted(os.listdir(where)) if where.is_dir() else []


def answer_json(done: subprocess.CompletedProcess) -> dict:
    try:
        return json.loads(done.stdout)
    except ValueError:
        return {}


def broken(stand: Stand, done: subprocess.CompletedProcess) -> tuple:
    line, reason, code = fallback_reason(stand, done)
    return (line, bool(reason) and reason.startswith("итог runner битый"), code)


def life(st: Stand) -> dict:
    """События начала и конца прогона в журнале runner стенда: {имя: [строки]} и порядок имён."""
    rows = st.events()
    return {"start": [e for e in rows if e.get("event") == "runner.start"],
            "end": [e for e in rows if e.get("event") == "runner.end"],
            "order": [e.get("event") for e in rows]}


def life_ids(lived: dict) -> tuple:
    """(id начала, id конца) — по одному; лишняя или пропавшая строка видна как None."""
    def one(rows: list) -> str | None:
        return rows[0].get("data", {}).get("id") if len(rows) == 1 else None
    return one(lived["start"]), one(lived["end"])


# ---- сверка тени: суд пар в этом процессе (механизм из дерева стенда, сеть подменена) ----

DAY_NS = 86400 * 10**9  # runner-job STALE_SEC: итог и ссылки прогона живут сутки
JUDGED = ("runner.shadow", "runner.flake", "runner.diverge")


class ShadowBench:
    """Механизм из дерева стенда, загруженный в этот процесс: состояние прогона и итог runner
    подменены, события копятся списком. Окружение двери стенда ставится только на время вызова:
    log_root и runner_conf читают паспорт и данные стенда, а не машины."""

    def __init__(self, st: Stand) -> None:
        self.st = st
        name = f"remote_run_bench_{id(self)}"
        loader = importlib.machinery.SourceFileLoader(name, str(st.tree / "scripts" / "remote-run.py"))
        self.body = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
        loader.exec_module(self.body)
        self.emitted: list[dict] = []
        self.states: dict[str, str] = {}
        self.summary = {"исход": "готов", "ступени": [{"имя": "выбор", "код": 0}]}

        vocabulary = self.body.events.OUTCOMES

        def emit(src, event, outcome, **kw):
            # Как настоящий писатель: исход вне словаря — потеря, строки в журнале нет.
            if outcome not in vocabulary:
                return False
            self.emitted.append({"event": event, "outcome": outcome, "data": kw.get("data") or {}})
            return True

        self.body.events = type("BenchEvents", (), {"emit": staticmethod(emit)})
        self.body.run_state = lambda d, run_id: self.states.get(run_id, "готов")
        self.body.fetch_summary = lambda d, job: self.summary
        self.door = self.body.Door(ADDRESS, str(st.key), str(st.known_hosts), st.project, st.package,
                                   st.state, {})
        self.base = git(st.project, "rev-parse", "HEAD")

    def pair(self, born_ns: int, *, entry: str = "вход-1", rules: str = "правила-1", **extra) -> Path:
        """Пара в форме start_shadow: задание (id — хвост time_ns), здешний вердикт, sha_входа."""
        run_id = f"host-1-{born_ns}"
        head = git(self.st.project, "rev-parse", "HEAD")
        job = {"id": run_id, "основа": head, "предмет": head, "база": self.base,
               "ступени": [{"имя": "выбор", "имена": ["стенд"]}], "паспорт": {"sha": "паспорт-1"}}
        pair = {"задание": job, "локально": {"код": 0, "ступень": "выбор", "красные": [], "выбор": ["стенд"]},
                "sha_входа": entry, "правила_sha": rules, **extra}
        path = self.st.state / "runner" / "тень" / f"{run_id}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(pair, ensure_ascii=False), encoding="utf-8")
        return path

    def in_stand(self, action):
        saved = dict(os.environ)
        os.environ.update({k: self.st.env[k] for k in ("HARNESS_DOOR_STAND_HOME", "HARNESS_HOME",
                                                       "LOG_DIR", "STATE_DIR")})
        try:
            return action()
        finally:
            os.environ.clear()
            os.environ.update(saved)

    def settle(self, path: Path) -> None:
        self.in_stand(lambda: self.body.settle_pair(self.door, path))

    def of(self, path: Path) -> list[dict]:
        return [e for e in self.emitted if e["data"].get("id") == path.stem]

    def count(self) -> dict | None:
        path = self.st.state / "runner" / "тень-счёт.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def paths_in(data, root: Path) -> list[Path]:
    """Строки данных события, называющие существующий файл под корнем стенда."""
    if isinstance(data, dict):
        return [p for value in data.values() for p in paths_in(value, root)]
    if isinstance(data, list):
        return [p for value in data for p in paths_in(value, root)]
    if isinstance(data, str) and data.startswith(str(root)) and Path(data).is_file():
        return [Path(data)]
    return []


def shadow_package_cases(check, roots: list[Path]) -> None:
    # (тень-пакет) пакет по порядку работы всегда грязный (sync_package пишет его, не коммитя):
    # задание берёт HEAD пакета как есть, без проверки чистоты; нет пакета — по-прежнему отказ.
    # Зелёной оставит: снимок грязного дерева пакета (take_snapshot) вместо HEAD — sha не равен HEAD.
    root, st = with_stand(package=True)
    roots.append(root)
    (st.package / "VERSION").write_text("пакет, правка\n", encoding="utf-8")
    (st.package / "чужое.txt").write_text("незакоммичено\n", encoding="utf-8")
    bench = ShadowBench(st)
    try:
        got = bench.in_stand(lambda: bench.body.package_head(bench.door))
    except bench.body.Unavailable as why:
        got = f"Unavailable: {why}"
    gone = bench.door._replace(package=root / "нет-такого")
    try:
        bench.in_stand(lambda: bench.body.package_head(gone))
        missing = "без отказа"
    except bench.body.Unavailable:
        missing = "Unavailable"
    check("(тень-пакет) грязный пакет — sha = HEAD пакета без отказа; пакета нет — Unavailable",
          (git(st.package, "rev-parse", "HEAD"), "Unavailable"), (got, missing))


def shadow_expired_cases(check, roots: list[Path], now: int) -> None:
    # (тень-истекла) «нет такого» у пары, чей id старше суток (runner-job снял её по STALE_SEC), —
    # не расхождение: итога и не могло быть. Событие «не судима», без счёта, пара снята.
    # Зелёной оставит: возраст по mtime файла пары — здесь файл свежий, старше только id;
    # контроль (тень-истекла-молодая) — «никогда не diverge на нет такого» краснеет там.
    root, st = with_stand()
    roots.append(root)
    bench = ShadowBench(st)
    old = bench.pair(now - 2 * DAY_NS)
    bench.states[old.stem] = "нет такого"
    bench.settle(old)
    rows = bench.of(old)
    check("(тень-истекла) пара старше суток, «нет такого» — одно событие skipped не из суда, без счёта, пара снята",
          ([], 1, "skipped", False, None, False),
          ([e for e in rows if e["event"] == "runner.diverge"], len(rows),
           rows[0]["outcome"] if len(rows) == 1 else None,
           len(rows) == 1 and rows[0]["event"] in JUDGED, bench.count(), old.exists()))
    root, st = with_stand()  # свой стенд: счёт контроля не зависит от исхода старой пары
    roots.append(root)
    bench = ShadowBench(st)
    young = bench.pair(now - 3600 * 10**9)
    bench.states[young.stem] = "нет такого"
    bench.settle(young)
    check("(тень-истекла-молодая) пара часового возраста, «нет такого» — по-прежнему runner.diverge и счёт",
          (["runner.diverge"], 1), ([e["event"] for e in bench.of(young)], (bench.count() or {}).get("пар")))


def shadow_old_key_cases(check, roots: list[Path], now: int) -> None:
    # (тень-старый-ключ) пара ключа (sha_входа + правила_sha), родившаяся до обнуления счёта под
    # новым ключом, судится, но ни в счёт, ни в diverge нового ключа не идёт: событие skipped с
    # меткой «старый ключ». Пара знает свой ключ сама: sha_входа и правила_sha (хеш правил паспорта).
    # Зелёной оставит: «пар 0» в данных diverge как метка — diverge старого ключа краснеет;
    # контроль (тень-ключ-текущий) — подавление diverge у всех пар краснеет там.
    root, st = with_stand()
    roots.append(root)
    bench = ShadowBench(st)
    bench.settle(bench.pair(now - 600 * 10**9, entry="вход-2"))
    stale = bench.pair(now - 3600 * 10**9, entry="вход-1")
    bench.states[stale.stem] = "нет такого"
    bench.settle(stale)
    rows = bench.of(stale)
    check("(тень-старый-ключ) пара старого ключа с расхождением — не diverge, skipped с «старый ключ», счёт цел",
          ([], True, {"пар": 1, "ключ": {"sha_входа": "вход-2", "правила_sha": "правила-1"}}, False),
          ([e for e in rows if e["event"] == "runner.diverge"],
           any(e["outcome"] == "skipped" and "старый ключ" in json.dumps(e, ensure_ascii=False) for e in rows),
           {k: (bench.count() or {}).get(k) for k in ("пар", "ключ")}, stale.exists()))
    current = bench.pair(now - 300 * 10**9, entry="вход-2")
    bench.states[current.stem] = "нет такого"
    bench.settle(current)
    check("(тень-ключ-текущий) пара текущего ключа с расхождением — runner.diverge, пар 2",
          (["runner.diverge"], 2), ([e["event"] for e in bench.of(current)], (bench.count() or {}).get("пар")))


def shadow_solo_output_cases(check, roots: list[Path], now: int) -> None:
    # (тень-соло-вывод) здешнее соло красное — его вывод доказательство расхождения: хвост stdout+stderr
    # (≤ 64 КБ) ложится файлом вне дерева соло (оно снимается), путь — в данных runner.diverge.
    # Зелёной оставит: голова вывода вместо хвоста — маркеров конца нет; файл в дереве соло —
    # оно снято, файла нет; весь вывод без предела — больше 64 КБ.
    root, st = with_stand()
    roots.append(root)
    (st.project / "scripts").mkdir()
    (st.project / "scripts" / "gates.sh").write_text(
        "echo ГОЛОВА-ВЫВОДА\nhead -c 200000 /dev/zero | tr '\\0' 'x'\necho\n"
        "echo ХВОСТ-СТДЕРР >&2\necho ХВОСТ-СТДАУТ\nexit 1\n", encoding="utf-8")
    git(st.project, "add", "scripts/gates.sh")
    git(st.project, "commit", "-q", "-m", "красный gates.sh")
    bench = ShadowBench(st)
    solo = bench.pair(now - 60 * 10**9, кандидаты={"стенд": f"host-2-{now}"})
    bench.settle(solo)
    diverged = [e for e in bench.of(solo) if e["event"] == "runner.diverge"]
    found = paths_in(diverged[0]["data"], root) if len(diverged) == 1 else []
    text = found[0].read_bytes() if len(found) == 1 else b""
    check("(тень-соло-вывод) diverge соло несёт путь к файлу хвоста здешнего вывода: оба конца есть, головы нет, ≤ 64 КБ",
          (1, 1, True, True, False, True),
          (len(diverged), len(found), "ХВОСТ-СТДАУТ".encode() in text, "ХВОСТ-СТДЕРР".encode() in text,
           "ГОЛОВА-ВЫВОДА".encode() in text, 0 < len(text) <= 64 * 1024 + 1024))


def shadow_exit_cases(check, roots: list[Path], now: int) -> None:
    # (тень-итог) критерий выхода §9.2: ≥ порога пар под текущим ключом и 0 runner.diverge в
    # последних «порог» пар. Порог — данные runner.yaml (тень.пар_для_выхода), в стенде 3.
    # Счёт хранит исход каждой пары: иначе «последние N» не вычислить.
    # Зелёной оставит: «расхождений за всё время ключа» вместо окна — шаг 4 (три чистых после
    # diverge) краснеет; порог константой в коде — стенд с порогом 3 краснеет; счёт без сброса
    # по ключу — шаг 5 краснеет.
    check("(тень-итог-данные) runner.yaml: тень.пар_для_выхода = 50 (§9.2)", 50,
          (yaml.safe_load(RUNNER_CONF.read_text(encoding="utf-8")).get("тень") or {}).get("пар_для_выхода"))
    root, st = with_stand()
    roots.append(root)
    with (st.tree / "harness" / "config" / "runner.yaml").open("a", encoding="utf-8") as fh:
        fh.write("\nтень:\n  пар_для_выхода: 3\n")
    bench = ShadowBench(st)
    key = {"sha_входа": "вход-1", "правила_sha": "правила-1"}
    born = iter(range(now - 3600 * 10**9, now, 10**9))

    def judge(outcomes: str, entry: str) -> tuple:
        for outcome in outcomes:
            path = bench.pair(next(born), entry=entry)
            if outcome == "d":
                bench.states[path.stem] = "нет такого"
            bench.settle(path)
        done = st.run("тень-итог")
        total = answer_json(done)
        return done.returncode, {k: total.get(k) for k in ("ключ", "пар", "расхождений_в_последних",
                                                           "чистая_серия", "готово", "порог")}

    def want(entry: str, pairs: int, diverged: int, clean: int, ready: bool) -> dict:
        return {"ключ": {**key, "sha_входа": entry}, "пар": pairs, "расхождений_в_последних": diverged,
                "чистая_серия": clean, "готово": ready, "порог": 3}

    steps = (("2 чистых", "oo", "вход-1", want("вход-1", 2, 0, 2, False)),
             ("+1 чистая", "o", "вход-1", want("вход-1", 3, 0, 3, True)),
             ("+1 diverge", "d", "вход-1", want("вход-1", 4, 1, 0, False)),
             ("+3 чистых", "ooo", "вход-1", want("вход-1", 7, 0, 3, True)),
             ("новый ключ", "o", "вход-2", want("вход-2", 1, 0, 1, False)))
    for number, (label, outcomes, entry, expected) in enumerate(steps, 1):
        check(f"(тень-итог-{number}) {label}: код 0, итог тени по счёту пар", (0, expected), judge(outcomes, entry))


def wait_overrun_bench(st: Stand, answers, lost: str) -> dict:
    """Ожидание итога в этом процессе: вход отвечает по часам answers(прошло_с), отмена и тревога
    копятся списком, потолок ожидания HARNESS_RUNNER_WAIT_SEC=2."""
    bench = ShadowBench(st)
    started = time.monotonic()
    bench.body.run_state = lambda d, run_id: answers(time.monotonic() - started)
    cancels: list[str] = []
    alerts: list[tuple] = []
    bench.body.cancel = lambda d, run_id: cancels.append(run_id)
    bench.body.alert = lambda *args: alerts.append(args)
    ticking = bench.door._replace(values={"RUNNER_POLL_SEC": "1", "RUNNER_LOST_SEC": lost})
    outcome: list[str] = []

    def wait() -> None:
        try:
            bench.body.wait_for_result(ticking, "host-1-1")
            outcome.append("итог")
        except bench.body.Unavailable as why:
            outcome.append(f"Unavailable: {why}")

    saved = os.environ.get("HARNESS_RUNNER_WAIT_SEC")
    os.environ["HARNESS_RUNNER_WAIT_SEC"] = "2"
    try:
        waiter = threading.Thread(target=wait, daemon=True)
        waiter.start()
        waiter.join(30)
    finally:
        if saved is None:
            os.environ.pop("HARNESS_RUNNER_WAIT_SEC", None)
        else:
            os.environ["HARNESS_RUNNER_WAIT_SEC"] = saved
    overruns = [e for e in bench.emitted if e["event"] == "runner.overrun"]
    return {"alive": waiter.is_alive(), "outcome": outcome, "cancels": cancels, "alerts": alerts,
            "overruns": overruns}


def wait_ceiling_cases(check, roots: list[Path]) -> None:
    # (тень-ждать-потолок) Слово владельца 15.12: превышение срока — сигнал, не обрыв. Вход отвечает
    # «идёт» дольше HARNESS_RUNNER_WAIT_SEC — итог дождан, отмены нет; за потолком одна строка
    # runner.overrun (id, секунды) и одна тревога. Раньше этот случай ждал обратного (Unavailable):
    # 16.12 так выброшены 2 ч пачки очереди слияния, честно шедшей на занятом runner.
    # Зелёной оставит: ничего из «снимает по сроку» — отмена и исход видны; строка на каждом опросе
    # за потолком — счёт строк и тревог ровно 1.
    root, st = with_stand()
    roots.append(root)
    seen = wait_overrun_bench(st, lambda passed: "идёт" if passed < 5 else "готов", lost="300")
    data = seen["overruns"][0]["data"] if len(seen["overruns"]) == 1 else {}
    check("(тень-ждать-потолок) «идёт» 5 с при HARNESS_RUNNER_WAIT_SEC=2 — итог принят, отмены нет, "
          "одна строка runner.overrun с id и секундами ≥ 2, одна тревога",
          (False, ["итог"], [], 1, "host-1-1", True, 1),
          (seen["alive"], seen["outcome"], seen["cancels"], len(seen["overruns"]), data.get("id"),
           isinstance(data.get("секунд"), (int, float)) and data.get("секунд") >= 2, len(seen["alerts"])))
    # (тень-ждать-потеря) за потолком потеря связи по-прежнему обрыв: «идёт» 3 с, затем опрос молчит
    # дольше RUNNER_LOST_SEC=2 — отмена того id и Unavailable «связь потеряна на прогоне».
    # Зелёной оставит: ничего из «после превышения ждёт вечно» — поток жив, исхода нет.
    root, st = with_stand()
    roots.append(root)
    seen = wait_overrun_bench(st, lambda passed: "идёт" if passed < 3 else None, lost="2")
    check("(тень-ждать-потеря) за потолком опрос молчит дольше RUNNER_LOST_SEC — отмена <id>, «связь потеряна»",
          (False, ["Unavailable: связь потеряна на прогоне"], ["host-1-1"]),
          (seen["alive"], seen["outcome"], seen["cancels"]))


def shadow_cases(check, roots: list[Path]) -> None:
    now = time.time_ns()
    shadow_package_cases(check, roots)
    shadow_expired_cases(check, roots, now)
    shadow_old_key_cases(check, roots, now)
    shadow_solo_output_cases(check, roots, now)
    shadow_exit_cases(check, roots, now)
    wait_ceiling_cases(check, roots)


def train_place_cases(check, roots: list[Path]) -> None:
    """(поезд, предел) проб помощников на runner не больше предела: рядом с воротами или ходом поезда — один,
    без них — другой; ворота и типовая не судятся."""
    root, st = with_server(conf_extra='RUNNER_WAIT_SEC="2"\n')
    roots.append(root)
    where = st.state / "runner" / "идут"
    where.mkdir(parents=True)
    limits = yaml.safe_load(RUNNER_CONF.read_text(encoding="utf-8"))["пробы_разом"]
    limit, quiet = limits["рядом_с_воротами"], limits["без_ворот"]
    alive = os.getpid()
    dead = subprocess.Popen(["true"])
    dead.wait()

    def occupy(*rows: tuple) -> None:
        for path in where.iterdir():
            path.unlink()
        for number, (pid, text) in enumerate(rows):
            (where / f"стенд-{pid}-{number}").write_text(text, encoding="utf-8")

    def outcome(done: subprocess.CompletedProcess) -> tuple:
        return done.returncode, "нет места" in done.stderr

    def advice(done: subprocess.CompletedProcess) -> tuple:
        return "локально" in done.stderr, "повтори" in done.stderr and "train.day" in done.stderr

    source = (SCRIPTS / "release-train.py").read_text(encoding="utf-8")
    day_lock = re.search(r'^DAY_LOCK = "(.+)"$', source, re.M).group(1)
    full = [(alive, "проба")] * limit
    occupy(*[(alive, "проба")] * (quiet - 1))
    check("(предел-место) ворот нет, проб на одну меньше предела — идёт", (0, False), outcome(probes(st)))
    occupy(*[(alive, "проба")] * (quiet - 1), (alive, "фон"))
    check("(предел-фон) фоновые ворота мест пробам не убавляют", (0, False), outcome(probes(st)))
    occupy(*[(alive, "проба")] * quiet)
    sent = len(verb_ids(st, "прогнать"))
    refused = probes(st)
    check("(предел-без-ворот) ворот нет, проб предел — код 10 «нет места», на runner не ушло",
          (10, True, 0), (*outcome(refused), len(verb_ids(st, "прогнать")) - sent))
    check("(предел-совет) хода нет — отказ зовёт гнать локально", (True, False), advice(refused))
    occupy(*full, (alive, "ворота"))
    refused = probes(st)
    check("(предел-ворота) идут ворота без поезда — предел как при ходе, совет — гнать локально",
          ((10, True), (True, False)), (outcome(refused), advice(refused)))
    occupy(*full)
    set_body(st, sleep=100)
    judge = subprocess.Popen(
        [sys.executable, str(st.tree / "scripts" / "remote-run.py"), "ворота", "--основа", st.shas["основа"],
         "--предмет", st.shas["предмет"], "--база", st.shas["база"], "--ступени",
         json.dumps(GATE_STEPS, ensure_ascii=False), "--итог-в", str(root / "итог-ворот")],
        env=st.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + HANG_SEC
    while len(running(st)) == limit and judge.poll() is None and time.monotonic() < deadline:
        time.sleep(0.2)
    check("(предел-клиент) метку «ворота» пишет сам клиент ворот — рядом с ним действует их предел",
          (10, True), outcome(probes(st)))
    judge.terminate()
    judge.wait(HANG_SEC)
    occupy()
    quiet_judge = subprocess.Popen([*judge.args, "--фоном"], env=st.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + HANG_SEC
    while not (marks := {path.read_text(encoding="utf-8") for path in where.iterdir()} - {""}) \
            and quiet_judge.poll() is None and time.monotonic() < deadline:
        time.sleep(0.2)
    check("(предел-фон-клиент) метку «фон» пишет сам клиент", {"фон"}, marks)
    quiet_judge.terminate()
    quiet_judge.wait(HANG_SEC)
    set_body(st)
    occupy(*full, (dead.pid, "ворота"))
    serve(st, отменить={"code": 255})  # иначе сироту снял бы этот же запуск до счёта
    check("(предел-мёртвые) клиент ворот умер — предел обычный", (0, False), outcome(probes(st)))
    serve(st)

    with open(st.log / day_lock, "a", encoding="utf-8") as day:
        fcntl.flock(day, fcntl.LOCK_EX)
        occupy(*full)
        sent = len(verb_ids(st, "прогнать"))
        refused = probes(st)
        check("(поезд-предел) ход идёт, проб в работе предел — код 10 «нет места», на runner не ушло",
              (10, True, 0), (*outcome(refused), len(verb_ids(st, "прогнать")) - sent))
        check("(поезд-совет) отказ не зовёт гнать локально, а называет, когда повторить",
              (False, True), advice(refused))
        occupy(*[(alive, "")] * limit)
        check("(поезд-старый) пустая метка клиента прежней версии — тоже проба", (10, True), outcome(probes(st)))
        occupy(*full)
        check("(поезд-ворота) ворота при полном пределе идут", (0, False), outcome(gates(st)[0]))
        occupy(*full[1:], *[(alive, "ворота")] * 3)
        check("(поезд-место) ворота в счёт проб не идут — место есть", (0, False), outcome(probes(st)))
        occupy(*full[1:], (dead.pid, "проба"))
        # Сирота остаётся в «идут»: «отменить» не ответило, иначе её снял бы этот же запуск до счёта.
        serve(st, отменить={"code": 255})
        check("(поезд-сирота) клиент умер — в счёт не идёт", (0, False), outcome(probes(st)))


def probe_place_cases(check, roots: list[Path]) -> None:
    """(место) счёт проб и ожидание места — в этом процессе: порядок задан стендом, а не везением."""
    root, st = with_stand()
    roots.append(root)
    bench = ShadowBench(st)
    client = bench.body
    where = st.state / "runner" / "идут"
    where.mkdir(parents=True)
    limit = client.runner_conf()["пробы_разом"]["рядом_с_воротами"]
    alive = os.getpid()
    client.train_running = lambda d: True
    count = client.running_jobs

    def fill(taken: int) -> None:
        for path in where.iterdir():
            path.unlink()
        for number in range(taken):
            (where / f"стенд-{alive}-{number}").write_text("проба", encoding="utf-8")

    def take(d, run_id: str, results: list) -> None:
        try:
            client.take_probe_place(d, run_id)
            results.append("место")
        except client.Unavailable:
            results.append("отказ")

    # Счёт длится полсекунды: без замка обе пробы сосчитают до того, как первая запишет себя.
    def slow_count(d) -> tuple[int, int]:
        seen = count(d)
        time.sleep(0.5)
        return seen

    fill(limit - 1)
    client.running_jobs = slow_count
    results: list[str] = []
    no_wait = bench.door._replace(values={"RUNNER_WAIT_SEC": "0"})
    pair = [threading.Thread(target=take, args=(no_wait, f"стенд-{alive}-10{n}", results)) for n in range(2)]
    for thread in pair:
        thread.start()
    for thread in pair:
        thread.join(30)
    check("(место-разом) две пробы на одно место — прошла одна", (["место", "отказ"], limit),
          (sorted(results), len(list(where.iterdir()))))

    # Соседняя проба кончилась сразу после первого счёта: место находит второй.
    def freeing_count(d) -> tuple[int, int]:
        seen = count(d)
        (where / f"стенд-{alive}-0").unlink(missing_ok=True)
        return seen

    fill(limit)
    client.running_jobs = freeing_count
    results = []
    take(bench.door._replace(values={"RUNNER_WAIT_SEC": "20", "RUNNER_POLL_SEC": "1"}), f"стенд-{alive}-200", results)
    check("(место-ожидание) место освободилось за время ожидания — проба идёт", ["место"], results)

    # Сосед умер, пока проба ждёт: его задание на runner ещё идёт, и снять его должна ждущая.
    client.running_jobs = count
    neighbour = subprocess.Popen(["sleep", "300"])
    fill(limit - 1)
    left = f"стенд-{neighbour.pid}-300"
    (where / left).write_text("проба", encoding="utf-8")
    cancelled: list[str] = []

    def record_cancel(d, run_id: str) -> None:
        cancelled.append(run_id)
        (where / run_id).unlink()

    client.cancel = record_cancel
    results = []
    waiting = bench.door._replace(values={"RUNNER_WAIT_SEC": "60", "RUNNER_POLL_SEC": "1"})
    thread = threading.Thread(target=take, args=(waiting, f"стенд-{alive}-301", results))
    thread.start()
    time.sleep(0.5)
    neighbour.kill()
    neighbour.wait()
    thread.join(90)
    check("(место-сирота) сосед умер за время ожидания — его задание снято, проба идёт", (["место"], [left]),
          (results, cancelled))


def line_cases(check, roots: list[Path]) -> None:
    """(очередь) порядок ждущих места на runner, метка ворот до отправки, ожидание в журнале."""
    root, st = with_stand()
    roots.append(root)
    bench = ShadowBench(st)
    client = bench.body
    going, line = st.state / "runner" / "идут", st.state / "runner" / "очередь"
    going.mkdir(parents=True)
    line.mkdir()
    client.train_running = lambda d: False
    limit = client.runner_conf()["пробы_разом"]["без_ворот"]
    alive, now = os.getpid(), time.time_ns()
    dead = subprocess.Popen(["true"])
    dead.wait()

    def ask(taken: int, *line_rows: tuple, **place) -> str:
        """Спросить место без ожидания при taken занятых и ждущих line_rows: (ранг, старше на с, pid, молчит с)."""
        for path in [*going.iterdir(), *line.iterdir()]:
            path.unlink()
        for number in range(taken):
            (going / f"стенд-{alive}-{number}").write_text("проба", encoding="utf-8")
        for rank, older, pid, silent in line_rows:
            path = line / f"{rank}-{now - older * 10**9}-{pid}"
            path.touch()
            os.utime(path, (time.time() - silent,) * 2)
        try:
            client.take_probe_place(bench.door, f"стенд-{alive}-900", client.Place(wait=0, came=now, pid=alive, **place))
            return "место"
        except client.PlaceBusy:
            return "занято"

    check("(очередь-порядок) место одно, раньше пришёл другой — оно его", "занято", ask(limit - 1, (1, 60, alive, 0)))
    check("(очередь-ждёт) спросивший без ожидания остался в очереди своим временем", [f"1-{now}-{alive}"],
          [path.name for path in line.iterdir() if path.name.startswith(f"1-{now}-")])
    check("(очередь-двоим) мест хватает и ему, и мне — беру", "место", ask(limit - 2, (1, 60, alive, 0)))
    check("(очередь-взял) взявший место из очереди вышел", [],
          [path.name for path in line.iterdir() if path.name.startswith(f"1-{now}-")])
    check("(очередь-младший) пришедший позже не держит", "место", ask(limit - 1, (1, -60, alive, 0)))
    check("(очередь-мёртвый) умерший ждущий не держит, его билет убран", ("место", []),
          (ask(limit - 1, (1, 60, dead.pid, 0)), list(line.iterdir())))
    check("(очередь-молчит) ждущий, который давно не спрашивал, не держит", "место",
          ask(limit - 1, (1, 60, alive, 600)))
    check("(очередь-вне) первоочередная берёт место раньше пришедших до неё", "место",
          ask(limit - 1, (1, 60, alive, 0), first="выпуск стоит"))
    check("(очередь-вне-двое) из двух первоочередных раньше та, что пришла первой", "занято",
          ask(limit - 1, (0, 60, alive, 0), first="выпуск стоит"))
    check("(очередь-вне-предел) первоочередная предела не обходит", "занято", ask(limit, first="выпуск стоит"))

    for path in [*going.iterdir(), *line.iterdir()]:
        path.unlink()
    bench.emitted.clear()
    for name in ("заметка", "1-не_число-5", "1-5"):
        (line / name).touch()
    try:
        client.take_probe_place(bench.door, f"стенд-{alive}-901", client.Place(wait=0))
        outcome = "место"
    except Exception as why:  # любая ошибка здесь — падение клиента
        outcome = type(why).__name__
    check("(очередь-посторонний) чужой и битый файл не роняет клиента, цел и назван в журнале",
          ("место", ["1-5", "1-не_число-5", "заметка"], [("skipped", ["1-5", "1-не_число-5", "заметка"])]),
          (outcome, sorted(path.name for path in line.iterdir()),
           [(row["outcome"], row["data"].get("файлы")) for row in bench.emitted if row["event"] == "runner.line-alien"]))

    seen: list[list] = []

    def stopped_send(*_args):
        seen.append([path.read_text(encoding="utf-8") for path in going.iterdir()])
        raise client.Unavailable("стенд: дальше не идём")

    ask(0)
    for path in going.iterdir():
        path.unlink()
    client.send_versions = stopped_send
    client.require_commits = lambda *_args: None
    client.package_head = lambda *_args: "п"
    try:
        client.submit_job(bench.door, client.Request("ворота", None, "о", "п", "б", [], None))
    except client.Unavailable:
        pass
    check("(очередь-ворота) ворота видны пробам до отправки версий, сорванная отправка метку снимает",
          ([["ворота"]], []), (seen, list(going.iterdir())))

    root, st = with_server(conf_extra='RUNNER_WAIT_SEC="2"\n')
    roots.append(root)
    out = root / "итог-вне"
    st.run("пробы", "--дерево", str(st.project), "--ступени", json.dumps(PROBE_STEPS, ensure_ascii=False),
           "--итог-в", str(out), "--вне-очереди", "выпуск стоит")
    gates(st)
    where = st.state / "runner" / "идут"
    for number in range(8):
        (where / f"стенд-{alive}-{number}").write_text("проба", encoding="utf-8")
    probes(st)
    rows = [(row["outcome"], row["data"].get("кто"), row["data"].get("вне_очереди"),
             isinstance(row["data"].get("ждал_с"), (int, float)))
            for row in st.events() if row["event"] == "runner.place"]
    check("(очередь-журнал) ожидание пробы, ворот и отказа — по строке, причина вне очереди названа",
          [("ok", "проба", "выпуск стоит", True), ("ok", "ворота", "", True), ("skipped", "проба", "", True)], rows)
    empty = st.run("пробы", "--дерево", str(st.project), "--ступени", "[]", "--итог-в", str(out), "--вне-очереди", " ")
    check("(очередь-причина) вне очереди без причины — отказ вызову", (2, True),
          (empty.returncode, "причин" in empty.stderr))


def pool_cases(check, roots: list[Path]) -> None:
    """(пул) договор с heavy-slot.sh: место без ожидания, знак места, снятие задания по сигналу."""
    root, st = with_server()
    roots.append(root)
    where = st.state / "runner" / "идут"
    where.mkdir(parents=True)
    mark = root / "знак"
    command = [sys.executable, str(st.tree / "scripts" / "remote-run.py"), "пробы", "--дерево", str(st.project),
               "--ступени", json.dumps(PROBE_STEPS, ensure_ascii=False), "--ждать-места", "0", "--знак-места", str(mark)]

    def start(name: str) -> subprocess.Popen:
        return subprocess.Popen([*command, "--итог-в", str(root / name)], env=st.env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                                preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_IGN))  # как под nohup

    others = [where / f"стенд-{os.getpid()}-{number}" for number in range(8)]
    for path in others:
        path.write_text("проба", encoding="utf-8")
    refused = start("итог-занято")
    said = refused.communicate(timeout=HANG_SEC)[1]
    check("(пул-занято) места нет — код 12 молча, без ssh, события и знака", (12, "", [], [], False),
          (refused.returncode, said, st.calls(), st.events(), mark.exists()))
    for path in others:
        path.unlink()

    set_body(st, sleep=100)
    client = start("итог-сигнал")
    deadline = time.monotonic() + HANG_SEC
    jobs = st.server / "jobs"
    while not (jobs.is_dir() and any(jobs.iterdir())) and client.poll() is None and time.monotonic() < deadline:
        time.sleep(0.2)
    begun = mark.read_text(encoding="utf-8") if mark.exists() else None
    waits = [json.loads(path.read_text(encoding="utf-8")).get("ждать_места_с") for path in jobs.iterdir()]
    check("(пул-срок) не ждать места — про предел проб, а на постановку остаётся срок паспорта", [120], waits)
    client.send_signal(signal.SIGHUP)
    time.sleep(2)
    check("(пул-nohup) закрытый терминал под nohup прогона не снимает", None, client.poll())
    client.send_signal(signal.SIGTERM)
    client.communicate(timeout=HANG_SEC)
    sent = verb_ids(st, "прогнать")
    check("(пул-сигнал) TERM — задание снято там и здесь, код 143", ("место", 143, sent, [], True),
          (begun, client.returncode, verb_ids(st, "отменить"), running(st), bool(sent)))


def waiting_orphan_cases(check, roots: list[Path]) -> None:
    """(сирота) клиент убит, а его задание ещё ждёт места runner: «стоп» не находит юнита, но прогон жив."""
    root, st = with_server(conf_extra='RUNNER_WAIT_SEC="120"\n')
    roots.append(root)
    set_body(st, sleep=100)  # дольше ожидания until: само не кончится
    places = yaml.safe_load(RUNNER_CONF.read_text(encoding="utf-8"))["места"]["всего"]
    for name in ("jobs", "slots"):
        (st.server / name).mkdir(exist_ok=True)
    # Эпоха в id — нынешняя: задание старше суток без юнита снимает уборка runner-job.
    others = [f"other-1-{time.time_ns() + number}" for number in range(places)]
    for number, name in enumerate(others, 1):
        (st.server / "jobs" / name).write_text("{}", encoding="utf-8")
        (st.server / "slots" / f"s{number}").write_text(f"{name}\n", encoding="utf-8")

    def until(ready) -> bool:
        deadline = time.monotonic() + 60
        while not ready() and time.monotonic() < deadline:
            time.sleep(0.2)
        return bool(ready())

    def mine() -> list[str]:
        return [p.name for p in (st.server / "jobs").iterdir() if p.name not in others and p.name[0] != "."]

    client = subprocess.Popen(
        [sys.executable, str(st.tree / "scripts" / "remote-run.py"), "ворота", "--основа", st.shas["основа"],
         "--предмет", st.shas["предмет"], "--база", st.shas["база"], "--ступени",
         json.dumps(GATE_STEPS, ensure_ascii=False), "--итог-в", str(root / "итог-убитого")],
        env=st.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    placed = until(mine)
    client.kill()
    client.wait()
    run_ids = mine()
    first = st.run("сироты")
    check("(сирота-ждёт) прогон ждёт места — метка осталась, код 3 «ещё есть»", (True, 3, run_ids),
          (placed, first.returncode, running(st)))
    (st.server / "jobs" / others[-1]).unlink()
    started = until(lambda: any(len(p.read_text(encoding="utf-8").split()) > 1
                                for p in (st.server / "slots").glob("s*")))
    second = st.run("сироты")
    check("(сирота-снята) прогон взял место — вторая уборка сняла его и метку, код 0", (True, 0, []),
          (started, second.returncode, running(st)))
    check("(сирота-тело) тело на runner остановлено", True, until(lambda: not mine()))


def secret_cases(check, roots: list) -> None:
    """Мимо снимка едут доводы и среда, а путь каталога секретов снимок не судит."""
    root, st = with_server()
    roots.append(root)
    token = "api" + "_key=" + "Zx81qLm" + "42pR9"
    comment = root / ".heavy-slot-command.sh"
    comment.write_text("# /home/user/" + "secrets/имя\n", encoding="utf-8")
    step = [{**PROBE_STEPS[0], "команда": [*PROBE_STEPS[0]["команда"], token]}]
    for name, keys, env in (("токен в доводе", ("--ступени", json.dumps(step, ensure_ascii=False)), {}),
                            ("токен в среде", (), {"HARNESS_ZZ": token}),
                            ("каталог секретов в комментарии", ("--вложить", str(comment)), {})):
        st.env.update(env)
        done = probes(st, *keys)
        _, reason, code = fallback_reason(st, done)
        for key in env:
            del st.env[key]
        check(f"(секрет) {name}: прогона и отправки нет, значение не названо", (True, 10, [], False, False),
              ("секрет" in (reason or ""), code, verb_ids(st, "прогнать"),
               any(c and c[-1].startswith("git-receive-pack") for c in st.calls()), "Zx81" in done.stderr))


def seconds_cases(check, roots: list) -> None:
    """Секунды прошлых ходов второго сервера едут с заданием: у коробки журнал секунд пуст."""
    root, st = with_server()
    roots.append(root)
    steps = [GATE_STEPS[0], {**GATE_STEPS[1], "имена": ["стенд", "долгая 1/2", "новая", "целая"]}]
    gates(st, steps)
    before = received(st, (verb_ids(st, "прогнать") or [""])[-1])
    check("(секунды) журнала секунд нет — задание без них", (True, False),
          (bool(before), "HARNESS_GATES_SECONDS" in before.get("среда", {})))
    (st.log / "runner").mkdir(exist_ok=True)
    rows = [{"event": "gate.check", "data": {"name": name, "secs": secs, **extra}}
            for name, secs, extra in (("стенд", 7, {}), ("долгая 1/2", 600.5, {}), ("стенд", 900, {"solo": True}), ("целая 2/3", 40, {}),
                                      ("чужая", 50, {}))]
    (st.log / "runner" / "gates-timing.jsonl").write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    done, _ = gates(st, steps)
    after = received(st, (verb_ids(st, "прогнать") or [""])[-1])
    check("(секунды) в среде задания — секунды выбранных проверок, без соло и чужих; прогон принят",
          (0, "стенд=7.000|долгая 1/2=600.500|целая 2/3=40.000"),
          (done.returncode, after.get("среда", {}).get("HARNESS_GATES_SECONDS")))
    check("(секунды) паспорт_sha от них не зависит: счёт пар тени не обнуляется", True,
          bool(before) and before["паспорт"]["sha"] == after.get("паспорт", {}).get("sha"))


def main() -> int:
    cases = Cases()
    check = cases.check
    roots: list[Path] = []
    alone = {"pool_cases": pool_cases, "line_cases": line_cases, "probe_place_cases": probe_place_cases,
             "train_place_cases": train_place_cases,
             "secret_cases": secret_cases, "seconds_cases": seconds_cases}.get("".join(sys.argv[1:2]))
    if alone:
        try:
            alone(check, roots)
        finally:
            for root in roots:
                shutil.rmtree(root, ignore_errors=True)
        return 1 if cases.failures else 0
    try:
        # (а) дверь закрыта пустым REMOTE_RUNNER: ни одного ssh, вывод пуст, событий 0 — и runner.start/
        # runner.end тоже: дверь закрыта раньше run.
        root, st = with_stand(runner="")
        roots.append(root)
        done = st.run("готов")
        check("(а) REMOTE_RUNNER пуст — ssh не звался, вывод пуст",
              ([], "", "", []), (st.calls(), done.stdout, done.stderr, st.events()))

        # (б) окружение называет чужой паспорт и чужой адрес — дверь берёт адрес паспорта стенда.
        root, st = with_stand()
        roots.append(root)
        evil = root / "evil"
        evil.mkdir()
        (evil / "harness.conf").write_text(f'REMOTE_RUNNER="{FOREIGN}"\nRUNNER_KNOWN_HOSTS=""\n',
                                           encoding="utf-8")
        (evil / "install.conf").write_text(f'PROJECT_DIR="{evil}"\n', encoding="utf-8")
        st.env.update(HARNESS_HOME=str(evil), HARNESS_CONF=str(evil / "harness.conf"),
                      HARNESS_INSTALL_CONF=str(evil / "install.conf"), REMOTE_RUNNER=FOREIGN,
                      RUNNER_KNOWN_HOSTS="", RUNNER_SSH_KEY=str(evil / "key"))
        done = st.run("готов")
        calls = st.calls()
        check("(б) HARNESS_HOME со своим REMOTE_RUNNER — ssh на адрес паспорта стенда-двери",
              (True, True, False, 0),
              (bool(calls), all(ADDRESS in c for c in calls),
               any(FOREIGN in " ".join(c) for c in calls), done.returncode))
        argv = calls[0] if calls else []

        def option(name: str) -> str:
            pairs = [argv[i + 1] for i in range(len(argv) - 1) if argv[i] == "-o"]
            return next((p.split("=", 1)[1] for p in pairs if p.split("=", 1)[0] == name), "")

        check("(б) ssh: ключ хоста закреплён, чужой конфиг и агент ssh не участвуют",
              ("yes", str(st.known_hosts), "yes", True, True, "auto",
               str(st.state / "runner" / "cm" / "%C")),
              (option("StrictHostKeyChecking"), option("UserKnownHostsFile"), option("IdentitiesOnly"),
               "-F" in argv and argv[argv.index("-F") + 1] == "/dev/null",
               "-i" in argv and argv[argv.index("-i") + 1] == str(st.key),
               option("ControlMaster"), option("ControlPath")))
        check("(б) готов: ответ runner — JSON в выводе, событий падения нет",
              (expected_anchor_sha(), []),
              (answer_sha(done.stdout),
               [e for e in st.events() if e.get("event") == "runner.fallback"]))
        cm = st.state / "runner" / "cm"
        check("(б) каталог сокетов ssh — права 700", "0o700",
              oct(cm.stat().st_mode & 0o777) if cm.is_dir() else "нет каталога")

        # (в) ssh код 255 — строка в выводе и событие в журнале runner стенда.
        root, st = with_stand()
        roots.append(root)
        st.scenario(code=255, stderr="ssh: connect to host stand.example port 22: Connection refused\n")
        done = st.run("готов")
        line, reason, code = fallback_reason(st, done)
        check("(в) ssh код 255 — «runner недоступен: …» в выводе и runner.fallback в журнале",
              (True, True, 10), (line, bool(reason) and "255" in reason, code))

        # (г) чужой sha_якоря — «вход устарел».
        root, st = with_stand()
        roots.append(root)
        st.scenario(stdout=json.dumps(st.ready(sha_якоря="0" * 64)))
        line, reason, code = fallback_reason(st, st.run("готов"))
        check("(г) готов с чужим sha_якоря — причина «вход устарел»",
              (True, True, 10), (line, bool(reason) and reason.startswith("вход устарел"), code))

        # (г2) входа рядом с клиентом нет — сравнить не с чем: недоступен, ssh не звался.
        root, st = with_stand(entry=False)
        roots.append(root)
        line, reason, code = fallback_reason(st, st.run("готов"))
        check("(г2) нет harness/runner/runner-entry — «вход не найден», ssh не звался",
              (True, True, 10, []),
              (line, bool(reason) and reason.startswith("вход не найден"), code, st.calls()))

        # (д) свободно меньше RUNNER_MIN_FREE_GB.
        root, st = with_stand()
        roots.append(root)
        st.scenario(stdout=json.dumps(st.ready(свободно_гб=5)))
        line, reason, code = fallback_reason(st, st.run("готов"))
        check("(д) свободно 5 ГБ < RUNNER_MIN_FREE_GB 20 — недоступен",
              (True, True, 10), (line, bool(reason) and reason.startswith("свободно"), code))

        # (д2) нет git на runner — недоступен.
        root, st = with_stand()
        roots.append(root)
        st.scenario(stdout=json.dumps(st.ready(версии={"git": "", "python3": "3.12.3", "bash": "5.2"})))
        line, reason, code = fallback_reason(st, st.run("готов"))
        check("(д2) на runner нет git — недоступен", (True, "нет git", 10), (line, reason, code))

        # (е) url.X.insteadOf в конфиге проекта стенда — отказ до ssh.
        root, st = with_stand()
        roots.append(root)
        git(st.project, "config", "--local", "url.ssh://evil.example/.insteadOf", "ssh://runner@stand.example/")
        line, reason, code = fallback_reason(st, st.run("готов"))
        check("(е) url.X.insteadOf в .git/config стенда — отказ, ssh не звался",
              (True, True, 10, []),
              (line, bool(reason) and "url." in reason, code, st.calls()))

        # (ж) файла known_hosts нет — дверь закрыта.
        root, st = with_stand(known_hosts=False)
        roots.append(root)
        done = st.run("готов")
        check("(ж) нет файла known_hosts — дверь закрыта, ssh не звался",
              ([], 10), (st.calls(), done.returncode))

        # (з) ssh молчит дольше RUNNER_SSH_TIMEOUT_SEC — недоступен, а не висит.
        # Короткий предел — только здесь: остальным случаям 2 с под нагрузкой не хватает на настоящий вход.
        root, st = with_stand(ssh_timeout="2")
        roots.append(root)
        st.scenario(sleep=5, stdout=json.dumps(st.ready()))
        line, reason, code = fallback_reason(st, st.run("готов"))
        check("(з) ssh молчит дольше предела — «не ответил»", (True, True, 10),
              (line, bool(reason) and "не ответил" in reason, code))

        # (и) отвечает НАСТОЯЩИЙ вход runner (стендовая дверь): ключи его ответа клиент понимает.
        # Поломка, которую ловит: клиент и вход назвали поля «готов» по-разному — каждый зелёный
        # на своей копии формы, а живой runner всегда «недоступен».
        # Порог выше нуля: при нуле ответ без «свободно_гб» читался бы как 0 и проходил.
        root, st = with_stand(min_free="0.001")
        roots.append(root)
        server = root / "server"
        (server / "code").mkdir(parents=True)
        (server / "conf").mkdir()
        for name, body in RUNNER_FILES.items():
            (server / "code" / name).write_bytes(body)
        shutil.copy2(RUNNER_CONF, server / "conf" / "runner.yaml")
        st.scenario(entry=str(server / "code" / "runner-entry"), stand_root=str(server))
        done = st.run("готов")
        check("(и) ответ настоящего входа «готов» принят: код 0, sha_якоря совпал, падений нет",
              (0, expected_anchor_sha(), []),
              (done.returncode, answer_sha(done.stdout),
               [e.get("data") for e in st.events() if e.get("event") == "runner.fallback"]))

        # (и2) ответ «готов» без «свободно_гб» или с нечислом — недоступен, а не «свободно 0».
        # Порог 0 нарочно: отсутствие ключа обязано отказать само, а не через сравнение с порогом.
        for label, answer in (("нет ключа", {k: v for k, v in Stand.ready().items()
                                             if k != "свободно_гб"}),
                              ("нечисло", Stand.ready(свободно_гб="много"))):
            root, st = with_stand(min_free="0")
            roots.append(root)
            st.scenario(stdout=json.dumps(answer, ensure_ascii=False))
            line, reason, code = fallback_reason(st, st.run("готов"))
            check(f"(и2) «свободно_гб»: {label} — недоступен, причина названа, код 10",
                  (True, True, 10), (line, bool(reason) and "свободно_гб" in reason, code))

        # (и3) ответ — JSON, но не объект: падение на локальный, а не трассировка с кодом 1.
        for label, body in (("список", "[]"), ("строка", '"готов"')):
            root, st = with_stand()
            roots.append(root)
            st.scenario(stdout=body)
            done = st.run("готов")
            line, reason, code = fallback_reason(st, done)
            check(f"(и3) ответ «готов» — {label} — недоступен, код 10, без трассировки",
                  (True, True, 10, False),
                  (line, bool(reason), code, "Traceback" in done.stderr))

        # (к-ссылки) в harness/runner/ master есть подкаталог и символьная ссылка: хеш клиента
        # берёт только обычные файлы верхнего уровня — как entry_sha_dir на runner.
        root, st = with_stand()
        roots.append(root)
        (st.project / "harness" / "runner" / "sub").mkdir()
        (st.project / "harness" / "runner" / "sub" / "x").write_text("вложенный\n", encoding="utf-8")
        (st.project / "harness" / "runner" / "link").symlink_to("runner-entry")
        git(st.project, "add", "-A")
        git(st.project, "commit", "-q", "-m", "подкаталог и ссылка")
        done = st.run("готов")
        check("(к-ссылки) подкаталог и ссылка в harness/runner/ — sha_якоря как у входа, код 0",
              (0, []), (done.returncode,
                        [e.get("data") for e in st.events() if e.get("event") == "runner.fallback"]))
        # ---- T4: прогон целиком (вход и runner-job настоящие, тело — FAKE_BODY) ----

        # (к) ворота: три sha проекта и HEAD пакета уезжают push на refs/runs/<id>/*, итог читается.
        # Зелёной оставит: ничего из «push не туда» — ссылка не на месте краснеет; клиент, что не
        # снимает идут/<id> после итога, краснеет последней строкой.
        root, st = with_server()
        roots.append(root)
        done, out = gates(st)
        ids = verb_ids(st, "прогнать")
        rid = ids[-1] if ids else ""
        answer = answer_json(done)
        check("(к) ворота: итог runner — код 0, машина runner, исход готов",
              (0, "runner", "готов"), (done.returncode, answer.get("машина"), answer.get("исход")))
        check("(к) push: refs/runs/<id>/{основа,предмет,база,вход} проекта и refs/runs/<id>/пакет пакета",
              ({**st.shas, "вход": git(st.project, "rev-parse", "master")},
               {"пакет": git(st.package, "rev-parse", "HEAD")}),
              (run_refs(st, "project", rid), run_refs(st, "package", rid)))
        job = received(st, rid)
        check("(к) задание несёт отправленные sha; ssh только на адрес паспорта; push — в project.git",
              ({**st.shas, "пакет": git(st.package, "rev-parse", "HEAD")}, True, True),
              ({key: job.get(key) for key in ("основа", "предмет", "база", "пакет")},
               all(ADDRESS in c for c in st.calls()),
               any(c[-1] == f"git-receive-pack '{PROJECT_REPO}'" for c in st.calls())))
        summary = out / "итог.json"
        check("(к) итог распакован в --итог-в, идут/ пуст, падений нет",
              (st.shas["основа"], [], []),
              (json.loads(summary.read_text(encoding="utf-8")).get("основа") if summary.is_file() else None,
               running(st), [e for e in st.events() if e.get("event") == "runner.fallback"]))
        # (к-жизнь) прогон виден на живой карте, объект «Машина», началом и концом.
        # Зелёной оставит: start до submit_job (id ещё нет) — id сверяется с id «прогнать»;
        # два конца (в finally и после него) — «ровно один»; конец без длительности — секунд.
        lived = life(st)
        end = lived["end"][0] if len(lived["end"]) == 1 else {}
        seconds = end.get("data", {}).get("секунд")
        check("(к-жизнь) успех: ровно один runner.start и один runner.end, id = id «прогнать»",
              (1, 1, (rid, rid)), (len(lived["start"]), len(lived["end"]), life_ids(lived)))
        check("(к-жизнь) успех: конец после начала, исход «готов», outcome ok, секунд — число ≥ 0",
              (True, "готов", "ok", True),
              ("runner.start" in lived["order"] and "runner.end" in lived["order"]
               and lived["order"].index("runner.start") < lived["order"].index("runner.end"),
               end.get("data", {}).get("исход"), end.get("outcome"),
               isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and seconds >= 0))

        # (л) снимок дерева (пробы): только отслеживаемое с незакоммиченной правкой, общий индекс цел.
        # Зелёной оставит: снимок `add -A` с .env в .gitignore стенда — здесь .gitignore нет, ловится;
        # снимок, что пишет общий индекс (`git add -u` без GIT_INDEX_FILE), меняет статус « M» → «M ».
        root, st = with_server()
        roots.append(root)
        (st.project / "README").write_text("стенд, правка\n", encoding="utf-8")
        (st.project / ".env").write_text("ENV_PROBE=1\n", encoding="utf-8")
        (st.project / "новый.txt").write_text("новый\n", encoding="utf-8")
        git(st.project, "add", "новый.txt")
        before = git(st.project, "status", "--porcelain")
        outer = root / ".heavy-slot-command.sh"
        outer.write_text("echo строка\n", encoding="utf-8")
        done = probes(st, "--вложить", str(outer))
        after = git(st.project, "status", "--porcelain")
        ids = verb_ids(st, "прогнать")
        job = received(st, ids[-1]) if ids else {}
        head = git(st.project, "rev-parse", "HEAD")
        subject = job.get("предмет", "")
        bare = st.server / "repo" / "project.git"
        names = git(bare, "ls-tree", "-r", "--name-only", subject).splitlines() if subject else []
        check("(л) снимок: основа = HEAD, предмет — новый коммит, README с правкой, .env нет, код 0",
              (head, True, "стенд, правка", False, 0),
              (job.get("основа"), bool(subject) and subject != head,
               git(bare, "show", f"{subject}:README") if "README" in names else None,
               ".env" in names, done.returncode))
        check("(л-новый) новый файл после git add едет в снимке", "новый",
              git(bare, "show", f"{subject}:новый.txt") if "новый.txt" in git(bare, "-c", "core.quotepath=false", "ls-tree", "--name-only", subject).splitlines() else None)
        check("(л-вложено) файл вне дерева едет в корне снимка, в дереве его нет", ("echo строка", False),
              (git(bare, "show", f"{subject}:{outer.name}") if outer.name in names else None, (st.project / outer.name).exists()))
        check("(л-nice) команда пробы уступает процессор воротам", [["nice", "-n", "19", *PROBE_STEPS[0]["команда"]]],
              [step.get("команда") for step in job.get("ступени", [])])
        check("(л) git status --porcelain дерева до и после снимка равен (прогон был)",
              (before, True), (after, bool(ids)))

        # (м) отслеживаемая строка формы токена — «снимок с секретом», ни push, ни «прогнать».
        # Зелёной оставит: суд секретов по HEAD, а не по диапазону HEAD..<снимок> (правка не в HEAD — ловится).
        root, st = with_server()
        roots.append(root)
        (st.project / "README").write_text("api" + "_key = \"" + "Zx81qLm" + "42pR9\"\n", encoding="utf-8")
        line, reason, code = fallback_reason(st, probes(st))
        check("(м) снимок с формой токена — «снимок с секретом», прогона и push нет",
              (True, "снимок с секретом", 10, [], False),
              (line, reason, code, verb_ids(st, "прогнать"),
               any(c and c[-1].startswith("git-receive-pack") for c in st.calls())))
        (st.project / "README").write_text("стенд\n", encoding="utf-8")
        outer = root / ".heavy-slot-command.sh"
        outer.write_text("api" + "_key = \"" + "Zx81qLm" + "42pR9\"\n", encoding="utf-8")
        _, reason, code = fallback_reason(st, probes(st, "--вложить", str(outer)))
        check("(м-вложено) токен в строке команды — тоже «снимок с секретом», прогона нет", ("снимок с секретом", 10, []),
              (reason, code, verb_ids(st, "прогнать")))
        secret_cases(check, roots)
        seconds_cases(check, roots)

        # (н) пакет с незакоммиченной правкой — прогон идёт, задание и ссылка несут HEAD пакета:
        # пакет по порядку работы всегда грязный (sync_package), отказ по грязи снимал каждую тень.
        # Зелёной оставит: снимок грязного дерева пакета — sha в задании не равен HEAD.
        root, st = with_server()
        roots.append(root)
        (st.package / "VERSION").write_text("пакет, правка\n", encoding="utf-8")
        done, _ = gates(st)
        ids = verb_ids(st, "прогнать")
        rid = ids[-1] if ids else ""
        head = git(st.package, "rev-parse", "HEAD")
        check("(н) пакет с правкой — код 0, задание и refs/runs/<id>/пакет = HEAD пакета, падений нет",
              (0, head, {"пакет": head}, []),
              (done.returncode, received(st, rid).get("пакет"), run_refs(st, "package", rid),
               [e for e in st.events() if e.get("event") == "runner.fallback"]))

        # (о) архив итога с чужой записью — «итог runner битый», вне каталога пусто.
        # Зелёной оставит: только extractall(filter="data") — он пропускает ссылки ВНУТРЬ каталога,
        # поэтому ссылки здесь указывают на итог.json (их обязан отказать свой отказ, §5.1).
        root, st = with_server()
        roots.append(root)
        for label, spec in (("../x", {"name": "../x"}), ("/etc/x", {"name": "/etc/x"}),
                            ("символьная ссылка", {"name": "ссылка", "type": "sym", "link": "итог.json"}),
                            ("жёсткая ссылка", {"name": "жёсткая", "type": "hard", "link": "итог.json"})):
            serve(st, итог={"append": spec})
            done, out = gates(st)
            check(f"(о) архив итога с {label} — «итог runner битый», вне каталога ничего",
                  (True, True, 10, []),
                  (*broken(st, done), sorted(str(p) for p in root.rglob("x"))))

        # (п) основа итога не равна отправленной — битый, а не зелёный.
        # Зелёной оставит: сверка только id итога; или сверка основы с той, что вернул сам итог.
        root, st = with_server()
        roots.append(root)
        set_body(st, итог={"основа": "0" * 40})
        done, _ = gates(st)
        check("(п) основа итога ≠ отправленной — «итог runner битый»", (True, True, 10), broken(st, done))
        # (п-жизнь) битый итог (Unavailable из run): конец прогона записан с ошибкой, падение — после него.
        # Зелёной оставит: runner.end только на успехе — здесь его нет; конец после fallback — порядок.
        lived = life(st)
        rid = (verb_ids(st, "прогнать") or [""])[-1]
        order = lived["order"]
        check("(п-жизнь) битый итог: один runner.start и один runner.end с id «прогнать», outcome error",
              (1, 1, (rid, rid), "error"),
              (len(lived["start"]), len(lived["end"]), life_ids(lived),
               lived["end"][0].get("outcome") if len(lived["end"]) == 1 else None))
        check("(п-жизнь) битый итог: runner.fallback записан ПОСЛЕ runner.end",
              True, "runner.end" in order and "runner.fallback" in order
              and order.index("runner.end") < len(order) - 1 - order[::-1].index("runner.fallback"))

        # (р) итог больше RUNNER_RESULT_MAX_MB — битый.
        # Зелёной оставит: предел, читаемый из среды или с умолчанием 200 вместо паспорта стенда.
        root, st = with_server(conf_extra='RUNNER_RESULT_MAX_MB="1"\n')
        roots.append(root)
        set_body(st, big_mb=2)
        done, _ = gates(st)
        check("(р) итог 2 МБ при RUNNER_RESULT_MAX_MB=1 — «итог runner битый»",
              (True, True, 10), broken(st, done))

        # (с) опрос не отвечает дольше RUNNER_LOST_SEC — отменить тот id, «связь потеряна на прогоне».
        # Спека §3.1 п. 7: «опрос не отвечает» (план T4 пишет «идёт» — случай (с2) держит разницу).
        # Зелёной оставит: ничего из «не отменил» — список отмен сверяется с id прогона.
        root, st = with_server(conf_extra='RUNNER_LOST_SEC="2"\n')
        roots.append(root)
        set_body(st, sleep=30)
        serve(st, состояние={"code": 255, "stderr": "ssh: connection to stand.example lost\n"})
        started = time.monotonic()
        line, reason, code = fallback_reason(st, gates(st)[0])
        ids = verb_ids(st, "прогнать")
        check("(с) опрос молчит дольше RUNNER_LOST_SEC — отменить <id>, «связь потеряна на прогоне»",
              (True, "связь потеряна на прогоне", 10, True, [], True),
              (line, reason, code, bool(ids) and verb_ids(st, "отменить") == ids, running(st),
               time.monotonic() - started < 25))
        # (с-жизнь) Unavailable из опроса — конец прогона записан с ошибкой, падение — после него.
        # Зелёной оставит: опрос вне try с runner.end — конца нет; конец после fallback — порядок.
        lived = life(st)
        order = lived["order"]
        check("(с-жизнь) связь потеряна: один runner.end с id «прогнать», outcome error, fallback после него",
              (1, (ids[-1] if ids else "", ids[-1] if ids else ""), "error", True),
              (len(lived["end"]), life_ids(lived),
               lived["end"][0].get("outcome") if len(lived["end"]) == 1 else None,
               "runner.end" in order and "runner.fallback" in order
               and order.index("runner.end") < len(order) - 1 - order[::-1].index("runner.fallback")))

        # (с2) прогон отвечает «идёт» дольше RUNNER_LOST_SEC — это не потеря связи: итог дождан.
        # Зелёной оставит: ничего из «снимает долгий прогон» — отмена видна в вызовах.
        root, st = with_server(conf_extra='RUNNER_LOST_SEC="2"\n')
        roots.append(root)
        set_body(st, sleep=4)
        done, _ = gates(st)
        check("(с2) «идёт» 4 с при RUNNER_LOST_SEC=2 — итог дождан, отмены нет",
              (0, "готов", []), (done.returncode, answer_json(done).get("исход"), verb_ids(st, "отменить")))

        # (т) клиент убит SIGKILL после «прогнать» — следующий запуск зовёт отменить с тем id.
        # Зелёной оставит: id в идут/ пишется ПОСЛЕ «прогнать» и SIGKILL успел раньше — здесь клиент
        # убит, когда задание уже в jobs/, а файл идут/ проверяется отдельно.
        root, st = with_server()
        roots.append(root)
        set_body(st, sleep=30)
        client = subprocess.Popen(
            [sys.executable, str(st.tree / "scripts" / "remote-run.py"), "ворота", "--основа", st.shas["основа"],
             "--предмет", st.shas["предмет"], "--база", st.shas["база"], "--ступени",
             json.dumps(GATE_STEPS, ensure_ascii=False), "--итог-в", str(root / "итог-убитого")],
            env=st.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and client.poll() is None:
            ids = verb_ids(st, "прогнать")
            if ids and (st.server / "jobs" / ids[0]).exists():
                break
            time.sleep(0.2)
        orphan_seen = running(st)
        client.send_signal(signal.SIGKILL)
        client.wait()
        ids = verb_ids(st, "прогнать")
        orphan = ids[0] if ids else ""
        set_body(st)
        gates(st)
        check("(т) после SIGKILL: идут/<id> был, следующий запуск — отменить <id>, файл снят",
              ([orphan] if orphan else ["<прогона не было>"], True, False),
              (orphan_seen, bool(orphan) and orphan in verb_ids(st, "отменить"),
               bool(orphan) and (st.state / "runner" / "идут" / orphan).exists()))

        # (у) тело дольше потолка — код 11, «не дошли», локального прогона нет.
        # Зелёной оставит: «предел» как битый итог (код 10) — ловится кодом и строкой «прогон локально».
        root, st = with_server()
        roots.append(root)
        set_body(st, sleep=30)
        steps = [{**step, "потолок_с": 1} for step in GATE_STEPS]
        done, _ = gates(st, steps)
        answer = answer_json(done)
        check("(у) тело дольше потолка — код 11, причина «не дошли», исход предел, локально не идёт",
              (11, "не дошли", "предел", False, []),
              (done.returncode, answer.get("причина"), answer.get("исход"), "прогон локально" in done.stderr,
               [e for e in st.events() if e.get("event") == "runner.fallback"]))
        # (у-жизнь) исход «предел» — конец прогона записан с этим исходом.
        # Зелёной оставит: runner.end только на «готов» — здесь его нет; исход, взятый не из итога, — «предел».
        lived = life(st)
        rid = (verb_ids(st, "прогнать") or [""])[-1]
        check("(у-жизнь) предел: один runner.start и один runner.end с id «прогнать», исход «предел»",
              (1, 1, (rid, rid), "предел"),
              (len(lived["start"]), len(lived["end"]), life_ids(lived),
               lived["end"][0].get("data", {}).get("исход") if len(lived["end"]) == 1 else None))

        # (ф) паспорт и среда задания (§6.2).
        # Зелёной оставит: паспорт без вычёркивания — краснеет множеством ключей; среда целиком из
        # os.environ — краснеет списком лишних; значение с \n, которое runner-job отказал бы, —
        # проба читает задание, ПРИСЛАННОЕ клиентом, а не принятое runner-job.
        root, st = with_server(conf_extra='TG_TOKEN_FILE="/etc/harness/tg"\n'
                                          'EVOLUTION_REMOTE_URL="http://evolution.example"\n'
                                          'PUBLIC_REMOTE="git@github.com:x/y.git"\nPLAIN_PROBE="как есть"\n')
        roots.append(root)
        st.env.update(HARNESS_PROBE_ENV="есть", STRANGE_PROBE_KEY="нет", MUTATION_PROBE_NL="a\nb")
        gates(st)
        ids = verb_ids(st, "прогнать")
        job = received(st, ids[-1]) if ids else {}
        sent = job.get("паспорт", {})
        got = {**config.из_текста(sent.get("install.conf", "")), **config.из_текста(sent.get("harness.conf", ""))}
        ours = {**config.из_файла(str(st.home / "install.conf")), **config.из_файла(str(st.home / "harness.conf"))}
        runner_yaml = yaml.safe_load(RUNNER_CONF.read_text(encoding="utf-8"))
        strike = runner_yaml["паспорт"]["вычеркнуть"]
        kept = {key for key in ours if not any(fnmatch.fnmatchcase(key, pattern) for pattern in strike)}
        # Ключи коробки уезжают и тогда, когда паспорта стенда у них нет (SECRETS_DIR, EVOLUTION_DIR).
        check("(ф) паспорт задания = паспорт стенда минус паспорт.вычеркнуть плюс коробка, REMOTE_RUNNER=\"\"",
              (sorted(kept | set(runner_yaml["коробка"]) | {"REMOTE_RUNNER", "PRE_COMMIT_HERE_ONLY"}), "", "как есть"),
              (sorted(got), got.get("REMOTE_RUNNER"), got.get("PLAIN_PROBE")))
        # Имена вшиты, а не взяты из runner.yaml: сократи там список вычеркнутого — сверка выше
        # сократилась бы вместе с ним, и путь к ключу бота уехал бы на runner зелёным.
        withheld = {"TG_TOKEN_FILE", "EVOLUTION_REMOTE_URL", "PUBLIC_REMOTE"}
        check("(ф) ключ бота, адрес сети и адрес сборки есть в паспорте стенда, но не уехали на runner",
              (withheld, set()), (withheld & set(ours), withheld & set(got)))
        boxed = {"PROJECT_DIR": "/w/project", "STARTER_DIR": "/w/package", "LOG_DIR": "/var/log/harness",
                 "STATE_DIR": "/var/lib/harness", "SECRETS_DIR": "/var/lib/harness/secrets-empty", "EVOLUTION_DIR": ""}
        check("(ф) пути паспорта — пути коробки; паспорт.sha — sha256",
              (boxed, True), ({key: got.get(key) for key in boxed},
                              bool(re.fullmatch(r"[0-9a-f]{64}", str(sent.get("sha", ""))))))
        # Зелёной оставит: список не уехал в паспорт или уехал не тот — коробка гонит гейты,
        # которые судят живую машину, и каждая пара тени расходится на pre-commit (замер 30.11).
        here_pre = yaml.safe_load(RUNNER_CONF.read_text(encoding="utf-8"))["здесь_pre_commit"]
        check("(ф) паспорт: PRE_COMMIT_HERE_ONLY — гейты pre-commit из runner.yaml→здесь_pre_commit",
              (True, " ".join(here_pre)),
              (bool(here_pre), config.из_текста(sent.get("install.conf", "")).get("PRE_COMMIT_HERE_ONLY")))
        env = job.get("среда", {})
        check("(ф) среда: белый ключ уехал; ключ вне списка, HARNESS_HOME, дверь стенда, значение с \\n — нет",
              ("есть", []),
              (env.get("HARNESS_PROBE_ENV"),
               [key for key in ("STRANGE_PROBE_KEY", "HARNESS_HOME", "HARNESS_DOOR_STAND_HOME",
                                "MUTATION_PROBE_NL") if key in env]))

        # (х) тень: очередь пишет обе строки stdin (ступени, вердикт) сразу после старта клиента, а
        # дочерний ssh, как настоящий, читает stdin, пока идёт. Клиент обязан не отдавать детям свой
        # stdin: иначе «готов» съедает строки, ступеней нет — код 0, ни пары, ни события.
        # Зелёной оставит: подставной ssh, который stdin не читает, — (х) ждёт съеденного 0 байт, а
        # (х-пауза) — контроль: те же строки после «готов» ложатся парой и при читающем ssh.
        for label, paused in (("х", False), ("х-пауза", True)):
            root, st = with_server()
            roots.append(root)
            (root / "ssh-reads-stdin").write_text("", encoding="utf-8")
            verdict = {"код": 0, "ступень": "выбор", "красные": [], "выбор": ["стенд"]}
            lines = "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in (GATE_STEPS, verdict))
            client = subprocess.Popen(
                [sys.executable, str(st.tree / "scripts" / "remote-run.py"), "ворота", "--тень",
                 "--основа", st.shas["основа"], "--предмет", st.shas["предмет"], "--база", st.shas["база"]],
                env=st.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            deadline = time.monotonic() + 30
            while paused and time.monotonic() < deadline and client.poll() is None \
                    and not any(c and c[-1].startswith("git-receive-pack") for c in st.calls()):
                time.sleep(0.1)
            client.communicate(lines, timeout=HANG_SEC)
            where = st.state / "runner" / "тень"
            pairs = sorted(where.glob("*.json")) if where.is_dir() else []
            judged = []
            deadline = time.monotonic() + 30
            while pairs and not judged and time.monotonic() < deadline:
                st.run("тень-сверить")
                judged = [e.get("event") for e in st.events()
                          if e.get("event") in ("runner.shadow", "runner.flake", "runner.diverge")]
                time.sleep(0.5)
            eaten = root / "ssh-stdin-eaten.log"
            check(f"({label}) тень, строки stdin {'после «готов»' if paused else 'сразу'}: код 0, пара легла, "
                  "суд записан, ssh stdin клиента не съел",
                  (0, 1, ["runner.shadow"], 0),
                  (client.returncode, len(pairs), judged, eaten.stat().st_size if eaten.exists() else 0))

        # (ц) тень на ступенях в форме настоящего runner-run ({имя, код, секунд}, красные — только
        # в вывод-выбор.log). Зелёной оставит: имена и красные из полей ступени, которых runner не
        # пишет, — у runner пусто, каждая пара расходится; (ц-красная) — красная там только из журнала.
        red_log = "  ПЛОХО · стенд (код 1)\n"
        for label, there, local_reds, want in (
                ("ц", {}, [], (["runner.shadow"], None)),
                ("ц-обе", {"код": 1, "вывод": red_log}, ["стенд"], (["runner.shadow"], None)),
                ("ц-красная", {"код": 1, "вывод": red_log}, [], ([], ["стенд"]))):
            root, st = with_server()
            roots.append(root)
            set_body(st, как_runner={"путь": str(RUNNER_SRC / "runner-run"), "ступени": {"выбор": there}})
            verdict = {"код": 1 if local_reds else 0, "ступень": "выбор", "красные": local_reds,
                       "выбор": ["стенд"]}
            lines = "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in (GATE_STEPS, verdict))
            client = subprocess.run(
                [sys.executable, str(st.tree / "scripts" / "remote-run.py"), "ворота", "--тень",
                 "--основа", st.shas["основа"], "--предмет", st.shas["предмет"], "--база", st.shas["база"]],
                env=st.env, input=lines, capture_output=True, text=True, timeout=HANG_SEC)
            where = st.state / "runner" / "тень"
            judged, solo = [], None
            deadline = time.monotonic() + 30
            while not judged and solo is None and time.monotonic() < deadline:
                st.run("тень-сверить")
                judged = [e.get("event") for e in st.events()
                          if e.get("event") in ("runner.shadow", "runner.flake", "runner.diverge")]
                pair = next(iter(sorted(where.glob("*.json"))), None) if where.is_dir() else None
                solo = sorted(json.loads(pair.read_text(encoding="utf-8")).get("кандидаты") or []) or None \
                    if pair else None
                time.sleep(0.5)
            check(f"({label}) тень, ступени как у runner-run: там {there.get('код', 0)}, здесь красные "
                  f"{local_reds} — суд {want[0]}, соло на {want[1]}", (0,) + want, (client.returncode, judged, solo))

        # (ч) тень на красном pre-commit. Гейт из runner.yaml→здесь_pre_commit судит живую машину,
        # коробка его не гонит: здешняя красная по нему — не расхождение, и выбор, который здесь не
        # шёл, не сравнивается (иначе каждое его имя «разное», и пара уходит в соло). Зелёной
        # оставит: здешние красные pre-commit судятся целиком — (ч) даёт diverge; сравнение без
        # pre-commit вовсе — (ч-сюда) и (ч-там) дают shadow. Гейт для (ч-сюда) — первый, которого в
        # списке нет: имя, вписанное сюда, краснеет ложно, как только гейт уходит в список.
        here_pre = yaml.safe_load(RUNNER_CONF.read_text(encoding="utf-8"))["здесь_pre_commit"]
        gate_names = re.findall(r'^\s*гейт "([^"]+)"',
                                (SCRIPTS / "pre-commit-gate.sh").read_text(encoding="utf-8"), re.M)
        judged_both = next(name for name in gate_names if name not in here_pre)
        fail_line = "[pre-commit] GATE FAIL: {}\n"
        for label, there, local_reds, want in (
                ("ч", {}, [here_pre[0]], (["runner.shadow"], [])),
                ("ч-сюда", {}, [judged_both], (["runner.diverge"], [judged_both])),
                ("ч-там", {"код": 1, "вывод": fail_line.format(here_pre[0])}, [],
                 (["runner.diverge"], [here_pre[0]]))):
            root, st = with_server()
            roots.append(root)
            set_body(st, как_runner={"путь": str(RUNNER_SRC / "runner-run"), "ступени": {"pre-commit": there}})
            verdict = ({"код": 3, "ступень": "pre-commit", "красные": local_reds, "выбор": None} if local_reds
                       else {"код": 0, "ступень": None, "красные": [], "выбор": ["стенд"]})
            lines = "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in (GATE_STEPS, verdict))
            client = subprocess.run(
                [sys.executable, str(st.tree / "scripts" / "remote-run.py"), "ворота", "--тень",
                 "--основа", st.shas["основа"], "--предмет", st.shas["предмет"], "--база", st.shas["база"]],
                env=st.env, input=lines, capture_output=True, text=True, timeout=HANG_SEC)
            where = st.state / "runner" / "тень"
            judged, names, solo = [], [], None
            deadline = time.monotonic() + 30
            while not judged and solo is None and time.monotonic() < deadline:
                st.run("тень-сверить")
                found = [e for e in st.events()
                         if e.get("event") in ("runner.shadow", "runner.flake", "runner.diverge")]
                judged = sorted({e["event"] for e in found})
                names = sorted(e.get("data", {}).get("имя") for e in found if e.get("data", {}).get("имя"))
                pair = next(iter(sorted(where.glob("*.json"))), None) if where.is_dir() else None
                solo = sorted(json.loads(pair.read_text(encoding="utf-8")).get("кандидаты") or []) or None \
                    if pair else None
                time.sleep(0.5)
            check(f"({label}) тень на pre-commit: там {there.get('код', 0)}, здесь красные {local_reds} — "
                  f"суд {want[0]} по {want[1]}, соло нет", (0,) + want + (None,),
                  (client.returncode, judged, names, solo))

        # (ш) соло здесь — тот же вызов, что ступень «выбор» runner-run: без --всё тяжёлая проба
        # «выбрано, не прогнано» красна на обеих сторонах, и каждая её пара — ложный flake.
        loader = importlib.machinery.SourceFileLoader("remote_run_solo", str(MECHANISM))
        body = importlib.util.module_from_spec(importlib.util.spec_from_loader("remote_run_solo", loader))
        loader.exec_module(body)
        seen: list[list[str]] = []
        body.git_out = lambda *args, **kwargs: ""
        body.log_root = lambda d: Path(tempfile.gettempdir())
        body.subprocess = type("FakeSubprocess", (), {
            "TimeoutExpired": subprocess.TimeoutExpired,
            "run": staticmethod(lambda argv, **kwargs: seen.append(argv) or subprocess.CompletedProcess(argv, 0, b"", b""))})
        door = type("SoloDoor", (), {"project": Path(tempfile.gettempdir()), "values": {}})()
        red = body.local_solo(door, {"основа": "a", "предмет": "b", "база": "c"}, "тяжёлая")
        check("(ш) соло здесь: gates.sh --только <имя> --всё, код 0 — зелёная",
              ([["bash", "scripts/gates.sh", "--только", "тяжёлая", "--всё"]], False), (seen, red))

        shadow_cases(check, roots)
        train_place_cases(check, roots)
        probe_place_cases(check, roots)
        pool_cases(check, roots)
        line_cases(check, roots)
        waiting_orphan_cases(check, roots)
    finally:
        for root in roots:
            shutil.rmtree(root, ignore_errors=True)

    print(f"test_remote_run: {'зелёный' if cases.ok else 'КРАСНЫЙ'} ({cases.paths} случаев, "
          f"ПЛОХО {cases.failures})")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
