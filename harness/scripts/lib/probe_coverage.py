"""Какие пробы покрыты записью мутаций — ОДНО место для двух читателей.

Читают его `scripts/build-live-check-list.py` (предикат класса D) и
`scripts/check-probe-mutations.py` (ворота «проба без записи мутаций»). Две
копии разошлись бы молча: одна считала бы покрытой пробу, которую вторая
краснит.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import yaml_fast  # noqa: E402


def normalize_key(key: str) -> str:
    # Живые данные пишут одну пробу как `scripts/./t.py`, `harness/../scripts/t.py`
    # и `scripts/t.sh#имя` (несколько механизмов у одной пробы); файл у всех один.
    return os.path.normpath(str(key).split("#")[0])


def _load(path: Path) -> dict:
    return yaml_fast.load_file(path) or {}


def covered_probes(mutations: Path, invariants: Path) -> set[str] | None:
    """Нормализованные пути проб с НАЗВАННОЙ мутацией, из обоих носителей.

    None — ни одного носителя нет на диске: «судить нечем» не равно «покрытых нет».
    """
    if not mutations.exists() and not invariants.exists():
        return None
    # Пустой файл и отсутствие файла покрывают одинаково — ничего.
    inputs = [path.read_bytes() if path.exists() else b"" for path in (mutations, invariants)]
    return set(yaml_fast.remembered("covered-probes", inputs, lambda: _covered(*inputs), code=(__file__,)))


def _covered(mutations: bytes, invariants: bytes) -> list[str]:
    named = {normalize_key(probe)
             for probe, record in ((yaml_fast.load(mutations) or {}).get("пробы") or {}).items()
             if (record or {}).get("мутация")}
    for invariant in (yaml_fast.load(invariants) or {}).get("инварианты") or []:
        if invariant.get("мутация"):
            # Только слова, похожие на путь пробы, и ЦЕЛЫМ словом: подстрока
            # зачла бы `test_a.py` по команде, зовущей `test_a.py.bak`.
            named |= {normalize_key(word)
                      for word in str(invariant.get("доказательство") or "").split()
                      if word.endswith((".py", ".sh"))}
    return sorted(named)


def unpaired_records(mutations: Path, invariants: Path) -> list[str]:
    """Записи, где мутаций и названных случаев разное число: «ключ: мутаций N, случаев M».

    Прибор (mutation-probe.sh) бросает такую запись целиком, и её проба остаётся без суда,
    хотя запись стоит в носителе и покрытие её засчитывает.
    """
    def count(value) -> int:
        return len(value) if isinstance(value, list) else int(value is not None)

    records = list((_load(mutations).get("пробы") or {}).items())
    records += [(item.get("id"), item) for item in _load(invariants).get("инварианты") or []]
    sizes = [(key, count((record or {}).get("мутация")), count((record or {}).get("мутация_случай")))
             for key, record in records]
    return [f"{key}: мутаций {edits}, случаев {cases}" for key, edits, cases in sizes
            if edits and edits != cases]


def declared_exceptions(mutations: Path) -> dict:
    """Ключ верхнего уровня `без_мутаций`: путь или каталог с `/` на конце → причина."""
    if not mutations.exists():
        return {}
    return _load(mutations).get("без_мутаций") or {}


def under_exception(probe: str, key: str) -> bool:
    # Каталог — только с `/` на конце: без него `scripts/test_e` накрыл бы
    # `scripts/test_env.sh` по префиксу.
    if key.endswith("/"):
        return probe.startswith(key)
    return probe == os.path.normpath(key)
