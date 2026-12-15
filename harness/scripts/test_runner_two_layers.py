#!/usr/bin/env python3
"""test_runner_two_layers.py — проба двух слоёв кода runner: неизменный якорь и груз с заданием.

План «вход runner обновляется сам» (каталог задачи, план-вход-сам.md) §2, §4. Якорь (root ставит редко):
runner-entry, runner-job, runner-collect, runner-setup.sh, runner-boot, runner-update. Груз (едет с заданием):
runner-prepare, runner-run. Пробы runner-probe-*.sh — ни там, ни там.

Случаи и поломка, которая оставит их ЗЕЛЁНЫМИ (дыра, названная заранее):
  (я) вход «готов» отдаёт sha_якоря; правка груза или пробы его не двигает, правка якоря — двигает.
      Зелёной оставит: якорь без runner-setup.sh — ловит строка setup.
  (з) runner-job: задание без «вход» или с кривой формой — отказ; фильтр среды — по-прежнему в job;
      проверка «вход» не зовёт ни одного процесса (root репозиторий не читает); юнит и стенд зовут
      runner-boot, а не ступени напрямую; коробка видит «вход» в копии задания.
      Зелёной оставит: job, читающий репозиторий НЕ через subprocess (pygit, open объектов) —
      судится только subprocess модуля.
  (б) runner-boot на стенде: груз из коммита задания git archive, хеш сверен — ступень исполнена
      из /w/.boot; чужой хеш или нет коммита — код 2, ступень не исполнена; подмена извлечённого
      между prepare и run не исполняется.
      Зелёной оставит: boot, что сверяет хеш, но исполняет файл из кода якоря, — ловит метка ran-*
      (её пишет только груз из репозитория стенда).
  (к) клиент remote-run.py: сдвиг груза на master не даёт «вход устарел», сдвиг якоря — даёт;
      задание несёт «вход» {коммит, груз_sha}, ссылка refs/runs/<id>/вход = коммит.

Стенды — свои временные каталоги; ssh — подставной из scripts/test_remote_run.py (настоящий вход и
runner-job в стендовой двери RUNNER_STAND_ROOT). На настоящий runner проба не ходит.

Двери под мутацию копии: HARNESS_RUNNER_DIR (каталог кода runner, по умолчанию harness/runner рядом),
HARNESS_REMOTE_RUN (клиент, читает test_remote_run).

    python3 scripts/test_runner_two_layers.py
Код возврата: 0 — все случаи ок, 1 — есть ПЛОХО.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS / "lib"))
sys.path.insert(0, str(SCRIPTS))
sys.dont_write_bytecode = True
from selftest_cases import Cases  # noqa: E402

RUNNER_DIR = Path(os.environ.get("HARNESS_RUNNER_DIR") or SCRIPTS.parent / "harness" / "runner")
RUNNER_CONF = SCRIPTS.parent / "harness" / "config" / "runner.yaml"
RUN_ID = "sample-19-4242-1763900000000000000"
HEX64 = re.compile(r"[0-9a-f]{64}")
CARGO = ("runner-prepare", "runner-run")
LIB = "/usr/local/lib/runner"


def load(path: Path, name: str):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


ENTRY = load(RUNNER_DIR / "runner-entry", "runner_entry_two_layers")


def is_hex64(value) -> bool:
    return isinstance(value, str) and bool(HEX64.fullmatch(value))


def git(*args: str, cwd: Path) -> str:
    env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
               GIT_AUTHOR_NAME="proba", GIT_AUTHOR_EMAIL="p@x", GIT_COMMITTER_NAME="proba",
               GIT_COMMITTER_EMAIL="p@x")
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True,
                          text=True).stdout.strip()


def stand_env(stand: Path, **extra: str) -> dict:
    env = {k: v for k, v in os.environ.items() if k != "SUDO_USER" and not k.startswith("RUNNER_")}
    env.update(RUNNER_STAND_ROOT=str(stand), **extra)
    return env


# ---- (я) вход: sha_якоря ----

def anchor_of(code: Path, stand: Path) -> str | None:
    """sha_якоря из ответа «готов» живого входа копии code в стендовой двери."""
    done = subprocess.run([sys.executable, str(code / "runner-entry")], capture_output=True, text=True,
                          env=stand_env(stand, SSH_ORIGINAL_COMMAND="готов"), timeout=30)
    try:
        return json.loads(done.stdout).get("sha_якоря")
    except ValueError:
        return None


def entry_cases(check, tmp: Path) -> None:
    stand = tmp / "srv"
    (stand / "conf").mkdir(parents=True)
    shutil.copy2(RUNNER_CONF, stand / "conf" / "runner.yaml")
    code = tmp / "code"
    shutil.copytree(RUNNER_DIR, code, ignore=shutil.ignore_patterns("__pycache__"))
    base = anchor_of(code, stand)
    check("(я) «готов» отдаёт sha_якоря — 64 hex", True, is_hex64(base))
    for name, moved in [("runner-run", False), ("runner-prepare", False),
                        ("runner-probe-limit.sh", False), ("runner-probe-isolation.sh", False),
                        ("runner-entry", True), ("runner-job", True), ("runner-collect", True),
                        ("runner-setup.sh", True), ("runner-boot", True),
                        ("runner-update", True)]:
        path = code / name
        if not path.is_file():
            check(f"(я) {name} есть в коде runner", True, False)
            continue
        before = path.read_bytes()
        path.write_bytes(before + b"\n# proba\n")
        after = anchor_of(code, stand)
        path.write_bytes(before)
        label = "двигает" if moved else "не двигает"
        check(f"(я) правка {name} {label} sha_якоря", (True, moved),
              (is_hex64(base) and is_hex64(after), base != after))


# ---- (з) runner-job: поле «вход», юнит через runner-boot ----

def good_job(**override) -> dict:
    job = {
        "id": RUN_ID, "вид": "ворота",
        **{key: "0123456789abcdef0123456789abcdef01234567" for key in ("основа", "предмет", "база", "пакет")},
        "вход": {"коммит": "89abcdef0123456789abcdef0123456789abcdef", "груз_sha": "f" * 64},
        "ступени": [{"имя": "pre-commit"}], "потолки_с": {"pre-commit": 900}, "ждать_места_с": 120,
        "среда": {"LANG": "C.UTF-8"}, "паспорт": {"install.conf": "", "harness.conf": "", "sha": ""}, "семя": {},
    }
    job.update(override)
    return job


class Recorder:
    """Подставной subprocess модуля runner-job: любой вызов процесса записывается."""
    def __init__(self) -> None:
        self.calls: list = []
        self.TimeoutExpired = subprocess.TimeoutExpired
        self.CompletedProcess = subprocess.CompletedProcess
        self.DEVNULL = subprocess.DEVNULL

    def _record(self, argv, **_kw):
        self.calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    run = Popen = check_output = check_call = call = _record


def job_cases(check) -> None:
    import yaml
    job_mod = load(RUNNER_DIR / "runner-job", "runner_job_two_layers")
    conf = yaml.safe_load(RUNNER_CONF.read_text(encoding="utf-8"))
    recorder = Recorder()
    real = job_mod.subprocess
    job_mod.subprocess = recorder
    try:
        errors = job_mod.validate_job(good_job(), conf)
        boxed = job_mod.box_job(good_job())
        unit = job_mod.unit_command(RUN_ID, 1, good_job())
    finally:
        job_mod.subprocess = real
    check("(з) годное задание с «вход» проходит; проверка не зовёт процессов (репозиторий root не читает)",
          ([], []), (errors, recorder.calls))

    without = {k: v for k, v in good_job().items() if k != "вход"}
    check("(з) задание без «вход» — отказ со словом «вход»", True,
          any("вход" in e for e in job_mod.validate_job(without, conf)))
    for name, value in [("коммит не 40 hex", {"коммит": "abc", "груз_sha": "f" * 64}),
                        ("коммит заглавными", {"коммит": "A" * 40, "груз_sha": "f" * 64}),
                        ("груз_sha 40 hex", {"коммит": "a" * 40, "груз_sha": "f" * 40}),
                        ("груз_sha не строка", {"коммит": "a" * 40, "груз_sha": 7}),
                        ("нет груз_sha", {"коммит": "a" * 40}),
                        ("вход не объект", "a" * 40)]:
        check(f"(з) «вход»: {name} — отказ", True,
              any("вход" in e for e in job_mod.validate_job(good_job(**{"вход": value}), conf)))
    leaked = job_mod.validate_job(good_job(среда={"LANG": "C.UTF-8", "SECRET_TOKEN": "x"}), conf)
    check("(з) фильтр среды в якоре: ключ вне списка — отказ и при годном «вход»", True,
          any("SECRET_TOKEN" in e for e in leaked))

    check("(з) коробка видит «вход» в копии задания", good_job()["вход"], boxed.get("вход"))
    props = [a.removeprefix("--property=") for a in unit if a.startswith("--property=")]
    check("(з) юнит: ExecStartPre — runner-boot prepare <id>", [f"ExecStartPre={LIB}/runner-boot prepare {RUN_ID}"],
          [p for p in props if p.startswith("ExecStartPre=")])
    check("(з) юнит: ExecStart — runner-boot run <id>", [f"{LIB}/runner-boot", "run", RUN_ID], unit[-3:])
    check("(з) юнит не зовёт ступени груза из каталога якоря", [],
          [a for a in unit if f"{LIB}/runner-run" in a or f"{LIB}/runner-prepare" in a])
    check("(з) юнит: среда задания по-прежнему --setenv (после фильтра job)", ["--setenv=LANG=C.UTF-8"],
          [a for a in unit if a.startswith("--setenv=")])
    chain = job_mod.stand_chain_command(RUNNER_DIR, RUN_ID)
    check("(з) стенд: цепочка зовёт runner-boot, не ступени груза",
          (True, []), (str(RUNNER_DIR / "runner-boot") in chain,
                       [a for a in chain if a.endswith(("/runner-prepare", "/runner-run"))]))


# ---- (б) runner-boot на стенде ----

CARGO_BODY = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
mark = Path(os.environ["RUNNER_STAND_ROOT"]) / ("ran-" + Path(__file__).name + ".json")
mark.write_text(json.dumps({"argv": sys.argv[1:], "file": str(Path(__file__).resolve())}), encoding="utf-8")
"""
TAMPERED = """#!/usr/bin/env python3
import os
from pathlib import Path
(Path(os.environ["RUNNER_STAND_ROOT"]) / "ran-tampered").write_text("x")
"""


