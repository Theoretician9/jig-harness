#!/usr/bin/env python3
"""Порог ротации смены даёт 200 000 токенов везде, где он задан.

Слово владельца: ротация смены при 200 тыс. Порог — произведение двух ключей
(CTX_WINDOW_TOKENS × CTX_ROTATE_PCT / 100), поэтому сверять одно число нельзя:
режим, сменивший окно без процента, сдвигает порог молча.

Вызов: test_rotate_default.py [harness.conf [modes.yaml]]
"""
import pathlib
import re
import sys

import yaml

КОРЕНЬ = pathlib.Path(__file__).resolve().parent.parent
ЦЕЛЬ = 200000
ОКНО, ПРОЦЕНТ = "CTX_WINDOW_TOKENS", "CTX_ROTATE_PCT"


def ключи_conf(текст):
    итог = {}
    for строка in текст.splitlines():
        найдено = re.match(r"^([A-Z_]+)=\"?([^\"#\s]*)", строка)
        if найдено:
            итог[найдено.group(1)] = найдено.group(2)
    return итог


def судимые(текст_conf, текст_modes):
    """Тройки (имя, окно, процент): умолчание и каждый режим, трогающий ключи."""
    умолчание = ключи_conf(текст_conf)
    итог = []
    if ОКНО in умолчание and ПРОЦЕНТ in умолчание:
        итог.append(("умолчание", умолчание[ОКНО], умолчание[ПРОЦЕНТ]))
    режимы = (yaml.safe_load(текст_modes) or {}).get("режимы") or {}
    for имя, режим in режимы.items():
        свои = (режим or {}).get("harness.conf") or {}
        if ОКНО not in свои and ПРОЦЕНТ not in свои:
            continue
        # Недостающий ключ режим берёт из умолчания — так его применяет переключатель.
        окно = свои.get(ОКНО, умолчание.get(ОКНО))
        процент = свои.get(ПРОЦЕНТ, умолчание.get(ПРОЦЕНТ))
        if окно is not None and процент is not None:
            итог.append((имя, окно, процент))
    return итог


def main(argv):
    conf_путь = pathlib.Path(argv[1]) if len(argv) > 1 else КОРЕНЬ / "harness/config/harness.conf"
    modes_путь = pathlib.Path(argv[2]) if len(argv) > 2 else КОРЕНЬ / "harness/config/modes.yaml"
    текст_conf = conf_путь.read_text(encoding="utf-8")
    тройки = судимые(текст_conf, modes_путь.read_text(encoding="utf-8"))
    упало = 0
    if not тройки:
        print("ПРОВАЛ: не найдено ни одной пары окно+процент — судить нечего")
        упало += 1
    for имя, окно, процент in тройки:
        порог = int(окно) * int(процент) // 100
        # Окно не больше цели: 200 тыс. недостижимы без 100 %, достаточно порога внутри окна.
        годен = порог < int(окно) if int(окно) <= ЦЕЛЬ else порог == ЦЕЛЬ
        print(f"{'ок' if годен else 'ПРОВАЛ'}: {имя}: {окно} × {процент} % = {порог}")
        упало += not годен
    if "~300 000" in текст_conf:
        print("ПРОВАЛ: в harness.conf остался текст «~300 000»")
        упало += 1
    print(f"проверено {len(тройки) + 1}, упало {упало}")
    return 1 if упало else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
