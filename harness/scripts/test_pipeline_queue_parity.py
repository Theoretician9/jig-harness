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
    в журнал обходов;
  * К. В пачке цена карточки — по её коммитам диапазона HARNESS_GATE_RANGE, а не
    по всей пачке: мелкая карточка без spec: рядом с крупной проходит. Крупная без
    spec: отказана и в пачке, и мелкими коммитами; коммит без трейлера и строки
    индекса, которых нет в коммитах, вменены каждой карточке; коммит с двумя
    трейлерами — каждой целиком. commit-msg меряет ветку так же. id, которого нет в
    карте, — не карточка: коммит ничей. Переименование объёма не переносит, дверь с
    HARNESS_PIPELINE_DOOR_CARDS открыта только этим карточкам, а крупный итог без
    единой крупной карточки — предупреждение с именами;
  * П. Собранный документ (`собирает:` реестра на основании диапазона) цены карточке не
    добавляет, чей бы коммит его ни принёс; собранный лишь частично (`собирает_частично:`) — в цене. Код рядом с ним в ничьём коммите, коммит с темой
    очереди и документ, который собранным объявила сама ветка, вменяются как прежде.
  * З. Опасный код диапазона без хозяина не остаётся: коммит уже закрытой карточки (test, done) требует её
    бумаги безопасности, рядом с закрытием соседа и без него; коммит без карточки карты — отказ с его sha.
    Безобидный коммит закрытой карточки и опасный код карточки в работе проходят. Ворота и суд истории
    с тем же диапазоном говорят одно.

Окружение своё: git-репозиторий во временном каталоге с копией scripts/.
Двери мутаций: PIPELINE_GATE_UNDER_TEST (check-pipeline.py), PIPELINE_PRICE_UNDER_TEST
(pipeline.py), MERGE_QUEUE_UNDER_TEST (merge-queue.py, рядом нужен lib/),
GIT_COMMIT_LOCKED_UNDER_TEST (git-commit-locked.sh).

    python3 scripts/test_pipeline_queue_parity.py [--случай собранные|закрытые]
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
             "HARNESS_PIPELINE_DOOR_CARDS",
             "HARNESS_GATE_RANGE", "HARNESS_BACKLOG_OWNER_WORD", "HARNESS_MODE", "HARNESS_TASK",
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
    for name in ("pipeline.yaml", "security-check-list.yaml"):
        shutil.copy2(SOURCE / "harness" / "config" / name, REPO / "harness" / "config")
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


def door_card_cases(module, base):
    """Дверь коммита открыта его карточкам, а не всей пачке: gate_env называет их списком."""
    def cards_of(name, *messages):
        git("checkout", "-qb", name, base)
        for message in messages:
            git("commit", "-qm", message, "--allow-empty", "--no-verify")
        tip = git("rev-parse", "HEAD").stdout.strip()
        git("checkout", "-q", "master")
        env = module.gate_env(REPO, base, tip)
        return env.get("HARNESS_PIPELINE_FORCE"), env.get("HARNESS_PIPELINE_DOOR_CARDS")

    door_w1 = "первая\n\nDev-Map: hr.w1\nPipeline-Door: стенд\n"
    plain_w2 = "вторая\n\nDev-Map: hr.w2\n"
    ownerless = "ничья\n\nPipeline-Door: стенд\n"
    cases.check("В-7 gate_env: дверь на hr.w1 — hr.w2 в списке карточек двери нет", ("1", "hr.w1"),
                cards_of("door-one", door_w1, plain_w2))
    cases.check("В-7 gate_env: двери обеих — обе, каждая раз", ("1", {"hr.w1", "hr.w2"}, 2),
                (lambda force, ids: (force, set((ids or "").split()), len((ids or "").split())))(
                    *cards_of("door-both", door_w1, door_w1, plain_w2 + "Pipeline-Door: стенд\n")))
    cases.check("В-7 gate_env: дверь без трейлера карточки — списка нет, дверь общая", ("1", None),
                cards_of("door-ownerless", door_w1, ownerless))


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
    door_card_cases(module, base)

    git("read-tree", "-u", "-m", tip)
    code, out = stage([], env)
    git("read-tree", "-u", "-m", "HEAD")
    journal = LOG_DIR / "пайплайн-обходы.jsonl"
    rows = [json.loads(r) for r in journal.read_text(encoding="utf-8").splitlines() if r.strip()] \
        if journal.is_file() else []
    cases.check("В-6 ворота очереди с env двери: код 0, обход в журнале с sha и веткой",
                (0, True), (code, any(door_sha[:12] in r.get("почему", "")
                                      and "door-branch" in r.get("почему", "") for r in rows)))


