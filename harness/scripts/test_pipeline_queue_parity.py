#!/usr/bin/env python3
"""Проба: локальный суд пайплайна совпадает с судом ворот очереди.

13.12 очередь отказала 14 веткам гейтом «пайплайн», хотя локально они прошли:
карточка трейлера была в plan, а отказ врал «трейлер не назвал ни одной»;
локально цена считалась по коммиту, очередь судит всю ветку; дверь FORCE
жила в окружении коммита и до ворот очереди не доходила.

Контракт, который судится:
  * А. Трейлер называет карточку не в wip/test — отказ называет её и статус:
    «карточка <id> в статусе <s> — переведи в wip …», без «не назвал ни одной»
    (и на commit-msg, и в очереди переменной HARNESS_PIPELINE_DEV_MAP);
  * Б. commit-msg судит цену ветки от merge-base с master вместе с индексом:
    два мелких коммита задачи без spec: на ветке — красный на втором; тот же
    мелкий коммит прямо на master — зелёный;
  * Г. Трейлер на карточку в plan при мелкой работе — код 0 и подсказка
    перевести карточку в wip;
  * В. commit-msg, прошедший с HARNESS_PIPELINE_FORCE и причиной, дописывает в
    сообщение трейлер «Pipeline-Door: <причина>»; без двери — не дописывает;
    обёртка git-commit-locked.sh не считает этот трейлер расхождением, а иную
    приписку — считает; merge-queue.gate_env даёт воротам дверь, только если
    трейлер есть в коммитах ветки, и причина несёт sha и ветку — она же уходит
    в журнал обходов.

Окружение своё: git-репозиторий во временном каталоге с копией scripts/.
Двери мутаций: PIPELINE_GATE_UNDER_TEST (check-pipeline.py), PIPELINE_PRICE_UNDER_TEST
(pipeline.py), MERGE_QUEUE_UNDER_TEST (merge-queue.py, рядом нужен lib/),
GIT_COMMIT_LOCKED_UNDER_TEST (git-commit-locked.sh).

    python3 scripts/test_pipeline_queue_parity.py
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from functools import partial
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent
UNDER_TEST = {
    "check-pipeline.py": os.environ.get("PIPELINE_GATE_UNDER_TEST"),
    "pipeline.py": os.environ.get("PIPELINE_PRICE_UNDER_TEST"),
    "git-commit-locked.sh": os.environ.get("GIT_COMMIT_LOCKED_UNDER_TEST"),
}
sys.path.insert(0, str(HERE / "lib"))
from selftest_cases import Cases                          # noqa: E402
from stand import git_run_with                             # noqa: E402

WORK = Path(tempfile.mkdtemp(prefix="pipeline-parity-probe-"))
REPO = WORK / "repo"
LOG_DIR = WORK / "log"
CONF = WORK / "harness.conf"
LOG_DIR.mkdir()
(WORK / "install.conf").write_text(f'LOG_DIR="{LOG_DIR}"\n', encoding="utf-8")
CONF.write_text('PROD_PATHS="app/"\nGUARD_PATHS="scripts/hooks/"\nAUTOMATION_LEVEL="full"\n',
                encoding="utf-8")
os.environ.update({
    "HARNESS_HOME": str(WORK / "home"),
    "HARNESS_INSTALL_CONF": str(WORK / "install.conf"),
    "HARNESS_CONF": str(CONF),
    "LOG_DIR": str(LOG_DIR),
    "HARNESS_LOG_DIR": str(LOG_DIR),
    "HARNESS_DOSKA": str(WORK / "doska.json"),
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "proba", "GIT_AUTHOR_EMAIL": "p@p",
    "GIT_COMMITTER_NAME": "proba", "GIT_COMMITTER_EMAIL": "p@p",
})
for door in ("HARNESS_PIPELINE_FORCE", "HARNESS_PIPELINE_WHY", "HARNESS_PIPELINE_DEV_MAP",
             "HARNESS_BACKLOG_OWNER_WORD", "HARNESS_MODE", "HARNESS_TASK",
             "HARNESS_COMMIT_LOCK_HELD", "GIT_INDEX_FILE"):
    os.environ.pop(door, None)

cases = Cases()
TODAY = subprocess.run(["date", "+%Y-%m-%d"], capture_output=True, text=True).stdout.strip()
WIP_IDS = ["hr.w1", "hr.w2", "hr.w3"]


run_git = git_run_with(check=False, timeout=60)
git = partial(run_git, REPO)


def card(task_id, status="wip", spec=True):
    rows = [f"      - id: {task_id}", f"        status: {status}",
            f'        title: "Задача {task_id}"', f'        summary: "образец пробы {task_id}"',
            f"        глубина: {{ уровень: крупная, характер: разработка, кем: смена, "
            f'когда: "{TODAY}" }}',
            f'        when: {{ started: "{TODAY}" }}']
    if spec:
        rows.append('        spec: "docs/spec.md"')
    return "\n".join(rows)


def map_text(cards_text):
    return ("version: 1\nqueue: []\nlayers:\n  - { id: infra, label: \"Инфра\", color: \"#5aa06a\" }\n"
            "lines:\n  - id: core\n    layer: infra\n    name: \"Ядро\"\n    tasks:\n"
            + "\n".join(cards_text) + "\n")


# hr.w2 — без spec: (её крупная работа красна), hr.p — в plan.
CARDS = [card(t, spec=t != "hr.w2") for t in WIP_IDS] + [card("hr.p", "plan")]


def build_repo():
    (REPO / "scripts" / "hooks").mkdir(parents=True)
    for source in [*(SOURCE / "scripts").glob("*.py"), *(SOURCE / "scripts").glob("*.sh")]:
        shutil.copy2(source, REPO / "scripts" / source.name)
    for name, path in UNDER_TEST.items():
        if path:
            shutil.copy2(path, REPO / "scripts" / name)
    shutil.copytree(SOURCE / "scripts" / "lib", REPO / "scripts" / "lib",
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(SOURCE / "scripts" / "hooks" / "guard_bash.py", REPO / "scripts" / "hooks")
    (REPO / "harness" / "config").mkdir(parents=True)
    shutil.copy2(SOURCE / "harness" / "config" / "pipeline.yaml", REPO / "harness" / "config")
    (REPO / "docs").mkdir()
    (REPO / "docs" / "spec.md").write_text("спека случая\n", encoding="utf-8")
    (REPO / "docs" / "spec-REVIEW.md").write_text("ревью спеки случая\n", encoding="utf-8")
    (REPO / "dev-map.yaml").write_text(map_text(CARDS), encoding="utf-8")
    (REPO / "app").mkdir()
    git("init", "-q", "-b", "master")
    git("add", "-A")
    git("commit", "-qm", "стенд")


def stage(args, env=None):
    done = subprocess.run([sys.executable, str(REPO / "scripts" / "check-pipeline.py"), *args],
                          capture_output=True, text=True, timeout=180, cwd=REPO,
                          env={**os.environ, **(env or {})})
    return done.returncode, done.stdout + done.stderr


_files = iter(range(10_000))


def stage_new_prod(lines):
    """Новый файл прода в индекс: цена 3 (прод) + 1 (новый) + строки // 100."""
    path = REPO / "app" / f"f{next(_files)}.py"
    path.write_text("".join(f"x{i} = {i}\n" for i in range(lines)), encoding="utf-8")
    git("add", str(path.relative_to(REPO)))


