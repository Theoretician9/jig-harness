#!/usr/bin/env python3
"""Список путей на удаление под одной кнопкой: предмет согласия, хранение и форма.

Предмет — «список <sha256>»: хэш самого списка, поэтому изменённый список прежнее «Да» не открывает.
Список лежит в <журналы>/delete-lists/<sha256>.json: в строку журнала запросов сотня путей не
помещается, писатель событий её обрезал бы. Файл не охраняется: содержимое сверяется с именем.

Пишет дверь protected-delete.py; читают она же, ask-consent.py, судья owner_word.py и диспетчер.
"""
from __future__ import annotations

import contextlib
import fnmatch
import hashlib
import json
import os
import re
import stat
import time
from datetime import datetime, timedelta
from pathlib import Path

SUBJECT = re.compile(r"список ([0-9a-f]{64})")
FOLDER = "delete-lists"
OWN_FILE = re.compile(r"[0-9a-f]{64}\.json(?:\.\d+\.part)?")
# Дольше любого срока кнопки: после него список уже ничего не открывает.
KEEP_DAYS = 14


class ListError(Exception):
    """Списка под этим предметом нет, или он не тот, на который дано согласие."""


def is_list(subject: str) -> bool:
    return bool(SUBJECT.fullmatch(subject))


def canonical(paths: list[str]) -> list[str]:
    """Один список — одна запись: без повторов, по порядку, без косой черты на конце."""
    return sorted({path.rstrip("/") or "/" for path in paths})


def subject_of(paths: list[str]) -> str:
    return f"список {hashlib.sha256(json.dumps(canonical(paths)).encode()).hexdigest()}"


def file_of(log: Path, subject: str) -> Path:
    return log / FOLDER / f"{subject.split(' ')[1]}.json"


def write_private(path: Path, text: str) -> None:
    """Целиком или никак, только владельцу файла: в списке бывают имена секретов."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    draft = path.with_name(f"{path.name}.{os.getpid()}.part")
    draft.touch(mode=0o600)
    draft.write_text(text, encoding="utf-8")
    draft.replace(path)


def save(log: Path, paths: list[str]) -> str:
    """Положить список и вернуть его предмет; отжившие списки убираются здесь же.

    Каталог-ссылка увёл бы уборку в секреты или копии: там она удаляла бы без кнопки.
    """
    if (log / FOLDER).is_symlink():
        raise ListError(f"{log / FOLDER} — ссылка: списки туда не кладу и уборку там не веду")
    subject = subject_of(paths)
    write_private(file_of(log, subject), json.dumps(canonical(paths)))
    for old in (log / FOLDER).iterdir():
        with contextlib.suppress(FileNotFoundError):
            if OWN_FILE.fullmatch(old.name) and old.stat().st_mtime < time.time() - KEEP_DAYS * 86400:
                old.unlink()
    return subject


def load(log: Path, subject: str) -> list[str]:
    try:
        paths = json.loads(file_of(log, subject).read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise ListError(f"список под кнопкой не прочитан: {type(err).__name__}") from err
    if (not isinstance(paths, list) or not all(isinstance(path, str) for path in paths)
            or paths != canonical(paths) or subject_of(paths) != subject):
        raise ListError("файл списка не тот, на который спрошена кнопка")
    return paths


def shape_refusal(paths: list[str]) -> str:
    """Почему список нельзя спросить по одному его виду; пусто — можно.

    Путь обязан быть собственным адресом цели: ссылка в любой его части увела бы удаление туда, чего
    владелец в списке не видел. Перевод строки в имени подделал бы строку вложения.
    """
    for path in paths:
        if not path.isprintable():
            return "в пути непечатный знак — такой путь удаляется своей кнопкой"
        if not path.startswith("/"):
            return f"{path} — в списке нужны полные пути"
        if os.path.realpath(path) != path:
            return f"{path} — путь идёт через ссылку, «..» или записан не прямо"
    listed = set(paths)
    for path in paths:
        above = next((str(parent) for parent in Path(path).parents if str(parent) in listed), None)
        if above:
            return f"{path} лежит внутри {above} — в списке оставь что-то одно"
    return ""


def last_change(path: str, linked: dict[tuple[int, int], tuple[int, int]]) -> float:
    """Последняя перемена файла или дерева по ctime: дату правки вернёт любой, ctime ставит ядро.

    У файла с несколькими жёсткими ссылками ctime меняет и удаление соседней ссылки. Первый зов — до
    удалений — судит и его по ctime и запоминает в linked размер и дату правки; дальше прежние размер
    и дата значат, что сменилось только число ссылок.
    """
    def fail(error: OSError) -> None:
        raise error

    newest, places = 0.0, [path]
    for folder, folders, names in os.walk(path, onerror=fail) if os.path.isdir(path) else ():
        places += [os.path.join(folder, name) for name in folders + names]
    for place in places:
        info = os.lstat(place)
        inode, content = (info.st_dev, info.st_ino), (info.st_size, info.st_mtime_ns)
        newest = max(newest, info.st_mtime if linked.get(inode) == content else info.st_ctime)
        if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
            linked.setdefault(inode, content)
    return newest


def drift(path: str, shown: float, linked: dict[tuple[int, int], tuple[int, int]]) -> str:
    """Почему на диске уже не то, о чём спрошен владелец; пусто — то самое. Метки журнала — до секунды."""
    if os.path.realpath(path) != path:
        return f"{path} — путь подменён ссылкой"
    if last_change(path, linked) >= shown + 1:
        return f"{path} изменён после вопроса владельцу — спроси заново (--спросить)"
    return ""


def last_marks(paths: list[str], field: str, rows: list[dict], moment) -> dict[str, float]:
    """{путь списка: время последней записи журнала о нём}; поле field записи называет путь."""
    listed, marks = set(paths), {}
    for row in rows:
        if row.get(field) in listed:
            marks[row[field]] = max(moment(row), marks.get(row[field], 0.0))
    return marks


def fresh_copy_left(copies: Path, removed: list[str], max_hours: str) -> datetime | None:
    """Время новейшей целой ночной копии, которую список не тронет; None — такой нет.

    Копия, из которой список берёт хоть один файл, не в счёт: печать её после этого не сойдётся.
    """
    import backup_age  # поздний импорт: судью слова грузит каждый зов сторожа команд, а возраст нужен двери
    import copy_seal
    hours = int(max_hours) if re.fullmatch(r"[1-9]\d{0,4}", max_hours) else backup_age.DEFAULT_HOURS
    now, times = datetime.now(), []
    for entry in copies.iterdir():
        taken = copy_seal.taken_at(entry.name) if fnmatch.fnmatchcase(entry.name, backup_age.OWN_COPY) else None
        if (taken and now - timedelta(hours=hours) <= taken <= now + backup_age.CLOCK_SKEW
                and not any(Path(path).is_relative_to(entry.resolve()) for path in removed)
                and backup_age.is_ready(entry)):
            times.append(taken)
    return max(times, default=None)
