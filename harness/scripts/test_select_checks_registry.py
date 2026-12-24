#!/usr/bin/env python3
"""Проба: выбор берёт проверку, когда ветка меняет файл-ЦЕЛЬ записи её реестра (правило «цели реестра»).

    python3 scripts/test_select_checks_registry.py

Почему. Ветка ab7aa3b правила scripts/update.py — очередь выбрала 11 проверок, но не
«мутации стоят» (mutation-probe.sh --сверить-тексты): тексты мутаций, чья цель — update.py,
отстали, ушли в master, и master покраснел для всех. Проверка судит файлы, названные в ДАННЫХ
реестра (probe-mutations.yaml: поле «механизм»; invariants.yaml: поле «файл»), а не те, что
она зовёт или читает литералом, — ни одно прежнее правило таких файлов не видит.

Правило: `цели_реестров:` (release-train.yaml) — файл проверки → список {реестр, раздел, поле};
проверка задета файлом F, если F — значение поля (строка или список) хоть одной записи раздела
или сам реестр. Путь от пакета (`${STARTER_DIR}/harness/scripts/…`) — это его пара в дереве проекта;
предмет без пары (USTANOVIT.sh живёт только в пакете) ветка тронуть не может, его не берут.
Ключ без проверки с таким файлом и нечитаемый реестр — код 2: «не прочитали» не равно «пусто».

Стенд — make_stand модуля плюс своя проверка-сверщик и два своих реестра. Выбор зовётся так
же, как его зовёт очередь (merge-queue.py: --корень --имена --файлы).

Дверь мутаций: SELECT_CHECKS — путь судимого select-checks.py (мутировать КОПИЮ).
Код возврата: 0 — зелёная, 1 — красная.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SUBJECT = Path(os.environ.get("SELECT_CHECKS") or HERE / "select-checks.py")
CHECK = "сверка реестра"

REGISTRY_GATES = f'проверка "{CHECK}" bash scripts/verify-registry.sh --сверить\n'
REGISTRY_FILES = {
    # Ни литерала пути цели, ни вызова: связь — только в данных реестра.
    "scripts/verify-registry.sh": "#!/usr/bin/env bash\nexit 0\n",
    "harness/config/muts.yaml": (
        "пробы:\n"
        "  scripts/test_one.py:\n"
        "    механизм: scripts/target_one.py\n"
        "  scripts/test_two.py:\n"
        "    механизм:\n"
        "    - scripts/target_two.py\n"
        "    - ${STARTER_DIR}/harness/scripts/target_pkg.py\n"
        "  scripts/test_three.py:\n"
        "    механизм: ${STARTER_DIR}/USTANOVIT.sh\n"),
    "harness/config/invs.yaml": "инварианты:\n- id: И-1\n  файл: harness/demons/inv_target.sh\n",
    "scripts/target_one.py": "X = 1\n",
    "scripts/target_two.py": "X = 2\n",
    "scripts/target_pkg.py": "X = 4\n",
    "harness/demons/inv_target.sh": "exit 0\n",
    "scripts/unrelated.py": "X = 3\n",
}
REGISTRY_TRAIN = """\
цели_реестров:
  scripts/verify-registry.sh:
  - {реестр: harness/config/muts.yaml, раздел: пробы, поле: механизм}
  - {реестр: harness/config/invs.yaml, раздел: инварианты, поле: файл}
"""
STALE_TRAIN = """\
цели_реестров:
  scripts/no-such-check.sh:
  - {реестр: harness/config/muts.yaml, раздел: пробы, поле: механизм}
"""
MISSING_TRAIN = """\
цели_реестров:
  scripts/verify-registry.sh:
  - {реестр: harness/config/absent.yaml, раздел: пробы, поле: механизм}
"""

checked = failed = 0


def check(name: str, expected, actual) -> None:
    global checked, failed
    checked += 1
    if expected == actual:
        print(f"  ок    {name}")
    else:
        failed += 1
        print(f"  ПЛОХО {name}: ждали «{expected}», вышло «{actual}»")


def load_subject():
    # Модуль с @dataclass грузится только с записью в sys.modules (как merge-queue._load).
    spec = importlib.util.spec_from_file_location("select_checks_subject", SUBJECT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def stand(sc, base: Path, name: str, train_tail: str) -> Path:
    root = base / name
    sc.make_stand(root, gates=sc.STAND_GATES + REGISTRY_GATES, train=sc.STAND_TRAIN + train_tail)
    sc.make_files(root, REGISTRY_FILES)
    return root


def queue_pick(root: Path, *files: str) -> tuple[int, list, str]:
    """Вызов, как у очереди: код, имена через «|», stderr."""
    proc = subprocess.run([sys.executable, str(SUBJECT), "--корень", str(root), "--имена",
                           "--файлы", *files], capture_output=True, text=True)
    return proc.returncode, [n for n in proc.stdout.strip().split("|") if n], proc.stderr


def picked(root: Path, f: str) -> bool:
    code, names, err = queue_pick(root, f)
    if code:
        print(f"        код {code}: {err.strip()}")
    return code == 0 and CHECK in names


def main() -> int:
    if not SUBJECT.is_file():
        print(f"ПЛОХО: нет {SUBJECT} — проверять нечего")
        return 1
    sc = load_subject()
    with tempfile.TemporaryDirectory(prefix="proba-select-registry-") as raw:
        base = Path(raw)
        root = stand(sc, base, "реестры", REGISTRY_TRAIN)
        bare = stand(sc, base, "без-ключа", "")
        stale = stand(sc, base, "ключ-без-проверки", STALE_TRAIN)
        missing = stand(sc, base, "нет-реестра", MISSING_TRAIN)

        # Стенд судит то, что думает: проверка в разборе, файл её — сверщик.
        parsed = {c.name: sc.check_file(c.words)
                  for c in sc.parse_checks((root / sc.GATES).read_text(encoding="utf-8"))}
        check("стенд: проверка-сверщик в разборе gates.sh", "scripts/verify-registry.sh", parsed.get(CHECK))
        check("стенд: без ключа цель не выбирает (иначе проба судит не правило)",
              False, picked(bare, "scripts/target_one.py"))

        print("── цели реестра ──")
        check("1 БОЛЬНОЙ: цель записи (механизм: строка) — выбрана", True, picked(root, "scripts/target_one.py"))
        check("2 цель из списка механизмов — выбрана", True, picked(root, "scripts/target_two.py"))
        check("3 второй реестр (инварианты, поле файл) — выбрана", True,
              picked(root, "harness/demons/inv_target.sh"))
        check("4 сам реестр — выбрана", True, picked(root, "harness/config/muts.yaml"))
        check("5 файл вне реестров — не выбрана", False, picked(root, "scripts/unrelated.py"))
        check("6 цель названа от пакета, ветка правит её пару в проекте — выбрана", True,
              picked(root, "scripts/target_pkg.py"))
        check("6а предмет без пары в проекте выбор не роняет и не берётся", False, picked(root, "USTANOVIT.sh"))
        code, _, err = queue_pick(stale, "scripts/target_one.py")
        check("7 ключ без проверки с таким файлом — код 2 и имя", (2, True),
              (code, "scripts/no-such-check.sh" in err))
        code, _, err = queue_pick(missing, "scripts/target_one.py")
        check("8 нечитаемый реестр — код 2 и имя", (2, True), (code, "harness/config/absent.yaml" in err))

    print(f"проверено {checked}, плохих {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