def commit_msg(message, env=None):
    path = WORK / "message.txt"
    path.write_text(message, encoding="utf-8")
    code, out = stage(["--commit-msg", str(path)], env)
    return code, out, path.read_text(encoding="utf-8")


def honest_text_cases():
    stage_new_prod(350)
    code, out, _ = commit_msg("правка\n\nDev-Map: hr.p\n")
    cases.check("А-1 commit-msg, трейлер на hr.p в plan, крупная работа: код 1", 1, code)
    cases.check("А-1 отказ называет карточку и статус: «карточка hr.p в статусе plan»",
                True, "карточка hr.p в статусе plan" in out)
    cases.check("А-1 отказ предлагает «переведи в wip» и не врёт «не назвал ни одной»",
                (True, False), ("переведи в wip" in out, "не назвал ни одной" in out))
    code, out = stage([], {"HARNESS_PIPELINE_DEV_MAP": "hr.p"})
    cases.check("А-2 очередь: трейлер ветки hr.p в plan — код 1, «карточка hr.p в статусе plan»",
                (1, True), (code, "карточка hr.p в статусе plan" in out))
    git("reset", "-q")


def branch_price_cases():
    # На master: мелкий коммит (цена 5) задачи без spec: — зелёный, как прежде.
    stage_new_prod(150)
    code, out, _ = commit_msg("правка на master\n\nDev-Map: hr.w2\n")
    cases.check("Б-1 мелкий коммит прямо на master (merge-base = HEAD): commit-msg 0", 0, code)
    git("commit", "-qm", "правка на master\n\nDev-Map: hr.w2\n", "--no-verify")

    git("checkout", "-qb", "helper")
    stage_new_prod(150)
    git("commit", "-qm", "первый шаг\n\nDev-Map: hr.w2\n", "--no-verify")
    stage_new_prod(150)
    code, out, _ = commit_msg("второй шаг\n\nDev-Map: hr.w2\n")
    cases.check("Б-2 ветка: два мелких коммита hr.w2 (вместе крупная) — commit-msg 1 про spec:",
                (1, True), (code, "spec:" in out))
    git("commit", "-qm", "второй шаг\n\nDev-Map: hr.w2\n", "--no-verify")
    git("checkout", "-q", "master")


