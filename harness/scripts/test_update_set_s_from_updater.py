#!/usr/bin/env python3
"""Набор S судится данными выпуска, если у старой копии их ещё нет.

Команда перехода зовёт НОВЫЙ update.py из извлечения выпуска
(<D>/harness/scripts/update.py, рядом <D>/harness/config с update-rollback.yaml и
copy-subject-checks.yaml) с --корень старой копии, у которой этих файлов нет.
Обновлятор искал их только в корне копии — набор S выходил пуст, и переход
отказывал. Данные выпуска лежат рядом с самим обновлятором: третий каталог
поиска — config при его harness/.

Стенд — свой каталог: «извлечение» <D>/harness/scripts/update.py (+ lib) и
<D>/harness/config с обоими файлами; «старая копия» — каталог с пустым
harness/config. Обновлятор берётся из двери UPDATE_UNDER_TEST (по умолчанию
рядом с пробой) — так проба судит мутанта в копии.

Случаи:
  С1 check_set_s(корень старой копии) — имена из данных извлечения;
  С2 главные_проверки(корень старой копии) — имена из извлечения, не None;
  С3 файлы есть в корне копии — берутся они, а не данные извлечения.

Прогон: python3 scripts/test_update_set_s_from_updater.py   (0 — все случаи прошли)
"""
import importlib.util
import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
UPDATER = Path(os.environ.get("UPDATE_UNDER_TEST") or HERE / "update.py")

ГЛАВНЫЕ_ВЫПУСКА = 'главные:\n  - имя: "сторож выпуска"\n    почему: "стенд"\n'
ПРЕДМЕТ_ВЫПУСКА = 'проверки:\n  - имя: "предмет выпуска"\n    предмет: машина\n'
ГЛАВНЫЕ_КОПИИ = 'главные:\n  - имя: "сторож копии"\n    почему: "стенд"\n'
ПРЕДМЕТ_КОПИИ = 'проверки:\n  - имя: "предмет копии"\n    предмет: данные\n'

случаев = неудач = 0


def судить(имя: str, беды: list) -> None:
    global случаев, неудач
    случаев += 1
    if беды:
        неудач += 1
        print(f"ПЛОХО · {имя}")
        for беда in беды:
            print(f"    {беда}")
    else:
        print(f"ок  · {имя}")


def стенд(корень: Path) -> tuple:
    """Извлечение выпуска с обновлятором и данными; старая копия без данных."""
    извлечение = корень / "D"
    скрипты = извлечение / "harness" / "scripts"
    скрипты.mkdir(parents=True)
    shutil.copy(UPDATER, скрипты / "update.py")
    shutil.copytree(HERE / "lib", скрипты / "lib")
    данные = извлечение / "harness" / "config"
    данные.mkdir()
    (данные / "update-rollback.yaml").write_text(ГЛАВНЫЕ_ВЫПУСКА, encoding="utf-8")
    (данные / "copy-subject-checks.yaml").write_text(ПРЕДМЕТ_ВЫПУСКА, encoding="utf-8")
    копия = корень / "копия"
    (копия / "harness" / "config").mkdir(parents=True)
    return скрипты / "update.py", копия


def загрузить(путь: Path):
    спец = importlib.util.spec_from_file_location("обновление_из_выпуска", путь)
    модуль = importlib.util.module_from_spec(спец)
    спец.loader.exec_module(модуль)
    return модуль


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="set-s-") as врем:
        путь, копия = стенд(Path(врем))
        модуль = загрузить(путь)

        набор = модуль.check_set_s(корень=копия)
        ждём = {"сторож выпуска", "предмет выпуска"}
        судить("С1 набор S старой копии — из данных выпуска",
               [] if набор == ждём else [f"ждали {sorted(ждём)}, получили {sorted(набор)}"])

        главные = модуль.главные_проверки(корень=копия)
        судить("С2 главные проверки старой копии — из данных выпуска",
               [] if главные == {"сторож выпуска"} else [f"ждали {{'сторож выпуска'}}, получили {главные!r}"])

        данные_копии = копия / "harness" / "config"
        (данные_копии / "update-rollback.yaml").write_text(ГЛАВНЫЕ_КОПИИ, encoding="utf-8")
        (данные_копии / "copy-subject-checks.yaml").write_text(ПРЕДМЕТ_КОПИИ, encoding="utf-8")
        набор = модуль.check_set_s(корень=копия)
        главные = модуль.главные_проверки(корень=копия)
        ждём = {"сторож копии", "предмет копии"}
        беды = []
        if набор != ждём:
            беды.append(f"набор S: ждали {sorted(ждём)}, получили {sorted(набор)}")
        if главные != {"сторож копии"}:
            беды.append(f"главные: ждали {{'сторож копии'}}, получили {главные!r}")
        судить("С3 данные в корне копии важнее данных выпуска", беды)

    print(f"случаев {случаев}, неудач {неудач}")
    return 1 if неудач else 0


if __name__ == "__main__":
    sys.exit(main())
