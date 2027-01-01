"""Экран «Агенты»: сессии и помощники деревом, лента одного, его правки, коммиты и итог. Только чтение.

Журналов сессий служба панели не видит: указатель и ленты кладёт сторона агента (scripts/lib/agents_index.py,
agents_feed.py) уже под маской. Отсюда уходит одно — отметка «смотрят такого-то», пустой файл с номером из
указателя; путей и имён файлов браузер не называет. Доступ судит server.py — одной проверкой на все адреса view_data.py.
"""
import json
import re
from datetime import datetime
from pathlib import Path

import settings  # первым: ставит путь к scripts/lib
import overview
import state

FOLDER, SETTLED, LIVE = "agents", "index.json", "live.json"
PAGE = 20                   # сессий за раз
CHILDREN = 12               # помощников под сессией, пока её не раскрыли
TASKS_MAX = 300
STALE_S = 300
NOT_YET = "Указатель агентов ещё не собран: первый сбор идёт несколько минут"
PARTS = {"файл": "f", "коммит": "c"}
NUMBER = re.compile(r"\d{1,5}")


def _folder() -> Path:
    return settings.состояние_дир() / FOLDER


def _read(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _day(row: dict) -> str:
    """День по поясу сервера: в журнале время всемирное."""
    try:
        return datetime.fromisoformat(str(row["до"] or row["с"]).replace("Z", "+00:00")).astimezone().date().isoformat()
    except ValueError:
        return ""


def _load(settled: Path, live: Path) -> dict:
    """{номер: строка}: живое поверх улёгшегося."""
    rows = {}
    for path in (settled, live):
        for row in (_read(path) or {}).get("строки") or ():
            rows[row["id"]] = {**row, "день": _day(row)}
    return rows


def _rows() -> dict:
    folder = _folder()
    return overview._by_version([folder / SETTLED, folder / LIVE], _load)


def _order(row: dict) -> tuple:
    return row["идёт"], row["до"] or row["с"] or ""


def _fits(row: dict, params: dict) -> bool:
    words = params.get("искать", "").casefold().split()
    text = " ".join(str(row.get(key) or "") for key in ("имя", "задача", "модель", "тип", "id")).casefold()
    return all(word in text for word in words) and params.get("день", row["день"]) == row["день"] \
        and params.get("задача", row["задача"]) == row["задача"] and ("живые" not in params or row["идёт"])


def _depth(row: dict, rows: dict) -> int:
    """Помощник помощника стоит глубже. Предел — от петли в данных."""
    depth = 0
    while row and row["родитель"] in rows and depth < 5:
        row, depth = rows[row["родитель"]], depth + 1
    return depth


def _branch(row: dict, below: dict, rows: dict) -> list:
    """Помощник и под ним его помощники."""
    found = [{**row, "глубина": _depth(row, rows)}]
    for child in sorted(below.pop(row["id"], ()), key=_order, reverse=True):
        found += _branch(child, below, rows)
    return found


def _children(helpers: list, rows: dict) -> list:
    here = {row["id"] for row in helpers}
    below = {}
    for row in helpers:
        below.setdefault(row["родитель"] if row["родитель"] in here else None, []).append(row)
    return [line for row in sorted(below.pop(None, ()), key=_order, reverse=True) for line in _branch(row, below, rows)]


def _tree(rows: dict, params: dict) -> dict:
    fit = [row for row in rows.values() if _fits(row, params)]
    groups = {}
    for row in fit:
        groups.setdefault(row["сессия"], []).append(row)
    lost = {"вид": "сессия", "родитель": None, "имя": "", "задача": None, "модель": None, "тип": None, "с": None, "до": None, "токены": None, "ответов": None,
            "конец": None, "идёт": False, "день": ""}
    tops = [(rows.get(ident) or {**lost, "id": ident, "сессия": ident}, [row for row in group if row["id"] != ident]) for ident, group in groups.items()]
    tops.sort(key=lambda top: max(map(_order, [*top[1], *([top[0]] if top[0] in fit else [])])), reverse=True)
    start = int(params["с"]) if NUMBER.fullmatch(params.get("с", "")) else 0
    opened, shown = params.get("раскрыть"), []
    for top, helpers in tops[start:start + PAGE]:
        lines = _children(helpers, rows)
        kept = lines if top["id"] == opened else lines[:CHILDREN]
        shown.append({**top, "помощников": len(lines), "помощники": kept})
    by_day = [row for row in rows.values() if params.get("день", row["день"]) == row["день"]]
    return {"сессии": shown, "сессий": len(tops), "найдено": len(fit), "всего": len(rows), "живых": sum(row["идёт"] for row in rows.values()),
            "дни": sorted({row["день"] for row in rows.values() if row["день"]}, reverse=True),
            "задачи": sorted({row["задача"] for row in by_day if row["задача"]})[:TASKS_MAX]}


def _task_title(task: str | None) -> str | None:
    if not task:
        return None
    found = state.find_task(state.board(), task)
    return overview.hide_addresses(str(found.get("название") or ""), overview.bracketed) or None if found else None


def _one(row: dict, params: dict) -> tuple:
    """Лента одного: голова и порция. Пока сторона агента готовит — `готовится`."""
    folder, key = _folder(), row["id"]
    state.mark(folder / "screen.want")
    state.mark_viewer()         # карта дремлет без зрителя, а ленту запускает она
    if not state.mark(folder / f"{key}.want"):
        return 503, {"нет данных": "Ленту готовить некому: служба панели не смогла поставить отметку «смотрят»"}
    for name, sign in PARTS.items():
        if name in params:
            made = _read(folder / f"{key}.{sign}{params[name]}.json") if NUMBER.fullmatch(params[name]) else None
            return (200, {name: made}) if made else (404, {"нет данных": "Этой правки ещё нет: подожди несколько секунд"})
    head, agent = _read(folder / f"{key}.head.json"), {**row, "название_задачи": _task_title(row["задача"])}
    if head is None:
        trouble = _read(folder / "trouble.json")
        return (503, {"нет данных": trouble["беда"]}) if trouble else (200, {"агент": agent, "готовится": True, "голова": None, "порция": None})
    last = max(0, head["порций"] - 1)
    number = int(params["часть"]) if NUMBER.fullmatch(params.get("часть", "")) else last
    made = _read(folder / f"{key}.{number}.json")
    return 200, {"агент": agent, "готовится": made is None and head["порций"] > 0, "голова": head,
                 "порция": made and {"номер": number, "события": made["события"]}}


def answer(_rest: list, params: dict) -> tuple:
    """/agenty — дерево: `искать`, `день`, `задача`, `живые`, `с`, `раскрыть`; ?агент=<номер> — лента: `часть`, `файл`, `коммит`."""
    try:
        rows, taken = _rows(), (_folder() / LIVE).stat().st_mtime
    except OSError:
        return 503, {"нет данных": NOT_YET}
    if "агент" in params:
        row = rows.get(params["агент"])
        return _one(row, params) if row else (404, {"нет данных": "Такого агента в указателе нет"})
    state.mark_viewer()
    state.mark(_folder() / "screen.want")
    return 200, {"снято": datetime.fromtimestamp(taken).astimezone().isoformat(timespec="seconds"), **_tree(rows, params)}
