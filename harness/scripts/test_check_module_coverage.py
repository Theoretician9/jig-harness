#!/usr/bin/env python3
"""Проба сторожа покрытия модулей `scripts/check-module-coverage.py` — чёрным ящиком.

Зачем. Владелец 08.12.2026 (память/owner-orders-08-12-verbatim.md): харнес делится
на согласованные модули. Обещание «каждый механизм реестра — ровно в одном модуле»
держит данные `harness/config/modules.yaml` и этот сторож. Сторож, которого не
роняет его же поломка, — не сторож: каждый больной случай — здоровый стенд с ОДНОЙ
поломкой, красный засчитывается только при коде ≠ 0 И названном предмете.

Стенд — свой каталог mktemp: реестры механизмов, архитектуры и журналов, модули,
режимы и библиотека процессов; пути подаются доводами. Последний случай судит живые данные дерева.

Прогон:
    python3 scripts/test_check_module_coverage.py
    python3 -m pytest scripts/test_check_module_coverage.py   (если pytest стоит)
Дверь: CHECK_MODULE_COVERAGE_SRC — путь судимого сторожа (для мутаций копии).
Код возврата: 0 — все случаи прошли, 1 — есть неудача.
"""
import copy
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ЗДЕСЬ = Path(__file__).resolve().parent
КОРЕНЬ = ЗДЕСЬ.parent
СТОРОЖ = Path(os.environ.get("CHECK_MODULE_COVERAGE_SRC") or ЗДЕСЬ / "check-module-coverage.py")

АРХИТЕКТУРА = {"версия": 1, "части": [
    {"id": "alpha", "элементы": [{"id": "alpha.one"}, {"id": "alpha.two"}]},
    {"id": "beta", "элементы": [{"id": "beta.one"}]},
]}
МЕХАНИЗМЫ = {"механизмы": [
    {"файл": "scripts/a.py", "элемент": "alpha.one"},
    {"файл": "scripts/b.py", "элемент": "alpha.two"},
    {"файл": "scripts/c.py", "элемент": "beta.one"},
    {"файл": "scripts/d.py", "элемент": "alpha"},
]}
МОДУЛИ = {"версия": 1, "модули": [
    {"id": "first", "имя": "Первый", "назначение": "x", "никогда_не_выключается": True,
     "уровни": {"минимум": "a", "максимум": "b"}, "элементы": ["alpha.one", "alpha.two", "alpha"]},
    {"id": "second", "имя": "Второй", "назначение": "y", "уровни": {"максимум": "c"},
     "элементы": ["beta.one"]},
], "режимы_установки": {
    "экономный": {"first": "минимум", "second": "выкл"},
    "хакатон": {"first": "максимум", "second": "максимум"},
}, "контракты": [
    {"от": "first", "кому": "second", "данные": "d", "формат": "jsonl",
     "носитель": "/var/log/x.jsonl", "журнал": "x", "писатель": "first",
     "владелец_схемы": "first", "версия": 1, "статус": "есть"},
    {"от": "*", "кому": ["first", "second"], "данные": "e", "формат": "jsonl",
     "носитель": "/var/log/y.jsonl", "писатель": "*", "владелец_схемы": "second",
     "версия": 1, "статус": "план", "задача": "t.one"},
]}
ЖУРНАЛЫ = {"journals": {"x": {"file": "x.jsonl", "writers": ["scripts/a.py"]}}}
РЕЖИМЫ = {"обязательные_задания": ["job-a"], "режимы": {
    "хакатон": {"смысл": "всё, кроме своих", "кроме_заданий": ["job-old"]},
    "экономный": {"задания": ["job-b"], "службы_проверок": []},
}}
БИБЛИОТЕКА = {"процессы": [
    {"id": "job-a", "класс": "фоновый", "статус": "работает", "файлы": ["scripts/a.py"]},
    {"id": "job-b", "класс": "фоновый", "статус": "работает", "файлы": ["scripts/b.py"]},
    {"id": "job-c", "класс": "фоновый", "статус": "работает", "файлы": ["scripts/c.py"]},
    {"id": "job-old", "класс": "фоновый", "статус": "снят 05.11", "файлы": ["scripts/gone.sh"]},
    {"id": "hook-x", "класс": "по внутреннему действию", "статус": "работает", "файлы": ["scripts/gone.py"]},
]}


