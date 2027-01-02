#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Свежесть стека: что из ПО харнеса отстало, насколько и есть ли среди нового заплатки.

Владелец 23.10.2026: «Автоматически регулярно проверяет все патчи, новые версии по,
и рекомендует обновиться». Эта часть (Ф1–Ф2) только МЕРИТ и РЕКОМЕНДУЕТ: ничего не
ставит, `/etc` не правит, модель не зовёт. Реестр частей — данные
`harness/config/stack.yaml`; здесь код, в котором нет ветви «если часть такая-то».

Прогон:
    stack_freshness.py --замер [--печать]   # переписывает $LOG_DIR/stack/замер.json; код 0 | 2
    stack_freshness.py --печать             # по строке на часть из последнего замера
    stack_freshness.py --сводка             # решение: «шлю: N» + текст | «отложено: …» | «молчу: …» (коды 0 | 3)
    stack_freshness.py --отправлено --неделя N [--вне-очереди]   # после кода 0 от tg_send.sh
    stack_freshness.py --ответы             # «стек да/нет N» из inbox.jsonl; печатает несказанные отказы
    stack_freshness.py --сказано <текст>    # после кода 0 (доставлен) или 4 (отвергнут правилами канала) от tg_send.sh: второй раз не печатать
    stack_freshness.py --selftest           # пробы рядом (фоном)

