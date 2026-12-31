#!/usr/bin/env python3
"""Проба: правка файла, который проба называет умолчанием двери подмены, берёт эту пробу
(правило «предмет двери»), и при `--прямые` — тоже.

    python3 scripts/test_select_checks_doors.py

Почему. 23.12 правка acceptance-watch.sh прошла очередь без «код 4 канала — не повтор»: проба
называет демона как `${HARNESS_ACCEPTANCE_WATCH:-$DEMONS/<файл>}`, такой формы не
видело ни одно правило, и красную нашёл поезд.

Тяжёлая проба, которая кладёт файл в свой стенд поимённо, — такой же предмет: правка
stack-template.py прошла без «базы продукта в ночной копии», потому что двери на него у пробы нет.

Стенд — свои ворота в git-дереве (тёзок различает список файлов git). Последние случаи — настоящее
дерево: список дверей берётся своим разбором текста проб, пустой — провал.

Дверь мутаций: SELECT_CHECKS — путь судимого select-checks.py (мутировать КОПИЮ рядом с ним).
Код возврата: 0 — зелёная, 1 — красная.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SUBJECT = Path(os.environ.get("SELECT_CHECKS") or HERE / "select-checks.py")
LIVE_PUT, LIVE_PUT_CHECK = "scripts/stack-template.py", "база продукта в ночной копии"
LIVE_SUBJECT, LIVE_CHECK = "harness/demons/acceptance-watch.sh", "код 4 канала — не повтор"

STAND = {
    "scripts/gates.sh": """\
проверка "дверь" bash scripts/test_door.sh
проверка "вложенная" bash scripts/test_nested.sh
проверка "на Python" python3 scripts/test_py_door.py
проверка "комментарий" bash scripts/test_comment.sh
проверка "без двери" bash scripts/test_plain.sh
проверка "тёзка-близкий" bash scripts/test_near.sh
проверка "тёзка-дальний" bash scripts/test_far.sh
проверка "ключи" bash scripts/test_keys.sh
if [ "${1:-}" = "--всё" ]; then
    проверка "тяжёлая" bash scripts/test_heavy.sh
    проверка "тяжёлая-стенд" bash scripts/test_heavy_put.sh
