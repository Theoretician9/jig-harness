#!/usr/bin/env python3
"""Проба: новый импорт в файле, который проба кладёт в свой стенд, берёт эту пробу и при `--прямые`
(правило «кладёт в стенд»); то же — новый импорт в том, что положенный файл импортирует.

    python3 scripts/test_select_checks_stands.py

Почему. Судья получил новый импорт, проба положила судью в стенд без нового соседа и покраснела.
Очередь в хакатоне зовёт выбор с `--прямые`, где «кто зовёт» нет, и красную нашёл поезд.

Правка без нового импорта пробу не берёт: соседи в стенде прежние. Дольше порога `выбор: стенд_до_с`
и без замера проба не берётся, а называется в stderr. Последний случай — настоящее дерево.

Правило «судит обходом»: проба, которая сама обходит каталог по шаблону с расширением кода, судит в нём
каждый файл, хотя по имени не называет ни одного. «Один источник среза» краснел на master от
branch_flow.py: список входов пробы был короче её обхода.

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
LIVE_STANDS = {
    "хеш-деревья": {"scripts/check-secret-in-logs.py", "scripts/lib/yaml_fast.py"},
    "общий кэш ворот": {"scripts/select-checks.py", "scripts/lib/stand_copies.py"},     # список — импортом
}
LIVE_SCAN, LIVE_SCAN_CHECK = "scripts/lib/branch_flow.py", "один источник среза поезда и прошлого выпуска"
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
проверка "список импортом" python3 scripts/test_list_from.py
проверка "список модуля" python3 scripts/test_list_module.py
проверка "список через третий" python3 scripts/test_list_chain.py
проверка "чужой список мимо" python3 scripts/test_list_unused.py
проверка "свой текст в тройных кавычках" python3 scripts/test_text_own.py
проверка "список рядом с текстом" python3 scripts/test_text_list.py
проверка "битый модуль списка" python3 scripts/test_list_broken.py
проверка "модуль-тёзка рядом" python3 scripts/test_module_near.py
проверка "модули-тёзки в стороне" python3 scripts/test_module_far.py
проверка "имя из двух модулей" python3 scripts/test_module_either.py
проверка "обход каталога" python3 scripts/test_scan_folder.py
проверка "обход вглубь" python3 scripts/test_scan_deep.py
проверка "обход раскладкой" python3 scripts/test_scan_copy.py
проверка "обход стенда" python3 scripts/test_scan_stand.py
проверка "обход без расширения" python3 scripts/test_scan_any.py
проверка "функцией библиотеки" bash scripts/test_library.sh
проверка "библиотека без вызова" bash scripts/test_library_idle.sh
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
    "scripts/test_names.py": 'from pathlib import Path\nCOPIED = ("judge.py",)\nOTHER = ("none.txt",)\n',
    "scripts/test_list_from.py": 'import shutil\nfrom test_names import (OTHER,\n                        COPIED as PUT)\n'
                                 'for rel in PUT:\n    shutil.copy(HERE / rel, STAND)\n',
    "scripts/test_list_module.py": 'import shutil\nimport test_names as base\n'
                                   'for rel in base.COPIED:\n    shutil.copy(HERE / rel, STAND)\n',
    "scripts/test_list_chain.py": 'import shutil\nfrom test_list_from import PUT\n'
                                  'for rel in PUT:\n    shutil.copy(HERE / rel, STAND)\n',
    "scripts/test_list_unused.py": 'import shutil\nfrom test_names import COPIED, OTHER\nprint(COPIED)\n'
                                   'for rel in OTHER:\n    shutil.copy(HERE / rel, STAND)\n',
    "scripts/test_text_own.py": 'import shutil\nHELP = """справка"""\nshutil.copy(HERE / "judge.py", STAND)\n',
    "scripts/texts.py": 'HELP = """справка"""\nCOPIED = ("judge.py",)\n',
    "scripts/test_text_list.py": 'import shutil\nfrom texts import COPIED\n'
                                 'for rel in COPIED:\n    shutil.copy(HERE / rel, STAND)\n',
    # Битый модуль и относительный импорт не роняют выбор: свою копию проба называет сама.
    "scripts/broken.py": 'COPIED = ("none.txt",\n',
    "scripts/test_list_broken.py": 'import shutil\nfrom broken import COPIED\nfrom . import EXTRA\n'
                                   'for rel in (*COPIED, *EXTRA, "judge.py"):\n    shutil.copy(HERE / rel, STAND)\n',
    "scripts/near_names.py": 'COPIED = ("none.txt",)\n',
    "scripts/lib/near_names.py": 'COPIED = ("judge.py",)\n',
    "scripts/test_module_near.py": 'import shutil\nfrom near_names import COPIED\n'
                                   'for rel in COPIED:\n    shutil.copy(HERE / rel, STAND)\n',
    "scripts/hooks/far_names.py": 'COPIED = ("none.txt",)\n',
    "scripts/lib/far_names.py": 'COPIED = ("judge.py",)\n',
    "scripts/test_module_far.py": 'import shutil\nfrom far_names import COPIED\n'
                                  'for rel in COPIED:\n    shutil.copy(HERE / rel, STAND)\n',
    "scripts/test_module_either.py": 'import shutil\ntry:\n    from test_names import COPIED as PUT\n'
                                     'except ImportError:\n    from test_names import OTHER as PUT\n'
                                     'for rel in PUT:\n    shutil.copy(HERE / rel, STAND)\n',
    "scripts/test_scan_folder.py": 'ROOT = Path(os.environ.get("X") or Path(__file__).resolve().parents[1])\n'
                                'SCRIPTS = ROOT / "scripts"\nfound = [*(SCRIPTS / "hooks").glob("*.py")]\n',
    "scripts/test_scan_deep.py": 'HERE = Path(__file__).resolve().parent\nfor kind in ("*.py", "*.sh"):\n'
                                 '    judge((HERE.parent / "harness").rglob(kind))\n',
    "scripts/test_scan_copy.py": 'import shutil\nHERE = Path(__file__).parent\n'
                                 'for path in [*(HERE / "hooks").glob("*.py")]:\n    shutil.copy(path, STAND)\n',
    "scripts/test_scan_stand.py": 'T = Path(tempfile.mkdtemp())\nfound = list((T / "scripts/hooks").glob("*.py"))\n',
    "scripts/test_scan_any.py": 'found = list((Path(__file__).parent / "hooks").glob("*"))   # не "*.py"\n',
    # Список стенда — в функции библиотеки, добавка пробы — доводом её вызова.
    "scripts/lib/put.sh": 'put() {\n    local file\n    for file in other.sh "${@:2}"; do\n'
                          '        cp "$HERE/$file" "$1/" || exit 1\n    done\n}\n',
    "scripts/test_library.sh": 'source "$HERE/lib/put.sh"\nput "$T" \\\n    judge.py\n',
    "scripts/test_library_idle.sh": 'source "$HERE/lib/put.sh"\necho "put judge.py"\n',
    "scripts/hooks/scanned.py": "A = 1\n",
    "harness/demons/tool.sh": "true\n",
    "scripts/judge.py": "A = 1\n",
    "scripts/other.sh": "true\n",
    "scripts/lib/neighbor.py": "A = 1\n",
    "scripts/lib/deeper.py": "x = 1\n",
    "scripts/lib/voice.sh": "true\n",
    "scripts/twin.py": "A = 1\n",
    "scripts/lib/twin.py": "A = 2\n",
}
PUTS_JUDGE = ["цикл", "путём", "переменной", "питон-цикл", "питон-функция", "питон-текстом",
              "список импортом", "список модуля", "список через третий",
              "свой текст в тройных кавычках", "список рядом с текстом", "битый модуль списка",
              "модули-тёзки в стороне", "имя из двух модулей", "функцией библиотеки"]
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
        check("5 новый source положенного сценария", (["цикл", "путём", "питон-цикл", "функцией библиотеки"], []),
              direct("scripts/other.sh", 'source "$HERE/lib/voice.sh"\n'))
        check("6 тёзка рядом с пробой", ["тёзка-близкий"], direct("scripts/twin.py", "import deeper\n")[0])
        check("7 тёзка в подкаталоге", FAR_TWIN, direct("scripts/lib/twin.py", "import deeper\n")[0])

        commit({"scripts/judge.py": "import neighbor\nimport deeper\n"})
        check("8 обычный выбор берёт те же пробы", True, set(PUTS_JUDGE) <= set(chosen()[0]))
        check("8а пачка из двух диапазонов: судится импорт каждого", ([n for n in ALL if n in PUTS_JUDGE + FAR_TWIN], []),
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

        def scanning(file: str, *extra: str) -> tuple[list, list]:
            return pick(subject, root, logs, "--файлы", file, *extra)

        timing(logs, dict.fromkeys(ALL, 5))
        check("14 БОЛЬНОЙ: файл обойдённого каталога берёт пробы, что судят обходом", (["обход каталога"], []),
              scanning("scripts/hooks/scanned.py", "--прямые"))
        check("15 обход вглубь: второй шаблон цикла", (["обход вглубь"], []), scanning("harness/demons/tool.sh", "--прямые"))
        check("16 --поезд: правило молчит", ([], []), scanning("scripts/hooks/scanned.py", "--поезд"))
        timing(logs, {"обход каталога": LIMIT, "обход вглубь": LIMIT + 1})
        check("17 на пороге — взята, дольше — названа",
              [(["обход каталога"], []), ([], ["не прогнано, долгие: обход вглубь"])],
              [scanning(file, "--прямые") for file in ("scripts/hooks/scanned.py", "harness/demons/tool.sh")])
        check("18 настоящее дерево: правка branch_flow.py берёт «один источник среза»", True,
              LIVE_SCAN_CHECK in pick(subject, ROOT, logs, "--файлы", LIVE_SCAN, "--прямые", "--всё")[0])

        lean = load(subject)
        built = []
        for name in ("call_graph", "reads_of"):
            made = getattr(lean, name)
            setattr(lean, name, lambda *a, _made=made, _name=name, **kw: built.append(_name) or _made(*a, **kw))
        os.environ["LOG_DIR"] = str(logs)
        timing(logs, dict.fromkeys(ALL, 5))
        rows = lean.run(root, ["scripts/hooks/scanned.py"], False, direct=True)
        check("19 БОЛЬНОЙ: --прямые — граф и читатели не строятся, прямая проба взята",
              ([], ["обход каталога"]), (built, [c.name for c, _, _ in rows]))
        built.clear()
        lean.run(root, ["scripts/hooks/scanned.py"], False)
        check("20 обычный выбор строит и граф, и читателей", ["call_graph", "reads_of"], built)

        select = load(subject)
        checks = select.parse_checks((ROOT / select.GATES).read_text(encoding="utf-8"))
        stands = select.stands_of(ROOT, checks, sorted(set().union(*LIVE_STANDS.values())))
        for name, files in LIVE_STANDS.items():
            check(f"13 настоящее дерево: стенд «{name}» несёт {' и '.join(sorted(files))}", files,
                  files & stands.get(name, set()))

    print(f"проверено {checked}, плохих {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
