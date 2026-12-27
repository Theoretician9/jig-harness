#!/usr/bin/env python3
"""Порядок починки, когда сторож команд сломан или завис: отказ с текстом, Read его файлов открыт.

Зовут двое: вход guard_entry.py, если не загрузился или упал сам сторож, и команда хука в
.claude/settings.json, если до вердикта не дошёл вход:
    python3 scripts/hooks/guard_repair.py <код входа>      # вызов инструмента — в stdin

Только стандартная библиотека: от сломанных модулей харнеса этот файл не зависит.
"""
import sys

if __name__ == "__main__":
    del sys.path[0]         # файл glob.py рядом с хуками не должен подменить модуль Python

import json
import os

HOOKS = os.path.dirname(os.path.realpath(__file__))
GUARD_DIRS = (HOOKS, os.path.join(os.path.dirname(HOOKS), "lib"))
TIMED_OUT = 124         # код утилиты timeout


def reads_guard(call: str) -> bool:
    """Read файла сторожа, по настоящему пути: ссылка наружу его не открывает."""
    try:
        payload = json.loads(call)
        path = payload["tool_input"]["file_path"] if payload["tool_name"] == "Read" else ""
    except (ValueError, KeyError, TypeError):
        return False
    return os.path.dirname(os.path.realpath(path)) in GUARD_DIRS


def refuse(call: str, trouble: str, place: str) -> int:
    if reads_guard(call):
        return 0
    print(f"""Сторож команд не дал ответа: {trouble}
Место: {place}

Вызов НЕ выполнен. Пока сторож сломан, Bash закрыт целиком, а Read открыт только для его файлов:
{GUARD_DIRS[0]} и {GUARD_DIRS[1]}.
Почини сторожа сейчас сам, не спрашивая: так решил владелец харнеса 26.12.2026.
Порядок починки без Bash:
  1. Возможно, идёт обновление — подожди минуту и повтори: файлы сторожа ложатся по одному, и правка
     поверх них смешала бы два выпуска. Повторилось — дальше.
  2. Read названного файла.
  3. Edit или Write: верни его к виду последнего коммита. На копии харнеса пройдёт только правка,
     после которой файл побайтно равен коммиту; отказ покажет, чем он ещё отличается.
  4. повтори команду: сторож читается заново на каждый вызов, перезапуск не нужен.
Сломан сам коммит: у хозяина харнеса чини файл как обычный код, копию чинит обновление харнеса —
оно идёт своим процессом, мимо хуков.
Хуки в .claude/settings.json не отключай, правил сторожа не ослабляй. Чужую недописанную правку в
общем файле назови в отчёте.""", file=sys.stderr)
    return 2


def main() -> int:
    code = int(sys.argv[1])
    if code == TIMED_OUT:
        trouble = "вход не ответил в срок. Машина перегружена — повтори вызов; повторилось — сторож завис"
    else:
        trouble = f"вход сторожа упал, код {code}; причина — в строках выше"
    return refuse(sys.stdin.read(), trouble, os.path.join(HOOKS, "guard_entry.py"))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--help"]:
        print(__doc__)
        sys.exit(0)
    sys.exit(main())