def write_prod(name, lines, mark="x"):
    path = REPO / "app" / name
    path.parent.mkdir(exist_ok=True)      # git убирает опустевший каталог при переходе на master
    path.write_text("".join(f"{mark}{i} = {i}\n" for i in range(lines)), encoding="utf-8")
    git("add", str(path.relative_to(REPO)))


def judge_batch(name, commits, env=None, extra=None, subject="шаг"):
    """Суд пачки, как у ворот очереди: HEAD — основание, в индексе — вершина ветки.

    commits — [(карточки, файл, строк, метка)], строка вместо числа — новое имя файла;
    extra — (файл, строк, метка) в индексе сверх вершины. env дополняет переменные ворот, значение None снимает переменную."""
    base = git("rev-parse", "master").stdout.strip()
    git("checkout", "-qb", name, "master")
    for ids, file_name, lines, mark in commits:
        if isinstance(lines, str):
            git("mv", f"app/{file_name}", f"app/{lines}")
        else:
            write_prod(file_name, lines, mark)
        git("commit", "-qm", f"{subject}\n\n" + "".join(f"Dev-Map: {i}\n" for i in ids), "--no-verify")
    tip = git("rev-parse", "HEAD").stdout.strip()
    git("checkout", "-q", "master")
    git("read-tree", "-u", "-m", "HEAD", tip)
    if extra:
        write_prod(*extra)
    named = dict.fromkeys(i for ids, *_ in commits for i in ids)
    gate = {"HARNESS_PIPELINE_DEV_MAP": " ".join(named), "HARNESS_GATE_RANGE": f"{base}..{tip}",
            **(env or {})}
    code, out = stage([], {k: v for k, v in gate.items() if v is not None})
    git("reset", "-q", "--hard", "master")
    return code, out


def batch_price_cases():
    small = (["hr.w2"], "small.py", 20, "s")
    large = (["hr.w1"], "large.py", 350, "l")
    code, out = judge_batch("k1", [small, large])
    cases.check("К-1 пачка: мелкая hr.w2 без spec: и крупная hr.w1 со spec: — код 0", 0, code)
    cases.check("К-1 цена каждой своя: hr.w2 — 4, hr.w1 — 7", (True, True),
                ("hr.w2: в пачке обычная (цена 4)" in out, "hr.w1: в пачке крупная (цена 7)" in out))
    code, out = judge_batch("k2", [(["hr.w1"], "a.py", 20, "a"), (["hr.w2"], "b.py", 350, "b")])
    cases.check("К-2 пачка: крупная hr.w2 без spec: — код 1, отказ называет её", (1, True),
                (code, "hr.w2: задача крупная (цена 7" in out))
    code, out = judge_batch("k3", [large, *((["hr.w2"], "grown.py", 90 * i, "p") for i in range(1, 5))])
    cases.check("К-3 крупная hr.w2 четырьмя коммитами по 90 строк — сумма, код 1",
                (1, True), (code, "hr.w2: задача крупная" in out))
    code, out = judge_batch("k4", [small, ([], "nobody.py", 350, "n")])
    cases.check("К-4 крупный коммит без трейлера вменён карточке пачки — код 1", (1, True),
                (code, "hr.w2: задача крупная" in out))
    cases.check("К-4 вывод называет, кому он вменён", True,
                "без трейлера Dev-Map" in out and "вменены каждой карточке: hr.w2" in out)
    code, out = judge_batch("k5", [(["hr.w1", "hr.w2"], "both.py", 250, "d")])
    cases.check("К-5 коммит с двумя трейлерами: цена 6 каждой целиком, не доля — код 1", (1, True),
                (code, "hr.w2: задача крупная (цена 6" in out))
    code, out = judge_batch("k6", [small, large], {"HARNESS_GATE_RANGE": None})
    cases.check("К-6 без диапазона — как раньше: цена всего индекса, код 1", (1, True),
                (code, "hr.w2: задача крупная" in out))
    code, out = judge_batch("k7", [small, large], {"HARNESS_GATE_RANGE": "нет..такого"})
    cases.check("К-7 диапазон не прочитан — цена всего индекса, код 1", (1, True),
                (code, "hr.w2: задача крупная" in out))
    code, out = judge_batch("k8", [small], extra=("extra.py", 350, "e"))
    cases.check("К-8 строки индекса вне коммитов диапазона вменены карточке — код 1", (1, True),
                (code, "hr.w2: задача крупная" in out))
    code, out = judge_batch("k9", [(["hr.w1"], "c.py", 20, "c"), (["hr.p"], "d.py", 350, "d")])
    cases.check("К-9 крупная карточка в plan рядом с мелкой в wip — код 1, названа", (1, True),
                (code, "карточка hr.p в статусе plan" in out))
    code, _ = judge_batch("k10", [large, *((["hr.w2"], "again.py", 90, mark) for mark in "abcd")])
    cases.check("К-10 файл, переписанный четырьмя коммитами, — строки итога, код 0", 0, code)
    code, out = judge_batch("k12", [large, (["hr.w2"], "large.py", 370, "l")])
    cases.check("К-12 «новый файл» — у создавшей карточки: дописавшая hr.w2 стоит 3", (0, True),
                (code, "hr.w2: в пачке обычная (цена 3)" in out))

    git("checkout", "-qb", "k11", "master")
    write_prod("k11.py", 350)
    git("commit", "-qm", "крупная\n\nDev-Map: hr.w1\n", "--no-verify")
    write_prod("k11-small.py", 20)
    code, _, _ = commit_msg("мелочь\n\nDev-Map: hr.w2\n")
    cases.check("К-11 commit-msg: мелкий коммит hr.w2 на ветке с крупной hr.w1 — код 0", 0, code)
    write_prod("k11-small.py", 350)
    code, _, _ = commit_msg("крупная\n\nDev-Map: hr.w2\n")
    cases.check("К-11 commit-msg: крупный коммит hr.w2 на той же ветке — код 1", 1, code)
    git("reset", "-q", "--hard", "master")
    git("checkout", "-q", "master")


