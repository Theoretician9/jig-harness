#!/usr/bin/env python3
"""Проба: `check-pipeline.py --по-истории` читает историю ОДНИМ проходом git.

Факт 14.12.2026: проверка ворот «пайплайн-история» шла 3104+ с и держала очередь
слияния больше часа. На каждую незакрытую задачу (их 700+) шёл свой
`git log --grep=^Dev-Map: <id>` по всей истории, на каждый её коммит — свой
`git show --numstat`. Число проходов по истории росло с картой и историей сразу.

Контракт, который судится (настоящий `--по-истории` на стенде):
  * вызовов git за прогон — не больше трёх (`rev-parse --git-dir`, `log` тел и `log` счёта
    строк) и четыре на сверку дерева до и после суда (HEAD и правки), сколько бы задач и
    коммитов ни было;
  * счёт строк коммита (23.12.2026: 233 из 590 с) помнится между прогонами в LOG_DIR: второй
    прогон считает только новые коммиты, вердикт тот же; битая память — счёт заново;
  * вердикт прежний: крупная задача без спеки названа с ценой 6; три карточки
    коммита пачки делят его объём и долга не получают; задача без коммитов
    молчит; итог — «задач с долгом: 1 из 4 судимых», код 1;
  * долг старой карточки прощает только отметка docs/pipeline-debt.yaml: в пределах числа и
    пока после водораздела нет коммита кода; расти отметка не может;
  * у копии файла отметок нет: долг до водораздела назван, а красит только код после него.

Окружение своё: временный git-репозиторий с копией scripts/, свой harness.conf,
LOG_DIR; git — обёртка через PATH-дверь, пишет каждый вызов в журнал стенда.
Двери мутаций: PIPELINE_GATE_UNDER_TEST (check-pipeline.py) и
PIPELINE_PRICE_UNDER_TEST (pipeline.py) — пути к судимым копиям.

    python3 scripts/test_pipeline_history_one_pass.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent
GATE = Path(os.environ.get("PIPELINE_GATE_UNDER_TEST") or HERE / "check-pipeline.py").resolve()
PRICE = Path(os.environ.get("PIPELINE_PRICE_UNDER_TEST") or HERE / "pipeline.py").resolve()
sys.path.insert(0, str(HERE / "lib"))
from selftest_cases import Cases                          # noqa: E402
from stand import git_with                                 # noqa: E402

WORK = Path(tempfile.mkdtemp(prefix="pipeline-history-probe-"))
REPO = WORK / "repo"
LOG_DIR = WORK / "log"
BIN = WORK / "bin"
CALLS = WORK / "git-calls.txt"
REAL_GIT = shutil.which("git")
SMALL_TASKS = 6
TODAY = subprocess.run(["date", "+%Y-%m-%d"], capture_output=True, text=True).stdout.strip()

cases = Cases()


def environment():
    LOG_DIR.mkdir()
    BIN.mkdir()
    wrapper = BIN / "git"
    wrapper.write_text(f'#!/bin/bash\nprintf "%s\\n" "$*" >> "{CALLS}"\nexec "{REAL_GIT}" "$@"\n',
                       encoding="utf-8")
    wrapper.chmod(0o755)
    (WORK / "install.conf").write_text(f'LOG_DIR="{LOG_DIR}"\n', encoding="utf-8")
    (WORK / "harness.conf").write_text('PROD_PATHS="app/"\nGUARD_PATHS="scripts/hooks/"\n',
                                       encoding="utf-8")
    env = {k: v for k, v in os.environ.items()
           if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "HARNESS_PIPELINE_WHY",
                        "HARNESS_PIPELINE_FORCE", "HARNESS_PIPELINE_DEV_MAP", "HARNESS_GATE_RANGE")}
    env.update({
        "HARNESS_HOME": str(WORK / "home"),
        "HARNESS_INSTALL_CONF": str(WORK / "install.conf"),
        "HARNESS_CONF": str(WORK / "harness.conf"),
        "LOG_DIR": str(LOG_DIR),
        "HARNESS_LOG_DIR": str(LOG_DIR),
        "HARNESS_DOSKA": str(WORK / "doska.json"),
        "HARNESS_PAPERS_ROOT": str(REPO),
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
    })
    return env


git = partial(git_with(exe=REAL_GIT, config=("user.name=proba", "user.email=p@p"), timeout=120), REPO)


def commit(files, message):
    for name, text in files.items():
        (REPO / name).parent.mkdir(parents=True, exist_ok=True)
        (REPO / name).write_text(text, encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "--no-verify", "-m", message)


def card(task_id, started=True):
    when = f'        when: {{ started: "{TODAY}" }}\n' if started else ""
    return (f"      - id: {task_id}\n        status: test\n"
            f'        title: "Задача {task_id}"\n{when}')


def build_repo(env):
    (REPO / "scripts").mkdir(parents=True)
    for source in [*(SOURCE / "scripts").glob("*.py"), SOURCE / "scripts" / "check-secrets.sh"]:
        shutil.copy2(source, REPO / "scripts" / source.name)
    shutil.copy2(GATE, REPO / "scripts" / "check-pipeline.py")
    shutil.copy2(PRICE, REPO / "scripts" / "pipeline.py")
    shutil.copytree(SOURCE / "scripts" / "lib", REPO / "scripts" / "lib",
                    ignore=shutil.ignore_patterns("__pycache__"))
    (REPO / "harness" / "config").mkdir(parents=True)
    for name in ("pipeline.yaml", "security-check-list.yaml"):
        shutil.copy2(SOURCE / "harness" / "config" / name, REPO / "harness" / "config")
    small = [f"hr.small-{n}" for n in range(SMALL_TASKS)]
    batch = ["hr.batch-a", "hr.batch-b", "hr.batch-c"]
    cards = "".join(card(i) for i in small + batch + ["hr.silent"]) + card("hr.big", False)
    (REPO / "dev-map.yaml").write_text(
        "version: 1\nlines:\n  - id: core\n    layer: infra\n    tasks:\n" + cards,
        encoding="utf-8")
    git("init", "-q", "-b", "master")
    commit({}, "стенд")
    code = "".join(f"x{i} = {i}\n" for i in range(350))
    for n, task_id in enumerate(small):
        commit({f"docs/small-{n}.md": "строка\n"}, f"мелочь {n}\n\nDev-Map: {task_id}\n")
        commit({f"docs/small-{n}.md": "строка\nещё\n"}, f"ещё {n}\n\nDev-Map: {task_id}\n")
    commit({"app/batch.py": code},
           "пачка\n\n" + "".join(f"Dev-Map: {i}\n" for i in batch))
    commit({"app/big.py": code}, "крупная без спеки\n\nDev-Map: hr.big\n")
    return env


def run(env):
    CALLS.write_text("", encoding="utf-8")
    env = {**env, "PATH": f"{BIN}:{env.get('PATH', '')}"}
    done = subprocess.run([sys.executable, str(REPO / "scripts" / "check-pipeline.py"),
                           "--по-истории"], cwd=REPO, env=env, capture_output=True, text=True,
                          timeout=600)
    calls = [line for line in CALLS.read_text(encoding="utf-8").splitlines() if line]
    return done.returncode, done.stdout + done.stderr, calls


def debt_marks(env):
    """Долги hr.big и hr.silent уже в истории; водораздел — сегодня, поздние коммиты — 2099 год."""
    config = REPO / "harness" / "config" / "pipeline.yaml"
    marks = REPO / "docs" / "pipeline-debt.yaml"
    # Ключ живёт в настройке своей установки и у копии его может не быть: стенд кладёт свой.
    text = re.sub(r"(?m)^  водораздел_долга:.*\n", "", config.read_text(encoding="utf-8"))
    text, count = re.subn(r"(?m)^строгость:\n", f'строгость:\n  водораздел_долга: "{TODAY}"\n', text)
    cases.check("в pipeline.yaml есть секция строгость", 1, count)
    config.write_text(text, encoding="utf-8")

    def judged(content):
        marks.write_text(content, encoding="utf-8")
        code, out, _ = run(env)
        return code, [i for i in ("hr.big", "hr.silent") if f"  {i}: крупная" in out], out

    def late(files, message):
        os.environ["GIT_COMMITTER_DATE"] = "2099-01-02T00:00:00"
        try:
            commit(files, message)
        finally:
            del os.environ["GIT_COMMITTER_DATE"]

    # Файла отметок у копии нет: карту и историю она ведёт свою, а бумаг за прошлое с неё не спрашивали.
    code, out, _ = run(env)
    cases.check("файла отметок нет: долг до водораздела назван, но не красный", (0, True),
                (code, "старых до водораздела: 2" in out))
    late({"app/late.py": "z = 1\n"}, "поздний код без отметок\n\nDev-Map: hr.silent\n")
    code, out, _ = run(env)
    cases.check("файла отметок нет: код после водораздела судят целиком", (1, ["hr.silent"]),
                (code, [i for i in ("hr.big", "hr.silent") if f"  {i}: крупная" in out]))
    git("reset", "-q", "--hard", "HEAD~1")
    config.write_text(text, encoding="utf-8")
    cases.check("отметка прощает свою карточку, новую без отметки судят", (1, ["hr.silent"]),
                judged("hr.big: 1\n")[:2])
    code, _, out = judged("hr.big: 1\nhr.silent: 1\n")
    cases.check("все долги по отметкам: код 0, число названо", (0, True), (code, "старых по отметкам: 2" in out))
    base = git("rev-parse", "HEAD")
    commit({}, "отметки")
    ranged = {**env, "HARNESS_GATE_RANGE": f"{base}..HEAD"}
    cases.check("очередь: файл отметок появился в самой ветке — проходит", 0, run(ranged)[0])
    base = git("rev-parse", "HEAD")
    for name, content, want in (
            ("новая отметка", "hr.big: 1\nhr.silent: 1\nhr.batch-a: 1\n", "hr.batch-a: 0 → 1"),
            ("выросшая отметка", "hr.big: 2\nhr.silent: 1\n", "hr.big: 1 → 2")):
        commit({"docs/pipeline-debt.yaml": content}, name)
        code, out, _ = run({**env, "HARNESS_GATE_RANGE": f"{base}..HEAD"})
        cases.check(f"очередь: {name} уже в HEAD, база без неё — красный", (1, True), (code, want in out))
        git("reset", "-q", "--hard", base)
    code, out, _ = run({**env, "HARNESS_GATE_RANGE": f"{'0' * 39}1..HEAD"})
    cases.check("очередь: база не читается — красный, а не «файла не было»", (1, True),
                (code, "база отметок" in out))
    marks.unlink()
    code, out, _ = run(env)
    cases.check("файл отметок удалён — красный, а не прощение всем", (1, True), (code, "отметки удалены" in out))
    code, _, out = judged("hr.big: 2\nhr.silent: 1\n")
    cases.check("отметка выросла против HEAD — красный", (1, True), (code, "hr.big: 1 → 2" in out))
    code, _, out = judged("hr.big: 1\nhr.silent: 1\nhr.batch-a: 1\n")
    cases.check("новая отметка против HEAD — красный", (1, True), (code, "hr.batch-a: 0 → 1" in out))
    cases.check("битые отметки — красный, а не «долгов нет»", 1, judged("- hr.big\n")[0])
    late({"docs/pipeline-debt.yaml": "hr.big: 1\nhr.silent: 1\n", ".tasks/hr.big/note.md": "бумага\n"},
         "поздняя бумага\n\nDev-Map: hr.big\n")
    cases.check("поздняя бумага отметку не снимает", 0, judged("hr.big: 1\nhr.silent: 1\n")[0])
    late({"app/big.py": "x = 1\n"}, "поздний код\n\nDev-Map: hr.big\n")
    cases.check("поздний код снимает отметку: карточку судят целиком", (1, ["hr.big"]),
                judged("hr.big: 1\nhr.silent: 1\n")[:2])


def main():
    try:
        env = build_repo(environment())
        code, out, calls = run(env)
        tree_checks = [c for c in calls if c.endswith((" rev-parse HEAD", " diff --binary HEAD"))]
        cases.check("дерево сверено до и после суда: четыре вызова git", 4, len(tree_checks))
        reads = len(calls) - len(tree_checks)
        cases.check(f"вызовов git на суд не больше трёх (было {reads})", True, reads <= 3)
        if reads > 3:
            print("\n".join(calls[:8]))
        cases.check("вердикт: код 1 — долг крупной задачи", 1, code)
        cases.check("крупная без спеки названа с ценой 6", True,
                    "hr.big: крупная по всей истории (цена 6)" in out)
        cases.check("итог: долг у одной из четырёх судимых", True,
                    "задач с долгом: 1 из 4 судимых" in out)
        cases.check("карточки пачки делят объём и долга не получают", [],
                    [i for i in ("hr.batch-a", "hr.batch-b", "hr.batch-c") if i in out])
        cases.check("никто не «немой»: история прочитана", False, "СУДИТЬ НЕ УДАЛОСЬ" in out)
        if code != 1 or "(цена 6)" not in out:
            print(out)
        again = run(env)
        cases.check("второй прогон: код и вывод те же", (code, out), again[:2])
        cases.check("второй прогон: строки прежних коммитов не считаются", [],
                    [call for call in again[2] if "--numstat" in call])
        commit({"app/new.py": "".join(f"y{i} = {i}\n" for i in range(350))},
               "новая крупная\n\nDev-Map: hr.silent\n")
        fresh = run(env)
        cases.check("новый коммит посчитан: его задача крупная", True,
                    "hr.silent: крупная по всей истории" in fresh[1])
        memory = LOG_DIR / "pipeline-numstat.json"
        good = memory.read_text(encoding="utf-8") if memory.exists() else "{}"
        alien = json.dumps(dict.fromkeys(json.loads(good), 5))
        for label, text in (("битая", "{битый"), ("чужая: список", "[1, 2]"), ("чужая: не строки", alien)):
            memory.write_text(text, encoding="utf-8")
            cases.check(f"память {label} — счёт заново, вывод тот же", fresh[:2], run(env)[:2])
            cases.check(f"память {label} — переписана целой", json.loads(good),
                        json.loads(memory.read_text(encoding="utf-8")))
        memory.unlink()
        with ThreadPoolExecutor(4) as pool:
            together = list(pool.map(lambda _: run(env)[:2], range(4)))
        cases.check("четыре прогона разом без памяти: у всех тот же вывод", [fresh[:2]] * 4, together)
        cases.check("после них память цела, черновиков нет", (json.loads(good), [memory.name]),
                    (json.loads(memory.read_text(encoding="utf-8")),
                     [p.name for p in LOG_DIR.glob("pipeline-numstat*")]))
        debt_marks(env)
    finally:
        shutil.rmtree(WORK, ignore_errors=True)
    print(f"{'ЗЕЛЁНЫЙ' if cases.ok else 'КРАСНЫЙ'}: путей {cases.paths}, провалов {cases.failures}")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