def прогнать(механизмы, модули, архитектура=АРХИТЕКТУРА, журналы=ЖУРНАЛЫ, режимы=РЕЖИМЫ,
             библиотека=БИБЛИОТЕКА):
    with tempfile.TemporaryDirectory(prefix="module-coverage-") as каталог:
        к = Path(каталог)
        пути = {}
        for имя, данные in (("mechanisms", механизмы), ("modules", модули),
                            ("architecture", архитектура), ("journals", журналы),
                            ("modes-config", режимы), ("library", библиотека)):
            пути[имя] = к / f"{имя}.yaml"
            пути[имя].write_text(yaml.safe_dump(данные, allow_unicode=True), encoding="utf-8")
        доводы = [x for имя, путь in пути.items() for x in (f"--{имя}", str(путь))]
        итог = subprocess.run([sys.executable, str(СТОРОЖ), *доводы],
                              capture_output=True, text=True, timeout=60)
    return итог.returncode, итог.stdout + итог.stderr


def красный(код, вывод, предмет):
    assert код != 0, f"ждали красный, код 0:\n{вывод}"
    assert "Traceback" not in вывод, f"красный от трейсбека не считается:\n{вывод}"
    assert предмет in вывод, f"предмет «{предмет}» не назван:\n{вывод}"


def test_healthy_stand_green():
    код, вывод = прогнать(МЕХАНИЗМЫ, МОДУЛИ)
    assert код == 0, вывод
    assert "механизмов 4, отнесено 4, непокрытых 0, дважды отнесённых 0" in вывод, вывод


def test_uncovered_mechanism_red():
    модули = copy.deepcopy(МОДУЛИ)
    модули["модули"][0]["элементы"] = ["alpha.one", "alpha"]
    код, вывод = прогнать(МЕХАНИЗМЫ, модули)
    красный(код, вывод, "scripts/b.py")
    assert "непокрытых 1" in вывод, вывод


def test_element_in_two_modules_red():
    модули = copy.deepcopy(МОДУЛИ)
    модули["модули"][1]["элементы"].append("alpha.two")
    код, вывод = прогнать(МЕХАНИЗМЫ, модули)
    красный(код, вывод, "scripts/b.py")
    assert "дважды отнесённых 1" in вывод, вывод


def test_file_in_two_modules_red():
    модули = copy.deepcopy(МОДУЛИ)
    модули["модули"][0]["механизмы"] = ["scripts/c.py"]
    модули["модули"][1]["механизмы"] = ["scripts/c.py"]
    код, вывод = прогнать(МЕХАНИЗМЫ, модули)
    красный(код, вывод, "scripts/c.py")


def test_explicit_file_overrides_element_green():
    модули = copy.deepcopy(МОДУЛИ)
    модули["модули"][1]["механизмы"] = ["scripts/d.py"]
    код, вывод = прогнать(МЕХАНИЗМЫ, модули)
    assert код == 0, вывод
    assert "дважды отнесённых 0" in вывод, вывод


def test_empty_registry_red():
    код, вывод = прогнать({"механизмы": []}, МОДУЛИ)
    красный(код, вывод, "пуст")


def test_unknown_element_red():
    модули = copy.deepcopy(МОДУЛИ)
    модули["модули"][1]["элементы"].append("gamma.ghost")
    код, вывод = прогнать(МЕХАНИЗМЫ, модули)
    красный(код, вывод, "gamma.ghost")


def test_unknown_file_red():
    модули = copy.deepcopy(МОДУЛИ)
    модули["модули"][1]["механизмы"] = ["scripts/ghost.py"]
    код, вывод = прогнать(МЕХАНИЗМЫ, модули)
    красный(код, вывод, "scripts/ghost.py")


