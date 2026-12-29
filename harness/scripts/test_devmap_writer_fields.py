#!/usr/bin/env python3
"""Проба: имя поля карточки, которое писатель карты берёт из ТАБЛИЦЫ, есть в схеме.

Авария 01.12.2026: в таблицу acceptance.ПОМЕТКА_ИСХОДА добавили исход
«ждёт-мутаций» → поле «мутации_ждут», а в harness/config/devmap-schema.yaml
поля не было. Приёмка записала его в карточку, карта стала невалидной: упали
демоны acceptance-watch и check-builder, гейт схемы не пускал коммит записей
писателей, очередь слияния стояла кодом 4 около двух часов. Поле внесли в схему
(4fc7687a2), но ничто не мешало повторить: литерал в одном месте ловит ревью,
а имя из таблицы-данных не видно ни в одной строке записи.

Что судит. Для каждой таблицы из ТАБЛИЦЫ_ПОЛЕЙ — её значения (у словаря —
значения, у кортежа и списка — элементы), взятые РАЗБОРОМ исходника писателя
(ast + literal_eval, без импорта: модуль писателя тянет конфиг проекта). Каждое
имя обязано стоять в «поля» схемы карты. «устаревшие» не годятся: их число на
карте ограничено сверху, и новая запись писателя сделает гейт красным.
Нет таблицы, таблица пуста или не литерал — провал: переименование таблицы не
должно молча выключать пробу.

Почему таблицы перечислены здесь. Поиск 01.12.2026 по scripts/ и harness/
(модульные таблицы, среди значений которых есть имена полей схемы) нашёл у
писателей карты только две таблицы имён полей — обе в scripts/acceptance.py.
task-closer.sh, archive-map.py, map-from-message.py, check-builder.sh пишут
поля литералами в одном месте (closed_reason, снято_когда…). Новый писатель с
таблицей полей — строка сюда.

Двери:
    DEVMAP_FIELDS_SCHEMA  путь к схеме карты (умолчание —
                          harness/config/devmap-schema.yaml от корня). Дверь
                          только у этой пробы: гейт схему из среды не берёт.
Прогон (только фоном):
    python3 scripts/test_devmap_writer_fields.py
Последняя строка: `ПОЛЯ ПИСАТЕЛЕЙ: случаев N, неудач F`.
"""
import ast
import os
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "lib"))
import demon_parts  # noqa: E402

SCHEMA = Path(os.environ.get("DEVMAP_FIELDS_SCHEMA")
              or ROOT / "harness" / "config" / "devmap-schema.yaml")

# (файл писателя от корня, имя модульной таблицы, чем она служит)
ТАБЛИЦЫ_ПОЛЕЙ = (
    ("scripts/acceptance.py", "ПОМЕТКА_ИСХОДА", "исход приёмки → поле пометки"),
    ("scripts/acceptance.py", "ПОМЕТКИ_СТРОИТЕЛЯ", "пометки — долг строителя"),
)


def names_of(path: Path, table: str) -> list[str]:
    """Имена полей из модульной таблицы файла и его частей; пусто — если таблицы нет."""
    tree = ast.parse(demon_parts.text_at(path))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == table for t in node.targets):
            value = ast.literal_eval(node.value)
            return list(value.values()) if isinstance(value, dict) else list(value)
    return []


def main() -> int:
    fields = set((yaml.safe_load(SCHEMA.read_text(encoding="utf-8")) or {}).get("поля") or {})
    cases = fails = 0

    def case(ok: bool, text: str) -> None:
        nonlocal cases, fails
        cases += 1
        fails += not ok
        print(f"{'ок ' if ok else 'НЕТ'} {text}")

    case(bool(fields), f"в схеме {SCHEMA} есть «поля» ({len(fields)})")
    for rel, table, what in ТАБЛИЦЫ_ПОЛЕЙ:
        names = names_of(ROOT / rel, table)
        case(bool(names), f"{rel}:{table} ({what}) разобрана — имён {len(names)}")
        for name in names:
            case(name in fields, f"{rel}:{table} пишет «{name}» — поле есть в схеме")
    print(f"ПОЛЯ ПИСАТЕЛЕЙ: случаев {cases}, неудач {fails}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
