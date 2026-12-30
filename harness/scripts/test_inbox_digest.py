#!/usr/bin/env python3
"""Проба имени спутника отказов у inbox-digest.py.

Беда (3.10 отчёта соседней установки, повтор класса их `7600c30`): спутник
отказов родства пишется в `память/.детали-разобрано`. Всё в `память/` едет в
контекст модели, а такие имена — латиницей (владелец 21.09.2026); гейт имён
этот файл отверг бы, но судит только НОВЫЕ пути в коммите, а файл рождает
демон. Тот же класс уже чинили: `.задачи-разобрано` → `.tasks-triaged`.

Проба судит ПОВЕДЕНИЕ, а не константу: зовёт настоящего писателя
(`отказать_в_родстве`) на стенде и судит гейтом имён КАЖДЫЙ файл, который он
родил. Прочитанное обратно (`отказы_родства`) обязано совпасть с записанным —
иначе переименование писателя без читателя прошло бы молча.

Двери для мутаций: INBOX_DIGEST_UNDER_TEST и CHECK_FILE_NAMES_UNDER_TEST.

    python3 scripts/test_inbox_digest.py
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import sys
import tempfile
import types
from pathlib import Path

ЗДЕСЬ = Path(__file__).resolve().parent
ПОДСУДНЫЙ = Path(os.environ.get("INBOX_DIGEST_UNDER_TEST") or ЗДЕСЬ / "inbox-digest.py")
ГЕЙТ_ИМЁН = Path(os.environ.get("CHECK_FILE_NAMES_UNDER_TEST") or ЗДЕСЬ / "check-file-names.py")


def загрузить(путь: Path, имя: str):
    спец = importlib.util.spec_from_file_location(имя, путь)
    модуль = importlib.util.module_from_spec(спец)
    спец.loader.exec_module(модуль)
    return модуль


def main() -> int:
    свод = загрузить(ПОДСУДНЫЙ, "inbox_digest_под_тестом")
    гейт = загрузить(ГЕЙТ_ИМЁН, "check_file_names_для_пробы")
    словарь = гейт.английские_слова()
    плохо, всего = 0, 0

    def итог(верно: bool, имя: str, подробно: str = "") -> None:
        nonlocal плохо, всего
        всего += 1
        if верно:
            print(f"  ок    {имя}")
        else:
            плохо += 1
            print(f"  ПЛОХО {имя}" + (f" — {подробно}" if подробно else ""))

    with tempfile.TemporaryDirectory() as стенд:
        корень = Path(стенд)
        with contextlib.redirect_stdout(io.StringIO()):
            свод.отказать_в_родстве("hr.проба-родства", корень)
        рождённые = sorted(str(п.relative_to(корень)) for п in корень.rglob("*") if п.is_file())
        итог(len(рождённые) == 1, "писатель отказа родил ровно один файл",
             f"файлы: {рождённые}")
        нелатинские = гейт.находки(рождённые)
        итог(not нелатинские,
             "БОЛЬНОЙ 3.10: имя спутника отказов — латиница (оно едет в контекст модели)",
             f"гейт имён отверг: {нелатинские}")
        транслит = гейт.транслитные_имена(рождённые, словарь=словарь)
        итог(not транслит, "имя спутника отказов — английские слова, не транслит",
             f"транслит: {транслит}")
        итог(all(р.startswith("память/") for р in рождённые),
             "спутник лежит в память/ — там его ищут писатель и читатель",
             f"файлы: {рождённые}")
        прочитано = свод.отказы_родства(корень)
        итог(прочитано == {"hr.проба-родства"},
             "читатель видит записанный отказ — писатель и читатель на одном имени",
             f"прочитано: {прочитано}")

    # Находка sample-28 08.12 п.3: id вида tg-lead-<число> ронял свод ValueError —
    # порядок брался float(id), а id не обязан быть временем.
    with tempfile.TemporaryDirectory() as стенд:
        инбокс = Path(стенд)
        for имя, возраст in (("1794916438.1", 600), ("tg-lead-7", 60)):
            ф = инбокс / f"{имя}.txt"
            ф.write_text(f"проба порядка {имя}", encoding="utf-8")
            os.utime(ф, (1_800_000_000 - возраст, 1_800_000_000 - возраст))
        try:
            строки = свод.свод(инбокс, инбокс / "нет-карты.yaml", сейчас=1_800_000_000)
            порядок = [с for с in строки if "проба порядка" in с]
            верно, подробно = len(порядок) == 2 and "tg-lead-7" in порядок[0], f"строки: {порядок}"
        except ValueError as ош:
            верно, подробно = False, f"ValueError: {ош}"
        итог(верно, "БОЛЬНОЙ sample-28 08.12: id не число — свод цел, новое первым", подробно)

    # Два письма стоили трёх полных разборов карты, 12–21 с, и хук конца хода снимали по сроку.
    with tempfile.TemporaryDirectory() as стенд:
        логи, инбокс, карта = Path(стенд) / "log", Path(стенд) / "inbox", Path(стенд) / "dev-map.yaml"
        логи.mkdir()
        инбокс.mkdir()
        for номер in (1, 2):
            (инбокс / f"{номер}00.0.txt").write_text("переделать механизм расстановки карточек", encoding="utf-8")
        карточки = "".join(f"      - id: t.{n}\n        status: plan\n        title: Карточка {n}\n" for n in range(210))
        текст = (f"queue: []\nlines:\n  - id: core\n    tasks:\n{карточки}      - id: hr.parent\n        status: wip\n"
                 "        title: Механизм расстановки карточек\n")
        карта.write_text(текст, encoding="utf-8")
        было = {имя: os.environ.get(имя) for имя in ("LOG_DIR", "HARNESS_ACTIVE_LINE")}
        os.environ.update(LOG_DIR=str(логи), HARNESS_ACTIVE_LINE="core")
        # Подменяется yaml внутри модуля, а не load: load уходит процессам разбора по имени.
        целиком, настоящий = [], свод.yaml_fast.yaml
        свод.yaml_fast.yaml = types.SimpleNamespace(YAMLError=настоящий.YAMLError, load=lambda источник, Loader: (
            целиком.append(str(источник).count("- id: t.")) or настоящий.load(источник, Loader=Loader)))
        try:
            первый = свод.свод(инбокс, карта, сейчас=1_800_000_000)
            второй = свод.свод(инбокс, карта, сейчас=1_800_000_000)
            карта.write_text(текст.replace("hr.parent", "hr.renamed"), encoding="utf-8")
            третий = "\n".join(свод.свод(инбокс, карта, сейчас=1_800_000_000))
        finally:
            свод.yaml_fast.yaml = настоящий
            for имя, значение in было.items():
                os.environ.pop(имя) if значение is None else os.environ.update({имя: значение})
        итог(max(целиком) < 100, "свод не разбирает карту целиком", f"карточек в разборах: {целиком}")
        итог("hr.parent" in "\n".join(первый) and первый == второй, "свод из памяти карточек — тот же", f"{первый} / {второй}")
        итог("hr.renamed" in третий and "hr.parent" not in третий, "УСТАРЕВШИЙ: карта сменилась — свод по новой карте", третий)

    print(f"\nвсего путей: {всего}, неудач: {плохо}")
    return 1 if плохо else 0


if __name__ == "__main__":
    sys.exit(main())
