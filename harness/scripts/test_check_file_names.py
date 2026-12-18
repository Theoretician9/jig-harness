#!/usr/bin/env python3
"""Проба гейта имён: служебные скрипты задачи судятся только на латиницу.

Беда (3.2 отчёта соседней установки, 18.10.2026): гейт имён отвергал `typecheck`,
`tsc`, `selfcheck`, `probe-sn-*` в `.tasks/*/run/` — одноразовых файлах
задачи, которые модулем не становятся. Там краснел словарь транслита, хотя
транслита в именах нет. Обход того сервера — внести слова в общий словарь
пакета (`874e272`), то есть продуктовые слова уезжали всем установкам.

Правило: под `.tasks/<задача>/run/` имя судится только на латиницу, без
словаря; всё прочее — как раньше. Два носителя у правила — гейт
(`транслитные_имена`) и хук создания файла (`--hook`), и проба судит оба.

Дверь для мутаций: CHECK_FILE_NAMES_UNDER_TEST — путь к испорченной копии.

    python3 scripts/test_check_file_names.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ЗДЕСЬ = Path(__file__).resolve().parent
ПОДСУДНЫЙ = Path(os.environ.get("CHECK_FILE_NAMES_UNDER_TEST")
                 or ЗДЕСЬ / "check-file-names.py")


def загрузить(путь: Path):
    спец = importlib.util.spec_from_file_location("check_file_names_под_тестом", путь)
    модуль = importlib.util.module_from_spec(спец)
    спец.loader.exec_module(модуль)
    return модуль


def main() -> int:
    гейт = загрузить(ПОДСУДНЫЙ)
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

    if not словарь:
        print("ПРОБА СЛОМАНА: словарь английского не прочитан — суда о транслите нет")
        return 1

    # (путь, ждём ли находку транслита, имя случая)
    транслит = [
        (".tasks/hr.x/run/typecheck.sh", False,
         "БОЛЬНОЙ 3.2: .tasks/*/run/typecheck.sh — служебный скрипт, словарь не судит"),
        (".tasks/hr.x/run/tsc.sh", False, "БОЛЬНОЙ 3.2: .tasks/*/run/tsc.sh"),
        (".tasks/hr.x/run/selfcheck.py", False, "БОЛЬНОЙ 3.2: .tasks/*/run/selfcheck.py"),
        (".tasks/hr.x/run/probe-sn-1.py", False, "БОЛЬНОЙ 3.2: .tasks/*/run/probe-sn-1.py"),
        ("scripts/typecheck-x.py", True,
         "сосед: scripts/typecheck-x.py — код харнеса по-прежнему судится словарём"),
        (".tasks/hr.x/typecheck.sh", True,
         "сосед: .tasks/<задача>/ вне run/ — по-прежнему судится словарём"),
        ("scripts/proverka-vorot.sh", True,
         "сосед: транслит в коде харнеса — находка, как раньше"),
    ]
    for путь, ждём, имя in транслит:
        найдено = гейт.транслитные_имена([путь], словарь=словарь)
        итог(bool(найдено) == ждём, имя, f"находки: {найдено}")

    # Латиница под run/ держится по-прежнему: послабление — про словарь, не про
    # кириллицу (её git отдаёт байтами, и проверки по путям слепнут).
    найдено = гейт.находки([".tasks/hr.x/run/проверка.sh"])
    итог(len(найдено) == 1,
         "сосед: .tasks/*/run/проверка.sh — кириллица в имени кода по-прежнему находка",
         f"находки: {найдено}")

    # Второй носитель — хук создания файла: правило, перекрытое одним путём из
    # двух, обходится вторым. Путь несуществующий: хук судит только рождение.
    with tempfile.TemporaryDirectory() as стенд:
        хук = [
            (".tasks/hr.zz-проба/run/typecheck.sh", 0,
             "БОЛЬНОЙ 3.2: хук пропускает создание .tasks/*/run/typecheck.sh"),
            (".tasks/hr.zz-проба/run/проверка.sh", 2,
             "сосед: хук отказывает .tasks/*/run/проверка.sh (кириллица)"),
            ("scripts/typecheck-x.py", 2,
             "сосед: хук отказывает scripts/typecheck-x.py (словарь)"),
        ]
        for путь, ждём, имя in хук:
            нагрузка = json.dumps({"tool_name": "Write",
                                   "tool_input": {"file_path": путь}})
            вышло = subprocess.run([sys.executable, str(ПОДСУДНЫЙ), "--hook"],
                                   input=нагрузка, capture_output=True, text=True,
                                   cwd=стенд, timeout=60)
            итог(вышло.returncode == ждём, имя,
                 f"код {вышло.returncode}, ждали {ждём}: {вышло.stderr.strip()[:160]}")

        # Журналы согласия: из них судья читает «Да» владельца, и правка их инструментом —
        # подделка (безопасность hr.consent-buttons-doors, F1). Файлы существуют: правило
        # судит запись в журнал, а не рождение имени. Сосед того же каталога — свободен.
        логи = Path(стенд) / "log"
        логи.mkdir()
        for имя in ("consent-buttons.jsonl", "consent-requests.jsonl", "inbox.jsonl", "other.jsonl"):
            (логи / имя).write_text("", encoding="utf-8")
        журналы = [
            ("Write", "file_path", "consent-buttons.jsonl", 2, "Write в журнал кнопок — отказ"),
            ("Edit", "file_path", "consent-buttons.jsonl", 2, "Edit журнала кнопок — отказ"),
            ("Edit", "file_path", "consent-requests.jsonl", 2, "Edit журнала просьб — отказ"),
            ("NotebookEdit", "notebook_path", "inbox.jsonl", 2, "NotebookEdit журнала входящих — отказ"),
            ("Edit", "file_path", "other.jsonl", 0, "контроль: Edit соседнего журнала — пропущен"),
        ]
        for инструмент, поле, имя_журнала, ждём, имя in журналы:
            нагрузка = json.dumps({"tool_name": инструмент,
                                   "tool_input": {поле: str(логи / имя_журнала)}})
            вышло = subprocess.run([sys.executable, str(ПОДСУДНЫЙ), "--hook"],
                                   input=нагрузка, capture_output=True, text=True,
                                   cwd=стенд, timeout=60)
            итог(вышло.returncode == ждём, f"журнал согласия: {имя}",
                 f"код {вышло.returncode}, ждали {ждём}: {вышло.stderr.strip()[:160]}")

        # Итоги ворот: замок публикации и очередь слияний верят им как проверке, строка,
        # вписанная инструментом, сняла бы ворота без прогона. Пишут их pre-commit-gate.sh
        # и gates.sh из оболочки — этот хук их не видит. Путь через симлинк судится так же.
        for имя in ("gates.jsonl", "ворота-итог.jsonl", "gates-timing.jsonl"):
            (логи / имя).write_text("", encoding="utf-8")
        ссылка = Path(стенд) / "логи-ссылка"
        ссылка.symlink_to(логи)
        ворота = [
            ("Write", "file_path", логи / "gates.jsonl", 2, "Write в gates.jsonl — отказ"),
            ("Edit", "file_path", логи / "gates.jsonl", 2, "Edit gates.jsonl — отказ"),
            ("Write", "file_path", логи / "ворота-итог.jsonl", 2, "Write в ворота-итог.jsonl — отказ"),
            ("Edit", "file_path", логи / "ворота-итог.jsonl", 2, "Edit ворота-итог.jsonl — отказ"),
            ("NotebookEdit", "notebook_path", логи / "gates.jsonl", 2, "NotebookEdit gates.jsonl — отказ"),
            ("Edit", "file_path", ссылка / "ворота-итог.jsonl", 2,
             "Edit ворота-итог.jsonl через симлинк — отказ"),
            ("Edit", "file_path", Path("log") / "gates.jsonl", 2,
             "Edit gates.jsonl относительным путём — отказ"),
            ("Edit", "file_path", логи / "gates-timing.jsonl", 0,
             "контроль: Edit соседа gates-timing.jsonl — пропущен"),
        ]
        for инструмент, поле, путь_журнала, ждём, имя in ворота:
            нагрузка = json.dumps({"tool_name": инструмент,
                                   "tool_input": {поле: str(путь_журнала)}})
            вышло = subprocess.run([sys.executable, str(ПОДСУДНЫЙ), "--hook"],
                                   input=нагрузка, capture_output=True, text=True,
                                   cwd=стенд, timeout=60)
            итог(вышло.returncode == ждём, f"журнал ворот: {имя}",
                 f"код {вышло.returncode}, ждали {ждём}: {вышло.stderr.strip()[:160]}")

        # Файлы поезда выпусков (безопасность фазы 2 поезда, F1, F5): согласие на
        # месяц выпусков и журнал поезда (прошлый выпуск — ширина ворот). Пишут их диспетчер
        # канала и publish.sh своим процессом; Write из сессии — подделка. Имя судится в любом
        # каталоге и до рождения файла: согласия чаще всего ещё нет, и Write его СОЗДАЁТ.
        чужой = Path(стенд) / "чужой-каталог"
        чужой.mkdir()
        (логи / "release-train.jsonl").write_text("", encoding="utf-8")
        for имя in ("release-train-gates-1.log", "release-train.yaml"):
            (логи / имя).write_text("", encoding="utf-8")
        поезд = [
            ("Write", "file_path", логи / "release-train-consent.json", 2,
             "Write создаёт release-train-consent.json — отказ"),
            ("Edit", "file_path", логи / "release-train-consent.json", 2,
             "Edit release-train-consent.json — отказ"),
            ("NotebookEdit", "notebook_path", логи / "release-train-consent.json", 2,
             "NotebookEdit release-train-consent.json — отказ"),
            ("Write", "file_path", чужой / "release-train-consent.json", 2,
             "Write release-train-consent.json в другом каталоге — отказ"),
            ("Write", "file_path", логи / "release-train.jsonl", 2, "Write в release-train.jsonl — отказ"),
            ("Edit", "file_path", логи / "release-train.jsonl", 2, "Edit release-train.jsonl — отказ"),
            ("NotebookEdit", "notebook_path", логи / "release-train.jsonl", 2,
             "NotebookEdit release-train.jsonl — отказ"),
            ("Edit", "file_path", ссылка / "release-train.jsonl", 2,
             "Edit release-train.jsonl через симлинк — отказ"),
            ("Write", "file_path", чужой / "release-train.jsonl", 2,
             "Write release-train.jsonl в другом каталоге — отказ"),
            ("Edit", "file_path", логи / "release-train-gates-1.log", 0,
             "контроль: Edit соседа release-train-gates-1.log — пропущен"),
            ("Edit", "file_path", логи / "release-train.yaml", 0,
             "контроль: Edit данных поезда release-train.yaml — пропущен"),
        ]
        for инструмент, поле, путь_журнала, ждём, имя in поезд:
            нагрузка = json.dumps({"tool_name": инструмент,
                                   "tool_input": {поле: str(путь_журнала)}})
            вышло = subprocess.run([sys.executable, str(ПОДСУДНЫЙ), "--hook"],
                                   input=нагрузка, capture_output=True, text=True,
                                   cwd=стенд, timeout=60)
            итог(вышло.returncode == ждём, f"файл поезда: {имя}",
                 f"код {вышло.returncode}, ждали {ждём}: {вышло.stderr.strip()[:160]}")

    # Словарь копии: копия sample-28 держала свои слова в
    # файле пакета, и обновление вставало на чистоте пакета. Свои слова копии — в файле ключа
    # NAME_WORDS_LOCAL вне пакета; гейт и хук читают его вместе со словарём пакета.
    with tempfile.TemporaryDirectory() as стенд:
        свой = Path(стенд) / "name-words.local.txt"
        свой.write_text("# слова копии\nzorvaxq  # своё слово\n", encoding="utf-8")
        conf = Path(стенд) / "harness.conf"
        conf.write_text(f'NAME_WORDS_LOCAL="{свой}"\n', encoding="utf-8")
        пустой = Path(стенд) / "empty.conf"
        пустой.write_text("", encoding="utf-8")
        путь_копии = getattr(гейт, "путь_словаря_копии", None)
        итог(путь_копии is not None and путь_копии(str(conf)) == свой,
             "ключ NAME_WORDS_LOCAL даёт путь словаря копии",
             f"путь: {путь_копии and путь_копии(str(conf))}")
        умолчание = путь_копии(str(пустой)) if путь_копии else None
        итог(str(умолчание).endswith("/agent/name-words.local.txt"),
             "нет ключа — словарь копии по умолчанию в каталоге agent корня установки",
             f"путь: {умолчание}")
        прежний = гейт.HARNESS_CONF
        гейт.HARNESS_CONF = str(conf)
        try:
            слова = гейт.английские_слова()
        finally:
            гейт.HARNESS_CONF = прежний
        итог("zorvaxq" in слова and "nginx" in слова,
             "словарь гейта — пакет и копия вместе", f"zorvaxq: {'zorvaxq' in слова}, nginx: {'nginx' in слова}")
        итог(not гейт.транслитные_имена(["scripts/zorvaxq-run.py"], словарь=слова),
             "слово из словаря копии снимает находку")
        итог(bool(гейт.транслитные_имена(["scripts/zorvaxq-run.py"], словарь=словарь)),
             "контроль: без словаря копии то же имя — находка")
        нагрузка = json.dumps({"tool_name": "Write", "tool_input": {"file_path": "scripts/zorvaxq-run.py"}})
        for conf_хука, ждём, имя in ((conf, 0, "хук читает словарь копии по ключу"),
                                    (пустой, 2, "контроль: хук без словаря копии — отказ")):
            вышло = subprocess.run([sys.executable, str(ПОДСУДНЫЙ), "--hook"], input=нагрузка,
                                   capture_output=True, text=True, cwd=стенд, timeout=60,
                                   env={**os.environ, "HARNESS_CONF": str(conf_хука)})
            итог(вышло.returncode == ждём, имя,
                 f"код {вышло.returncode}, ждали {ждём}: {вышло.stderr.strip()[:160]}")
        итог(str(умолчание) in вышло.stderr, "отказ хука называет путь словаря копии",
             вышло.stderr.strip()[-200:])

    # Находка sample-27 08.12 п.4: без аргументов и без трубы гейт ждал ввода с
    # терминала молча. Терминал стенда — псевдотерминал, а не настоящий.
    import pty
    ведущий, ведомый = pty.openpty()
    try:
        вышло = subprocess.run([sys.executable, str(ПОДСУДНЫЙ)], stdin=ведомый,
                               capture_output=True, text=True, timeout=10)
        итог(вышло.returncode == 2 and "check-file-names.py" in вышло.stderr,
             "БОЛЬНОЙ sample-27 08.12: без трубы — код 2 и подсказка, не ожидание",
             f"код {вышло.returncode}: {вышло.stderr.strip()[:160]}")
    except subprocess.TimeoutExpired:
        итог(False, "БОЛЬНОЙ sample-27 08.12: без трубы — код 2 и подсказка, не ожидание",
             "ждал ввода 10 с")
    finally:
        os.close(ведущий)
        os.close(ведомый)

    print(f"\nвсего путей: {всего}, неудач: {плохо}")
    return 1 if плохо else 0


if __name__ == "__main__":
    sys.exit(main())