Двери стенда (окружение): HARNESS_STACK_REGISTRY, HARNESS_STACK_SOURCES (каталог
записанных ответов), HARNESS_STACK_NOW, HARNESS_STACK_BOOT_DIR,
HARNESS_STACK_REBOOT_FILE, HARNESS_APT_HISTORY, HARNESS_STACK_APT_LISTS_STAMP.
"""
from __future__ import annotations

import argparse
import datetime as dt
import gzip
import hashlib
import http.client
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, NamedTuple, Optional

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import config  # noqa: E402 — один читатель паспорта установки на весь харнес
import copy_layer  # noqa: E402
from roots import project_root  # noqa: E402

TIMEOUT_SEC = 20
RESPONSE_LIMIT = 2 * 1024 * 1024      # nodejs.org 335 КБ, pypi 50 КБ; больше — не тот ответ
ANSWER_WINDOW_DAYS = 7
OUT_OF_BAND_MIN_DAYS = 3
ITEMS_MAX = 5
CHANNEL_CEILING = 1400                  # жёсткий потолок канала из память/TONE.md: сверх него tg_send отказывает навсегда
EVENT_NAMES_MAX = 160                   # длина перечня имён в строке «мимо двери»
UNKNOWN_DAYS = 21                       # столько суток подряд «не узнать свежую» — часть считается немеряемой
MARKER = "стек"                         # единственный носитель метки вопроса; ключ данных заведёт З-1
QUESTIONS_LOG = "stack-вопросы.jsonl"

# Образец версии — по ИСТОЧНИКУ: apt-версии (`1:2.43.0-1ubuntu7.4`) под semver не подходят.
SHAPES = {"semver": re.compile(r"[0-9]+(\.[0-9]+){1,3}"),
          "debian": re.compile(r"([0-9]+:)?[0-9][A-Za-z0-9.+~-]*"),
          "kernel": re.compile(r"[0-9]+\.[0-9]+\.[0-9]+-[0-9]+")}
# Индекс nodejs.org открывается пре-релизами (v27.0.0-alpha…): их форма не semver.
PRERELEASE = re.compile(r"-(alpha|beta|rc|nightly)")
SOURCE_SHAPE = {"apt": "debian", "apt-ждущие": "debian", "npm": "semver", "nodejs-dist": "semver",
                "pypi": "semver", "перезагрузка": "kernel"}
# Смена версии этих частей между замерами — не «мимо двери»: она ожидаема.
DOOR_NOT_WATCHED = {"перезагрузка", "apt-ждущие"}
STATE_OF_ATTENTION = ("отстала", "отстала_с_заплаткой")


# Тело судьи — части lib/stack_freshness_<имя>.py. Они исполняются здесь, в пространстве имён этого модуля:
# подмена функции судьи в пробе видна каждой части.
PARTS = ("versions", "sources", "state", "measure", "summary", "answers")
PART_FILES = tuple(Path(__file__).resolve().parent / "lib" / f"stack_freshness_{part}.py" for part in PARTS)
for _part in PART_FILES:
    try:
        _text = _part.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ImportError(f"stack_freshness.py: нет части {_part}: раскладка не закончена, повтори позже") from None
    exec(compile(_text, str(_part), "exec"), globals())
del _part, _text


def record_question(log_dir, ts, week, items, out_of_band, text):
    line = json.dumps({"ts": ts.isoformat(), "неделя": week, "пункты": items, "вне_очереди": out_of_band,
                       "текст": text}, ensure_ascii=False)
    # Читатель с splitlines() считает эти знаки концом строки; JSON-escape возвращает их дословно.
    for sep in (" ", " ", "\x85"):
        line = line.replace(sep, "\\u%04x" % ord(sep))
    log_dir.mkdir(parents=True, exist_ok=True)
    with open(log_dir / QUESTIONS_LOG, "a", encoding="utf-8") as out:
        out.write(line + "\n")


# ── вход ────────────────────────────────────────────────────────────────────
def selftest():
    here = Path(__file__).resolve().parent
    code = 0
    for name in ("test_stack_freshness.py", "test_stack_watch.py"):
        code |= subprocess.run([sys.executable, "-B", str(here / name)]).returncode
    return code


def command_reboot(env):
    """Нужна ли перезагрузка и какое ядро ждём: слово и код для сторожа окна ротации (0 нужна, 1 не нужна, 3 неизвестно)."""
    registry = load_registry(env.registry_path)
    if isinstance(registry, Broken):
        print(f"неизвестно: {registry.reason}")
        return 3
    part = next((p for p in registry.parts if p["свежая"]["источник"] == "перезагрузка"), None)
    if part is None:
        print("неизвестно: в реестре нет части с источником «перезагрузка»")
        return 3
    current = read_current(part, env.ctx)
    if not isinstance(current, Current) or not current.version:
        print(f"неизвестно: {getattr(current, 'reason', 'текущее ядро не прочитано')}")
        return 3
    latest = source_reboot(part, current.version, env.ctx)
    if isinstance(latest, Unknown):
        print(f"неизвестно: {latest.reason}")
        return 3
    if not latest.newer:
        print("не нужна")
        return 1
    # Одно reboot-required без нового ядра: ждём то же ядро, что сейчас.
    expected = latest.version if numeric_key(latest.version) > numeric_key(current.version) else current.version
    print(f"нужна: {expected}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Свежесть стека харнеса")
    for flag, dest in (("--замер", "measure"), ("--печать", "show"), ("--сводка", "summary"),
                       ("--отправлено", "sent"), ("--ответы", "answers"), ("--вне-очереди", "oob"),
                       ("--selftest", "selftest"), ("--перезагрузка", "reboot")):
        parser.add_argument(flag, dest=dest, action="store_true")
    parser.add_argument("--неделя", dest="week", type=int)
    parser.add_argument("--сказано", dest="said")
    args = parser.parse_args(argv)
    if args.selftest:
        return selftest()
    env = build_env()
    try:
        if args.reboot:
            return command_reboot(env)
        if args.said is not None:
            return command_said(env, args.said)
        if args.sent:
            return command_sent(env, args.week or env.ctx.now.isocalendar()[1], args.oob)
        if args.summary:
            return command_summary(env)
        if args.answers:
            return command_answers(env)
        code, rows = 0, None
        if args.measure:
            code, rows = command_measure(env)
        elif args.show:
            rows = (read_state_file(env.stack_dir / "замер.json") or {}).get("части", [])
        if args.show:
            print("\n".join(format_rows(rows)))
        return code
    except (RuntimeError, ValueError, OSError) as error:
        print(f"сбой: {error}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
