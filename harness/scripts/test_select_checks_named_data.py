#!/usr/bin/env python3
"""Проба: правка реестра или образца берёт проверки, которые называют его сами (правило «называет данные»).

    python3 scripts/test_select_checks_named_data.py

Почему. Законная запись в retention.yaml прошла очередь и поезд без пробы создателей диска, а новый
экран в scripts/fixtures/pane-question — без пробы, которая считает экраны каталога: обе краснели на master.

Стенд — свои ворота в git-дереве и свой журнал замеров. Последние случаи — настоящее дерево: каждый образец
scripts/fixtures обязан иметь проверку, список берётся из git, пустой — провал.

Дверь мутаций: SELECT_CHECKS — путь судимого select-checks.py (мутировать КОПИЮ рядом с ним).
Код возврата: 0 — зелёная, 1 — красная.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SUBJECT = Path(os.environ.get("SELECT_CHECKS") or HERE / "select-checks.py")
CONF, REGISTRY, COMMON = (f"harness/config/{name}" for name in ("harness.conf", "reg.yaml", "common.yaml"))
TRAIN = "harness/config/release-train.yaml"
STAND = {
    "scripts/gates.sh": """\
проверка "сегменты" python3 scripts/test_segments.py
проверка "переменная" bash scripts/test_variable.sh
проверка "комментарий" bash scripts/test_comment.sh
проверка "похожее имя" bash scripts/test_similar.sh
проверка "один экран" bash scripts/test_one_screen.sh
проверка "ключ А" bash scripts/test_key_a.sh
проверка "ключ Б" bash scripts/test_key_b.sh
проверка "судья" python3 scripts/judge.py --selftest
проверка "перепись" bash scripts/test_census.sh
if [ "${1:-}" = "--всё" ]; then
    проверка "тяжёлая" bash scripts/test_heavy.sh
    проверка "тяжёлая, каталог" python3 scripts/test_heavy_screens.py
