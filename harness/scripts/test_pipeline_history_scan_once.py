#!/usr/bin/env python3
"""Проба: `check-pipeline.py --по-истории` сканирует секреты дерева один раз за прогон.

Факт 23.12.2026: проверка ворот «пайплайн-история» шла час и держала очередь слияния.
Правило секретов шага «безопасность» звало check-secrets.sh по ВСЕМУ дереву на каждую
крупную задачу, хотя вход у вызовов один и тот же: дерево за прогон не меняется.

Контракт (настоящий `--по-истории` на стенде соседней пробы):
  * запусков check-secrets.sh — один и при двух судимых задачах, и при шести;
  * находка достаётся той задаче, чей коммит внёс строку, и только ей;
  * другой корень — другой вход: сканируется сам; вне области прогона память не живёт;
  * правки задачи читает один `git show` на все её коммиты (23.12.2026: 672 вызова, 148 с):
    строки обоих коммитов на месте, а у задачи без коммитов правок нет;
  * коммиты задачи из одного прохода истории — те же, что у `git log --grep`;
  * коммит или правка отслеживаемого файла посреди прогона — красное «дерево сменилось»,
    а не вердикт по смеси старого и нового (24.12.2026).

Двери мутаций — у соседней пробы: PIPELINE_GATE_UNDER_TEST, SECURITY_UNDER_TEST.

    python3 scripts/test_pipeline_history_scan_once.py
"""
import importlib.util
import secrets
import shutil
import subprocess
import sys

import test_pipeline_history_ignores_index as stand

BIN = stand.WORK / "bin"
CALLS = stand.WORK / "bash-calls.txt"
REAL_BASH = shutil.which("bash")
MORE_TASKS = [f"hr.more-{n}" for n in range(4)]
LEAKY = "hr.more-2"
LEAKY_FILE = f"app/{LEAKY}.py"
TWICE = "hr.twice"
MOVED = "дерево сменилось посреди прогона"

cases = stand.cases


def counting_bash():
    BIN.mkdir()
    wrapper = BIN / "bash"
    wrapper.write_text(f'#!{REAL_BASH}\nprintf "%s\\n" "$*" >> "{CALLS}"\n'
                       f'[ -z "$MID_RUN" ] || eval "$MID_RUN"\nexec "{REAL_BASH}" "$@"\n',
                       encoding="utf-8")
    wrapper.chmod(0o755)


def judge(env):
    """(вывод суда истории, число запусков скана секретов, код)."""
    CALLS.write_text("", encoding="utf-8")
    done = subprocess.run([sys.executable, str(stand.REPO / "scripts" / "check-pipeline.py"),
                           "--по-истории"], cwd=stand.REPO, capture_output=True, text=True,
                          env={**env, "PATH": f"{BIN}:{env['PATH']}"}, timeout=600)
    calls = CALLS.read_text(encoding="utf-8").splitlines()
    return done.stdout + done.stderr, sum("check-secrets.sh" in call for call in calls), done.returncode


def add_tasks():
    card_map = stand.REPO / "dev-map.yaml"
    stand.commit({"dev-map.yaml": card_map.read_text(encoding="utf-8")
                  + "".join(map(stand.card, MORE_TASKS))}, "карточки")
    code = "".join(f"y{i} = {i}\n" for i in range(350))
    # Значение собирается здесь: литерал в пробе сам был бы находкой скана.
    leak = f'{"tok" + "en"} = "{secrets.token_hex(12)}"\n'
    for task_id in MORE_TASKS:
        stand.commit({f"app/{task_id}.py": code + (leak if task_id == LEAKY else "")},
                     f"крупная\n\nDev-Map: {task_id}\n")


