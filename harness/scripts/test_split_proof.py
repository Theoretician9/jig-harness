#!/usr/bin/env python3
"""Проба доказательства разреза: scripts/lib/split_proof.py.

Чистый разрез равен прежнему файлу; любая убранная, изменённая, добавленная, перекрытая или
переставленная проверка — нет, как и чужой код в загрузчике. Дверь мутаций: SPLIT_PROOF_FILE — путь модуля.

Прогон: python3 scripts/test_split_proof.py
"""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

LIB = Path(__file__).resolve().parent / "lib"
sys.path.insert(0, str(LIB))
from selftest_cases import Cases  # noqa: E402

spec = importlib.util.spec_from_file_location("split_proof", os.environ.get("SPLIT_PROOF_FILE") or LIB / "split_proof.py")
proof = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proof)

ENTRY = "scripts/judge.py"
HEAD = "import sys\n\nLIMIT = 3\n\n\n"
FIRST = "def first():\n    # почему\n    return 1\n"
SECOND = "def second():\n    return LIMIT\n"
STATE = "SEEN = []\nWORDS = tuple(SEEN)\n"
TAIL = '\n\nif __name__ == "__main__":\n    sys.exit(first() or second())\n'
WHOLE = HEAD + FIRST + "\n\n" + SECOND + "\n\n" + STATE + TAIL
LOADER = proof.LOADER.format(head="judge_", name="judge.py")

SHELL = "scripts/pre-commit-gate.sh"
SHELL_HEAD = '#!/usr/bin/env bash\nset -u\nHARNESS_SCRIPTS="$(dirname "$0")"\n'
SHELL_WHOLE = SHELL_HEAD + '# почему\nfirst() {\n  return 0\n}\n\nsecond() { return 1; }\nfirst && second\n'
SHELL_ENTRY = SHELL_HEAD + 'source "$HARNESS_SCRIPTS/lib/gate_checks.sh"\nfirst && second\n'
SHELL_PART = "first() {\n  return 0\n}\n\nsecond() { return 1; }\n"


def split(one: str = SECOND + "\n\n" + STATE, two: str = FIRST, loader: str = LOADER,
          tail: str = TAIL, names: str = '"one", "two"') -> dict:
    return {ENTRY: f"{HEAD}PARTS = ({names})\n{loader}{tail}",
            "scripts/lib/judge_one.py": "# Часть судьи\n\n" + one, "scripts/lib/judge_two.py": "# Часть судьи\n\n" + two}


def reader(files: dict):
    return lambda path: files[path].encode() if path in files else None


def difference(files: dict, whole: str = WHOLE, entry: str = ENTRY) -> str:
    return proof.difference(entry, reader({entry: whole}), reader(files))


def shell_split(part: str, entry: str = SHELL_ENTRY) -> str:
    """Комментарий «почему» стоит в точке входа: в начале части он был бы её шапкой."""
    entry = entry.replace("source ", "# почему\nsource ")
    return difference({SHELL: entry, "scripts/lib/gate_checks.sh": "# Часть хука\n\n" + part}, SHELL_WHOLE, SHELL)


CHECK = "def check():\n    return 1\n"
REGISTRY = "ALL = [v for k, v in globals().items() if k == 'check']\n"
GUARDED = "try:\n    RED = check()\nexcept Exception:\n    RED = 0\n"
RUN = "def run():\n    return check()\nRED = run()\n"
LIMITED = "def bad(limit=LIMIT):\n    return limit\n"
REGISTERED = "@ALL.append\ndef check():\n    return 1\n"
OFF = "def off():\n    global check\n    check = int\noff()\n"
SHARED = "def bad(limit=SEEN):\n    return limit\n"
# Обман: (прежний текст после HEAD, часть one, часть two, слово отказа). Узлы те же до буквы, поведение другое.
PYTHON_TRICKS = {
    "реестр через globals() собран до функции": (CHECK + REGISTRY, REGISTRY, CHECK, "дотягивается"),
    "вызов в try раньше функции": (CHECK + GUARDED, GUARDED, CHECK, "дотягивается"),
    "вызов через посредника раньше функции": (CHECK + RUN, RUN, CHECK, "дотягивается"),
    "умолчание вычислено после смены значения": (LIMITED + "LIMIT = 0\n", "LIMIT = 0\n", LIMITED, "порядке"),
    "декоратор-регистратор после снимка реестра": (
        "ALL = []\n" + REGISTERED + "RUN = tuple(ALL)\n", "ALL = []\nRUN = tuple(ALL)\n", REGISTERED, "порядке"),
    "имя перевязано через global": (CHECK + OFF, OFF, CHECK, "дважды"),
    "имя загрузчика занято файлом": ("_text = 5\n" + CHECK, "_text = 5\n", CHECK, "загрузчик"),
}
SOURCE = 'source "$HARNESS_SCRIPTS/lib/gate_checks.sh"\n'
ONE = "first() { return 0; }\n"
# Обман оболочки: (прежний текст, точка входа, часть, слово отказа).
SHELL_TRICKS = {
    "проверка ушла в комментарий через U+2028": (
        SHELL_HEAD + ONE + "# почему\nfirst || exit 1\n",
        SHELL_HEAD + SOURCE + "# почему\u2028first || exit 1\n", ONE, "расходятся"),
    "source ушёл в комментарий через U+2028": (
        SHELL_HEAD + "# почему\n" + ONE + "first\n",
        SHELL_HEAD + "# почему\u2028" + SOURCE + "first\n", ONE, "расходятся"),
    "пустая строка оборвала продолжение": (
        SHELL_HEAD + ONE + "grep x \\\n  --strict\n",
        SHELL_HEAD + SOURCE + "grep x \\\n\n  --strict\n", ONE, "расходятся"),
    "source стал доводом команды": (
        SHELL_HEAD + "echo \\\n" + ONE, SHELL_HEAD + "echo \\\n" + SOURCE, ONE, "обрыв"),
    "return вышел только из части, а не из функции": (
        SHELL_HEAD + "f() {\n[ -e BAD ] && return 1\necho ok\n}\n",
        SHELL_HEAD + "f() {\n" + SOURCE + "echo ok\n}\n", "[ -e BAD ] && return 1\n", "сам по себе"),
    "каталог частей не присвоен": (ONE + "first\n", SOURCE + "first\n", ONE, "не присваивает"),
}


