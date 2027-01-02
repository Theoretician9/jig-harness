#!/usr/bin/env python3
"""remote-run.py — клиент runner прогонов на втором сервере: дверь, проверка готовности, падение на локальный.

Спека runner прогонов на втором сервере: §3.1 п. 1, 3–11; §4.2–4.4; §5.1; §6.1, §6.2.

Вся клиентская логика runner живёт здесь: очередь, приёмка и пул тяжёлых прогонов только зовут
клиент и читают его итог. Ключи REMOTE_RUNNER, RUNNER_* берутся в режиме двери — из паспорта
машины (config.корень_двери): окружение назвало бы клиенту чужой адрес и чужой ключ хоста, а
клиент отправляет туда код проекта.

    remote-run.py готов
        0 — runner готов, ответ входа (JSON) в stdout;
        10 — дверь закрыта (тихо) или runner недоступен (строка «runner недоступен: <причина> —
             прогон локально» в stderr и событие runner.fallback в журнале runner).

    remote-run.py ворота --основа <sha> --предмет <sha> --база <sha> --ступени <json> --итог-в <каталог>
    remote-run.py ворота --тень --основа <sha> --предмет <sha> --база <sha>
        Тень (спека §3.1 п. 2): задание уходит на runner, итог НЕ ждётся. Со stdin — две строки JSON:
        ступени задания (раньше: версии уходят, пока здешние ворота считают; пусто — отправлять нечего),
        затем здешний вердикт; клиент кладёт пару в $STATE_DIR/runner/тень/<id>.json, пустой вердикт —
        задание снято.
    remote-run.py тень-сверить [--до <время>]
        Судит законченные пары (§9.2): совпало — runner.shadow; разный итог имени — соло-задание на
        runner и `gates.sh --только <имя>` здесь, затем runner.flake (соло совпали) или runner.diverge.
        Незаконченная пара остаётся; повторный вызов судит дальше. 0 — всегда, кроме недоступного входа (10).
    remote-run.py тень-итог
        Критерий выхода тени (§9.2) по счёту пар: JSON {ключ, пар, расхождений_в_последних, чистая_серия,
        готово, порог}. Порог — runner.yaml тень.пар_для_выхода, окно — последние «порог» пар; готово —
        пар не меньше порога и расхождений в окне нет. Код 0, ssh не зовётся (10 — дверь закрыта).
    remote-run.py пробы|мутации --дерево <каталог> --ступени <json> --итог-в <каталог>
    TERM, INT и HUP клиенту снимают его задание на runner; код 128 + номер сигнала.
    remote-run.py сироты
        Снять прогоны, чей клиент здесь умер. 0 — таких не осталось; 3 — остались (прогон ещё ждёт
        места, и снимать на runner нечего, или вход не ответил): повторить позже; 10 — дверь закрыта.

        Ступень — {"имя", "потолок_с", …}: потолок клиент переносит в задание.потолки_с.
        0 — итог получен и сверен, в stdout JSON {"машина": "runner", "исход", "ступени"}, итог
            распакован в --итог-в; 10 — как у `готов` (вызывающий идёт локально); 11 — потолок
            вышел («не дошли», исход «предел»): локально НЕ перегонять, это удвоило бы потолок.
        «пробы» и «мутации» берут снимок дерева (основа = HEAD дерева, предмет = снимок отслеживаемых
        файлов); «база» им не нужна — runner-job требует sha, шлём основу.
        Их в работе не больше runner.yaml пробы_разом: рядом с воротами на runner или ходом поезда
        (занят замок хода) — меньше, без них — больше. Места нет за RUNNER_WAIT_SEC — 10, как при
        занятых местах runner (--ждать-места 0 — не ждать: сразу код 12, молча, без события); при ходе строка в stderr называет, когда повторить. Ворота и типовая
        не ограничены и пробам видны до отправки версий. Место берёт пришедший раньше; --вне-очереди
        <причина> — раньше всех проб, причина идёт в журнал. Спрашивающий с --ждать-места 0 называет себя
        --билет <приход, нс>-<pid>. Ожидание — событие runner.place (кто, ждал_с). --знак-места <файл>: слово «место», как только место занято. Команда ступени идёт
        под nice 19: коробки делят процессор одного среза, и ворота берут его раньше.

    паспорт.sha — sha256 канонического JSON (sort_keys, ensure_ascii=False) объекта
    {"паспорт": {"install.conf": текст, "harness.conf": текст}, "среда": {…}} задания.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import fnmatch
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path, PurePosixPath
from typing import NamedTuple

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import cards  # noqa: E402
import config  # noqa: E402
import events  # noqa: E402
import gate_seconds  # noqa: E402
import git_redirect  # noqa: E402
import layout_lock  # noqa: E402
import outgoing_secrets  # noqa: E402

SRC = "scripts/remote-run.py"
UNAVAILABLE = 10
ORPHANS_LEFT = 3
LIMIT = 11
NO_PLACE = 12
RUNNER_DIR = "harness/runner"
ENTRY = f"{RUNNER_DIR}/runner-entry"


# Тело клиента — части lib/remote_run_<имя>.py. Они исполняются здесь, в пространстве имён этого модуля:
# подмена функции клиента в пробе видна каждой части.
PARTS = ("door", "job", "place", "result", "run", "shadow", "typical")
PART_FILES = tuple(Path(__file__).resolve().parent / "lib" / f"remote_run_{part}.py" for part in PARTS)
for _part in PART_FILES:
    try:
        _text = _part.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ImportError(f"remote-run.py: нет части {_part}: раскладка не закончена, повтори позже") from None
    exec(compile(_text, str(_part), "exec"), globals())
del _part, _text


def with_door(action) -> int:
    """Дверь закрыта — тихо 10; иначе сироты, затем действие; недоступность — строка и событие, код 10."""
    d = door()
    if d is None:
        return UNAVAILABLE

    def stop(number, _frame) -> None:
        for other in STOP_SIGNALS:
            signal.signal(other, signal.SIG_IGN)  # второй сигнал не обрывает снятие задания
        raise Cancelled(number)

    for number in STOP_SIGNALS:
        if signal.getsignal(number) is not signal.SIG_IGN:  # nohup вызывающего остаётся в силе
            signal.signal(number, stop)
    try:
        cancel_orphans(d)
        return action(d)
    except Cancelled as why:
        cancel_own(d)
        return 128 + why.args[0]
    except PlaceBusy:
        return NO_PLACE
    except ForeignVersion as why:
        print(f"runner не звался: {why} — прогон локально", file=sys.stderr)
        return UNAVAILABLE
    except Unavailable as why:
        return fallback(str(why), why.advice)
    except OSError as why:
        return fallback(str(why))


def parse_request(kind: str, argv: list[str]) -> tuple[Request, bool]:
    """Запрос и признак тени: тень отправляет задание и не берёт итог, потому --итог-в ей не нужен."""
    parser = argparse.ArgumentParser(prog=f"remote-run.py {kind}")
    parser.add_argument("--ступени")
    if kind == "ворота":
        parser.add_argument("--тень", action="store_true")
        parser.add_argument("--фоном", action="store_true")
        parser.add_argument("--итог-в")
        parser.add_argument("--пакет", default="")
        for name in ("основа", "предмет", "база"):
            parser.add_argument(f"--{name}", required=True)
    else:
        parser.add_argument("--итог-в", required=True)
        parser.add_argument("--дерево", required=True)
        parser.add_argument("--ждать-места", type=int)
        parser.add_argument("--знак-места", type=Path)
        parser.add_argument("--билет", default="0-0")
        parser.add_argument("--вне-очереди")
        parser.add_argument("--вложить", type=Path, action="append", default=[])
    args = vars(parser.parse_args(argv))
    shadow = bool(args.get("тень"))
    if not shadow and not (args["итог_в"] and args["ступени"]):
        parser.error("нужны --ступени и --итог-в (или --тень)")
    stages = json.loads(args["ступени"]) if args["ступени"] else []
    out_dir = Path(args["итог_в"]) if args["итог_в"] else None
    if kind == "ворота":
        return Request(kind, None, args["основа"], args["предмет"], args["база"], stages, out_dir, args["пакет"],
                       background=args["фоном"]), shadow
    if args["вне_очереди"] is not None and not args["вне_очереди"].strip():
        parser.error("--вне-очереди: назови причину, она идёт в журнал")
    came, pid = map(int, args["билет"].split("-"))
    tree = Path(args["дерево"])
    head = git_out(tree, "rev-parse", "HEAD")
    stages = [{**step, "команда": ["nice", "-n", "19", *step["команда"]]} if step.get("команда") else step
              for step in stages]
    return Request(kind, tree, head, "", head, stages, out_dir,
                   place=Place(args["ждать_места"], came, pid, args["вне_очереди"] or ""),
                   place_mark=args["знак_места"], attached=tuple(args["вложить"])), shadow


def cmd_run(kind: str, argv: list[str]) -> int:
    req, shadow = parse_request(kind, argv)

    return with_door(lambda d: start_shadow(d, req) if shadow else run(d, req))


def cmd_settle(argv: list[str]) -> int | None:
    if argv and (len(argv) != 2 or argv[0] != "--до"):
        return None
    until = float(argv[1]) if argv else None
    return with_door(lambda d: settle_pairs(d, until))


COMMANDS = {"готов": lambda argv: cmd_ready() if not argv else None,
            "тень-сверить": lambda argv: cmd_settle(argv),
            "тень-итог": lambda argv: cmd_total(argv),
            "ворота": lambda argv: cmd_run("ворота", argv),
            "мутации": lambda argv: cmd_run("мутации", argv),
            "пробы": lambda argv: cmd_run("пробы", argv),
            "типовая": lambda argv: cmd_typical(argv),
            "сироты": lambda argv: with_door(lambda d: ORPHANS_LEFT if orphans(d) else 0)}


def main(argv: list[str]) -> int:
    handler = COMMANDS.get(argv[0]) if argv else None
    result = handler(argv[1:]) if handler else None
    if result is None:
        print(__doc__, file=sys.stderr)
        return 2
    return result


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