def own_work_cases():
    """Чьё это: выдуманные id, переименование, создатель файла, ничьи строки."""
    write_prod("base.py", 150, "b")
    write_prod("renamed.py", 600, "r")
    git("commit", "-qm", "файлы основания", "--no-verify")
    small = (["hr.w2"], "small.py", 20, "s")

    code, _ = judge_batch("b1", [([f"hr.x{i}"], "ghost.py", 190 * i, "g") for i in (1, 2, 3)])
    cases.check("Б1-1 крупная работа под тремя id, которых нет в карте, — код 1", 1, code)
    code, out = judge_batch("b2", [(["hr.w2"], "mix.py", 190, "m"), (["hr.x1"], "mix.py", 380, "m")])
    cases.check("Б1-2 коммит с id не из карты вменён карточке пачки — код 1, названа", (1, True),
                (code, "hr.w2: задача крупная" in out))
    git("checkout", "-qb", "b3", "master")
    codes = []
    for i in (1, 2, 3):
        write_prod("ghost.py", 190 * i, "g")
        message = f"шаг\n\nDev-Map: hr.x{i}\n"
        codes.append(commit_msg(message)[0])
        git("commit", "-qm", message, "--no-verify")
    git("checkout", "-q", "master")
    cases.check("Б1-3 commit-msg: те же три коммита — второй и третий красные", [0, 1, 1], codes)

    code, out = judge_batch("v1", [(["hr.w1"], "renamed.py", "after.py", ""),
                                   (["hr.w1"], "after.py", 950, "r"), small])
    cases.check("В1-1 hr.w1 переименовала и дописала 350 строк: hr.w2 стоит 4, код 0", (0, True),
                (code, "hr.w2: в пачке обычная (цена 4)" in out))
    code, out = judge_batch("v2", [(["hr.w1"], "renamed.py", 950, "r"),
                                   (["hr.w1"], "renamed.py", "after.py", ""), small])
    cases.check("В1-2 сначала дописала, потом переименовала — то же", (0, True),
                (code, "hr.w2: в пачке обычная (цена 4)" in out))

    code, _ = judge_batch("m1", [(["hr.w1"], "empty.py", 0, ""), (["hr.w2"], "empty.py", 250, "e")])
    cases.check("М1 пустой файл создала hr.w1, строки вписала hr.w2 — цена 6, код 1", 1, code)
    code, _ = judge_batch("n1", [(["hr.w2"], "base.py", 160, "b"), ([], "nobody.py", 250, "n")])
    cases.check("К-13 новый файл ничьего коммита — новый каждой карточке: цена 6, код 1", 1, code)
    code, _ = judge_batch("n2", [small], extra=("small.py", 350, "s"))
    cases.check("К-14 лишние строки индекса в файле, которого коммит касался, — код 1", 1, code)


