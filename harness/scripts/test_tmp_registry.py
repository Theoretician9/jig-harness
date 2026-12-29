#!/usr/bin/env python3
"""T-R: каждый создатель временного каталога в коде харнеса записан в реестр уборки /tmp.

    python3 scripts/test_tmp_registry.py      # 0 — реестр полон

Суд отдельно от проб самой уборки (test_tmp_sweep.py): те идут минуты и только в полном прогоне, и
создатель без записи доходил до master. Этот идёт секунды, и выбор берёт его на любой файл
кода, где создатель может появиться (входы_проб в release-train.yaml).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from test_tmp_sweep import HERE, QUARANTINE, UNKNOWN, WASTE, load_cfg

# Создатель временного имени: литеральный префикс Python-вызова или шаблона shell `mktemp`.
# Шаблон с переменной (`/tmp/$MARK.XXXX`) имени не называет — его не берём.
CREATOR_PATTERNS = (
    re.compile(r"(?:mkdtemp|mkstemp|TemporaryDirectory|NamedTemporaryFile)"
               r"\([^()]*?\bprefix\s*=\s*[\"']([^\"']+)[\"']"),
    re.compile(r"mktemp\s+(?:-d\s+)?[\"']?(?:\$\{TMPDIR:-/tmp\}|/tmp)/([^\"'\s/$]+?)X{3,}"),
    re.compile(r"mktemp\s+(?:-d\s+)?-t\s+[\"']?([^\"'\s/$]+?)X{3,}"),
    # `-p <каталог>`: каталог переменный (вид пакета у судьи среза), имя — литерал.
    re.compile(r"mktemp\s+(?:-d\s+)?-p\s+(?:\"[^\"]*\"|\S+)\s+[\"']?([^\"'\s/$]+?)X{3,}"),
)
# Префикс именем константы: значение — из строки `ИМЯ = "…"` того же файла.
NAMED_PREFIX = re.compile(r"(?:mkdtemp|mkstemp|TemporaryDirectory|NamedTemporaryFile)"
                          r"\([^()]*?\bprefix\s*=\s*(\w+)\s*[,)]")
# Пары «проект | пакет»: хуки и панель в пакете лежат иначе, чем в проекте.
CREATOR_DIRS = ((HERE,), (HERE / "lib",), (HERE / "hooks", HERE.parent / "hooks"),
                (HERE.parent / "harness" / "panel", HERE.parent / "panel"))


def layout_script() -> Path:
    # Раскладчик в проект не кладётся, а его самотест сорит в /tmp из ворот проекта.
    local = HERE.parent / "razlozhit-harnes.sh"
    if local.is_file():
        return local
    sys.path.insert(0, str(HERE / "lib"))
    import config
    return config.katalog_paketa() / "harness" / "razlozhit-harnes.sh"


def tree_creators() -> dict[str, list[str]]:
    dirs = [next((d for d in pair if d.is_dir()), None) for pair in CREATOR_DIRS]
    missing = [str(pair[0]) for pair, d in zip(CREATOR_DIRS, dirs) if d is None]
    assert not missing, f"каталоги создателей не найдены: {missing}"
    layout = layout_script()
    assert layout.is_file(), f"раскладчик не найден: {layout}"
    creators: dict[str, list[str]] = {}
    sources = [s for folder in dirs for s in sorted([*folder.glob("*.py"), *folder.glob("*.sh")])]
    for source in [*sources, layout]:
        text = source.read_text(encoding="utf-8", errors="replace")
        for pattern in CREATOR_PATTERNS:
            for found in pattern.finditer(text):
                line = text.count("\n", 0, found.start()) + 1
                creators.setdefault(found[1], []).append(f"{source}:{line}")
        for found in NAMED_PREFIX.finditer(text):
            value = re.search(rf"^{found[1]}\s*=\s*[\"']([^\"']+)[\"']", text, re.M)
            if value:
                line = text.count("\n", 0, found.start()) + 1
                creators.setdefault(value[1], []).append(f"{source}:{line}")
    return creators


def judge_registry() -> None:
    """Каждый префикс отходов — ровно префикс временного каталога, который
    создаёт код харнеса (mkdtemp/mkstemp/TemporaryDirectory/NamedTemporaryFile/
    mktemp в scripts, хуках, панели); и обратно: каждый такой создатель записан в
    отходы, защищено или не_отходы, а у записи не_отходы есть создатель;
    dognat/cdp — не отходы (дерево разбора конфликта); реестр не пуст."""
    cfg = load_cfg()
    waste = cfg.get("отходы_проб") or []
    assert waste, "реестр отходов пуст — проба ничего бы не судила"
    creators = tree_creators()
    assert creators, "в дереве не найдено ни одного создателя временного каталога"
    bad = [p for p in waste if p.startswith(("dognat", "cdp"))]
    assert not bad, f"в реестре отходов работа, а не отходы: {bad}"
    no_dash = [p for p in waste if not p.endswith("-")]
    assert not no_dash, f"префиксы без дефиса ловят чужое: {no_dash}"
    orphan = [p for p in waste if p not in creators]
    assert not orphan, f"у префиксов нет создателя-пробы: {orphan}"
    assert WASTE in waste, f"{WASTE} — отход, на котором стоят пробы, не в реестре"
    assert not any(UNKNOWN.startswith(p) for p in waste), f"{UNKNOWN} попал в реестр"
    protected = cfg.get("защищено") or []
    not_waste = cfg.get("не_отходы") or []
    stands = cfg.get("стенды_харнеса") or []
    assert stands, "нет стенды_харнеса — семьи proba-/live-check-probe-/evo- уборка не видит"
    bad_stands = [s for s in stands if not s.endswith("-")]
    assert not bad_stands, f"префиксы стендов без дефиса ловят чужое: {bad_stands}"
    top_stands = tuple(s for s in stands if "/" not in s)
    covered = [p for p in not_waste if p.startswith(top_stands)]
    assert not covered, f"не_отходы под префиксом стендов — уборка их всё равно возьмёт: {covered}"
    unregistered = [f"{p} ({creators[p][0]})" for p in sorted(creators)
                    if not p.startswith((*waste, *protected, *top_stands)) and p not in not_waste]
    assert not unregistered, f"создатель есть, записи в реестре нет: {unregistered}"
    stale = [p for p in not_waste if p not in creators]
    assert not stale, f"в не_отходы префиксы без создателя: {stale}"
    for name in ("claude-", "cc-socks", QUARANTINE):
        assert name in protected, f"«{name}» не в защищено"
    assert ".sql" in (cfg.get("похоже_на_данные") or []), "«.sql» не в похоже_на_данные"
    terms = cfg.get("сроки_ч") or {}
    for key in ("отходы_ночь", "отходы_давление", "неизвестное_ночь",
                "неизвестное_давление", "карантин"):
        assert key in terms, f"нет срока «{key}»"


def main() -> int:
    try:
        judge_registry()
    except AssertionError as trouble:
        print(f"ПРОВАЛ T-R: {trouble}")
        return 1
    print("ок     T-R")
    return 0


if __name__ == "__main__":
    sys.exit(main())
