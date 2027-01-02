#!/usr/bin/env python3
"""Проба: сверки реестра («сроки присмотра», «устройство») и пробы, останавливавшие поезд, выбираются
по своим входам — живыми данными.

    python3 scripts/test_select_checks_registry_inputs.py

Почему. 25.12 дважды за утро ветка с чистой предпроверкой и зелёными воротами ломала поезд или
следующую подачу. Пачка «сторож раз в 15 минут» сменила срок в harness.conf, паспорт в
mechanisms.yaml остался 10: выбор очереди «сроки присмотра» не взял (читателей harness.conf и
mechanisms.yaml сотни — правило «читает файл» отказывает по потолку), и поезд отказал через 25 минут
ворот. Ветка части 2 добавила пробу без хозяина — предпроверка не звала «устройство», ворота очереди
отказали после ~7 минут тяжёлой части.

Носитель — данные, не код: `входы_проб:` в release-train.yaml называют входы обеих сверок (их и
берёт выбор очереди и поезда), `предпроверка_по_входам:` — какие из них предпроверка зовёт, когда
дешёвые правила выбора (select-checks.picked_cheaply) их берут.

Стенд — клон дерева (git clone --shared) с живыми данными выбора поверх HEAD; ветки стенда меняют
по одному файлу. Выбор очереди зовётся так же, как его зовёт merge-queue.py (--корень --имена
--читатели-имена --диапазон).

Дверь мутаций: SELECT_CHECKS — путь судимого select-checks.py (мутировать КОПИЮ).
Код возврата: 0 — зелёная, 1 — красная.
"""
from __future__ import annotations

import concurrent.futures
import functools
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from stand import git_with  # noqa: E402

git = git_with(config=("core.quotepath=false",))
LIVE_ROOT = HERE.parent
SUBJECT = Path(os.environ.get("SELECT_CHECKS") or HERE / "select-checks.py")
PERIODS = "сроки присмотра"
REGISTRY = "устройство"
MUTATIONS = "пробы без мутаций"
CONF = "harness/config/harness.conf"
MECHANISMS = "harness/config/mechanisms.yaml"
JOBS = "harness/config/system-jobs.yaml"
# Новый журнал без образца строки роняет пробу записи, а читателей реестра журналов больше потолка.
JOURNALS, EVENTS = "harness/config/journals.yaml", "события: проба записи"
# Посторонний файл: его не читает ни одна из двух сверок.
UNRELATED = "harness/config/letter-courtesy.yaml"
# Проверка, останавливавшая поезд, и файл правки, от которой она краснеет.
TRAIN_STOPS = (
    ("файлы суда ветки", "scripts/lib/record_merge.py"),
    ("файлы суда ветки", "scripts/lib/owner_word.py"),
    ("писатели карты в библиотеке", "scripts/acceptance.py"),
    ("писатель настроек", CONF),
    ("допуск поезда раз за ход, один сигнал «очередь занята»", "scripts/lib/release_draft.py"),
    ("события: проба ворот", "scripts/lib/layout_journal.py"),
    ("писатель тревог", "scripts/lib/demon_parts.py"),
    ("очередь: быстрый путь хакатона", "scripts/check-pipeline.py"),
    ("харнес чист: прозвища продукта", "scripts/compare-with-package.py"),
    ("устройство-самотест", "scripts/compare-with-package.py"),
    ("доустановка", "scripts/lib/layout_parts.sh"),
    ("установка: один список предпосылок", "scripts/lib/layout_parts.sh"),
    ("двери согласия", "scripts/publish.sh"),
    ("слово владельца: носитель", "scripts/publish.sh"),
    ("слово владельца: носитель", "scripts/lib/publish_train.sh"),
    # Вид «f» судит check-switches.py, которого проверка зовёт строкой команды.
    ("носители обещаний", "harness/config/switches.yaml"),
)
# Проба, которая сверяет свои данные с именами объявлений gates.sh: правка одного объявления может её покраснить.
DECLARATIONS_READER = "ворота копии: проверки проекта"
# Стенд этой пробы — копии живых файлов: новый импорт в любом из них роняет её, и поезд не уходит.
TREES = "хеш-деревья"
# Заплата, которую судит проба запертой копии: правка файла, на который она ложится, может её сломать.
RESCUE = "запертая ключом копия отпирается"
RESCUE_PATCH = ".tasks/*/void-keys-rescue.patch"
# Данные выбора берутся из рабочего дерева: проба судит их, а не HEAD.
SELECTION_DATA = ("scripts/gates.sh", "harness/config/release-train.yaml", MECHANISMS)