def security_module():
    spec = importlib.util.spec_from_file_location("security_once",
                                                  stand.REPO / "scripts" / "check-security.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def judge_in_process():
    security = security_module()
    checklist = security.load_checklist()
    scans = []
    real_run = subprocess.run

    def counted(command, *args, **kwargs):
        if "check-secrets.sh" in " ".join(map(str, command)):
            scans.append(command)
        return real_run(command, *args, **kwargs)

    def leaks(task_id, root=stand.REPO):
        found, _ = security.run_rules(task_id, root, checklist, staged=False)
        return [f["file"] for f in found if f["rule"] == "secrets"]

    other = stand.WORK / "other"
    stand.git("clone", "-q", str(stand.REPO), str(other))
    plain = {task_id: security.task_commits(task_id, stand.REPO) for task_id in MORE_TASKS}
    security.subprocess.run = counted
    try:
        with security.run_cache_scope():
            cases.check("находка секрета — у задачи, внёсшей строку", [LEAKY_FILE], leaks(LEAKY))
            cases.check("чужая находка соседней задаче не достаётся", [], leaks(MORE_TASKS[0]))
            cases.check("один корень — один скан", 1, len(scans))
            cases.check("находка есть и в другом корне", [LEAKY_FILE], leaks(LEAKY, other))
            cases.check("другой корень сканируется сам", 2, len(scans))
            cases.check("коммиты задач из одного прохода те же, что у git log --grep", plain,
                        {i: security.task_commits(i, stand.REPO) for i in MORE_TASKS})
        leaks(LEAKY)
        cases.check("вне области прогона скан идёт заново", 3, len(scans))
    finally:
        security.subprocess.run = real_run
    judge_added_lines(security)


def judge_added_lines(security):
    for n in (1, 2):
        stand.commit({"app/twice.py": f"a = {n}\n", f"app/twice-{n}.py": f"b = {n}\n"},
                     f"правка {n}\n\nDev-Map: {TWICE}\n")
    calls, real_git = [], security.git

    def counted(root, *args):
        calls.append(args[0])
        return real_git(root, *args)

    security.git = counted
    try:
        lines = security.added_lines(TWICE, stand.REPO, staged=False)
        cases.check("два коммита задачи — один git show", 1, calls.count("show"))
        cases.check("строки обоих коммитов, новее первыми",
                    {"app/twice.py": [(1, "a = 2"), (1, "a = 1")], "app/twice-1.py": [(1, "b = 1")],
                     "app/twice-2.py": [(1, "b = 2")]}, lines)
        cases.check("у задачи без коммитов правок нет", {},
                    security.added_lines("hr.no-commits", stand.REPO, staged=False))
    finally:
        security.git = real_git


def judge_moved_tree(env):
    """Бумаги закрыты дверью карточек — спокойный прогон зелёный; правит дерево обёртка bash,
    когда суд зовёт скан секретов."""
    card_map = stand.REPO / "dev-map.yaml"
    door = "        обход_пайплайна: стенд судит смену дерева, а не бумаги задач\n        spec: "
    stand.commit({"dev-map.yaml": card_map.read_text(encoding="utf-8").replace("        spec: ", door)}, "дверь")
    stand.write({"app/twice.py": "a = 3\n"})  # правлен до прогона: `git status` новой правки не покажет

    def run(change=""):
        out, _, code = judge({**env, "MID_RUN": f"cd '{stand.REPO}' && {change}" if change else ""})
        return "[пайплайн-история] чисто" in out, MOVED in out.splitlines()[-1], code

    cases.check("спокойное дерево — зелёное", (True, False, 0), run())
    cases.check("правка файла посреди прогона — красное", (True, True, 1), run("echo 'a = 4' >> app/twice.py"))
    cases.check("коммит посреди прогона — красное", (True, True, 1),
                run("git -c user.name=p -c user.email=p@p commit -q --no-verify --allow-empty -m чужой"))


def main():
    try:
        env = stand.environment()
        stand.build_repo()
        counting_bash()
        out, scans, _ = judge(env)
        cases.check("стенд: судимы две задачи", True, "из 2 судимых" in out)
        cases.check("две задачи — один скан дерева", 1, scans)
        add_tasks()
        out, scans, _ = judge(env)
        cases.check("стенд: судимы шесть задач", True, "из 6 судимых" in out)
        cases.check("шесть задач — тот же один скан", 1, scans)
        cases.check("долг «безопасность» — у задачи с секретом", True,
                    stand.NO_PAPER in stand.task_block(out, LEAKY))
        cases.check("у соседней чистой задачи долга «безопасность» нет", False,
                    stand.NO_PAPER in stand.task_block(out, MORE_TASKS[0]))
        if not cases.ok:
            print(out)
        judge_in_process()
        judge_moved_tree(env)
    finally:
        shutil.rmtree(stand.WORK, ignore_errors=True)
    print(f"{'ЗЕЛЁНЫЙ' if cases.ok else 'КРАСНЫЙ'}: путей {cases.paths}, провалов {cases.failures}")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
