"""Запас scripts/lib на время укладки: пока выпуск ложится пофайлово, обновлятор и сторож команд читают
модули одной с ними сборки. Кладёт и снимает его дверь укладки scripts/layout-door.py.

Договор с точками входа: запас лежит рядом с lib (та же глубина пути) под хэшем той точки входа, для
которой он годится; она и берёт модули оттуда. Приставка имени одна на обе: её знают .gitignore копий и
двери прежних выпусков, они снимут и запас сторожа.
"""
import os
import shutil
from pathlib import Path

import layout_manifest

UPDATER = "scripts/update.py"
GUARD = "scripts/hooks/guard_bash.py"
PREFIX = ".updater-"


def _draft(project: str) -> Path:
    draft = Path(project, "scripts", f"{PREFIX}draft")
    shutil.rmtree(draft, ignore_errors=True)
    return draft


def _keep(project: str, key: str, modules: dict, copy) -> None:
    """Запас встаёт переименованием, сразу полным. Оставшийся от оборванного прогона не переснимается:
    файлы вокруг него уже смешаны, а по нему, возможно, работают."""
    shelter = Path(project, "scripts", f"{PREFIX}{key}")
    if shelter.is_dir():
        return
    draft = _draft(project)
    for name, source in modules.items():
        copy(source, str(draft / name))
    os.rename(draft, shelter)


def _present(project: str) -> dict:
    return {module.name: str(module) for module in Path(project, "scripts", "lib").glob("*.py")}


def keep_updater(project: str, entries: list, copy) -> None:
    """Прежний набор — точке входа обновлятора, что стоит в проекте: оборванную укладку есть чем откатить."""
    entry = Path(project, UPDATER)
    touched = any(e.writes and (e.rel == UPDATER or e.rel.startswith("scripts/lib/")) for e in entries)
    # Обновлятор одним файлом о запасе не знает.
    if touched and entry.is_file() and any(Path(project, "scripts", "lib").glob("updater_*.py")):
        _keep(project, layout_manifest.git_blob(str(entry)), _present(project), copy)


def stage_guard(project: str, entries: list, copy):
    """Новый набор — новой точке входа сторожа. Возвращает её запись, которую класть первой: одна замена
    переводит проект на новый набор, а lib, где файлы меняются по одному, сторож не читает, пока запас не
    снят. Точка входа не меняется — переводит само имя запаса.
    None — класть обычным порядком: сторож удержан, не меняется или о запасе не знает."""
    guard = next((e for e in entries if e.rel == GUARD and e.state != "held"), None)
    laid = {Path(e.rel).name: e.src for e in entries
            if e.writes and e.rel.endswith(".py") and os.path.dirname(e.rel) == "scripts/lib"}
    if guard is None or not (guard.writes or laid) or PREFIX not in Path(guard.src).read_text(encoding="utf-8"):
        return None
    _keep(project, guard.blob_new, {**_present(project), **laid}, copy)
    return guard if guard.writes else None


def drop_all(project: str) -> None:
    """Выпуск лёг целиком. Имя снимается раньше содержимого: полупустой запас хуже никакого."""
    draft = _draft(project)
    for shelter in Path(project, "scripts").glob(f"{PREFIX}*"):
        os.rename(shelter, draft)
        shutil.rmtree(draft)
