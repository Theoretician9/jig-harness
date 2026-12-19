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
  * та же строка в КОММИТЕ задачи долг даёт — суд безопасности на стенде жив.

Окружение своё: временный git-репозиторий с копией scripts/, свой harness.conf и LOG_DIR.
Дверь мутаций: PIPELINE_GATE_UNDER_TEST (check-pipeline.py), SECURITY_UNDER_TEST
(check-security.py) — пути к судимым копиям.

    python3 scripts/test_pipeline_history_ignores_index.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent
GATE = Path(os.environ.get("PIPELINE_GATE_UNDER_TEST") or HERE / "check-pipeline.py").resolve()
SECURITY = Path(os.environ.get("SECURITY_UNDER_TEST") or HERE / "check-security.py").resolve()
sys.path.insert(0, str(HERE / "lib"))
from selftest_cases import Cases                          # noqa: E402

WORK = Path(tempfile.mkdtemp(prefix="pipeline-history-index-probe-"))
REPO = WORK / "repo"
LOG_DIR = WORK / "log"
TODAY = subprocess.run(["date", "+%Y-%m-%d"], capture_output=True, text=True).stdout.strip()
NO_PAPER = "нет бумаги шага «безопасность»"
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


def git(*args):
    done = subprocess.run(["git", "-C", str(REPO), "-c", "user.name=proba", "-c",
                           "user.email=p@p", *args], capture_output=True, text=True, timeout=120)
    if done.returncode != 0:
        raise AssertionError(f"стенд: git {args[0]} упал: {done.stderr}")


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


def build_repo():
    (REPO / "scripts").mkdir(parents=True)
    # .sh тоже: правило секретов суда безопасности зовёт check-secrets.sh.
    for source in [*(SOURCE / "scripts").glob("*.py"), *(SOURCE / "scripts").glob("*.sh")]:
        shutil.copy2(source, REPO / "scripts" / source.name)
    shutil.copy2(GATE, REPO / "scripts" / "check-pipeline.py")
    shutil.copy2(SECURITY, REPO / "scripts" / "check-security.py")
    shutil.copytree(SOURCE / "scripts" / "lib", REPO / "scripts" / "lib",
                    ignore=shutil.ignore_patterns("__pycache__"))
    (REPO / "harness" / "config").mkdir(parents=True)
    for name in ("pipeline.yaml", "security-check-list.yaml"):
        shutil.copy2(SOURCE / "harness" / "config" / name, REPO / "harness" / "config")
    write({"dev-map.yaml": "version: 1\nlines:\n  - id: core\n    layer: infra\n    tasks:\n"
                           + card("hr.clean") + card("hr.touching"),
           "docs/spec.md": "# спека\n"})
    git("init", "-q", "-b", "master")
    commit({}, "стенд")
    code = "".join(f"x{i} = {i}\n" for i in range(350))
    commit({"app/clean.py": code}, "чистая крупная\n\nDev-Map: hr.clean\n")
    commit({"app/touching.py": code + TOUCHING_LINE}, "задевает класс\n\nDev-Map: hr.touching\n")
    # Индекс как в дереве ворот очереди: правка ветки лежит в индексе поверх HEAD.
    write({"app/branch.py": "import subprocess\n" + TOUCHING_LINE})
    git("add", "app/branch.py")


def task_block(out, task_id):
    """Строки вывода о задаче: её заголовок и беды под ним до следующей задачи."""
    rows, inside = [], False
    for row in out.splitlines():
        if row.startswith("  hr."):
            inside = row.startswith(f"  {task_id}:")
        if inside:
            rows.append(row)
    return "\n".join(rows)


def main():
    try:
        env = environment()
        build_repo()
        done = subprocess.run([sys.executable, str(REPO / "scripts" / "check-pipeline.py"),
                               "--по-истории"], cwd=REPO, env=env, capture_output=True,
                              text=True, timeout=600)
        out = done.stdout + done.stderr
        clean, touching = task_block(out, "hr.clean"), task_block(out, "hr.touching")
        cases.check("стенд: обе крупные задачи судимы (у них нет бумаг)", (True, True),
                    (bool(clean), bool(touching)))
        cases.check("строка в индексе не даёт долга «безопасность» чужой задаче", False,
                    NO_PAPER in clean)
        cases.check("строка в коммите задачи долг «безопасность» даёт", True,
                    NO_PAPER in touching)
        if not cases.ok:
            print(out)
    finally:
        shutil.rmtree(WORK, ignore_errors=True)
    print(f"{'ЗЕЛЁНЫЙ' if cases.ok else 'КРАСНЫЙ'}: путей {cases.paths}, провалов {cases.failures}")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
