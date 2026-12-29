#!/usr/bin/env python3
"""Проба: `check-pipeline.py --по-истории` судит историю задач, а не индекс git.

Факт 19.12.2026: очередь слияния дважды отказала ветке одного переключателя режима красной
«пайплайн-история» — «задач с долгом: 23 из 224», у старых крупных задач «нет бумаги
шага «безопасность»». Та же ветка локально и master были зелёными. Причина: дерево
ворот очереди стоит на HEAD=base с индексом ветки (`read-tree --reset -u <tip>`), а суд
шага «безопасность» (check-security: added_lines, отпечаток) добавлял `git diff --cached`
к строкам КАЖДОЙ задачи. Вся ветка, задевшая классы безопасности, приписывалась каждой
крупной задаче истории.

Контракт (настоящий `--по-истории` на стенде):
  * строка в индексе, задевающая класс безопасности, НЕ даёт долга «безопасность»
    задаче, чьи коммиты класс не задевали;
  * та же строка в КОММИТЕ задачи долг даёт — суд безопасности на стенде жив;
  * бумага безопасности, чей отпечаток сходился на коммите подписи, от чужой правки тех же
    строк не стареет; свой коммит кода после подписи и отпечаток, не сходившийся никогда, — долг.

Окружение своё: временный git-репозиторий с копией scripts/, свой harness.conf и LOG_DIR.
Дверь мутаций: PIPELINE_GATE_UNDER_TEST (check-pipeline.py), SECURITY_UNDER_TEST
(check-security.py) — пути к судимым копиям.

    python3 scripts/test_pipeline_history_ignores_index.py
"""
import hashlib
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
GATE = Path(os.environ.get("PIPELINE_GATE_UNDER_TEST") or HERE / "check-pipeline.py").resolve()
SECURITY = Path(os.environ.get("SECURITY_UNDER_TEST") or HERE / "check-security.py").resolve()
sys.path.insert(0, str(HERE / "lib"))
from selftest_cases import Cases                          # noqa: E402
from stand import git_with                                 # noqa: E402

WORK = Path(tempfile.mkdtemp(prefix="pipeline-history-index-probe-"))
REPO = WORK / "repo"
LOG_DIR = WORK / "log"
TODAY = subprocess.run(["date", "+%Y-%m-%d"], capture_output=True, text=True).stdout.strip()
NO_PAPER = "нет бумаги шага «безопасность»"
WHERE_BAD = "место ответа вне задачи"
LAST_LINE = 351
STALE = "отпечаток не совпал"
SIGNED = ("hr.foreign", "hr.own", "hr.never", "hr.papers")
TOUCHING_LINE = "subprocess.run(command, shell=True)\n"

cases = Cases()


def environment():
    LOG_DIR.mkdir()
    (WORK / "install.conf").write_text(f'LOG_DIR="{LOG_DIR}"\n', encoding="utf-8")
    (WORK / "harness.conf").write_text('PROD_PATHS="app/"\nGUARD_PATHS="scripts/hooks/"\n',
                                       encoding="utf-8")
    env = {k: v for k, v in os.environ.items()
           if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "HARNESS_PIPELINE_WHY",
                        "HARNESS_PIPELINE_FORCE", "HARNESS_PIPELINE_DEV_MAP",
                        "SECURITY_CHECKLIST")}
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


git = partial(git_with(config=("user.name=proba", "user.email=p@p"), timeout=120), REPO)


def write(files):
    for name, text in files.items():
        (REPO / name).parent.mkdir(parents=True, exist_ok=True)
        (REPO / name).write_text(text, encoding="utf-8")


def commit(files, message):
    write(files)
    git("add", "-A")
    git("commit", "-q", "--no-verify", "-m", message)


def card(task_id):
    return (f"      - id: {task_id}\n        status: test\n"
            f'        title: "Задача {task_id}"\n        spec: docs/spec.md\n'
            f'        when: {{ started: "{TODAY}" }}\n')


def build_repo(signed=()):
    (REPO / "scripts").mkdir(parents=True)
    # .sh тоже: правило секретов суда безопасности зовёт check-secrets.sh.
    for source in [*(SOURCE / "scripts").glob("*.py"), *(SOURCE / "scripts").glob("*.sh")]:
        shutil.copy2(source, REPO / "scripts" / source.name)
    shutil.copy2(GATE, REPO / "scripts" / "check-pipeline.py")
    shutil.copy2(SECURITY, REPO / "scripts" / "check-security.py")
    # Печать бумаги судит сторож модели.
    (REPO / "scripts" / "hooks").mkdir()
    shutil.copy2(SOURCE / "scripts" / "hooks" / "model_guard.py", REPO / "scripts" / "hooks")
    shutil.copytree(SOURCE / "scripts" / "lib", REPO / "scripts" / "lib",
                    ignore=shutil.ignore_patterns("__pycache__"))
    (REPO / "harness" / "config").mkdir(parents=True)
    for name in ("pipeline.yaml", "security-check-list.yaml"):
        shutil.copy2(SOURCE / "harness" / "config" / name, REPO / "harness" / "config")
    write({"dev-map.yaml": "version: 1\nlines:\n  - id: core\n    layer: infra\n    tasks:\n"
                           + card("hr.clean") + card("hr.touching") + "".join(map(card, signed)),
           "docs/spec.md": "# спека\n",
           ".gitignore": "__pycache__/\n"})
    git("init", "-q", "-b", "master")
    commit({}, "стенд")
    code = "".join(f"x{i} = {i}\n" for i in range(350))
    commit({"app/clean.py": code}, "чистая крупная\n\nDev-Map: hr.clean\n")
    commit({"app/touching.py": code + TOUCHING_LINE}, "задевает класс\n\nDev-Map: hr.touching\n")
    if signed:
        sign_then_change(signed, code)
    # Индекс как в дереве ворот очереди: правка ветки лежит в индексе поверх HEAD.
    write({"app/branch.py": "import subprocess\n" + TOUCHING_LINE})
    git("add", "app/branch.py")