def test_architecture_element_without_module_red():
    архитектура = copy.deepcopy(АРХИТЕКТУРА)
    архитектура["части"][1]["элементы"].append({"id": "beta.lonely"})
    код, вывод = прогнать(МЕХАНИЗМЫ, МОДУЛИ, архитектура)
    красный(код, вывод, "beta.lonely")


def test_never_off_module_switched_off_red():
    модули = copy.deepcopy(МОДУЛИ)
    модули["режимы_установки"]["экономный"]["first"] = "выкл"
    код, вывод = прогнать(МЕХАНИЗМЫ, модули)
    красный(код, вывод, "first")


def test_undescribed_level_red():
    модули = copy.deepcopy(МОДУЛИ)
    модули["режимы_установки"]["экономный"]["second"] = "средний"
    код, вывод = прогнать(МЕХАНИЗМЫ, модули)
    красный(код, вывод, "second")


def test_install_mode_missing_module_red():
    модули = copy.deepcopy(МОДУЛИ)
    del модули["режимы_установки"]["хакатон"]["second"]
    код, вывод = прогнать(МЕХАНИЗМЫ, модули)
    красный(код, вывод, "second")


def test_contract_unknown_module_red():
    модули = copy.deepcopy(МОДУЛИ)
    модули["контракты"][0]["кому"] = "ghostmod"
    код, вывод = прогнать(МЕХАНИЗМЫ, модули)
    красный(код, вывод, "ghostmod")


def test_duplicate_module_id_red():
    модули = copy.deepcopy(МОДУЛИ)
    модули["модули"][1]["id"] = "first"
    код, вывод = прогнать(МЕХАНИЗМЫ, модули)
    красный(код, вывод, "id first")


def test_element_without_mechanisms_in_two_modules_red():
    архитектура = copy.deepcopy(АРХИТЕКТУРА)
    архитектура["части"][1]["элементы"].append({"id": "beta.empty"})
    модули = copy.deepcopy(МОДУЛИ)
    модули["модули"][0]["элементы"].append("beta.empty")
    модули["модули"][1]["элементы"].append("beta.empty")
    код, вывод = прогнать(МЕХАНИЗМЫ, модули, архитектура)
    красный(код, вывод, "beta.empty")


def test_contract_schema_owner_star_red():
    модули = copy.deepcopy(МОДУЛИ)
    модули["контракты"][0]["владелец_схемы"] = "*"
    код, вывод = прогнать(МЕХАНИЗМЫ, модули)
    красный(код, вывод, "владелец_схемы")


def test_contract_without_writer_red():
    модули = copy.deepcopy(МОДУЛИ)
    del модули["контракты"][0]["писатель"]
    код, вывод = прогнать(МЕХАНИЗМЫ, модули)
    красный(код, вывод, "писатель")


def test_contract_bad_status_red():
    модули = copy.deepcopy(МОДУЛИ)
    модули["контракты"][0]["статус"] = "почти"
    код, вывод = прогнать(МЕХАНИЗМЫ, модули)
    красный(код, вывод, "почти")


def test_contract_list_side_unknown_module_red():
    модули = copy.deepcopy(МОДУЛИ)
    модули["контракты"][1]["кому"] = ["first", "ghostlist"]
    код, вывод = прогнать(МЕХАНИЗМЫ, модули)
    красный(код, вывод, "ghostlist")


def test_contract_journal_writer_in_other_module_red():
    модули = copy.deepcopy(МОДУЛИ)
    модули["контракты"][0]["писатель"] = "second"
    код, вывод = прогнать(МЕХАНИЗМЫ, модули)
    красный(код, вывод, "scripts/a.py")


def test_contract_unknown_journal_red():
    модули = copy.deepcopy(МОДУЛИ)
    модули["контракты"][0]["журнал"] = "ghost-journal"
    код, вывод = прогнать(МЕХАНИЗМЫ, модули)
    красный(код, вывод, "ghost-journal")


def test_requirement_violated_by_mode_red():
    модули = copy.deepcopy(МОДУЛИ)
    модули["модули"][0]["требует"] = [{"модуль": "second", "уровень": "максимум", "почему": "p"}]
    код, вывод = прогнать(МЕХАНИЗМЫ, модули)
    красный(код, вывод, "требует second")


