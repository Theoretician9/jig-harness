#!/usr/bin/env python3
"""Вход сторожа команд: сломанного сторожа превращает в отказ с порядком починки, а не в пропуск.

    python3 scripts/hooks/guard_entry.py scripts/hooks/guard_bash.py [срок суда, с]

Исходник сторожа собирается на каждом вызове: готового .pyc вход не читает и не пишет. Стоит это
десятые доли секунды, зато подложенный .pyc запретов не снимет. Сторож, который не загрузился или
упал, — отказ (код 2): текст и открытый Read его файлов даёт guard_repair.py. Не дошёл до вердикта сам вход — guard_repair.py
зовёт команда хука в .claude/settings.json.

Срок суда, после которого сторож судит по словам, задаёт команда хука: рядом стоит срок самого входа,
и первый обязан быть короче. Без довода действует срок из файла сторожа.

Вердикт — свои коды: 40 — пропуск, 42 — отказ. Обычные 0 и 2 отдаёт и сам Python: 0 — на пустом
файле, 2 — когда файла нет; принятые за вердикт, они пропустили бы команду без суда.
"""
import sys

from guard_repair import GUARD_DIRS, refuse

del sys.path[0]             # файл glob.py рядом с хуками не должен подменить модуль Python

import io
import os
import traceback
import types

VERDICTS = {0: 40, 2: 42}


def load(path: str):
    module = types.ModuleType("guard_bash")
    module.__file__ = path
    sys.modules[module.__name__] = module
    with open(path, "rb") as source:
        module.__source__ = source.read()
    exec(compile(module.__source__, path, "exec"), module.__dict__)
    return module


def where(error: Exception, guard: str) -> str:
    """Файл и строка беды: у синтаксической ошибки и у негодной части — в ней самой, у прочих — в следе."""
    if isinstance(error, SyntaxError) and error.filename:
        return f"{error.filename}:{error.lineno}"
    named = getattr(error, "filename", None) or getattr(error, "path", None)
    if isinstance(named, str) and os.path.dirname(os.path.realpath(named)) in GUARD_DIRS:
        return named
    own = [f"{frame.filename}:{frame.lineno}" for frame in traceback.extract_tb(error.__traceback__)
           if os.path.dirname(os.path.realpath(frame.filename)) in GUARD_DIRS and frame.filename != __file__]
    return own[-1] if own else guard


def main() -> int:
    guard = os.path.realpath(sys.argv[1])
    call = ""
    try:
        call = sys.stdin.read()
        sys.stdin = io.StringIO(call)       # сторож читает вызов сам, а отказ — ещё раз
        judge = load(guard)
        if len(sys.argv) > 2:
            judge.СРОК_СУДА_СЕК = int(sys.argv[2])
        return VERDICTS[judge.main()]
    except SystemExit:                      # сторож сам отказался грузиться без своей библиотеки
        return VERDICTS[refuse(call, "не загрузилась библиотека сторожа; причина — строкой выше", GUARD_DIRS[1])]
    except Exception as error:
        return VERDICTS[refuse(call, f"{type(error).__name__}: {error}", where(error, guard))]


if __name__ == "__main__":
    if sys.argv[1:2] == ["--help"]:
        print(__doc__)
        sys.exit(0)
    sys.exit(main())
