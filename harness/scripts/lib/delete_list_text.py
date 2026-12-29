#!/usr/bin/env python3
"""Вопрос владельцу о списке путей на удаление: что показать под кнопкой и что приложить.

Числа меряет диспетчер по диску, а не сессия. Имя секрета само бывает ключом доступа (И-3): и в вопросе,
и во вложении от секрета и от его слепка остаются каталог, размер и дата.
"""
from __future__ import annotations

import datetime as dt
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import delete_list  # noqa: E402

FIRST = 5
FOLDERS = 2
ROW_WIDTH = 66
# Опись идёт в круге диспетчера: дольше держать канал ради точного объёма нельзя.
MEASURE_LIMIT_S = 5
# Сюда дверь кладёт слепок удалённого секрета, и имя секрета остаётся в имени слепка.
SNAPSHOTS = "секреты-удалённые"
UNITS = ("байт", "КБ", "МБ", "ГБ", "ТБ")


def size_text(size: float) -> str:
    rank = 0
    while size >= 1000 and rank < len(UNITS) - 1:
        size, rank = size / 1000, rank + 1
    return f"{size:.{0 if rank == 0 or size >= 100 else 1}f} {UNITS[rank]}".replace(".", ",")


def paths_word(count: int) -> str:
    if count % 100 in range(11, 15) or count % 10 not in (1, 2, 3, 4):
        return "путей"
    return "путь" if count % 10 == 1 else "пути"


def measured(path: str, deadline: float) -> tuple[int, float, bool]:
    """(байт, последняя правка, досчитано ли) файла или дерева; ссылки не разыменовываются."""
    try:
        info = os.lstat(path)
    except OSError:
        return 0, 0.0, True
    if not os.path.isdir(path):
        return info.st_size, info.st_mtime, True
    size, newest = 0, info.st_mtime
    for folder, _folders, names in os.walk(path):
        if time.monotonic() > deadline:
            return size, newest, False
        for name in names:
            try:
                info = os.lstat(os.path.join(folder, name))
            except OSError:
                continue
            size, newest = size + info.st_size, max(newest, info.st_mtime)
    return size, newest, True


def tail_of(text: str, width: int) -> str:
    """Конец пути важнее начала: по нему копию и узнают."""
    return text if len(text) <= width else "…" + text[1 - width:]


def left_in(folder: str, listed: set[str]) -> str:
    try:
        rest = [entry.stat(follow_symlinks=False).st_mtime for entry in os.scandir(folder) if entry.path not in listed]
    except OSError:
        return f"Останется в {tail_of(folder, 60)}: каталог не прочитан."
    newest = f", новейшее от {dt.datetime.fromtimestamp(max(rest)):%d.%m.%Y %H:%M}" if rest else ""
    return f"Останется в {tail_of(folder, 60)}: {len(rest) or 'ничего'}{newest}."


def shown_name(path: str, secret: bool) -> str:
    folder = os.path.dirname(path)
    if secret:
        return f"секрет в каталоге {folder}"
    return f"слепок секрета в каталоге {folder}" if os.path.basename(folder) == SNAPSHOTS else path


def question(log: Path, subject: str, is_secret) -> tuple[str, list[str], int, str, str]:
    """(шапка, первые пути, всего путей, что останется, текст полного списка). ListError — списка нет."""
    paths = delete_list.load(log, subject)
    deadline = time.monotonic() + MEASURE_LIMIT_S
    total, secrets, counted, rows = 0, 0, True, []
    for path in paths:
        size, newest, whole = measured(path, deadline)
        secret = is_secret(Path(path))
        total, secrets, counted = total + size, secrets + secret, counted and whole
        when = f"{dt.datetime.fromtimestamp(newest):%d.%m.%Y}" if newest else "нет на диске"
        rows.append((f"{'' if whole else 'от '}{size_text(size)}, {when}", shown_name(path, secret)))
    head = (f"Удалить список: {len(paths)} {paths_word(len(paths))}, {'' if counted else 'не меньше '}{size_text(total)}. "
            "Одно «Да» — на весь список.")
    left = [left_in(folder, set(paths)) for folder in dict.fromkeys(os.path.dirname(path) for path in paths)]
    copies = ["Копии удаляемого не снимаются." if not secrets else
              f"Секретов {secrets}: перед удалением с каждого снимается копия; с остального — нет."]
    more = [f"И ещё каталогов: {len(left) - FOLDERS}, все — во вложении."] if len(left) > FOLDERS else []
    first = [f"{facts}: {tail_of(name, ROW_WIDTH - len(facts) - 2)}" for facts, name in rows[:FIRST]]

    listing = [f"{number}. {name} — {facts}" for number, (facts, name) in enumerate(rows, 1)]
    document = "\n".join([head, *left, *copies, "", *listing])
    return head, first, len(paths), "\n".join([*left[:FOLDERS], *more, *copies]), document