checked = failed = 0


def check(name: str, expected, actual) -> None:
    global checked, failed
    checked += 1
    if expected == actual:
        print(f"  ок    {name}")
    else:
        failed += 1
        print(f"  ПЛОХО {name}: ждали «{expected}», вышло «{actual}»")


def stand_copies(sc, root: Path, name: str) -> list:
    """Живые файлы, которые проба проверки name кладёт в стенд поимённо, — разбором самого выбора."""
    checks = [c for c in sc.parse_checks((root / sc.GATES).read_text(encoding="utf-8")) if c.name == name]
    code = [path for path in sc.tree_paths(root) if path.startswith("scripts/")]
    parse = functools.partial(sc.stand_copies.stand_subjects, imports_too=False)
    return sorted(sc.subjects_of(root, checks, code, None, parse).get(name, ()))


def patched_files(text: str) -> list:
    """Файлы, которые правит заплата, — из её заголовков."""
    return re.findall(r"^diff --git a/.+ b/(.+)$", text, re.M)


def load_subject():
    # Модуль с @dataclass грузится только с записью в sys.modules (как merge-queue._load).
    spec = importlib.util.spec_from_file_location("select_checks_subject", SUBJECT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def make_stand(base: Path) -> tuple[Path, str]:
    """Клон HEAD живого дерева с данными выбора из рабочего дерева; (корень, sha базы)."""
    root = base / "стенд"
    head = git(LIVE_ROOT, "rev-parse", "HEAD")
    subprocess.run(["git", "clone", "-q", "--shared", "--no-checkout", str(LIVE_ROOT), str(root)], check=True)
    git(root, "-c", "advice.detachedHead=false", "checkout", "-q", "--detach", head)
    for rel in SELECTION_DATA:
        shutil.copyfile(LIVE_ROOT / rel, root / rel)
    git(root, "-c", "user.name=стенд", "-c", "user.email=stand@local", "commit", "-q", "--allow-empty",
        "-am", "база: данные выбора рабочего дерева")
    return root, git(root, "rev-parse", "HEAD")


def period_changed(text: str) -> str:
    """Тот же конфиг, у первого срока строки HEARTBEAT_PERIODS — другое число."""
    line = re.search(r'^HEARTBEAT_PERIODS="[^"]*"', text, re.M)
    changed = re.sub(r":(\d+)", lambda m: f":{int(m.group(1)) + 1}", line.group(0), count=1)
    return text.replace(line.group(0), changed, 1)


def appended(text: str) -> str:
    return text + "\n# стенд: правка ветки\n"


def branch(root: Path, base: str, name: str, rel: str, edit) -> str:
    """Ветка от base с одной правкой файла rel; диапазон base..вершина."""
    where = root.parent / name
    subprocess.run(["git", "-c", "advice.detachedHead=false", "clone", "-q", "--shared", str(root), str(where)], check=True)
    git(where, "-c", "advice.detachedHead=false", "checkout", "-q", "--detach", base)
    path = where / rel
    path.write_text(edit(path.read_text(encoding="utf-8")), encoding="utf-8")
    git(where, "-c", "user.name=стенд", "-c", "user.email=stand@local", "commit", "-q", "-am", f"ветка: {rel}")
    return where


def queue_pick(where: Path, base: str) -> list:
    """Выбор, как у очереди (merge-queue.pick_with_readers)."""
    proc = subprocess.run([sys.executable, str(SUBJECT), "--корень", str(where), "--имена", "--читатели-имена",
                           "--диапазон", f"{base}..HEAD"], capture_output=True, text=True)
    if proc.returncode:
        print(f"        код {proc.returncode}: {proc.stderr.strip()[-400:]}")
        return [f"код {proc.returncode}"]
    return [n for n in proc.stdout.strip().split("|") if n]


def main() -> int:
    if not SUBJECT.is_file():
        print(f"ПЛОХО: нет {SUBJECT} — проверять нечего")
        return 1
    sc = load_subject()
    with tempfile.TemporaryDirectory(prefix="proba-registry-inputs-") as raw:
        root, base = make_stand(Path(raw))
        conf_text = (root / CONF).read_text(encoding="utf-8")
        check("стенд: правка меняет только срок", True,
              period_changed(conf_text) != conf_text and len(period_changed(conf_text)) - len(conf_text) in (0, 1))
        names = {c.name for c in sc.parse_checks((root / sc.GATES).read_text(encoding="utf-8"))}
        check("стенд: обе сверки в разборе gates.sh", True, {PERIODS, REGISTRY} <= names)

        print("── ворота очереди: выбор по диапазону ветки ──")
        cases = {"conf": (CONF, period_changed), "mech": (MECHANISMS, appended),
                 "jobs": (JOBS, appended), "other": (UNRELATED, appended)}
        trees = {key: branch(root, base, key, rel, edit) for key, (rel, edit) in cases.items()}
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(trees)) as pool:
            picks = dict(zip(trees, pool.map(lambda where: queue_pick(where, base), trees.values())))
        check("1 БОЛЬНОЙ: ветка меняет только срок в harness.conf — «сроки присмотра» выбрана",
              True, PERIODS in picks["conf"])
        check("2 ветка правит mechanisms.yaml — выбраны «сроки присмотра» и «устройство»",
              (True, True), (PERIODS in picks["mech"], REGISTRY in picks["mech"]))
        check("3 ветка правит system-jobs.yaml — «сроки присмотра» выбрана", True, PERIODS in picks["jobs"])
        check("4 ветка правит посторонний файл — «сроки присмотра» не выбрана", False, PERIODS in picks["other"])

        print("── предпроверка: дешёвые правила по списку предпроверка_по_входам ──")
        listed = sc.load_yaml(root / sc.TRAIN).get("предпроверка_по_входам") or []
        check("5 список предпроверки называет три сверки", True, {PERIODS, REGISTRY, MUTATIONS} <= set(listed))

        def cheap(files: list, added: set = frozenset()) -> list:
            return sc.picked_cheaply(root, listed, files, set(added))
        check("6 БОЛЬНОЙ: срок в harness.conf — предпроверка зовёт «сроки присмотра»", [PERIODS], cheap([CONF]))
        check("7 mechanisms.yaml — обе", [REGISTRY, PERIODS], cheap([MECHANISMS]))
        # «Устройство» сверяет с расписанием паспорта механизмов: задание без команды и время, повторённое в «когда».
        check("8 system-jobs.yaml — обе", [REGISTRY, PERIODS], cheap([JOBS]))
        check(f"14 БОЛЬНОЙ: journals.yaml — «{EVENTS}»", [EVENTS], cheap([JOURNALS]))
        for probe in ("scripts/test_stand_new.py", "harness/panel/test_stand_new.py"):
            check(f"9 БОЛЬНОЙ: новая проба {probe} — «{REGISTRY}» и «{MUTATIONS}»", {REGISTRY, MUTATIONS},
                  set(cheap([probe], {probe})))
        check("10 посторонний файл — никого", [], cheap([UNRELATED]))

        check(f"15 БОЛЬНОЙ: объявление в gates.sh судит «{DECLARATIONS_READER}»", True,
              DECLARATIONS_READER in (sc.load_yaml(root / sc.TRAIN).get("объявления_читают") or []))

        print("── остановки поезда: правка берёт проверку, которая от неё краснеет ──")
        for name, changed in TRAIN_STOPS:
            check(f"11 БОЛЬНОЙ: {changed} — «{name}»", [name], sc.picked_cheaply(root, [name], [changed], set()))
        copies = stand_copies(sc, LIVE_ROOT, TREES)
        check("стенд: список копий разобран — и общий стенд канала, и добавка пробы", (True, True, True),
              ("scripts/tg_send.sh" in copies, "scripts/lib/patterns.py" in copies, "scripts/limit_mark.py" in copies))
        # yaml_fast.py грузит маска журнала (check-secret-in-logs.py), а не сама проба.
        blind = [f for f in [*copies, "scripts/lib/yaml_fast.py"]
                 if sc.picked_cheaply(root, [TREES], [f], set()) != [TREES]]
        check(f"13 БОЛЬНОЙ: правка любого файла стенда берёт «{TREES}»", [], blind)
        patches = list(LIVE_ROOT.glob(RESCUE_PATCH))
        if patches:
            targets = [f for patch in patches for f in patched_files(patch.read_text(encoding="utf-8"))]
            check("стенд: файлы заплаты разобраны", True, bool(targets))
            blind = [f for f in targets if sc.picked_cheaply(root, [RESCUE], [f], set()) != [RESCUE]]
            check(f"14 БОЛЬНОЙ: правка любого файла заплаты берёт «{RESCUE}»", [], blind)
        else:
            print("  пропуск 14: каталоги задач копиям не едут, заплаты здесь нет")
        stopped = [name for name, _ in TRAIN_STOPS] + [TREES, RESCUE]
        check("12 посторонний файл — ни одной из них", [], sc.picked_cheaply(root, stopped, [UNRELATED], set()))

    print(f"проверено {checked}, плохих {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
