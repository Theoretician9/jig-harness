#!/usr/bin/env python3
"""Проба: гейт пайплайна судит крупную работу по карточке из трейлера Dev-Map.

16.11 в карте было пять wip, и
правило «ровно одна wip на всю карту» краснило каждый крупный коммит и каждое
слияние: смена и помощники ходили дверью HARNESS_PIPELINE_FORCE.

Контракт, который судится:
  * pre-commit (сообщения ещё нет), wip две и больше, работа крупная — суд
    откладывается до стадии commit-msg (код 0, слово «commit-msg» в выводе);
  * commit-msg: трейлер называет wip-карточку со спекой и ревью — код 0;
    трейлер называет карточку без spec: — код 1, отказ про spec:;
    трейлер называет карточку в plan — код 1, отказ называет её статус;
    трейлера нет — код 1, отказ называет число wip и дверь «Dev-Map: <id>»;
  * одна wip без трейлера — судится на pre-commit, как прежде;
  * очередь слияний (commit-msg нет): трейлеры ветки приходят переменной
    HARNESS_PIPELINE_DEV_MAP; пустая — отказ сразу, без откладывания;
  * хакатон активен, трейлера нет: коммит только память/ проходит (и отметки разбора
    без расширения при любом ключе DAEMON_OWNED_PATHS, с сообщением демона), путь вне память/ — отказ
    с подсказкой «Dev-Map: <id>»;
  * коммит передачи смены из одних записей спеки не просит, код рядом — просит;
  * merge-queue.branch_trailers берёт id только из коммитов ветки.

Окружение своё: git-репозиторий во временном каталоге с копией scripts/,
свой harness.conf, LOG_DIR, доска. Дверь мутаций: PIPELINE_GATE_UNDER_TEST —
путь к check-pipeline.py, который судится (кладётся в стенд вместо копии);
MERGE_QUEUE_UNDER_TEST — путь к merge-queue.py (рядом с ним нужен lib/).

    python3 scripts/test_pipeline_trailer_card.py
"""
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent
GATE = Path(os.environ.get("PIPELINE_GATE_UNDER_TEST") or HERE / "check-pipeline.py").resolve()
sys.path.insert(0, str(HERE / "lib"))
import config                                             # noqa: E402
from selftest_cases import Cases                          # noqa: E402
from stand import git_run_with                            # noqa: E402

WORK = Path(tempfile.mkdtemp(prefix="pipeline-trailer-probe-"))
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
})
# Диапазон ворот называет коммиты проекта: в стенде их нет, и гейт отказал бы каждому случаю.
for door in ("HARNESS_PIPELINE_FORCE", "HARNESS_PIPELINE_WHY", "HARNESS_PIPELINE_DEV_MAP",
             "HARNESS_GATE_RANGE", "HARNESS_BACKLOG_OWNER_WORD", "HARNESS_MODE"):
    os.environ.pop(door, None)

cases = Cases()
TODAY = subprocess.run(["date", "+%Y-%m-%d"], capture_output=True, text=True).stdout.strip()
WIP_IDS = ["hr.w1", "hr.w2", "hr.w3", "hr.w4", "hr.w5"]


git = git_run_with(config=("user.name=proba", "user.email=p@p"), check=False, timeout=60)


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