fi
""",
    "harness/config/mechanisms.yaml": "механизмы: []\n",
    TRAIN: ("данные_по_имени: {реестры: harness/config, потолок: 4, тяжёлая_до_с: 120, образцы: scripts/fixtures}\n"
            "читатели_по_ключу: [harness/config/harness.conf]\nвне_выбора: [scripts/test_census.sh]\n"),
    REGISTRY: "a: 1\n",
    COMMON: "a: 1\n",
    CONF: "KEY_A=1\nKEY_B=1\n",
    "scripts/test_segments.py": 'R = ROOT / "harness" / "config" / "reg.yaml"\nC = "common.yaml"\n',
    "scripts/test_variable.sh": 'R="$CONFIG/reg.yaml"\nC=common.yaml\n',
    "scripts/test_comment.sh": "# reg.yaml и fixtures/screens\nC=common.yaml\n",
    "scripts/test_similar.sh": 'R="$CONFIG/my-reg.yaml $CONFIG/reg.yaml.bak"\nC=common.yaml\n',
    "scripts/test_one_screen.sh": 'S="$ROOT/scripts/fixtures/screens/one.txt"\n',
    "scripts/test_key_a.sh": 'C="$ROOT/harness/config/harness.conf"; echo "$KEY_A"\n',
    "scripts/test_key_b.sh": 'C="$ROOT/harness/config/harness.conf"; echo "$KEY_B"\n',
    "scripts/test_census.sh": 'R="$CONFIG/reg.yaml"\n',
    "scripts/test_heavy.sh": 'R="$CONFIG/reg.yaml"\nC=common.yaml\n',
    "scripts/test_heavy_screens.py": 'S = HERE / "fixtures" / "screens"\n',
    "scripts/judge.py": "print(1)\n",
    "scripts/test_judge.py": 'S = HERE / "fixtures" / "judged"\nimport helper_sample\n',
    "scripts/fixtures/judged/one.txt": "1\n",
    "scripts/fixtures/helper_sample.py": "A = 1\n",
    "scripts/fixtures/screens/one.txt": "1\n",
    "scripts/fixtures/screens-other/one.txt": "1\n",
}
LIVE = (("harness/config/retention.yaml", "реестр создателей артефактов диска"),
        ("scripts/fixtures/pane-question/dialog-limit-80x24.txt", "пинок в открытый вопрос"))
# Образец, который не читает никто.
UNREAD = {"scripts/fixtures/live-map/edges-v1.json"}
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


def pick(root: Path, *args: str) -> tuple[list, str]:
    """Имена выбора и stderr; отказ выбора виден кодом."""
    proc = subprocess.run([sys.executable, str(SUBJECT), "--корень", str(root), "--имена", *args],
                          capture_output=True, text=True, env={**os.environ, "LOG_DIR": str(root / "log"), "MASTER_GATES": "0"})
    return ([n for n in proc.stdout.strip().split("|") if n] if proc.returncode == 0
            else [f"код {proc.returncode}: {proc.stderr.strip()}"]), proc.stderr


def measured(root: Path, seconds: int) -> None:
    (root / "log").mkdir(exist_ok=True)
    (root / "log/gates-timing.jsonl").write_text(
        json.dumps({"event": "gate.check", "data": {"name": "тяжёлая", "secs": seconds}}, ensure_ascii=False) + "\n", encoding="utf-8")


def stand_cases(sc, root: Path) -> None:
    sc.make_files(root, STAND)
    sc.git_in(root, "init", "-q")
    sc.git_in(root, "add", "-A")
    sc.git_in(root, "commit", "-q", "-m", "основа")
    light = ["сегменты", "переменная"]

    names, err = pick(root, "--файлы", REGISTRY, "--прямые")
    check("1 БОЛЬНОЙ: реестр назван сегментами или через переменную — взяты; комментарий, чужое имя, перепись — нет", light, names)
    check("2 тяжёлая без замера названа, а не потеряна", True, "не прогнано, тяжёлые: тяжёлая (без замера)" in err)
    measured(root, 84)
    check("3 БОЛЬНОЙ: тяжёлая с медианой до порога взята", [*light, "тяжёлая"], pick(root, "--файлы", REGISTRY, "--прямые")[0])
    check("4 БОЛЬНОЙ: поезд берёт то же", [*light, "тяжёлая"], pick(root, "--файлы", REGISTRY, "--поезд")[0])
    measured(root, 500)
    check("5 тяжёлая дольше порога не взята", light, pick(root, "--файлы", REGISTRY, "--прямые")[0])
    check("6 читателей больше потолка — правило молчит", [], pick(root, "--файлы", COMMON, "--прямые")[0])

    added = "scripts/fixtures/screens/new.txt"
    check("7 БОЛЬНОЙ: новый образец берёт тяжёлую пробу каталога без замера", ["тяжёлая, каталог"],
          pick(root, "--файлы", added, "--прямые")[0])
    check("8 поезд берёт её тоже", ["тяжёлая, каталог"], pick(root, "--файлы", added, "--поезд")[0])
    check("9 названный по имени образец берёт и пробу, которая читает его один", ["один экран", "тяжёлая, каталог"],
          pick(root, "--файлы", "scripts/fixtures/screens/one.txt", "--прямые")[0])
    check("10 каталог с похожим именем не берёт никого", [], pick(root, "--файлы", "scripts/fixtures/screens-other/one.txt", "--прямые")[0])

    check("10а БОЛЬНОЙ: каталог назван самотестом судьи, модуль-образец — импортом", [["судья"], ["судья"]],
          [pick(root, "--файлы", f"scripts/fixtures/{f}", "--прямые")[0] for f in ("judged/one.txt", "helper_sample.py")])

    sc.make_files(root, {CONF: "KEY_A=2\nKEY_B=1\n"})
    sc.git_in(root, "commit", "-q", "-am", "ключ")
    check("11 БОЛЬНОЙ: файл ключей по диапазону — только читатели ключа", ["ключ А"],
          pick(root, "--диапазон", "HEAD~1..HEAD", "--прямые")[0])
    sc.make_files(root, {TRAIN: "всегда_всё: []\n"})
    check("12 конфиг без ключа (копия старого вида) — правила нет", [], pick(root, "--файлы", REGISTRY, "--прямые")[0])


def live_cases(sc) -> None:
    checks = sc.parse_checks((ROOT / sc.GATES).read_text(encoding="utf-8"))
    spec = sc.load_yaml(ROOT / sc.TRAIN).get("данные_по_имени") or {}
    samples = [f for f in sc.tree_paths(ROOT) if f.startswith("scripts/fixtures/")]
    registries, owners = sc.named_data(ROOT, checks, [*samples, *(f for f, _ in LIVE)], sc.code_texts(ROOT), {}, spec)
    check("13 образцы дерева найдены", True, len(samples) > 20)
    check("14 БОЛЬНОЙ: у каждого образца есть проверка", [], sorted(set(samples) - UNREAD - set().union(*owners.values())))
    for f, name in LIVE:
        check(f"15 БОЛЬНОЙ: {f} — «{name}»", True, f in registries.get(name, ()) or f in owners.get(name, ()))


def main() -> int:
    if not SUBJECT.is_file():
        print(f"ПЛОХО: нет {SUBJECT} — проверять нечего")
        return 1
    sc = load_subject()
    if not hasattr(sc, "named_data"):
        check("правило «называет данные» есть в выборе", True, False)
    else:
        live_cases(sc)
    with tempfile.TemporaryDirectory(prefix="proba-registry-inputs-") as raw:
        stand_cases(sc, Path(raw))
    print(f"проверено {checked}, плохих {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
