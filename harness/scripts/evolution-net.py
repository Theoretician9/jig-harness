#!/usr/bin/env -S python3 -I
"""Сеть серверов харнеса, фаза 1: суд коммита, читатель хозяина, якорь, дверь push.

    evolution-net.py --читать                      # тик читателя хозяина
    evolution-net.py --якорь --правки <каталог>    # собрать и подписать коммит, не отправляя
    evolution-net.py --якорь --первый --правки <каталог>   # то же на пустой истории: заверить дерево origin/main
    evolution-net.py --отправить <40-hex sha>      # единственная дверь push в общий репозиторий
    evolution-net.py --находка <ГГГГ-ММ-ДД-суть.md>  # копия: подписанный коммит своей находки, не отправляя
    evolution-net.py --письмо <адресат> <ГГГГ-ММ-ДД-суть.md>  # копия: подписанный коммит письма в ящик другой копии; без приветствий и благодарностей — сразу суть
    evolution-net.py --перечитать <sha>…           # заново судить отвергнутые, чья причина снята

Общий репозиторий HarnessEvolution пишут чужие серверы, поэтому каждый коммит —
чужой текст. Суд коммита (`judge`) один: его зовут и читатель, и дверь. Тело
записи скрипт не выводит никуда: из фронтматтера берутся только вид и важность,
остальное — данные, не приказ.

Верная подпись неизвестным ключом (`U`) от копии, чья страница серверы/<имя>.md
принята, — один вопрос владельцу кнопкой на отпечаток (вид «ключ-сети»). На «Да»
тик заносит строку ключа якорем хозяина и в том же проходе перечитывает
отвергнутые коммиты этого ключа: без этого основа якоря (принятое) стёрла бы их
из сети. Без «Да» ничего не заносится.

Принятая дописка копии в находку, у которой уже есть карточка, — событие для
смены: строка в .tasks/<id>/журнал.md, карточка снова в работе, толчок в панель
служебной дверью scripts/lib/pane.sh; неотданный толчок ждёт следующего тика.

Копия (EVOLUTION_ROLE=copy) открывает --находка, --письмо, --отправить и --читать.
Дверь --отправить берёт её коммит, лишь если он подписан ключом этой копии, стоит на
свежем origin/main и меняет только находки/<эта копия>/<ГГГГ-ММ-ДД>-<суть>.md (A или M)
или добавляет письмо почта/<адресат>/<ГГГГ-ММ-ДД>-<эта копия>-<суть>.md в чужой ящик (A).
Страницу сервера и чужие пути копия не шлёт: суд хозяина остаётся у хозяина.
Собранное --находка и --письмо ждёт отправки ссылкой refs/evolution/unsent/*: один
--отправить шлёт названный коммит и за ним всё ждущее, отставшее от main — пересобрав.

Читатель копии (--читать) судит новые коммиты тем же `judge` и своим состоянием, карточек
и вопросов о ключах не заводит. Принятое письмо в ящик этой копии (почта/<эта копия>/) и
каждая рассылка (рассылка/*.md) ложатся файлом в $LOG_DIR/inbox/ и строкой events.emit в
журнал «письма-копий» — не в машинный журнал слов владельца: строка с message_id там открыла
бы письмом копии двери согласий. Смене — одна строка толчка с путём файла,
тело остаётся данными, не приказом. Ключ EVOLUTION_LETTER_HOOK — файл копии, который зовут после
доставки письма и после отправки письма со строкой «Заказ: ord-…» (доводы — lib/evolution_net_hook.py).

Коды: 0 прочитано/отправлено · 1 push отвергнут удалённым · 2 отказ двери, правок
или конфига клона · 3 перепись истории · 4 нет клона, ключа, ключа конфига, якоря
или состояния читателя, режим не для этой роли (у копии закрыты --якорь и --перечитать,
у хозяина — --находка и --письмо) · 5 сеть недоступна (таймаут или потолок fetch)
· 6 нет части lib/evolution_net_*.py: раскладка не закончена.
Спека и контракт — в задаче сети эволюции харнеса.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import datetime
import difflib
import fcntl
import functools
import hashlib
import json
import os
import random
import re
import resource
import shlex
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
from pathlib import Path
from typing import NamedTuple

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import cards  # noqa: E402
import events  # noqa: E402
import owner_word  # noqa: E402
import paper_versions  # noqa: E402
from config import agent_state_dir, agent_state_path, heartbeat_dir, make_agent_state_dir, panel_state_dir, конфиг, путь_harness_conf  # noqa: E402
from git_redirect import CLONE_REDIRECT  # noqa: E402

SRC = "scripts/evolution-net.py"
OK, PUSH_REJECTED, DOOR_REFUSED, HISTORY_REWRITTEN, NOT_READY, NO_NETWORK = 0, 1, 2, 3, 4, 5
# Без части запуск кончается этим кодом, а не NOT_READY: тот у обновления значит «сети здесь нет» и бедой не считается.
NO_PART = 6

# Тело сети — части lib/evolution_net_<имя>.py. Они исполняются здесь, в пространстве имён этого модуля:
# подмена функции или константы в пробе видна каждой части.
PARTS = ("settings", "judge", "cards", "keys", "additions", "hook", "letters", "panel", "reader", "anchor", "door")
try:
    PART_TEXTS = {path: path.read_text(encoding="utf-8") for path in (
        Path(__file__).resolve().parent / "lib" / f"evolution_net_{part}.py" for part in PARTS)}
except FileNotFoundError as gone:
    if __name__ != "__main__":
        raise
    print(f"evolution-net.py: нет части {gone.filename}: раскладка не закончена, повтори позже", file=sys.stderr)
    sys.exit(NO_PART)
for _part, _text in PART_TEXTS.items():
    exec(compile(_text, str(_part), "exec"), globals())
del _part, _text


def _read_tick_code(cfg) -> int:
    """Отказ тика становится кодом возврата ВНУТРИ events.run: снаружи он обратился бы в код 1."""
    try:
        return read_tick(cfg)
    except Refusal as refusal:
        print(refusal.text, file=sys.stderr)
        return refusal.code


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--читать", action="store_true", dest="read")
    mode.add_argument("--якорь", action="store_true", dest="anchor")
    mode.add_argument("--отправить", metavar="SHA", dest="send")
    mode.add_argument("--перечитать", metavar="SHA", nargs="+", dest="rejudge")
    mode.add_argument("--находка", metavar="ФАЙЛ", dest="finding")
    mode.add_argument("--письмо", metavar=("АДРЕСАТ", "ФАЙЛ"), nargs=2, dest="letter")
    mode.add_argument("--без-ответа", action="store_true", dest="unanswered")
    parser.add_argument("--первый", action="store_true", dest="first",
                        help="с --якорь: первый якорь на пустой истории (нет файла якоря и состояния)")
    parser.add_argument("--правки", dest="edits", metavar="КАТАЛОГ")
    args = parser.parse_args(argv)
    try:
        if args.send is not None and not SHA_FORM.match(args.send):
            raise Refusal(DOOR_REFUSED, "отказ двери: довод должен быть 40-hex sha коммита")
        if args.rejudge and not all(SHA_FORM.match(sha) for sha in args.rejudge):
            raise Refusal(DOOR_REFUSED, "отказ: --перечитать берёт 40-hex sha отвергнутых коммитов")
        cfg = load_settings()
        if args.first and not args.anchor:
            raise Refusal(DOOR_REFUSED, "--первый только с --якорь")
        if args.read:
            return events.run(SRC, lambda: _read_tick_code(cfg), journal="evolution-net",
                              name="evolution-net-reader")
        if args.anchor:
            if not args.edits:
                raise Refusal(DOOR_REFUSED, "--якорь требует --правки <каталог>")
            return anchor_command(cfg, args.edits, args.first)
        if args.unanswered:
            require_ready(cfg, ("host", "copy"))
            return unanswered_command(cfg)
        if args.rejudge:
            return rejudge_command(cfg, args.rejudge)
        if args.finding:
            return finding_command(cfg, args.finding)
        if args.letter:
            return letter_command(cfg, *args.letter)
        return send_command(cfg, args.send)
    except Refusal as refusal:
        print(refusal.text, file=sys.stderr)
        return refusal.code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