def test_requirement_met_green():
    модули = copy.deepcopy(МОДУЛИ)
    модули["модули"][1]["требует"] = [{"модуль": "first", "уровень": "минимум", "почему": "p"}]
    код, вывод = прогнать(МЕХАНИЗМЫ, модули)
    assert код == 0, вывод


def test_requirement_unknown_module_red():
    модули = copy.deepcopy(МОДУЛИ)
    модули["модули"][0]["требует"] = [{"модуль": "ghostdep", "уровень": "минимум", "почему": "p"}]
    код, вывод = прогнать(МЕХАНИЗМЫ, модули)
    красный(код, вывод, "ghostdep")


def test_mode_job_in_switched_off_module_red():
    режимы = copy.deepcopy(РЕЖИМЫ)
    режимы["режимы"]["экономный"]["задания"].append("job-c")
    код, вывод = прогнать(МЕХАНИЗМЫ, МОДУЛИ, режимы=режимы)
    красный(код, вывод, "job-c")


def test_hackathon_judges_whole_library_red():
    библиотека = copy.deepcopy(БИБЛИОТЕКА)
    библиотека["процессы"].append({"id": "job-orphan", "класс": "фоновый", "статус": "работает",
                                   "файлы": ["scripts/orphan.sh"]})
    код, вывод = прогнать(МЕХАНИЗМЫ, МОДУЛИ, библиотека=библиотека)
    красный(код, вывод, "job-orphan")


def test_hackathon_denied_job_not_judged():
    """Хакатон пускает всю библиотеку, кроме своих «кроме_заданий»: их модуль не судится."""
    библиотека = copy.deepcopy(БИБЛИОТЕКА)
    библиотека["процессы"].append({"id": "job-orphan", "класс": "фоновый", "статус": "работает",
                                   "файлы": ["scripts/orphan.sh"]})
    режимы = copy.deepcopy(РЕЖИМЫ)
    режимы["режимы"]["хакатон"]["кроме_заданий"].append("job-orphan")
    код, вывод = прогнать(МЕХАНИЗМЫ, МОДУЛИ, режимы=режимы, библиотека=библиотека)
    assert код == 0 and "job-orphan" not in вывод, вывод


def test_mode_unknown_job_red():
    режимы = copy.deepcopy(РЕЖИМЫ)
    режимы["обязательные_задания"].append("job-ghost")
    код, вывод = прогнать(МЕХАНИЗМЫ, МОДУЛИ, режимы=режимы)
    красный(код, вывод, "job-ghost")


def test_modes_config_mode_missing_in_modules_red():
    режимы = copy.deepcopy(РЕЖИМЫ)
    режимы["режимы"]["обычный"] = {"задания": []}
    код, вывод = прогнать(МЕХАНИЗМЫ, МОДУЛИ, режимы=режимы)
    красный(код, вывод, "обычный")


def test_live_tree_green():
    """Живые данные дерева: каждый механизм реестра — ровно в одном модуле."""
    итог = subprocess.run([sys.executable, str(СТОРОЖ)], capture_output=True, text=True,
                          timeout=120, cwd=str(КОРЕНЬ))
    вывод = итог.stdout + итог.stderr
    всего = len(yaml.safe_load((КОРЕНЬ / "harness/config/mechanisms.yaml")
                               .read_text(encoding="utf-8"))["механизмы"])
    assert итог.returncode == 0, вывод
    assert f"механизмов {всего}, отнесено {всего}, непокрытых 0, дважды отнесённых 0" in вывод, вывод


def main() -> int:
    случаи = [(имя, ф) for имя, ф in sorted(globals().items())
              if имя.startswith("test_") and callable(ф)]
    неудач = 0
    for имя, ф in случаи:
        try:
            ф()
            print(f"ok   {имя}")
        except AssertionError as ошибка:
            неудач += 1
            print(f"FAIL {имя}: {ошибка}")
    print(f"случаев {len(случаи)}, неудач {неудач}")
    return 1 if неудач else 0


if __name__ == "__main__":
    sys.exit(main())