fi
""",
    "harness/config/mechanisms.yaml": "механизмы: []\n",
    "harness/config/release-train.yaml": (
        "выбор: {тяжёлая_до_с: 60}\nчитатели_по_ключу:\n  - harness/config/harness.conf\n"
        "входы_проб_очереди:\n  scripts/test_plain.sh: [harness/demons/other.sh]\n"
        "  scripts/test_heavy_put.sh: [harness/demons/judged.sh]\n"),
    "scripts/test_door.sh": 'DEMONS="$ROOT/harness/demons"\nD="${X_DOOR:-$DEMONS/watch.sh}"\n',
    "scripts/test_nested.sh": 'D="${X_DOOR:-${DEMONS}/watch.sh}"\n',
    "scripts/test_py_door.py": ('W = Path(os.environ.get("X_DOOR")\n         or ROOT / "harness" / "demons" / "python-watch.sh")\n'
                                '# O = os.environ.get("O_DOOR") or ROOT / "harness/demons/other.sh"\n'),
    "scripts/test_comment.sh": '# D="${X_DOOR:-$DEMONS/watch.sh}"\ntrue # как ${X_DOOR:-$DEMONS/watch.sh}\n',
    "scripts/test_plain.sh": 'echo "watch.sh"\n',
    "scripts/test_near.sh": 'D="${X_DOOR:-$HERE/twin.py}"\n',
    "scripts/test_far.sh": 'D="${X_DOOR:-$HERE/lib/twin.py}"\n',
    "scripts/test_keys.sh": 'D="${X_DOOR:-$ROOT/harness/config/harness.conf}"\n',
    "scripts/test_heavy.sh": 'D="${X_DOOR:-$ROOT/harness/demons/watch.sh}"\n',
    "scripts/test_heavy_put.sh": 'cp "$ROOT/scripts/put.py" "$T/"\n',
    "scripts/put.py": "import inner\n",
    "scripts/inner.py": "A = 1\n",
    "harness/demons/watch.sh": "true\n",
    "harness/demons/other.sh": "true\n",
    "harness/demons/python-watch.sh": "true\n",
    "harness/demons/judged.sh": "true\n",
    "harness/config/harness.conf": "A=1\n",
    "scripts/twin.py": "A = 1\n",
    "scripts/lib/twin.py": "A = 2\n",
}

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


def pick(root: Path, file: str, *extra: str, **env: str) -> tuple[list, list]:
    """Имена выбора и строки stderr о непрогнанных тяжёлых; отказ выбора виден кодом."""
    proc = subprocess.run([sys.executable, str(SUBJECT), "--корень", str(root), "--имена",
                           "--файлы", file, *extra], capture_output=True, text=True,
                          env={**os.environ, "LOG_DIR": str(root / "log"), "MASTER_GATES": "0", **env})
    if proc.returncode:
        return [f"код {proc.returncode}: {proc.stderr.strip()}"], []
    return ([n for n in proc.stdout.strip().split("|") if n],
            [line for line in proc.stderr.splitlines() if line.startswith("не прогнано")])


def timing(folder: Path, *seconds: float, name: str = "тяжёлая") -> None:
    """Журнал времени ворот: ходы проверки по порядку."""
    folder.mkdir(parents=True, exist_ok=True)
    rows = [{"event": "gate.check", "data": {"name": name, "secs": s}} for s in seconds]
    (folder / "gates-timing.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def live_doors(probes: set, tracked: list) -> set:
    """(проба, файл) каждой двери настоящего дерева — своим разбором: общий с предметом разбор
    ослеп бы вместе с ним. Имя — единственное среди кода харнеса: тёзок судит стенд."""
    by_name = {}
    for path in tracked:
        if path.startswith(("scripts/", "harness/")):      # копии в шаблонах — не предмет проб
            by_name.setdefault(Path(path).name, []).append(path)
    pairs = set()
    for probe in probes:
        lines = (ROOT / probe).read_text(encoding="utf-8", errors="replace").splitlines()
        for line in lines:
            if line.lstrip().startswith("#"):
                continue
            for name in re.findall(r"\$\{\w+:-[^}]*/([\w.-]+\.(?:sh|py))[\"']?\}", line):
                if len(by_name.get(name, ())) == 1:
                    pairs.add((probe, by_name[name][0]))
    return pairs


def main() -> int:
    if not SUBJECT.is_file():
        print(f"ПЛОХО: нет {SUBJECT} — проверять нечего")
        return 1
    sc = load_subject()
    with tempfile.TemporaryDirectory(prefix="proba-select-doors-") as raw:
        root = Path(raw)
        sc.make_files(root, STAND)
        subprocess.run(["git", "-C", raw, "init", "-q"], check=True)
        subprocess.run(["git", "-C", raw, "add", "-A"], check=True)
        watch, unrun = pick(root, "harness/demons/watch.sh", "--прямые")
        check("1 БОЛЬНОЙ: --прямые берёт пробы, чья дверь называет файл, и только их", ["дверь", "вложенная"], watch)
        check("1а дверь записи Python: --прямые берёт пробу", (["на Python"], []),
              pick(root, "harness/demons/python-watch.sh", "--прямые"))
        check("2 тяжёлая без замера не взята, а названа", ["не прогнано, тяжёлые: тяжёлая (без замера)"], unrun)
        timing(root / "log", 40, 40, 500)
        check("2а медиана 40 с при пороге 60 — взята, строки нет", (["дверь", "вложенная", "тяжёлая"], []),
              pick(root, "harness/demons/watch.sh", "--прямые"))
        timing(root / "log", *[500] * 20, *[40] * sc.MEDIAN_OF_LAST)
        check("2г медиана — по последним ходам, а не по всей истории", True,
              "тяжёлая" in pick(root, "harness/demons/watch.sh", "--прямые")[0])
        shards = 'имя: "{проверка} {i}/{n}"\nшарды:\n  - проверка: тяжёлая\n    число: 2\n'
        sc.make_files(root, {"harness/config/check-shards.yaml": shards})
        timing(root / "log", 40, name="тяжёлая 1/2")
        check("2д шард без замера — вся проба без замера", (["дверь", "вложенная"],
              ["не прогнано, тяжёлые: тяжёлая 1/2 (без замера)|тяжёлая 2/2 (без замера)"]),
              pick(root, "harness/demons/watch.sh", "--прямые"))
        (root / "harness/config/check-shards.yaml").unlink()
        timing(root / "log", 40)
        timing(root / "log/runner", 90, 90, 1)
        check("2б замер runner старше местного: медиана 90 с — названа", (["дверь", "вложенная"], ["не прогнано, тяжёлые: тяжёлая"]),
              pick(root, "harness/demons/watch.sh", "--прямые"))
        check("2в обещание прогона master — только при MASTER_GATES=1", ["не прогнано, тяжёлые, уйдут в прогон master: тяжёлая"],
              pick(root, "harness/demons/watch.sh", "--прямые", MASTER_GATES="1")[1])
        check("3 обычный выбор — те же пробы", True, {"дверь", "вложенная"} <= set(pick(root, "harness/demons/watch.sh")[0]))
        check("4 файл без двери — пусто", ([], []), pick(root, "scripts/test_none.sh", "--прямые"))
        check("4а входы_проб_очереди: --прямые берёт, --поезд нет", (["без двери"], []),
              (pick(root, "harness/demons/other.sh", "--прямые")[0], pick(root, "harness/demons/other.sh", "--поезд")[0]))
        check("5 тёзка рядом с пробой: $HERE/имя", ["тёзка-близкий"], pick(root, "scripts/twin.py", "--прямые")[0])
        check("6 тёзка в подкаталоге: $HERE/lib/имя", ["тёзка-дальний"], pick(root, "scripts/lib/twin.py", "--прямые")[0])
        check("7 файл ключей судят читатели ключа, не дверь", [], pick(root, "harness/config/harness.conf", "--прямые")[0])
        check("8 --поезд: правило молчит — ни обычных, ни тяжёлой, ни строки о ней", ([], []),
              pick(root, "harness/demons/watch.sh", "--поезд"))
        check("8а --поезд --тяжёлые-предметы (ступень прогона master): только тяжёлая", ["тяжёлая"],
              pick(root, "harness/demons/watch.sh", "--поезд", "--тяжёлые-предметы")[0])
        check("8б тяжёлая кладёт файл в стенд, замера нет — названа",
              ([], ["не прогнано, тяжёлые: тяжёлая-стенд (без замера)"]), pick(root, "scripts/put.py", "--прямые"))
        timing(root / "log/runner", 40, name="тяжёлая-стенд")
        check("8в БОЛЬНОЙ: тяжёлая кладёт файл в стенд — взята", (["тяжёлая-стенд"], []),
              pick(root, "scripts/put.py", "--прямые"))
        timing(root / "log/runner", 61, name="тяжёлая-стенд")
        check("8е БОЛЬНОЙ: дольше порога — только названа, хотя у пробы есть строка в входах проб",
              ([], ["не прогнано, тяжёлые: тяжёлая-стенд"]), pick(root, "scripts/put.py", "--прямые"))
        check("8г импорт положенного файла — не предмет", ([], []), pick(root, "scripts/inner.py", "--прямые"))
        check("8д ступень прогона master берёт и её, --поезд — нет", (["тяжёлая-стенд"], []),
              (pick(root, "scripts/put.py", "--поезд", "--тяжёлые-предметы")[0], pick(root, "scripts/put.py", "--поезд")[0]))

    checks = sc.parse_checks((ROOT / sc.GATES).read_text(encoding="utf-8"))
    probes = {own for own in (sc.check_file(c.words) for c in checks) if own and (ROOT / own).is_file()}
    tracked = sc.tree_paths(ROOT)
    pairs = live_doors(probes, tracked)
    check("9 настоящее дерево: дверей найдено не меньше сотни", True, len(pairs) >= 100)
    subjects = sc.door_subjects(ROOT, probes, tracked)
    check("10 настоящее дерево: каждая дверь закрыта правилом", [],
          sorted(p for p in pairs if p[1] not in subjects.get(p[0], ())))
    check("11 настоящее дерево: правка приёмки берёт «код 4 канала»", True,
          LIVE_CHECK in pick(ROOT, LIVE_SUBJECT, "--прямые")[0])
    check("12 настоящее дерево: правка заготовки стека берёт «базу продукта»", True,
          LIVE_PUT_CHECK in pick(ROOT, LIVE_PUT, "--прямые", "--всё")[0])

    print(f"проверено {checked}, плохих {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