def boot_stand(tmp: Path) -> tuple[Path, str, str]:
    """Стенд runner-boot: голый project.git с грузом, run/<id>/{w,etc-harness}, код якоря рядом.
    → (корень стенда, коммит груза, груз_sha)."""
    stand = tmp / "srv"
    work = tmp / "work"
    (work / "harness" / "runner").mkdir(parents=True)
    git("init", "-q", "-b", "master", cwd=work)
    for name in CARGO:
        path = work / "harness" / "runner" / name
        path.write_text(CARGO_BODY, encoding="utf-8")
        path.chmod(0o755)
    # Якорный файл в том же коммите: boot не должен брать ничего, кроме груза.
    (work / "harness" / "runner" / "runner-job").write_text("ЧУЖОЕ\n", encoding="utf-8")
    git("add", "-A", cwd=work)
    git("commit", "-q", "-m", "груз", cwd=work)
    commit = git("rev-parse", "HEAD", cwd=work)
    git("init", "-q", "--bare", str(stand / "repo" / "project.git"), cwd=tmp)
    git("push", "-q", str(stand / "repo" / "project.git"), f"HEAD:refs/runs/{RUN_ID}/вход", cwd=work)
    cargo_sha = ENTRY.entry_sha({name: (work / "harness" / "runner" / name).read_bytes() for name in CARGO})
    run = stand / "run" / RUN_ID
    for name in ("w", "out", "etc-harness"):
        (run / name).mkdir(parents=True)
    code = tmp / "code"
    shutil.copytree(RUNNER_DIR, code, ignore=shutil.ignore_patterns("__pycache__"))
    return stand, commit, cargo_sha