def build_repo():
    (REPO / "scripts" / "hooks").mkdir(parents=True)
    for source in [*(SOURCE / "scripts").glob("*.py"), *(SOURCE / "scripts").glob("*.sh")]:
        shutil.copy2(source, REPO / "scripts" / source.name)
    shutil.copy2(GATE, REPO / "scripts" / "check-pipeline.py")
    shutil.copytree(SOURCE / "scripts" / "lib", REPO / "scripts" / "lib",
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(SOURCE / "scripts" / "hooks" / "guard_bash.py", REPO / "scripts" / "hooks")
    (REPO / "harness" / "config").mkdir(parents=True)
    shutil.copy2(SOURCE / "harness" / "config" / "pipeline.yaml", REPO / "harness" / "config")
    (REPO / "docs").mkdir()
    (REPO / "docs" / "spec.md").write_text("спека случая\n", encoding="utf-8")
    (REPO / "docs" / "spec-REVIEW.md").write_text("ревью спеки случая\n", encoding="utf-8")
    (REPO / "dev-map.yaml").write_text(map_text([card("hr.p", "plan")]), encoding="utf-8")
    git(REPO, "init", "-q", "-b", "master")
    git(REPO, "add", "-A")
    git(REPO, "commit", "-qm", "стенд")


def stage(args, env):
    done = subprocess.run([sys.executable, str(REPO / "scripts" / "check-pipeline.py"), *args],
                          capture_output=True, text=True, timeout=180, cwd=REPO, env=env)
    return done.returncode, done.stdout + done.stderr


def run(map_cards, message, extra_env=None, commit_msg=True):
    """Карта map_cards — в HEAD; в индекс — крупная правка (новый файл прода, 350 строк).

    Стадии как у git: pre-commit, затем commit-msg с message, если pre-commit
    пропустил. Вывод — (код pre-commit, код commit-msg или None, весь вывод)."""
    (REPO / "dev-map.yaml").write_text(map_text(map_cards), encoding="utf-8")
    git(REPO, "add", "dev-map.yaml")
    git(REPO, "commit", "-qm", "карта случая")
    # Каждый случай — свой новый файл: признак «новый файл» входит в цену.
    (REPO / "app").mkdir(exist_ok=True)
    big = REPO / "app" / f"big{len(list((REPO / 'app').iterdir()))}.py"
    big.write_text("".join(f"x{i} = {i}\n" for i in range(350)), encoding="utf-8")
    git(REPO, "add", str(big.relative_to(REPO)))
    env = {**os.environ, **(extra_env or {})}
    pre, out = stage([], env)
    second = None
    if pre == 0 and commit_msg:
        message_file = WORK / "message.txt"
        message_file.write_text(message, encoding="utf-8")
        second, more = stage(["--commit-msg", str(message_file)], env)
        out += more
    git(REPO, "commit", "-qm", "правка случая")
    return pre, second, out


def five_wip(spec_of=lambda task_id: True):
    return [card(task_id, spec=spec_of(task_id)) for task_id in WIP_IDS] + [card("hr.p", "plan")]


def gate_cases():
    build_repo()

    pre, second, out = run(five_wip(), "правка\n\nDev-Map: hr.w1\n")
    cases.check("Т-1 пять wip, трейлер hr.w1 со спекой: pre-commit 0, commit-msg 0",
                (0, 0), (pre, second))
    cases.check("Т-1 pre-commit назвал отложенный суд словом «commit-msg»", True, "commit-msg" in out)
    cases.check("Т-1 commit-msg судил именно hr.w1: «hr.w1: крупная … спека и ревью на месте»",
                True, "hr.w1: крупная" in out and "спека и ревью на месте" in out)

    pre, second, out = run(five_wip(), "правка без трейлера\n")
    cases.check("Т-2 пять wip, трейлера нет: pre-commit 0 (отложил), commit-msg 1", (0, 1),
                (pre, second))
    cases.check("Т-2 отказ называет число «wip — 5» и дверь «Dev-Map: <id>»", (True, True),
                ("wip — 5" in out, "Dev-Map: <id>" in out))

    pre, second, out = run(five_wip(lambda task_id: task_id != "hr.w2"), "правка\n\nDev-Map: hr.w2\n")
    cases.check("Т-3 трейлер на hr.w2 без spec: — commit-msg 1, отказ про spec:", (0, 1, True),
                (pre, second, "spec:" in out and "hr.w2" in out))

    pre, second, out = run(five_wip(), "правка\n\nDev-Map: hr.p\n")
    cases.check("Т-4 трейлер на карточку в plan: commit-msg 1, «карточка hr.p в статусе plan»",
                (0, 1, True), (pre, second, "карточка hr.p в статусе plan" in out))

    pre, _, out = run([card("hr.w1"), card("hr.p", "plan")], "", commit_msg=False)
    cases.check("Т-5 одна wip без трейлера — суд на pre-commit, как прежде: код 0, «hr.w1: крупная»",
                (0, True, False), (pre, "hr.w1: крупная" in out, "commit-msg" in out))
    pre, _, out = run([card("hr.w1", spec=False), card("hr.p", "plan")], "", commit_msg=False)
    cases.check("Т-6 одна wip без spec: — pre-commit 1, отказ про spec:", (1, True),
                (pre, "spec:" in out))

    pre, _, out = run(five_wip(), "", {"HARNESS_PIPELINE_DEV_MAP": "hr.w1"}, commit_msg=False)
    cases.check("Т-7 очередь: трейлеры ветки «hr.w1» переменной — pre-commit 0 и суд hr.w1",
                (0, True), (pre, "hr.w1: крупная" in out))
    pre, _, out = run(five_wip(lambda task_id: task_id != "hr.w3"), "",
                      {"HARNESS_PIPELINE_DEV_MAP": "hr.w3"}, commit_msg=False)
    cases.check("Т-8 очередь: трейлер ветки на hr.w3 без spec: — pre-commit 1", (1, True),
                (pre, "spec:" in out))
    pre, _, out = run(five_wip(), "", {"HARNESS_PIPELINE_DEV_MAP": ""}, commit_msg=False)
    cases.check("Т-9 очередь: трейлеров у ветки нет — отказ сразу, «wip — 5» и дверь трейлера",
                (1, True, True), (pre, "wip — 5" in out, "Dev-Map: <id>" in out))


def handover_cases():
    """Коммит передачи смены (STATE.md, docs/handover/, журналы .tasks/) цены не имеет;
    файл кода рядом или внутри тех же каталогов судится как прежде. Находка sample-35."""
    records = ["STATE.md", "docs/handover/{n}.md", *(f".tasks/hr.w1/{{n}}-{i}.md" for i in range(12))]
    message_file = WORK / "handover-message.txt"
    message_file.write_text("передача смены\n\nDev-Map: hr.w1\n", encoding="utf-8")
    one_wip, two_wip = [card("hr.w1", spec=False)], [card("hr.w1", spec=False), card("hr.w2")]
    closing = [card("hr.w1", "test", spec=False)]
    moved = (".tasks/hr.w1/moved.md", "harness/moved.md")
    for name, map_cards, extra, want in (
            ("передача, одна wip без spec:", one_wip, [], 0),
            ("передача, две wip (суд по трейлеру)", two_wip, [], 0),
            ("передача и файл прода", one_wip, ["app/handover.py"], 1),
            ("передача и файл прода, две wip", two_wip, ["app/handover2.py"], 1),
            ("передача и код внутри .tasks/", one_wip, [".tasks/hr.w1/probe.py"], 1),
            ("передача и файл вне списка", one_wip, ["docs/other.md"], 1),
            ("передача и перенос записи в харнес", one_wip, moved, 1),
            ("передача вместе с закрытием карточки", closing, [], 1)):
        number = name.replace(" ", "-").replace("/", "")
        (REPO / "dev-map.yaml").write_text(map_text(one_wip if map_cards is closing else map_cards), encoding="utf-8")
        if map_cards is closing:    # закрытие судит историю карточки: в ней крупная работа без спеки
            (REPO / "app" / "closed.py").write_text("y = 1\n" * 350, encoding="utf-8")
            git(REPO, "add", "app/closed.py")
        if extra is moved:
            (REPO / moved[0]).write_text("".join(f"запись {i}\n" for i in range(40)), encoding="utf-8")
            git(REPO, "add", moved[0])
        git(REPO, "add", "dev-map.yaml")
        git(REPO, "commit", "-qm", "карта случая" + ("\n\nDev-Map: hr.w1" if map_cards is closing else ""))
        for path in [record.format(n=number) for record in records] + [p for p in extra if extra is not moved]:
            (REPO / path).parent.mkdir(parents=True, exist_ok=True)
            (REPO / path).write_text("".join(f"{name} {i}\n" for i in range(40)), encoding="utf-8")
            git(REPO, "add", path)
        if extra is moved:
            git(REPO, "mv", *moved)
        if map_cards is closing:
            (REPO / "dev-map.yaml").write_text(map_text(closing), encoding="utf-8")
            git(REPO, "add", "dev-map.yaml")
        pre, out = stage([], dict(os.environ))
        code = pre
        if pre == 0:
            code, more = stage(["--commit-msg", str(message_file)], dict(os.environ))
            out += more
        cases.check(f"Т-12 {name}: код {want}", want, code)
        if code != want:
            print(out[-600:])
        git(REPO, "commit", "-qm", "случай передачи")


def demon_marks():
    """Отметки разбора под память/ из класса живого harness.conf: список ведут данные, не проба."""
    owned = config.из_файла(str(SOURCE / "harness" / "config" / "harness.conf")).get("DAEMON_OWNED_PATHS", "")
    return [path for path in owned.split() if path.startswith("память/")]


def demon_message():
    """Сообщение, которое пишет сам демон: берётся из его кода, трейлера карточки в нём нет."""
    source = (SOURCE / "harness" / "demons" / "memory-commit.sh").read_text(encoding="utf-8")
    return re.search(r'^MSG="(.*?)"$', source, re.S | re.M).group(1)


def memory_cases():
    """Хакатон активен, трейлера нет: коммит одной памяти (все пути в память/) не встаёт за
    трейлером, любой путь вне память/ — встаёт, как прежде (решение оркестратора 12.12)."""
    CONF.write_text(CONF.read_text(encoding="utf-8") + 'HARNESS_MODE="хакатон"\n', encoding="utf-8")
    hackathon_wip = card("hr.h").replace("уровень: крупная", "уровень: хакатон")
    (REPO / "dev-map.yaml").write_text(map_text([hackathon_wip, card("hr.p", "plan")]),
                                       encoding="utf-8")
    git(REPO, "add", "dev-map.yaml")
    git(REPO, "commit", "-qm", "карта хакатона")
    message_file = WORK / "memory-message.txt"
    message_file.write_text("запись памяти без трейлера\n", encoding="utf-8")
    for name, paths, want in (("только память/", ["память/запись.md"], 0),
                              ("память/ и docs/", ["память/вторая.md", "docs/x.md"], 1),
                              ("только docs/", ["docs/y.md"], 1)):
        for path in paths:
            (REPO / path).parent.mkdir(exist_ok=True)
            (REPO / path).write_text(f"правка {name}\n", encoding="utf-8")
            git(REPO, "add", path)
        code, out = stage(["--commit-msg", str(message_file)], dict(os.environ))
        cases.check(f"Т-11 хакатон активен, без трейлера, {name}: код {want}"
                    + ("" if want == 0 else ", подсказка «Dev-Map: hr.h»"),
                    (want, want == 1), (code, "Dev-Map: hr.h" in out))
        git(REPO, "commit", "-qm", f"случай {name}")

    marks = demon_marks()
    cases.check("Т-13 отметки разбора в классе демона есть, сообщение демона без Dev-Map", (True, False),
                (bool(marks), "Dev-Map" in demon_message()))
    message_file.write_text(demon_message() + "\n", encoding="utf-8")
    base_conf = CONF.read_text(encoding="utf-8")
    full, short, empty = " ".join([*marks, "docs/приёмка/"]), "память/.tasks-triaged docs/приёмка/", ""
    for name, owned, paths, want in (
            ("все отметки разбора, ключ полный", full, marks, 0),
            ("все отметки разбора, ключ прежний короткий", short, marks, 0),
            ("все отметки разбора, ключ пуст", empty, marks, 0),
            *((f"одна {mark}, ключ короткий", short, [mark], 0) for mark in marks),
            ("таблица передачи смены", short, ["docs/handover/счёт.tsv"], 0),
            ("отметка и код в память/", full, [*marks[:1], "память/проба.py"], 1),
            ("скрытый код память/.x.py", full, ["память/.x.py"], 1),
            ("имя-расширение память/.sh", full, ["память/.sh"], 1),
            ("отметка в подкаталоге", full, ["память/archive/.метка"], 1),
            ("незнакомый файл без расширения в память/", full, ["память/иное"], 1),
            ("класс демона вне память/", full, ["docs/приёмка/снимок"], 1)):
        CONF.write_text(base_conf + f'DAEMON_OWNED_PATHS="{owned}"\n', encoding="utf-8")
        for path in paths:
            (REPO / path).parent.mkdir(parents=True, exist_ok=True)
            with open(REPO / path, "a", encoding="utf-8") as stream:
                stream.write(f"{name}\n")
            git(REPO, "add", path)
        code, out = stage(["--commit-msg", str(message_file)], dict(os.environ))
        cases.check(f"Т-13 коммит демона при хакатоне, {name}: код {want}", want, code)
        if code != want:
            print(out[-600:])
        git(REPO, "commit", "-qm", f"случай {name}")


def queue_cases():
    queue = os.environ.get("MERGE_QUEUE_UNDER_TEST") or HERE / "merge-queue.py"
    spec = importlib.util.spec_from_file_location("merge_queue_probe", queue)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    where = WORK / "queue"
    where.mkdir()
    git(where, "init", "-q", "-b", "master")
    for number, message in enumerate(("база\n\nDev-Map: hr.master-only\n",
                                      "ветка 1\n\nDev-Map: hr.w1\n",
                                      "ветка 2\n\nDev-Map: hr.w2, hr.w1\n")):
        (where / f"f{number}.txt").write_text(str(number), encoding="utf-8")
        git(where, "add", "-A")
        git(where, "commit", "-qm", message)
        if number == 0:
            git(where, "checkout", "-qb", "work")
    tip = git(where, "rev-parse", "work").stdout.strip()
    cases.check("Т-10 merge-queue.branch_trailers: id только коммитов ветки, без повторов",
                "hr.w2 hr.w1", module.branch_trailers(where, tip))


# Гейт под счётом: какие тексты карты прошли разбор YAML целиком.
COUNTED = r"""
import runpy, sys, yaml
from pathlib import Path
plain = yaml.load
def load(stream, Loader):
    text = stream if isinstance(stream, str) else stream.read()
    if text.count("- id: hr.fill") > 100:
        with open(sys.argv[0] + ".log", "a") as log: log.write("карта\n")
    return plain(text, Loader=Loader)
yaml.load = load
sys.argv = sys.argv[1:]
sys.path.insert(0, str(Path(sys.argv[0]).parent))
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def map_once_case():
    """БОЛЬНОЙ СЛУЧАЙ: крупный коммит — 31 с процессора, из них 28 — разбор той же карты чистым Python."""
    filler = [card(f"hr.fill{n}", "plan") for n in range(300)]
    run([*five_wip(), *filler], "карта прочитана\n\nDev-Map: hr.w1\n")
    filler[7] = card("hr.fill7", "done")
    (REPO / "dev-map.yaml").write_text(map_text([*five_wip(), *filler]), encoding="utf-8")
    (REPO / "app" / "map_once.py").write_text("z = 1\n" * 350, encoding="utf-8")
    git(REPO, "add", "-A")
    gate, message = REPO / "scripts" / "check-pipeline.py", WORK / "map-once.txt"
    message.write_text("правка\n\nDev-Map: hr.w1\n", encoding="utf-8")
    done = subprocess.run([sys.executable, "-c", COUNTED, str(gate), "--commit-msg", str(message)],
                          capture_output=True, text=True, timeout=180, cwd=REPO)
    log = gate.with_name(gate.name + ".log")
    whole = log.read_text(encoding="utf-8").count("карта") if log.exists() else 0
    cases.check("Т-11 в карте сменилась одна карточка: суд прежний, вся карта заново не разбирается", (0, True, 0),
                (done.returncode, "hr.w1: крупная" in done.stdout, whole))
    git(REPO, "commit", "-qm", "карта сменилась")


def main():
    if sys.argv[1:] == ["--случай", "карта"]:
        chosen = (build_repo, map_once_case)
    else:
        chosen = (gate_cases, handover_cases, memory_cases, queue_cases, map_once_case)
    try:
        for case in chosen:
            case()
    finally:
        shutil.rmtree(WORK, ignore_errors=True)
    print(f"{'ЗЕЛЁНЫЙ' if cases.ok else 'КРАСНЫЙ'}: путей {cases.paths}, провалов {cases.failures}")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