def door_cards_cases():
    large = (["hr.w2"], "large.py", 350, "l")
    small = (["hr.w1"], "small.py", 20, "s")
    door = {"HARNESS_PIPELINE_FORCE": "1", "HARNESS_PIPELINE_WHY": "стенд пробы"}
    for name, cards_of_door, commits, want in (
            ("В2-1 дверь hr.w1, крупная hr.w2 — чужая, код 1", "hr.w1", [small, large], 1),
            ("В2-2 дверь hr.w2 — своя, код 0", "hr.w2", [small, large], 0),
            ("В2-3 дверь без списка карточек — как прежде, код 0", None, [small, large], 0),
            ("В2-4 дверь hr.w1, крупная hr.p в plan — код 1", "hr.w1",
             [small, (["hr.p"], "large.py", 350, "l")], 1),
            ("В2-5 дверь hr.p, она же крупная в plan, — код 0", "hr.p",
             [small, (["hr.p"], "large.py", 350, "l")], 0)):
        code, _ = judge_batch(f"d{name[3]}", commits, {**door, "HARNESS_PIPELINE_DOOR_CARDS": cards_of_door})
        cases.check(name, want, code)
    # Дверь чужой карточки не открывает и закрытие: hr.w2 уходит в test крупной и без спеки.
    git("checkout", "-qb", "closing", "master")
    write_prod("closed.py", 350)
    git("commit", "-qm", "работа\n\nDev-Map: hr.w2\n", "--no-verify")
    old = (REPO / "dev-map.yaml").read_text(encoding="utf-8")
    (REPO / "dev-map.yaml").write_text(
        old.replace("- id: hr.w2\n        status: wip", "- id: hr.w2\n        status: test"), encoding="utf-8")
    git("add", "dev-map.yaml")
    codes = [stage([], {**door, "HARNESS_PIPELINE_DEV_MAP": "hr.w1",
                        "HARNESS_PIPELINE_DOOR_CARDS": owner})[0] for owner in ("hr.w1", "hr.w2")]
    cases.check("В2-6 закрытие hr.w2 без спеки: дверь hr.w1 — код 1, дверь hr.w2 — код 0", [1, 0], codes)
    write_prod("beside.py", 350)
    code, _ = stage([], {**door, "HARNESS_PIPELINE_DEV_MAP": "hr.w1", "HARNESS_PIPELINE_DOOR_CARDS": "hr.w1"})
    cases.check("В2-7 то же закрытие рядом с крупной работой hr.w1, дверь hr.w1 — код 1", 1, code)
    git("reset", "-q", "--hard", "HEAD")
    git("checkout", "-q", "master")


