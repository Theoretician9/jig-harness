"""Коммиты задачи по трейлеру «Dev-Map: <id>» — один ответ для всех судей.

Судьи (доска, гейт пайплайна, приёмка) спрашивают две вещи: «коммиты задачи» и
«коммиты задачи, менявшие файл». Здесь это данные, а не доводы `git log`: ответ
один и тот же, спрошена одна задача или тысяча.

Внутри run_cache_scope история корня читается одним проходом на все задачи, вне
её — одним запросом на задачу. Отбор по задаче и по пути в обоих случаях делает
этот модуль, поэтому ответы совпадают.

Путь судится файлами самого коммита (слияния — файлами, которые отличаются от всех
родителей). `git log -- <путь>` упрощает историю и прячет коммит задачи за
слиянием, итог которого равен другому родителю; здесь такой коммит виден.
"""
from __future__ import annotations

import contextlib
import re
import subprocess
from pathlib import Path
from typing import NamedTuple

# Поля делит NUL: в сообщении коммита его быть не может. Не \x1e: str.splitlines()
# читателей режет по нему строку.
# --no-renames: переименование меняет и старое имя; без ключа git назвал бы только новое.
ARGS = ("log", "-c", "--name-only", "--no-renames", "--date=short",
        "--format=%x00%H%x00%h%x00%cs%x00%ad%x00%s%x00%B%x00")
FIELDS = 7
TRAILER = re.compile(r"^Dev-Map: (.*)$", re.M)


class Commit(NamedTuple):
    sha: str
    short: str
    committed: str
    authored: str
    subject: str
    files: tuple


def read_git(root, *args: str) -> list[str] | None:
    """Строки ответа git; None — git отказал или молчит."""
    try:
        done = subprocess.run(["git", "-C", str(root), "-c", "core.quotepath=false", *args],
                              capture_output=True, text=True, errors="replace", timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.splitlines() if done.returncode == 0 else None


# Память одного прогона: корень → {id: [коммиты]}. None — области нет.
_by_root: dict | None = None


@contextlib.contextmanager
def run_cache_scope():
    """Пока область открыта, история не меняется: она читается один раз на корень."""
    global _by_root
    before, _by_root = _by_root, {}
    try:
        yield
    finally:
        _by_root = before


def _by_task(lines: list[str]) -> dict[str, list[Commit]]:
    found: dict[str, list[Commit]] = {}
    fields = "\n".join(lines).split("\0")[1:]
    for at in range(0, len(fields) - FIELDS + 1, FIELDS):
        *head, body, names = fields[at:at + FIELDS]
        tasks = dict.fromkeys(TRAILER.findall(body))
        if tasks:
            commit = Commit(*head, tuple(name for name in names.split("\n") if name))
            for task_id in tasks:
                found.setdefault(task_id, []).append(commit)
    return found


def commits(root, task_id: str, path: str | None = None, read=read_git, shared: bool = True) -> list[Commit] | None:
    """Коммиты задачи, новые первыми; с `path` — менявшие этот файл или каталог.

    None — git не ответил: это не «коммитов нет». `read(корень, *доводы)` — чтение
    git вызывающего. `shared=False` — не брать общую память (ответы git пишутся
    в файл или берутся из него по доводам запроса одной задачи).
    """
    if not task_id:
        return []
    key = str(root)
    if shared and _by_root is not None:
        if key not in _by_root:
            lines = read(root, *ARGS)
            if lines is None:
                return None          # молчание git не запоминается
            _by_root[key] = _by_task(lines)
        by_task = _by_root[key]
    else:
        lines = read(root, *ARGS, "--extended-regexp", f"--grep=^Dev-Map: {task_id}$")
        if lines is None:
            return None
        by_task = _by_task(lines)
    found = by_task.get(task_id, [])
    if path is None:
        return list(found)
    inside = path.rstrip("/") + "/"
    return [c for c in found if any(name + "/" == inside or name.startswith(inside) for name in c.files)]


# ── Долг бумаг старых карточек ───────────────────────────────────────────────
# Отметка прощает карточке не больше записанного числа бед и только пока в её истории нет новых
# коммитов кода: тронутую карточку суд истории судит целиком, как новую. Новую отметку и рост
# старой против базы судимого диапазона суд называет долгом — иначе файл стал бы дверью.
DEBT_MARKS = "docs/pipeline-debt.yaml"
# Бумаги, карта и документы — не код: дописанная бумага не должна отнимать отметку.
NOT_CODE = (".tasks/", "docs/", "память/", "dev-map.yaml", "STATE.md")


def parse_debt_marks(text: str | None) -> dict[str, int]:
    """Отметки; ValueError — файл не разобран: нечитаемые отметки не «долгов нет»."""
    import yaml                      # доска и приёмка зовут модуль без отметок
    try:
        data = yaml.safe_load(text or "") or {}
    except yaml.YAMLError as trouble:
        raise ValueError(f"{DEBT_MARKS} не разобран: {trouble}") from trouble
    if not isinstance(data, dict) or not all(type(n) is int and n > 0 for n in data.values()):
        raise ValueError(f"{DEBT_MARKS} не разобран: ждём «карточка: число бед»")
    return data


def read_debt_marks(root) -> dict[str, int]:
    path = Path(root) / DEBT_MARKS
    return parse_debt_marks(path.read_text(encoding="utf-8")) if path.is_file() else {}


def grown_debt_marks(marks: dict[str, int], before: dict[str, int]) -> list[str]:
    """Отметки, которых в before не было или стало больше."""
    return [f"{card}: {before.get(card, 0)} → {n}" for card, n in sorted(marks.items()) if n > before.get(card, 0)]


def last_code_day(commits) -> str:
    """День последнего коммита кода; commits — [(день, [пути])], новые первыми. Кода нет — «»."""
    return next((day for day, paths in commits if any(not p.startswith(NOT_CODE) for p in paths)), "")


def debt_covered(mark: int | None, troubles: list, code_day: str, watershed: str) -> bool:
    """Прощён ли долг карточки: в пределах отметки, и кода после водораздела нет."""
    return mark is not None and len(troubles) <= mark and bool(watershed) and code_day <= watershed