def sign_then_change(signed, code):
    for task_id in signed:
        sign(task_id, code)
    # Файл короче подписанного: места ответа на LAST_LINE в нём уже нет.
    after_signing = "x7 = 70\n" + TOUCHING_LINE
    commit({"app/foreign.py": after_signing}, "чужая правка строк задачи")
    commit({"app/own.py": after_signing}, "своя правка после подписи\n\nDev-Map: hr.own\n")
    commit({"app/papers.py": after_signing}, "чужая правка строк задачи")
    commit({".tasks/hr.papers/журнал.md": "итог\n"}, "журнал после подписи\n\nDev-Map: hr.papers\n")


def fingerprint(task_id):
    spec = importlib.util.spec_from_file_location("security_of_stand", REPO / "scripts" / "check-security.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.code_fingerprint(task_id, REPO, "head")


def journal(name, **row):
    with open(LOG_DIR / name, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def sign(task_id, code):
    """Код задачи и бумага с печатью; у hr.never отпечаток не сходился и в день подписи."""
    commit({f"app/{task_id[3:]}.py": code + TOUCHING_LINE}, f"код\n\nDev-Map: {task_id}\n")
    value = "0" * 64 if task_id == "hr.never" else fingerprint(task_id)
    paper = f".tasks/{task_id}/безопасность.yaml"
    commit({paper: f'fingerprint_version: 2\ncode_fingerprint: "{value}"\nclasses: {{injection: {{touched: true, '
                   f'answers: [{{id: стенд, where: "app/{task_id[3:]}.py:{LAST_LINE + (task_id == "hr.papers")}"}}]}}}}\n'},
           f"бумага\n\nDev-Map: {task_id}\n")
    agent = f"agent-{task_id}"
    journal("skills.jsonl", skill="security-check", источник="хук", успех=True, агент=agent, ts=TODAY)
    journal("artifact-seals.jsonl", file=paper, источник="хук", agent=agent, model="claude-opus-5",
            sha256=hashlib.sha256((REPO / paper).read_bytes()).hexdigest(), ts=TODAY)


def task_block(out, task_id):
    """Строки вывода о задаче: её заголовок и беды под ним до следующей задачи."""
    rows, inside = [], False
    for row in out.splitlines():
        if row.startswith("  hr."):
            inside = row.startswith(f"  {task_id}:")
        if inside:
            rows.append(row)
    return "\n".join(rows)


def judge(env):
    done = subprocess.run([sys.executable, str(REPO / "scripts" / "check-pipeline.py"), "--по-истории"],
                          cwd=REPO, env=env, capture_output=True, text=True, timeout=600)
    return done.stdout + done.stderr


def main():
    try:
        env = environment()
        os.environ.update(env)
        build_repo(SIGNED)
        out = judge(env)
        clean, touching = task_block(out, "hr.clean"), task_block(out, "hr.touching")
        cases.check("стенд: обе крупные задачи судимы (у них нет бумаг)", (True, True),
                    (bool(clean), bool(touching)))
        cases.check("строка в индексе не даёт долга «безопасность» чужой задаче", False,
                    NO_PAPER in clean)
        cases.check("строка в коммите задачи долг «безопасность» даёт", True,
                    NO_PAPER in touching)
        cases.check("бумаги стенда запечатаны: суд дошёл до отпечатка", False,
                    any("не запечатан" in task_block(out, i) for i in SIGNED))
        for task_id, name, want in (
                ("hr.foreign", "чужая правка строк после подписи бумагу не старит", False),
                ("hr.papers", "свой коммит одних бумаг после подписи её не старит", False),
                ("hr.own", "свой коммит кода после подписи старит", True),
                ("hr.never", "отпечаток не сходился и на подписи — долг", True)):
            block = task_block(out, task_id)
            cases.check(name, (True, want), (bool(block), STALE in block))
        cases.check("место ответа было на подписи — чужое укорачивание файла не долг", False,
                    WHERE_BAD in task_block(out, "hr.foreign"))
        cases.check("места ответа не было и на подписи — долг", True,
                    WHERE_BAD in task_block(out, "hr.papers"))
        memory = LOG_DIR / "security-fingerprints.json"
        known = json.loads(memory.read_text(encoding="utf-8")) if memory.exists() else {}
        # Подписи hr.foreign, hr.papers, hr.never и дерево HEAD у hr.own и hr.never.
        cases.check("отпечатки запомнены", 5, len(known))
        cases.check("прогон с памятью: вердикт тот же", out, judge(env))
        memory.write_text(json.dumps(dict.fromkeys(known, "f" * 64)), encoding="utf-8")
        cases.check("ответ берётся из памяти: подменённая память старит бумагу", True,
                    STALE in task_block(judge(env), "hr.foreign"))
        memory.write_text("{битый", encoding="utf-8")
        cases.check("битая память — счёт заново, вердикт тот же", out, judge(env))
        if not cases.ok:
            print(out)
    finally:
        shutil.rmtree(WORK, ignore_errors=True)
    print(f"{'ЗЕЛЁНЫЙ' if cases.ok else 'КРАСНЫЙ'}: путей {cases.paths}, провалов {cases.failures}")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
