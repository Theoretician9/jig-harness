#!/usr/bin/env python3
"""Проба: ветка, которая правит файл пакета, получает в выбор весь список «сходимость»
(copy-subject-checks.yaml) — и тяжёлые его проверки, и в выборе хакатона `--прямые`.

    python3 scripts/test_select_checks_converge.py

Почему. 23.12 поезд отказан пять раз проверками, которых очередь не выбрала: последний —
«отправители», судят весь scripts/, а правка run-background.sh ни одним правилом их не задевала.

Стенд — make_stand модуля и список из трёх проверок: ничем не связанная с правкой, тяжёлая и
живая. Последний случай — настоящее дерево: выбор от правки run-background.sh содержит весь
настоящий список.

Дверь мутаций: SELECT_CHECKS — путь судимого select-checks.py (мутировать КОПИЮ рядом с ним).
Код возврата: 0 — зелёная, 1 — красная.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SUBJECT = Path(os.environ.get("SELECT_CHECKS") or HERE / "select-checks.py")
LIST = "harness/config/copy-subject-checks.yaml"
PACKAGE_FILE = "scripts/zeta.py"      # едет в пакет, проверок списка не задевает
OWN_FILE = "docs/own-note.md"         # в пакет не едет
CONVERGE = ["дельта", "тяжёлая", "после тяжёлых"]
LIST_TEXT = "проверки:\n  - имя: бета\nсходимость:\n" + "".join(f'  - имя: "{n}"\n' for n in CONVERGE)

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


def pick(root: Path, file: str, *extra: str) -> tuple[int, list, str]:
    proc = subprocess.run([sys.executable, str(SUBJECT), "--корень", str(root), "--имена",
                           "--файлы", file, *extra], capture_output=True, text=True)
    return proc.returncode, [n for n in proc.stdout.strip().split("|") if n], proc.stderr


def listed(root: Path, file: str, *extra: str) -> list:
    """Проверки списка, попавшие в выбор, в порядке списка; отказ выбора виден кодом."""
    code, names, err = pick(root, file, *extra)
    if code:
        return [f"код {code}: {err.strip()}"]
    return [n for n in CONVERGE if n in names]


def stand(sc, root: Path, text: str | None) -> Path:
    sc.make_stand(root)
    if text is not None:
        sc.make_files(root, {LIST: text})
    return root


def main() -> int:
    if not SUBJECT.is_file():
        print(f"ПЛОХО: нет {SUBJECT} — проверять нечего")
        return 1
    sc = load_subject()
    with tempfile.TemporaryDirectory(prefix="proba-select-converge-") as raw:
        base = Path(raw)
        root = stand(sc, base / "список", LIST_TEXT)
        bare = stand(sc, base / "без-списка", None)
        stale = stand(sc, base / "имя-вне-ворот", 'сходимость:\n  - имя: "нет такой"\n')

        check("стенд: без списка правка проверок не задевает (иначе проба судит не правило)",
              [], listed(bare, PACKAGE_FILE))
        check("1 БОЛЬНОЙ: правка файла пакета — весь список, тяжёлая тоже", CONVERGE, listed(root, PACKAGE_FILE))
        check("2 --прямые (хакатон) — весь список", CONVERGE, listed(root, PACKAGE_FILE, "--прямые"))
        check("3 правка вне пакета — списка нет", [], listed(root, OWN_FILE))
        check("4 раздел «проверки» того же файла правилом не берётся", False, "бета" in pick(root, PACKAGE_FILE)[1])
        check("5 --поезд — списка нет: его целиком гонит замок 6г", [], listed(root, PACKAGE_FILE, "--поезд"))
        code, _, err = pick(stale, PACKAGE_FILE)
        check("6 имя вне gates.sh — код 2 и имя", (2, True), (code, "нет такой" in err))

    real = [e["имя"] for e in yaml.safe_load((ROOT / LIST).read_text(encoding="utf-8"))["сходимость"]]
    _, names, _ = pick(ROOT, "scripts/run-background.sh")
    check("7 настоящее дерево: список не пуст", True, bool(real))
    check("8 настоящее дерево: правка run-background.sh берёт весь список", [], [n for n in real if n not in names])

    print(f"проверено {checked}, плохих {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
