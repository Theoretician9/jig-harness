#!/usr/bin/env python3
"""Сколько в очереди dev-map задач, которые агент может делать САМ.

Откуда взят: 12.08.2026, 00:50. Silence-watchdog сторожа сессий считал очередь
непустой по одному признаку — `queue:` не пуст. В очереди стояла `pr.first`,
чью формулировку даёт владелец, и разбудить агента было нечем: он просыпался,
тратил контекст на ответ «блокер тот же» и снова замолкал — и так каждые
SILENCE_MAX_MIN до утра. Предупреждение, которое горит всегда, не несёт
сведений; то же самое чинили 11.08 в stop_reminder.sh, там сузили до `wip`.

Работой считается задача БЕЗ поля `blocked` (строка-причина), и берётся она
из двух мест: очередь `queue:` (что запланировано) и статус `wip` (что уже
начато). Признак ставит агент той же правкой, что и объясняет блокировку.

Почему двух мест мало одного: 25.08.2026 сторож тишины молчал всю смену —
очередь карты была пуста (задачи приходили из канала и велись статусами), и
`работа: 0` означало не «делать нечего», а «прибор не туда смотрит». Silence-
watchdog при этом выключен: замолкни агент посреди задачи владельца, никто бы
не заметил. Начатая задача — работа по определению: её кто-то бросил.

Печатает две строки:
    работа: N
    ждут: id=причина; id=причина
Код возврата 0 всегда, когда карта прочиталась: это прибор, а не гейт.
`--пачки` — группы готовых задач: общие правимые файлы, иначе однотипные (ключ,
потолок из pipeline.yaml → пачка).
`--запустить [N] [--все]` — до N задач, которые можно отдать помощникам сейчас: они не
пересекаются файлами между собой, с живыми помощниками и с ветками очереди слияния; рядом —
почему остальные не готовы. `--поезд` — строка сводки: стоит ли поезд выпусков. Отбор — lib/parallel_tasks.py; `приоритет` и `пауза` — work-plan.yaml.
"""
from pathlib import Path
import datetime
import json
import os
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import contextlib
import subprocess
import sys

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import patterns as формы                          # noqa: E402
import config as конф                                    # noqa: E402
import cards as карточки_общие                           # noqa: E402
import paper_versions                                    # noqa: E402
import parallel_tasks                                    # noqa: E402
import live_config                                       # noqa: E402
import yaml_fast                                         # noqa: E402
from roots import project_root                           # noqa: E402

PROJECT = project_root(Path(__file__).resolve().parent.parent)

# Тело прибора — части lib/work_queue_<имя>.py; исполняются здесь, в пространстве имён этого модуля,
# по порядку кортежа. Нет части — ImportError, а не sys.exit: прибор грузят модулем, и отказ
# обязан ловиться у зовущего так же, как пропавшая библиотека.
PARTS = ("dependencies", "settings", "signals", "external", "order", "batches", "owner", "printing",
         "selftest")
for _part in PARTS:
    _path = Path(__file__).resolve().parent / "lib" / f"work_queue_{_part}.py"
    try:
        _text = _path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ImportError(f"work-queue.py: нет части {_path}: раскладка не закончена, повтори позже") from None
    exec(compile(_text, str(_path), "exec"), globals())
del _part, _path, _text


if __name__ == "__main__":
    if "--selftest" in sys.argv[1:]:
        sys.exit(selftest())
    if "--поезд" in sys.argv[1:]:
        print(train_line(настройки()["поезд_стоит"]))
        sys.exit(0)
    if len(sys.argv) < 2:
        print("нужен путь к dev-map.yaml", file=sys.stderr)
        sys.exit(2)
    if "--запустить" in sys.argv[1:]:
        rest = sys.argv[sys.argv.index("--запустить") + 1:]
        print_launchable(sys.argv[1], int(rest[0]) if rest and rest[0].isdigit() else None, "--все" in sys.argv)
        sys.exit(0)
    data = yaml_fast.load_map(Path(sys.argv[1]).read_text(encoding="utf-8"),
                              Path(конф.log_dir()) / parallel_tasks.CARDS_MEMORY) or {}
    if "--владельцу" in sys.argv[1:]:
        print("\n".join(для_владельца(data)))
        sys.exit(0)
    if "--проверки" in sys.argv[1:]:
        напечатать_проверки(data)
        sys.exit(0)
    if "--готовые" in sys.argv[1:]:
        напечатать_готовые(data, ждут="--ждут" in sys.argv[1:],
                           битые="--битые" in sys.argv[1:])
        sys.exit(0)
    if "--пачки" in sys.argv[1:]:
        напечатать_пачки(data)
        sys.exit(0)
    if "--следующая" in sys.argv[1:]:
        # Журнал внимания читается и здесь (находка ревью Q-06): этот путь зовут
        # хук завершения и преемник по STATE.md, и без слова владельца прибор
        # называл им НЕ ту задачу — то есть ровно там, где его слушают первым.
        наст_ = настройки()
        м = следующая(data, внимание=внимание_владельца(суток=наст_["внимание_суток"]),
                     тревоги=тревоги_сторожей(data))
        if м is None:
            работа, ждут = разобрать(data)
            print("СЛЕДУЮЩЕЙ РАБОТЫ НЕТ: всё заблокировано либо сделано.")
            for с in ждут:
                print(f"    ждёт: {с[:160]}")
            sys.exit(1)
        print(f"СЛЕДУЮЩАЯ РАБОТА: {м['id']} — {м['почему']}")
        sys.exit(0)
    напечатать(data, с_порядком="--порядок" in sys.argv[1:])