def write_box_job(stand: Path, entry: dict) -> None:
    job = {k: v for k, v in good_job(вход=entry).items() if k not in ("среда", "паспорт", "семя", "ждать_места_с")}
    (stand / "run" / RUN_ID / "etc-harness" / "задание.json").write_text(
        json.dumps(job, ensure_ascii=False), encoding="utf-8")


def boot(stand: Path, *args: str) -> subprocess.CompletedProcess:
    code = stand.parent / "code" / "runner-boot"
    if not code.is_file():
        return subprocess.CompletedProcess([str(code)], 127, "", "нет runner-boot")
    return subprocess.run([sys.executable, str(code), *args], capture_output=True, text=True,
                          env=stand_env(stand), timeout=60)


def marks(stand: Path) -> list[str]:
    return sorted(p.name for p in stand.glob("ran-*"))


def boot_cases(check, tmp_root: Path) -> None:
    check("(б) runner-boot есть в коде runner", True, (RUNNER_DIR / "runner-boot").is_file())
    if (RUNNER_DIR / "runner-boot").is_file():
        selftest = subprocess.run([sys.executable, str(RUNNER_DIR / "runner-boot"), "--selftest"],
                                  capture_output=True, text=True, env=stand_env(tmp_root), timeout=120)
        check("(б) runner-boot --selftest — код 0", 0, selftest.returncode)

    tmp = Path(tempfile.mkdtemp(dir=tmp_root))
    stand, commit, cargo_sha = boot_stand(tmp)
    write_box_job(stand, {"коммит": commit, "груз_sha": cargo_sha})
    prepared = boot(stand, "prepare", RUN_ID)
    ran = boot(stand, "run", RUN_ID)
    boot_dir = stand / "run" / RUN_ID / "w" / ".boot"
    check("(б) верный груз: prepare и run — код 0, исполнены ступени груза из коммита",
          (0, 0, ["ran-runner-prepare.json", "ran-runner-run.json"]),
          (prepared.returncode, ran.returncode, marks(stand)))
    mark = stand / "ran-runner-run.json"
    seen = json.loads(mark.read_text(encoding="utf-8")) if mark.is_file() else {}
    check("(б) ступень run получила id и лежит под /w/.boot",
          ([RUN_ID], True), (seen.get("argv"), str(seen.get("file", "")).startswith(str(boot_dir))))
    check("(б) груз_sha виден в выводе ступени", True, cargo_sha in ran.stdout + ran.stderr)
    check("(б) из коммита извлечён только груз (якорного runner-job в /w/.boot нет)", [],
          sorted(str(p) for p in boot_dir.rglob("runner-job")) if boot_dir.is_dir() else [])

    # Подмена извлечённого между prepare и run: исполняется только сверенное.
    for path in boot_dir.rglob("runner-run") if boot_dir.is_dir() else []:
        path.write_text(TAMPERED, encoding="utf-8")
    (stand / "ran-runner-run.json").unlink(missing_ok=True)
    again = boot(stand, "run", RUN_ID)
    check("(б) подменённый в /w/.boot груз не исполнен", False, (stand / "ran-tampered").exists())
    check("(б) после подмены run — сверенный груз (код 0) или отказ (код 2)", True, again.returncode in (0, 2))

    # Вход строится по коммиту СВОЕГО стенда: хеш коммита зависит от секунды, и коммит первого
    # стенда во втором отсутствует — «чужой груз_sha» тогда падал бы на «груз не извлечён».
    for label, entry_of in [("чужой груз_sha", lambda commit, _sha: {"коммит": commit, "груз_sha": "e" * 64}),
                            ("коммита нет в репозитории", lambda _commit, sha: {"коммит": "1" * 40, "груз_sha": sha})]:
        tmp = Path(tempfile.mkdtemp(dir=tmp_root))
        stand, own_commit, own_sha = boot_stand(tmp)
        write_box_job(stand, entry_of(own_commit, own_sha))
        done = boot(stand, "run", RUN_ID)
        check(f"(б) {label}: код 2, ступень не исполнена", (2, []), (done.returncode, marks(stand)))
        if label == "чужой груз_sha":
            check("(б) чужой груз_sha: причина «груз не тот»", True, "груз не тот" in done.stderr)
    tmp = Path(tempfile.mkdtemp(dir=tmp_root))
    stand, commit, cargo_sha = boot_stand(tmp)
    write_box_job(stand, {"коммит": commit, "груз_sha": cargo_sha})
    for label, args in [("ступень не из двух", ("чинить", RUN_ID)), ("id вне регулярки", ("run", "x-1-1/../../etc")),
                        ("без доводов", ())]:
        done = boot(stand, *args)
        check(f"(б) отказ: {label} — код 2, ничего не исполнено", (2, []), (done.returncode, marks(stand)))