def plan_hint_cases():
    stage_new_prod(50)
    code, out, _ = commit_msg("мелочь\n\nDev-Map: hr.p\n")
    cases.check("Г-1 мелкая работа, трейлер на hr.p в plan: код 0", 0, code)
    cases.check("Г-1 подсказка: «hr.p в статусе plan» и «wip»", True,
                "hr.p в статусе plan" in out and "wip" in out)
    git("commit", "-qm", "мелочь\n\nDev-Map: hr.p\n", "--no-verify")


def door_trailer_cases():
    stage_new_prod(50)
    door = {"HARNESS_PIPELINE_FORCE": "1", "HARNESS_PIPELINE_WHY": "стенд пробы"}
    code, _, text = commit_msg("с дверью\n\nDev-Map: hr.w1\n", door)
    cases.check("В-1 commit-msg с дверью: код 0, трейлер «Pipeline-Door: стенд пробы»",
                (0, True), (code, "Pipeline-Door: стенд пробы" in text))
    code, _, text = commit_msg("без двери\n\nDev-Map: hr.w1\n")
    cases.check("В-2 commit-msg без двери: трейлера Pipeline-Door нет", (0, False),
                (code, "Pipeline-Door:" in text))
    git("reset", "-q")


def wrapper_cases():
    where = WORK / "wrap"
    where.mkdir()
    run_git(where, "init", "-q", "-b", "master")
    hook = where / ".git" / "hooks" / "commit-msg"
    wrapper = REPO / "scripts" / "git-commit-locked.sh"
    for name, line, want in (("Pipeline-Door", "Pipeline-Door: стенд", 0),
                             ("иная приписка", "Other: стенд", 3)):
        hook.write_text(f"#!/bin/sh\nprintf '\\n{line}\\n' >> \"$1\"\n", encoding="utf-8")
        hook.chmod(0o755)
        (where / f"{len(name)}.txt").write_text(name, encoding="utf-8")
        run_git(where, "add", "-A")
        done = subprocess.run(["bash", str(wrapper), "-m", f"случай {name}"], cwd=where,
                              capture_output=True, text=True, timeout=120)
        cases.check(f"В-3 обёртка, хук дописал «{line}»: код {want}", want, done.returncode)


def queue_cases():
    queue = os.environ.get("MERGE_QUEUE_UNDER_TEST") or HERE / "merge-queue.py"
    spec = importlib.util.spec_from_file_location("merge_queue_parity_probe", queue)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    base = git("rev-parse", "master").stdout.strip()
    git("checkout", "-qb", "door-branch")
    stage_new_prod(350)
    git("commit", "-qm", "крупная через дверь\n\nDev-Map: hr.p\nPipeline-Door: стенд очереди\n",
        "--no-verify")
    door_sha = git("rev-parse", "HEAD").stdout.strip()
    stage_new_prod(10)
    git("commit", "-qm", "без двери\n\nDev-Map: hr.p\n", "--no-verify")
    tip = git("rev-parse", "HEAD").stdout.strip()
    git("checkout", "-q", "master")

    env = module.gate_env(REPO, base, tip)
    why = env.get("HARNESS_PIPELINE_WHY", "")
    cases.check("В-4 gate_env: трейлеры ветки и диапазон, как прежде",
                ("hr.p", f"{base}..{tip}"),
                (env.get("HARNESS_PIPELINE_DEV_MAP"), env.get("HARNESS_GATE_RANGE")))
    cases.check("В-4 gate_env: дверь открыта, причина несёт sha, ветку и «стенд очереди»",
                ("1", True, True, True),
                (env.get("HARNESS_PIPELINE_FORCE"), door_sha[:12] in why,
                 "door-branch" in why, "стенд очереди" in why))
    clean = module.gate_env(REPO, base, base)
    cases.check("В-5 gate_env: без трейлера в ветке двери нет", (None, None),
                (clean.get("HARNESS_PIPELINE_FORCE"), clean.get("HARNESS_PIPELINE_WHY")))

    git("read-tree", "-u", "-m", tip)
    code, out = stage([], env)
    git("read-tree", "-u", "-m", "HEAD")
    journal = LOG_DIR / "пайплайн-обходы.jsonl"
    rows = [json.loads(r) for r in journal.read_text(encoding="utf-8").splitlines() if r.strip()] \
        if journal.is_file() else []
    cases.check("В-6 ворота очереди с env двери: код 0, обход в журнале с sha и веткой",
                (0, True), (code, any(door_sha[:12] in r.get("почему", "")
                                      and "door-branch" in r.get("почему", "") for r in rows)))


def main():
    try:
        build_repo()
        honest_text_cases()
        branch_price_cases()
        plan_hint_cases()
        door_trailer_cases()
        wrapper_cases()
        queue_cases()
    finally:
        shutil.rmtree(WORK, ignore_errors=True)
    print(f"{'ЗЕЛЁНЫЙ' if cases.ok else 'КРАСНЫЙ'}: путей {cases.paths}, провалов {cases.failures}")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