def built_docs_cases():
    """Пересборка очереди: коммит без трейлера, в нём одни собранные документы."""
    registry = REPO / "harness" / "config" / "mechanisms.yaml"
    registry.write_text("механизмы:\n- файл: scripts/build-doc.py\n  собирает: [docs/built.md, app/built.py]\n"
                        "- файл: scripts/build-page.py\n  собирает: app/page.py\n  собирает_частично: true\n",
                        encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "реестр", "--no-verify")
    small = (["hr.w2"], "small.py", 20, "s")
    rebuilt = ([], "built.py", 350, "b")
    code, out = judge_batch("p1", [small, rebuilt])
    cases.check("П-1 ничей коммит из одних собранных документов: hr.w2 — код 0", 0, code)
    cases.check("П-1 вменённым он не назван", False, "вменены каждой карточке" in out)
    code, out = judge_batch("p2", [small, rebuilt, ([], "nobody.py", 350, "n")])
    cases.check("П-2 рядом ничей коммит с кодом — вменён, код 1", (1, True),
                (code, "Dev-Map на карточку карты: 1 — вменены каждой карточке: hr.w2" in out))
    code, _ = judge_batch("p3", [small, ([], "forged.py", 350, "n")],
                          subject="Очередь слияния: пересборка собранных документов после rebase")
    cases.check("П-3 подделанная тема очереди работы не прячет — код 1", 1, code)
    code, _ = judge_batch("p4", [small, (["hr.w2"], "built.py", 350, "b")])
    cases.check("П-4 собранный документ в коммите самой карточки — цены не добавил, код 0", 0, code)

    code, out = judge_batch("p6", [small, (["hr.w2"], "page.py", 350, "h")])
    cases.check("П-6 350 строк руками в частично собранном документе — в цене, код 1", (1, True),
                (code, "hr.w2: задача крупная" in out))

    git("checkout", "-qb", "p5", "master")
    registry.write_text("механизмы:\n- файл: scripts/build-doc.py\n  собирает: app/hidden.py\n", encoding="utf-8")
    write_prod("hidden.py", 350)
    git("add", "-A")
    git("commit", "-qm", "прячу\n\nDev-Map: hr.w2\n", "--no-verify")
    tip = git("rev-parse", "HEAD").stdout.strip()
    git("checkout", "-q", "master")
    git("read-tree", "-u", "-m", "HEAD", tip)
    code, _ = stage([], {"HARNESS_PIPELINE_DEV_MAP": "hr.w2", "HARNESS_GATE_RANGE": f"master..{tip}"})
    git("reset", "-q", "--hard", "master")
    cases.check("П-5 ветка сама объявила свой код собранным — код 1", 1, code)


DANGEROUS = "import subprocess\nsubprocess.run(command, shell=True)\n"