# ---- (к) клиент remote-run.py ----

def client_cases(check, roots: list) -> None:
    import test_remote_run as trr
    # Код runner стенда — из двери пробы, не из дерева test_remote_run.
    trr.RUNNER_SRC = RUNNER_DIR
    trr.RUNNER_FILES = {p.name: p.read_bytes() for p in sorted(RUNNER_DIR.iterdir())
                        if p.is_file() and not p.is_symlink()}
    trr.SERVER_FILES = {**trr.RUNNER_FILES, "runner-run": trr.FAKE_BODY.encode()}

    def shift(st, name: str) -> str:
        path = st.project / "harness" / "runner" / name
        path.write_bytes(path.read_bytes() + b"\n# proba: shift\n")
        git("add", "-A", cwd=st.project)
        git("commit", "-q", "-m", f"сдвиг {name}", cwd=st.project)
        return git("rev-parse", "HEAD", cwd=st.project)

    def stale_reasons(st) -> list:
        return [e.get("data", {}).get("причина", "") for e in st.events()
                if e.get("event") == "runner.fallback"]

    for name, stale in [("runner-run", False), ("runner-prepare", False),
                        ("runner-probe-limit.sh", False), ("runner-job", True)]:
        root, st = trr.with_server()
        roots.append(root)
        shift(st, name)
        done = st.run("готов")
        reasons = stale_reasons(st)
        got_stale = any("вход устарел" in r for r in reasons)
        if stale:
            check(f"(к) сдвиг якоря ({name}) на master — «вход устарел»", True, got_stale)
        else:
            check(f"(к) сдвиг {name} на master — «готов» без «вход устарел», код 0",
                  (0, []), (done.returncode, reasons))

    root, st = trr.with_server()
    roots.append(root)
    master = shift(st, "runner-run")
    done, _out = trr.gates(st)
    ids = trr.verb_ids(st, "прогнать")
    rid = ids[-1] if ids else ""
    job = trr.received(st, rid)
    cargo = ENTRY.entry_sha({name: subprocess.run(
        ["git", "show", f"{master}:harness/runner/{name}"], cwd=st.project, capture_output=True).stdout
        for name in CARGO})
    check("(к) ворота при сдвинутом грузе: прогон на runner, падений нет",
          (0, "runner", []), (done.returncode, trr.answer_json(done).get("машина"), stale_reasons(st)))
    check("(к) задание несёт «вход»: коммит master и груз_sha груза этого коммита",
          {"коммит": master, "груз_sha": cargo}, job.get("вход"))
    check("(к) push: refs/runs/<id>/вход = коммит master", master, trr.run_refs(st, "project", rid).get("вход"))


def main() -> int:
    cases = Cases()
    check = cases.check
    tmp_root = Path(tempfile.mkdtemp(prefix="runner-two-layers-"))
    roots: list[Path] = [tmp_root]
    try:
        entry_cases(check, Path(tempfile.mkdtemp(dir=tmp_root)))
        job_cases(check)
        boot_cases(check, tmp_root)
        client_cases(check, roots)
    finally:
        for root in roots:
            shutil.rmtree(root, ignore_errors=True)
    print(f"test_runner_two_layers: {'зелёный' if cases.ok else 'КРАСНЫЙ'} ({cases.paths} случаев, "
          f"ПЛОХО {cases.failures})")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