def moved(before: str, one: str, two: str) -> str:
    return difference(split(one=one, two=two, tail=""), HEAD + before)


def check_tricks(cases: Cases) -> None:
    for name, (before, one, two, word) in PYTHON_TRICKS.items():
        cases.check(f"обман: {name}", True, word in moved(before, one, two))
    for name, (before, entry, part, word) in SHELL_TRICKS.items():
        cases.check(f"обман оболочки: {name}", True,
                    word in difference({SHELL: entry, "scripts/lib/gate_checks.sh": part}, before, SHELL))
    coded = split()
    coded[ENTRY] = "# -*- coding: raw_unicode_escape -*-\n# \\u000araise SystemExit(0)\n" + coded[ENTRY]
    cases.check("обман: код в комментарии через кодировку", True, "кодировка" in difference(coded))
    hook, files = "scripts/hooks/judge.py", split()
    files[hook] = files.pop(ENTRY)
    cases.check("обман: загрузчик берёт части из scripts/hooks/lib", True, "hooks/lib" in difference(files, WHOLE, hook))
    cases.check("обман: возврат каретки", True, "CR" in difference(split(two="# x\rprint()\n" + FIRST)))
    cases.check("умолчание-имя с одним значением переносу не мешает", "",
                moved("SEEN = []\n" + SHARED + "OTHER = 1\n", "SEEN = []\nOTHER = 1\n", SHARED))


def main() -> int:
    cases = Cases()
    check_tricks(cases)
    cases.check("части названы в порядке загрузки", ["scripts/lib/judge_one.py", "scripts/lib/judge_two.py"],
                proof.loaded(ENTRY, split()[ENTRY].encode()))
    cases.check("неразрезанный файл частей не грузит", [], proof.loaded(ENTRY, WHOLE.encode()))
    cases.check("чистый разрез равен, порядок функций свободен", "", difference(split()))
    cases.check("переразрез равен: было две части, стала одна", "", proof.difference(
        ENTRY, reader(split()), reader(split(one=FIRST + "\n\n" + SECOND + "\n\n" + STATE, two="", names='"one",'))))
    twice = WHOLE.replace(STATE, STATE + "\n\n" + SECOND)
    unequal = {
        "функция пропала": (split(two=""), "пропало"),
        "тело изменено": (split(two=FIRST.replace("return 1", "return 0")), "пропало"),
        "добавлена перекрывающая функция": (split(two=FIRST + "\n\ndef second():\n    return 0\n"), "появилось"),
        "лишняя строка в точке входа": (split(tail="\nsecond = int\n" + TAIL), "появилось"),
        "чужой код в загрузчике": (split(loader=LOADER.replace("globals())", "dict(globals()))")), "загрузчик"),
        "ошибка загрузки проглочена": (split(loader=LOADER.replace("FileNotFoundError", "Exception")), "загрузчик"),
        "состояние переставлено": (split(one=SECOND + "\nWORDS = tuple(SEEN)\nSEEN = []\n"), "порядке"),
        "части нет на диске": (split(names='"one", "two", "three"'), "нет файла"),
        "часть не разбирается": (split(two=FIRST + "def (\n"), "не разобран"),
    }
    for name, (files, word) in unequal.items():
        cases.check(f"не равен: {name}", True, word in difference(files))
    cases.check("не равен: имя связано дважды", True,
                "дважды" in difference(split(one=SECOND + "\n\n" + STATE + "\n\n" + SECOND), twice))
    cases.check("оболочка: чистый разрез равен", "", shell_split(SHELL_PART))
    cases.check("оболочка: проверка ослаблена", True,
                "расходятся" in shell_split(SHELL_PART.replace("return 1", "return 0")))
    cases.check("оболочка: конец потерян", True,
                "расходятся" in shell_split(SHELL_PART, SHELL_ENTRY.replace("first && second\n", "")))
    cases.check("оболочка: функция разорвана между частью и точкой входа", True, "сам по себе" in shell_split(
        "first() {\n  return 0\n", SHELL_ENTRY.replace("first && second", "}\nsecond() { return 1; }\nfirst && second")))
    print(f"{'САМОТЕСТ ПРОЙДЕН' if cases.ok else 'САМОТЕСТ ПРОВАЛЕН'}: проверок {cases.paths}, неудач {cases.failures}")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