def closed_card_cases():
    """Новый опасный коммит уже закрытой карточки: перехода статуса нет, и гейт закрытия её не видит."""
    (REPO / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    ids = {"hr.t1": "test", "hr.d1": "done", "hr.n1": "wip", "hr.n2": "wip"}
    (REPO / "dev-map.yaml").write_text(map_text([card(i, status) for i, status in ids.items()]), encoding="utf-8")
    (REPO / "docs" / "dev-map-archive.yaml").write_text(map_text([card("hr.old", "done")]), encoding="utf-8")
    git("rm", "-rq", "--cached", ".")
    git("add", "-A")
    git("commit", "-qm", "карта случая", "--no-verify")
    for task_id in ids:
        write_prod(f"{task_id[3:]}.py", 1)
        git("commit", "-qm", f"прежняя работа\n\nDev-Map: {task_id}\n", "--no-verify")
    base = git("rev-parse", "HEAD").stdout.strip()

    def verdicts(name, commits, close):
        """(ворота, суд истории, sha последнего коммита кода)."""
        git("checkout", "-qb", name, base)
        for number, (trailer, text) in enumerate(commits):
            (REPO / "app" / f"{name}{number}.py").write_text(text, encoding="utf-8")
            git("add", "-A")
            git("commit", "-qm", "шаг\n" + (f"\nDev-Map: {trailer}\n" if trailer else ""), "--no-verify")
        sha = git("rev-parse", "HEAD").stdout[:12]
        if close:
            path = REPO / "dev-map.yaml"
            path.write_text(path.read_text(encoding="utf-8").replace(
                f"- id: {close}\n        status: wip", f"- id: {close}\n        status: test"), encoding="utf-8")
            git("commit", "-qam", f"закрыта\n\nDev-Map: {close}\n", "--no-verify")
        tip = git("rev-parse", "HEAD").stdout.strip()
        named = list(dict.fromkeys(trailer for trailer, _ in commits if trailer))
        span = {"HARNESS_GATE_RANGE": f"{base}..{tip}"}
        history = stage(["--по-истории", "--карточки", *named], span)
        git("checkout", "-q", "--detach", base)
        git("read-tree", "--reset", "-u", tip)
        gate = stage([], {**span, "HARNESS_PIPELINE_DEV_MAP": " ".join(named)})
        git("read-tree", "--reset", "-u", base)
        return gate, history, sha

    harmless = "a = 1\n"
    for name, title, commits, close, paper in (
            ("z1", "З-1 test, опасный коммит", [("hr.t1", DANGEROUS)], "", "hr.t1/безопасность.yaml"),
            ("z2", "З-2 done, опасный коммит", [("hr.d1", DANGEROUS)], "", "hr.d1/безопасность.yaml"),
            ("z3", "З-3 test, рядом закрывается hr.n1", [("hr.n1", harmless), ("hr.t1", DANGEROUS)], "hr.n1",
             "hr.t1/безопасность.yaml"),
            ("z4", "З-4 без трейлера, рядом карточка в работе", [("hr.n1", harmless), ("", DANGEROUS)], "", ""),
            ("z5", "З-5 карточки трейлера нет в карте", [("hr.ghost", DANGEROUS)], "", ""),
            ("z8", "З-8 карточка трейлера в архиве карты", [("hr.old", DANGEROUS)], "", "")):
        gate, history, sha = verdicts(name, commits, close)
        cases.check(f"{title}: ворота и суд истории — код 1, назван предмет", [(1, True)] * 2,
                    [(code, (paper or sha) in out) for code, out in (gate, history)])
    for name, title, commits, close in (
            ("z6", "З-6 безобидный коммит закрытой", [("hr.t1", harmless)], ""),
            ("z7", "З-7 опасный код карточки в работе, сосед закрывается",
             [("hr.n2", DANGEROUS), ("hr.n1", harmless)], "hr.n1")):
        gate, history, _ = verdicts(name, commits, close)
        cases.check(f"{title}: ворота и суд истории — код 0", [0, 0], [gate[0], history[0]])
    git("checkout", "-qf", "master")


def split_warning_cases():
    parts = [([task_id], "split.py", 190 * i, "w") for i, task_id in enumerate(["hr.w2", "hr.w3"], 1)]
    code, out = judge_batch("s1", parts)
    line = next((x for x in out.splitlines() if "ПРЕДУПРЕЖДЕНИЕ" in x), "")
    cases.check("В3-1 итог крупный, крупных карточек нет: код 0 и предупреждение с обеими", (0, True, True),
                (code, "hr.w2" in line, "hr.w3" in line))
    code, out = judge_batch("s2", [(["hr.w2"], "small.py", 20, "s"), (["hr.w1"], "large.py", 350, "l")])
    cases.check("В3-2 крупная карточка в пачке есть — предупреждения нет", (0, False),
                (code, "ПРЕДУПРЕЖДЕНИЕ" in out))


def amend_cases():
    """commit --amend: HEAD — ещё старый коммит, в индексе — новый итог."""
    git("checkout", "-qb", "amend", "master")
    write_prod("big.py", 350)
    git("commit", "-qm", "крупная\n\nDev-Map: hr.w1\n", "--no-verify")
    write_prod("amended.py", 20)
    git("commit", "-qm", "мелочь\n\nDev-Map: hr.w2\n", "--no-verify")
    write_prod("amended.py", 40)
    code, _, _ = commit_msg("мелочь\n\nDev-Map: hr.w2\n")
    cases.check("А-3 amend мелкого коммита hr.w2 рядом с крупной hr.w1 — код 0", 0, code)
    write_prod("amended.py", 350)
    code, _, _ = commit_msg("уже крупная\n\nDev-Map: hr.w2\n")
    cases.check("А-4 amend дорастил коммит hr.w2 до крупного — код 1", 1, code)
    git("reset", "-q", "--hard", "HEAD")
    write_prod("big.py", 350, "y")
    code, _, _ = commit_msg("переписал\n\nDev-Map: hr.w2\n")
    cases.check("К-15 commit-msg: hr.w2 переписала 350 строк файла hr.w1 — код 1", 1, code)
    git("reset", "-q", "--hard", "HEAD")
    git("checkout", "-q", "master")


def main():
    try:
        build_repo()
        if sys.argv[1:] == ["--случай", "собранные"]:
            built_docs_cases()
            return 0 if cases.ok else 1
        if sys.argv[1:] == ["--случай", "закрытые"]:
            closed_card_cases()
            return 0 if cases.ok else 1
        honest_text_cases()
        branch_price_cases()
        plan_hint_cases()
        door_trailer_cases()
        wrapper_cases()
        batch_price_cases()
        own_work_cases()
        door_cards_cases()
        split_warning_cases()
        built_docs_cases()
        amend_cases()
        queue_cases()
        closed_card_cases()
    finally:
        shutil.rmtree(WORK, ignore_errors=True)
    print(f"{'ЗЕЛЁНЫЙ' if cases.ok else 'КРАСНЫЙ'}: путей {cases.paths}, провалов {cases.failures}")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
