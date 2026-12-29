"""Таблица мутаций: один читатель для сверки текстов и прогона (mutation-probe.sh).

Носителей два: harness/config/invariants.yaml и probe-mutations.yaml. Стенд называет свои через
HARNESS_INVARIANTS и HARNESS_PROBE_MUTATIONS, иначе проба судила бы боевые данные.
"""
import os

import yaml

PACKAGE_ROOT = "${STARTER_DIR}"


def as_list(value) -> list:
    """Поле записи — строка или список: у механизма бывает несколько мест, где ложь незаметна."""
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def mechanism_path(path):
    """Механизм вне дерева назван от пакета; каталог пакета прибор кладёт в MECH_STARTER."""
    return path.replace(PACKAGE_ROOT, os.environ.get("MECH_STARTER", ""), 1) if isinstance(path, str) else path


def load_records() -> tuple[list, dict]:
    """(инварианты, {проба: запись}); механизм пробы — всегда список путей.

    Инварианты есть в каждой установке: нет файла — исключение, а не пустая таблица. Таблицы
    проб у установки может не быть."""
    invariants = os.environ.get("HARNESS_INVARIANTS") or "harness/config/invariants.yaml"
    probes = os.environ.get("HARNESS_PROBE_MUTATIONS") or "harness/config/probe-mutations.yaml"
    with open(invariants, encoding="utf-8") as fh:
        rules = (yaml.safe_load(fh) or {}).get("инварианты") or []
    records = {}
    if os.path.exists(probes):
        with open(probes, encoding="utf-8") as fh:
            records = (yaml.safe_load(fh) or {}).get("пробы") or {}
    return rules, {probe: {**(record or {}), "механизм": [mechanism_path(m) for m in as_list((record or {}).get("механизм"))]}
                   for probe, record in records.items()}


def mutation_cases(record: dict) -> tuple[list, str]:
    """([(выражение, имя случая)], беда): непарную запись не судит ни один режим — имя случая
    досталось бы чужой мутации."""
    edits, cases = as_list(record.get("мутация")), as_list(record.get("мутация_случай"))
    if edits and len(edits) != len(cases):
        return [], f"мутаций {len(edits)}, названных случаев {len(cases)} — данные не парны"
    return list(zip(edits, cases)), ""
