#!/usr/bin/env python3
"""Проба: ветка, которая ДОБАВЛЯЕТ или переименовывает файл, получает в выбор проверки из
`новые_файлы_судят:` (release-train.yaml) — и в выборе хакатона `--прямые` тоже.

    python3 scripts/test_select_checks_added.py

Почему. Хакатон гоняет только прямые пробы правленых файлов. Ветка П9 добавила три файла без
паспорта в mechanisms.yaml; «устройство» (реестр против репозитория) в выбор не попала, ветка
слилась, и поезд выпуска 17.12 отказан этой красной. Новый файл — вид изменения, а не имя:
правило берёт статус диффа (A, R), проверки — данные.

Стенд — make_stand модуля, проверка-сверщик реестра и git с основой и тремя ветками
(добавлен файл, переименован, только изменён существующий). Выбор зовётся так, как его зовёт
очередь хакатона (merge-queue.py judge_direct: --корень --диапазон --прямые).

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
CHECK = "устройство"

ADDED_GATES = f'проверка "{CHECK}" python3 scripts/check-registry.py\n'
ADDED_FILES = {"scripts/check-registry.py": "print('реестр')\n"}
ADDED_TRAIN = "новые_файлы_судят:\n  - scripts/check-registry.py\n"
LIVE_TRAIN = HERE.parent / "harness" / "config" / "release-train.yaml"
MUTATIONS_CHECK = "пробы без мутаций"
CARRIER_CHECK = "личность: носитель сессии"
STALE_TRAIN = "новые_файлы_судят:\n  - scripts/no-such-check.py\n"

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


def live_rule(sc) -> tuple[str, dict, str]:
    """Боевой список `новые_файлы_судят:` на стенде: (объявления его проверок из gates.sh, их файлы, сам список)."""
    data = sc.load_yaml(LIVE_TRAIN)
    judges = data["новые_файлы_судят"]
    gates = (HERE / "gates.sh").read_text(encoding="utf-8")
    declared = [c for c in sc.parse_checks(gates) if sc.check_file(c.words) in judges]
    return ("".join(f'проверка "{c.name}" {" ".join(c.words)}\n' for c in declared),
            {file: "" for file in judges},
            sc.yaml.safe_dump({key: data[key] for key in ("новые_файлы_судят", "новые_файлы_шаблоны")}, allow_unicode=True))


def stand(sc, root: Path, train_tail: str, gates: str = ADDED_GATES, files: dict = ADDED_FILES) -> Path:
    """Основа — коммит на master; ветки added, renamed, modified — по одному коммиту от неё."""
    sc.make_stand(root, gates=sc.STAND_GATES + gates, train=sc.STAND_TRAIN + train_tail)
    sc.make_files(root, files)
    sc.git_in(root, "init", "-q", "-b", "master")
    sc.git_in(root, "add", "-A")
    sc.git_in(root, "commit", "-q", "-m", "основа")
    branches = {
        "added": lambda: (root / "scripts/test_new_thing.py").write_text("X = 1\n", encoding="utf-8"),
        "renamed": lambda: (root / "scripts/zeta.py").rename(root / "scripts/zeta_new.py"),
        "paper": lambda: (root / "docs/новая-бумага.md").write_text("бумага\n", encoding="utf-8"),
        "code": lambda: (root / "scripts/new_part.py").write_text("X = 1\n", encoding="utf-8"),
        "modified": lambda: (root / "scripts/zeta.py").write_text("print('z2')\n", encoding="utf-8"),
    }
    for name, change in branches.items():
        sc.git_in(root, "checkout", "-q", "-b", name, "master")
        change()
        sc.git_in(root, "add", "-A")
        sc.git_in(root, "commit", "-q", "-m", name)
    sc.git_in(root, "checkout", "-q", "master")
    return root


def pick(root: Path, branch: str, *extra: str) -> tuple[int, list, str]:
    proc = subprocess.run([sys.executable, str(SUBJECT), "--корень", str(root), "--имена",
                           "--диапазон", f"master..{branch}", *extra], capture_output=True, text=True)
    return proc.returncode, [n for n in proc.stdout.strip().split("|") if n], proc.stderr


def picked(root: Path, branch: str, *extra: str, name: str = CHECK) -> bool:
    code, names, err = pick(root, branch, *extra)
    if code:
        print(f"        код {code}: {err.strip()}")
    return code == 0 and name in names


def main() -> int:
    if not SUBJECT.is_file():
        print(f"ПЛОХО: нет {SUBJECT} — проверять нечего")
        return 1
    sc = load_subject()
    with tempfile.TemporaryDirectory(prefix="proba-select-added-") as raw:
        base = Path(raw)
        root = stand(sc, base / "новые", ADDED_TRAIN)
        bare = stand(sc, base / "без-ключа", "")
        stale = stand(sc, base / "ключ-без-проверки", STALE_TRAIN)

        parsed = {c.name: sc.check_file(c.words)
                  for c in sc.parse_checks((root / sc.GATES).read_text(encoding="utf-8"))}
        check("стенд: проверка-сверщик в разборе gates.sh", "scripts/check-registry.py", parsed.get(CHECK))
        check("стенд: без ключа новый файл не выбирает (иначе проба судит не правило)",
              False, picked(bare, "added", "--прямые"))

        print("── новые файлы ──")
        check("1 БОЛЬНОЙ: --прямые, ветка добавила файл — выбрана", True, picked(root, "added", "--прямые"))
        check("2 --прямые, ветка переименовала файл — выбрана", True, picked(root, "renamed", "--прямые"))
        check("3 --прямые, ветка только изменила существующий файл — не выбрана", False,
              picked(root, "modified", "--прямые"))
        check("4 полный выбор, ветка добавила файл — выбрана", True, picked(root, "added"))
        code, _, err = pick(stale, "added", "--прямые")
        check("5 ключ без проверки с таким файлом — код 2 и имя", (2, True),
              (code, "scripts/no-such-check.py" in err))

        print("── боевой список ──")
        gates, files, train = live_rule(sc)
        live = stand(sc, base / "боевой-список", train, gates, files)
        for keys in ((), ("--прямые",)):
            check(f"6 БОЛЬНОЙ: добавлена проба{' ' + keys[0] if keys else ''} — «{MUTATIONS_CHECK}» выбраны", True,
                  picked(live, "added", *keys, name=MUTATIONS_CHECK))
        for branch, wanted in (("added", True), ("paper", False), ("code", False)):
            check(f"8 {'БОЛЬНОЙ: ' if not wanted else ''}ветка {branch}: «{CARRIER_CHECK}» — только на новую пробу", wanted,
                  picked(live, branch, "--прямые", name=CARRIER_CHECK))
        check("10 список проверок — имена: ветку судит выбор из master, иной вид записи его роняет", [],
              [item for item in sc.load_yaml(LIVE_TRAIN)["новые_файлы_судят"] if not isinstance(item, str)])
        check("9 новую бумагу по-прежнему судит сверщик реестра", True, picked(live, "paper", "--прямые", name=CHECK))
        check("7 проба только изменена — «пробы без мутаций» не выбраны", False,
              picked(live, "modified", "--прямые", name=MUTATIONS_CHECK))

    print(f"проверено {checked}, плохих {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
