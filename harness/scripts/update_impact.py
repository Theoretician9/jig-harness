#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Разбор обновлений сервера: что изменилось в версиях, которых у нас ещё нет, и что с этим делать.

Читает `$LOG_DIR/stack/замер.json` (его пишет stack_freshness.py), по каждой отставшей части берёт
записи об изменениях из источника (вид — `изменения.вид` в реестре стека), вырезает записи СТРОГО
новее текущей версии и не новее свежей, ставит классы по данным `harness/config/update-impact.yaml`
и пишет `$LOG_DIR/stack/разбор.json`. Сеть, HTTP-клиент, пределы ответа, кэш по ETag, стенд записанных
ответов — всё из stack_freshness.py: второго клиента здесь нет.

Поверх классов — затронутость нашего кода (§3.3–3.4), класс рекомендации по таблице §3.5 и
ночной карман unattended-upgrades (§3.5.1). Отчёт владельцу (§7) собирает `--отчёт`; шлёт его
демон stack-watch.sh тем же каналом, что сводку, и после доставки зовёт `--сказано`: сказанное не
повторяется каждый день (`$LOG_DIR/stack/сказано.json`), открытая дыра напоминает о себе редко. Ломающее с нашим именем заводит карточку правки
кода (§3.6) общим писателем карты; сбой разбора на тех же записях второй день подряд — одна строка
отчёта и кэш сбоя до новой записи (§6).

Прогон:
    update_impact.py             # суточный разбор; код 0 | 2
    update_impact.py --отчёт     # «шлю: …» + текст (код 0) | «молчу: …» | «отложено: пауза|лимит» (код 3)
    update_impact.py --сказано   # отчёт доставлен: запомнить то, что в нём названо
    update_impact.py --снято <id>  # «СНЯТО <id>» (код 0), когда разбор не находит наших имён в её ломающих пунктах
    update_impact.py --снято <id> --причина <текст>  # снятие «разобрано, не о нас»: помнится, карточка закрыта для разбора
    update_impact.py --selftest  # самопроверка на записанных строках, без сети
"""
from __future__ import annotations

import argparse
import ast
import dataclasses
import functools
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import date as dt_date
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import NamedTuple, Optional

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import stack_freshness as sf  # noqa: E402 — http_get, recorded_or_live, compare, write_json_atomic
sys.path.insert(0, str(HERE / "lib"))
import cards  # noqa: E402 — общий писатель карты: блок карточки, лок, сверка id
import config  # noqa: E402 — образец ключа, когда его нет в конфиге копии
import events  # noqa: E402 — журнал событий: update.card, update.installed

SRC = "scripts/update_impact.py"

# Тело разбора — части lib/update_impact_<имя>.py; исполняются здесь, в пространстве имён этого модуля,
# по порядку кортежа. Дверь укладки кладёт точку входа после частей: суточный прогон во время обновления
# копии не застаёт её без них.
PARTS = ("sources", "classes", "names", "model", "night", "recommendation",
         "report", "cards", "analysis", "selftest")
for _part in PARTS:
    _path = HERE / "lib" / f"update_impact_{_part}.py"
    try:
        _text = _path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ImportError(f"update_impact.py: нет части {_path}: раскладка не закончена, повтори позже") from None
    exec(compile(_text, str(_path), "exec"), globals())
del _part, _path, _text


def main(argv=None):
    parser = argparse.ArgumentParser(description="Разбор обновлений сервера")
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--отчёт", dest="report", action="store_true")
    parser.add_argument("--сказано", dest="told", action="store_true")
    parser.add_argument("--снято", dest="dismissed", metavar="ID")
    parser.add_argument("--причина", dest="reason", help="с --снято: разобрано, не о нас — почему")
    args = parser.parse_args(argv)
    if args.selftest:
        return selftest()
    try:
        if args.dismissed:
            return command_dismissed(args.dismissed, args.reason)
        if args.told:
            return command_told()
        return command_report() if args.report else command_analyse()
    except (RuntimeError, ValueError, OSError) as error:
        print(f"сбой: {error}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
