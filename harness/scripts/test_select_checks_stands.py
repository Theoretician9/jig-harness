#!/usr/bin/env python3
"""Проба: новый импорт в файле, который проба кладёт в свой стенд, берёт эту пробу и при `--прямые`
(правило «кладёт в стенд»); то же — новый импорт в том, что положенный файл импортирует.

    python3 scripts/test_select_checks_stands.py

Почему. Судья получил новый импорт, проба положила судью в стенд без нового соседа и покраснела.
Очередь в хакатоне зовёт выбор с `--прямые`, где «кто зовёт» нет, и красную нашёл поезд.

Правка без нового импорта пробу не берёт: соседи в стенде прежние. Дольше порога `выбор: стенд_до_с`
и без замера проба не берётся, а называется в stderr. Последний случай — настоящее дерево.

Дверь мутаций: SELECT_CHECKS — путь судимого select-checks.py, STAND_COPIES — его разбора копий.
Код возврата: 0 — зелёная, 1 — красная.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from stand import git_with  # noqa: E402

ROOT = HERE.parent
git = git_with(config=("user.name=t", "user.email=t@t"))
SUBJECT = Path(os.environ.get("SELECT_CHECKS") or HERE / "select-checks.py")
PARSER = Path(os.environ.get("STAND_COPIES") or HERE / "lib/stand_copies.py")
LIVE_CHECK = "хеш-деревья"
LIVE_FILES = ("scripts/check-secret-in-logs.py", "scripts/lib/yaml_fast.py")
LIMIT = 60

GATES = """\
проверка "цикл" bash scripts/test_loop.sh
проверка "путём" bash scripts/test_path.sh
проверка "переменной" bash scripts/test_variable.sh
проверка "питон-цикл" python3 scripts/test_py_loop.py
проверка "питон-функция" python3 scripts/test_py_function.py
проверка "питон-текстом" python3 scripts/test_py_text.py
проверка "каталогом" bash scripts/test_folder.sh
проверка "без копии" bash scripts/test_echo.sh
проверка "приёмник" bash scripts/test_target.sh
проверка "тёзка-близкий" bash scripts/test_near.sh
проверка "тёзка-дальний" bash scripts/test_far.sh
проверка "питон-подкаталог" python3 scripts/test_py_far.py
"""
STAND = {
    "scripts/gates.sh": GATES,
    "harness/config/mechanisms.yaml": "механизмы: []\n",
    "harness/config/release-train.yaml": (
        f"выбор: {{тяжёлая_до_с: 60, стенд_до_с: {LIMIT}}}\nвыбор_глубина_вызовов: 0\n"),
    "scripts/test_loop.sh": 'for f in other.sh \\\n    judge.py; do\n    cp "$HERE/$f" "$T/"\ndone\n',
    "scripts/test_path.sh": 'cp "$HERE/judge.py" "$HERE/other.sh" "$T/" 2>/dev/null || true\n',
    "scripts/test_variable.sh": 'JUDGE="$HERE/judge.py"\nln -s "$JUDGE" "$T/x"\n',
    "scripts/test_py_loop.py": 'import shutil\nNAMES = ("judge.py", "other.sh")\nfor name in NAMES:\n'
                               '    shutil.copy2(HERE / name, STAND)\n',
    "scripts/test_py_function.py": 'import shutil\ndef put(name):\n    shutil.copy(HERE / name, STAND)\nput("judge.py")\n',
    "scripts/test_py_text.py": '(STAND / "a.py").write_text((HERE / "judge.py").read_text(encoding="utf-8"))\n',
    "scripts/test_folder.sh": 'cp -r "$HERE/lib" "$T/"\ncp "$HERE"/*.py "$T/"\n',
    "scripts/test_echo.sh": '# cp "$HERE/judge.py" "$T/"\ncp "$HERE/none.txt" "$T/"\necho judge.py\n',
    "scripts/test_target.sh": 'cp "$T/made.txt" "$T/judge.py"\n',
    "scripts/test_near.sh": 'cp "$HERE/twin.py" "$T/"\n',
    "scripts/test_far.sh": 'cp "$HERE/lib/twin.py" "$T/"\n',
    "scripts/test_py_far.py": 'import shutil\nshutil.copy(HERE / "lib" / "twin.py", STAND)\n',
    "scripts/judge.py": "A = 1\n",
    "scripts/other.sh": "true\n",
    "scripts/lib/neighbor.py": "A = 1\n",
    "scripts/lib/deeper.py": "x = 1\n",
    "scripts/lib/voice.sh": "true\n",
    "scripts/twin.py": "A = 1\n",
    "scripts/lib/twin.py": "A = 2\n",
}
PUTS_JUDGE = ["цикл", "путём", "переменной", "питон-цикл", "питон-функция", "питон-текстом"]
FAR_TWIN = ["тёзка-дальний", "питон-подкаталог"]
ALL = [line.split('"')[1] for line in GATES.splitlines()]

checked = failed = 0


def check(name: str, expected, actual) -> None:
    global checked, failed
    checked += 1
    if expected == actual:
        print(f"  ок    {name}")
    else:
        failed += 1
        print(f"  ПЛОХО {name}: ждали «{expected}», вышло «{actual}»")


def pick(subject: Path, root: Path, logs: Path, *args: str) -> tuple[list, list]:
    """Имена выбора и строки stderr о непрогнанных; отказ выбора виден кодом."""
    proc = subprocess.run([sys.executable, str(subject), "--корень", str(root), "--имена", *args],
                          capture_output=True, text=True,
                          env={**os.environ, "LOG_DIR": str(logs), "MASTER_GATES": "0"})
    if proc.returncode:
        return [f"код {proc.returncode}: {proc.stderr.strip()}"], []
    return ([n for n in proc.stdout.strip().split("|") if n],
            [line for line in proc.stderr.splitlines() if line.startswith("не прогнано")])


def timing(logs: Path, seconds: dict) -> None:
    logs.mkdir(parents=True, exist_ok=True)
    rows = [{"event": "gate.check", "data": {"name": name, "secs": secs}} for name, secs in seconds.items()]
    (logs / "gates-timing.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def judged_copy(folder: Path) -> Path:
    """Каталог scripts с судимыми файлами: мутант разбора виден выбору только рядом с ним."""
    code = folder / "scripts"
    shutil.copytree(HERE / "lib", code / "lib", ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("gates_cache.py", "check-who-calls.py", "compare-with-package.py"):
        shutil.copy(HERE / name, code / name)
    shutil.copy(SUBJECT, code / "select-checks.py")
    if PARSER.is_file():
        shutil.copy(PARSER, code / "lib/stand_copies.py")
    return code / "select-checks.py"


def load(subject: Path):
    # Модуль с @dataclass грузится только с записью в sys.modules.
    spec = importlib.util.spec_from_file_location("select_checks_subject", subject)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="proba-select-stands-") as raw:
        base = Path(raw)
        subject, root, logs = judged_copy(base / "код"), base / "дерево", base / "журналы"

        def commit(files: dict) -> None:
            for rel, text in files.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(text, encoding="utf-8")
            git(root, "add", "-A")
            git(root, "commit", "-qm", "правка")

        def chosen(*extra: str) -> tuple[list, list]:
            return pick(subject, root, logs, "--диапазон", "HEAD~1..HEAD", *extra)

        def direct(file: str, text: str) -> tuple[list, list]:
            commit({file: text})
            return chosen("--прямые")

        root.mkdir()
        git(root, "init", "-q")
        commit(STAND)
        timing(logs, dict.fromkeys(ALL, 5))
        check("1 правка без нового импорта, import лишь в пояснении — пробы не взяты и не названы", ([], []),
              direct("scripts/judge.py", '"""Пояснение:\nimport neighbor\n"""\nimport json\nA = 2\n'))
        check("2 БОЛЬНОЙ: новый импорт — пробы, кладущие файл, и только они", (PUTS_JUDGE, []),
              direct("scripts/judge.py", "import json\nimport neighbor\nA = 2\n"))
        check("3 импорт переставлен, а не добавлен", ([], []),
              direct("scripts/judge.py", "import neighbor\nimport json\nA = 2\n"))
        check("4 БОЛЬНОЙ: новый импорт у импорта положенного файла", (PUTS_JUDGE, []),
              direct("scripts/lib/neighbor.py", "from deeper import x\n"))
        check("5 новый source положенного сценария", (["цикл", "путём", "питон-цикл"], []),
              direct("scripts/other.sh", 'source "$HERE/lib/voice.sh"\n'))
        check("6 тёзка рядом с пробой", ["тёзка-близкий"], direct("scripts/twin.py", "import deeper\n")[0])
        check("7 тёзка в подкаталоге", FAR_TWIN, direct("scripts/lib/twin.py", "import deeper\n")[0])

        commit({"scripts/judge.py": "import neighbor\nimport deeper\n"})
        check("8 обычный выбор берёт те же пробы", True, set(PUTS_JUDGE) <= set(chosen()[0]))
        check("8а пачка из двух диапазонов: судится импорт каждого", (PUTS_JUDGE + FAR_TWIN, []),
              pick(subject, root, logs, "--диапазон", "HEAD~2..HEAD~1", "--диапазон", "HEAD~1..HEAD", "--прямые"))
        check("9 --поезд: правило молчит", ([], []), chosen("--поезд"))
        check("10 --файлы: диапазона нет, импорт не с чем сравнить", ([], []),
              pick(subject, root, logs, "--файлы", "scripts/judge.py", "--прямые"))
        slow = {**dict.fromkeys(ALL, 5), "цикл": LIMIT, "путём": LIMIT + 1}
        del slow["переменной"]
        timing(logs, slow)
        check("11 на пороге — взята; дольше и без замера — названы",
              ([n for n in PUTS_JUDGE if n not in ("путём", "переменной")],
               ["не прогнано, долгие: путём|переменной (без замера)"]), chosen("--прямые"))
        check("12 --всё берёт и долгие, строки нет", (PUTS_JUDGE, []), chosen("--прямые", "--всё"))

        select = load(subject)
        checks = select.parse_checks((ROOT / select.GATES).read_text(encoding="utf-8"))
        check(f"13 настоящее дерево: стенд «{LIVE_CHECK}» несёт {' и '.join(LIVE_FILES)}", set(LIVE_FILES),
              select.stands_of(ROOT, checks, list(LIVE_FILES)).get(LIVE_CHECK))

    print(f"проверено {checked}, плохих {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
