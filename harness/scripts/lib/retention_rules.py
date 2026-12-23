"""Суд записи retention.yaml, по которой УДАЛЯЮТ: один для гейта и уборщиков (И-1).

Гейт (check-retention.py) краснеет на негодной записи, уборщики (persistent-tmp-sweep.py и сети в
docker-sweep.py) её пропускают. Суд один: иначе запись, прошедшая гейт, стирала бы чужое там, где
уборщик понимает её иначе.
"""
import math
import os
import re
from collections import Counter
from pathlib import Path

import yaml

try:
    from re import _parser as regex_parser
except ImportError:  # Python до 3.11
    import sre_parse as regex_parser

VAR_TMP = "/var/tmp"
VAR_TMP_CLEANER = "scripts/persistent-tmp-sweep.py: sweep"
NETWORK_PLACE = "docker networks"
NETWORK_CLEANER = "scripts/docker-sweep.py: сети"
# Столько первых знаков имени маска обязана назвать буквально: короче («harness-», «proba-») —
# это уже слово, с которого начинают и свои каталоги люди.
LITERAL_START = 10
# Наименьший срок, часов: стенды и сети живут минуты, и меньший срок снял бы их у идущего прогона.
MIN_HOURS = 1
# Имена, которые начинаются с переменной части (sha, PROJECT_NAME, pid). Маска здесь повторена
# целиком нарочно: ослабить её правкой одних данных нельзя.
VARIABLE_START = {
    ("door-checks", r"[0-9a-f]{8}-[0-9]+-[0-9]{10}(\.results|\.tar)?"),
    (NETWORK_PLACE, "[A-Za-z0-9][A-Za-z0-9_-]*-check-[0-9]+-[0-9]{10}-[A-Za-z0-9_-]+"),
    (NETWORK_PLACE, "dc[0-9]+t[0-9]{10}-check-[A-Za-z0-9_-]+"),
}


def read_creators(registry: str) -> list:
    """Раздел «создатели»; нет файла или раздела — пусто, не разобран или не список — ValueError."""
    try:
        data = yaml.safe_load(Path(registry).read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        return []
    except yaml.YAMLError as exc:
        raise ValueError(f"не YAML: {exc}") from exc
    rows = (data.get("создатели") or []) if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError("раздел «создатели» — не список записей")
    return rows


def literal_start(mask: str) -> int:
    """Сколько первых знаков имени маска называет буквально. Общее начало ветвей «|» разбор
    выносит сам, у ветвей без общего начала здесь 0."""
    count = 0
    for kind, _ in regex_parser.parse(mask):
        if kind is not regex_parser.LITERAL:
            break
        count += 1
    return count


def place_problem(where, root: str) -> str | None:
    if not isinstance(where, str):
        return f"где «{where}» — не строка"
    if where != os.path.normpath(where) or (where != root and not where.startswith(root + "/")):
        return f"где «{where}» — нужен путь внутри {root} без «..», «//» и «/» на конце"
    try:
        real = os.path.realpath(where)
    except ValueError as exc:   # нулевой байт
        return f"где {where!r} — не путь: {exc}"
    return None if real == where else f"где «{where}» идёт через ссылку"


def mask_problem(place: str, mask) -> str | None:
    if not isinstance(mask, str) or not mask:
        return f"маска «{mask}» — нужна непустая строка"
    try:
        re.compile(mask)    # часть отказов (просмотр назад без длины) даёт только сборка, не разбор
        start = literal_start(mask)
    except (re.error, OverflowError, RecursionError) as exc:
        return f"маска «{mask}» не разбирается: {exc}"
    if re.search(r"(?<!\\)\.[*+{]", mask):
        return f"маска «{mask}» берёт любые символы — забрала бы чужое"
    if start < LITERAL_START and (place, mask) not in VARIABLE_START:
        return f"маска «{mask}» начинается с {start} буквальных знаков, нужно от {LITERAL_START} — забрала бы чужое"
    return None


def term_problem(hours) -> str | None:
    # Сравнение, а не isfinite: у nan оно ложно, а огромное целое не переполняет float.
    if isinstance(hours, (int, float)) and not isinstance(hours, bool) and MIN_HOURS <= hours < math.inf:
        return None
    return f"срок_ч «{hours}» — нужно конечное число часов от {MIN_HOURS}"


def repeated_names(rows: list) -> set:
    """Имена, что в разделе не одни: класс записи и её срок ищутся по имени, у тёзок он был бы чужой."""
    names = Counter(row["имя"] for row in rows if isinstance(row, dict) and isinstance(row.get("имя"), str))
    return {name for name, count in names.items() if count > 1}


def row_problems(row, *, network: bool, root: str = VAR_TMP) -> list[str]:
    """Почему по записи нельзя удалять; пусто — можно."""
    if not isinstance(row, dict):
        return [f"запись «{row}» — не словарь"]
    where = row.get("где")
    if network:
        place = NETWORK_PLACE
        wrong_place = None if where == NETWORK_PLACE else f"где «{where}» — у сетей бывает только «{NETWORK_PLACE}»"
    else:
        place = where[len(root) + 1:] if isinstance(where, str) else ""
        wrong_place = place_problem(where, root)
    name = None if isinstance(row.get("имя"), str) and row["имя"] else "нет имени"
    return [p for p in (name, wrong_place, mask_problem(place, row.get("маска")), term_problem(row.get("срок_ч"))) if p]


def split_rows(rows: list, cleaner: str, root: str = VAR_TMP) -> tuple[list, list]:
    """(годные записи уборщика, [(имя, где, причина)] негодных). Запись-не-словарь ничья: её
    называет каждый уборщик."""
    good, bad = [], []
    repeated = repeated_names(rows)
    for row in rows:
        if isinstance(row, dict) and row.get("уборщик") != cleaner:
            continue
        fields = row if isinstance(row, dict) else {}
        problems = row_problems(row, network=cleaner == NETWORK_CLEANER, root=root)
        if isinstance(fields.get("имя"), str) and fields["имя"] in repeated:
            problems.append("имя повторено в другой записи")
        if problems:
            bad.append((str(fields.get("имя") or "?"), str(fields.get("где") or "?"), "; ".join(problems)))
        else:
            good.append(row)
    return good, bad
