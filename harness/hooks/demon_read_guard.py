#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Сторож чтения секретов фоновыми моделями.

Агент демона идёт из пустого каталога, и сторож команд проекта у него не грузится, а Read
разрешён без границы пути. Запрет ставит обёртка scripts/claude-demon.sh, двумя слоями:
  * правила permissions.deny: их Claude Code применяет сам и убирает закрытое из Grep и Glob;
  * этот хук на Read|Grep|Glob|Bash: судит настоящий путь — ссылку, «..», «~», каталог выше.
Список путей — harness/config/demon-read-deny.yaml.

Двери «скрипту передан путь секрета», как у сторожа команд (lib/secret_read.py), здесь нет.
Скрипт, в чьём тексте назван закрытый путь, запускается, только если он закоммичен и не
изменён или положен раскладкой: свою пробу с таким путём демон не исполнит.

Барьер, а не изоляция: программа, которая строит путь сама, сюда не видна.

    demon_read_guard.py --deny-rules   правила для --settings, JSON; код 1 — список не собран
    demon_read_guard.py                хук PreToolUse: код 2 — отказ, 0 — пропуск

Сбой хука — отказ: агент работает без присмотра, и его остановка дешевле утечки.
"""
from __future__ import annotations

import glob
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "lib"))
import config       # noqa: E402
import secret_read  # noqa: E402

LIST = HERE.parent.parent / "harness" / "config" / "demon-read-deny.yaml"
DENY = ("Чтение секретов закрыто фоновым моделям: прочитанное ложится в журнал потока и уходит в "
        "запрос. Закрыт и каталог выше, если поиск по нему достал бы секрет: ищи в более узком "
        "каталоге. Нужен факт о секрете — назови это в ответе, его проверит смена.")
WALKERS = secret_read.RECURSIVE_VERBS | {"find", "ls", "tree", "du"}
MAGIC = re.compile(r"[*?\[]")


def settings() -> dict:
    values = {**config.конфиг(config.путь_harness_conf()), **config.конфиг()}
    # Обёртка берёт эти места и из одного окружения, без строки в паспорте.
    values.update({k: os.environ[k] for k in ("PROJECT_DIR", "LOG_DIR") if os.environ.get(k)})
    return values


def closed_paths(values: dict) -> list[str]:
    """Закрытые пути, как названы и по настоящему файлу. Пустой список — ошибка, а не «всё можно»."""
    import yaml  # здесь: его отсутствие должно стать отказом хука, а не падением с кодом 1
    named = []
    for row in yaml.safe_load(LIST.read_text(encoding="utf-8"))["пути"]:
        if "ключ" in row:
            named += str(values.get(row["ключ"]) or "").split()
        else:
            named.append(row["путь"].format(PROJECT_DIR=values["PROJECT_DIR"], LOG_DIR=values["LOG_DIR"]))
    named = [os.path.normpath(os.path.expanduser(p)) for p in named]
    closed = {q for p in named if os.path.isabs(p) for q in (p, os.path.realpath(p))} - {"/"}
    if not closed:
        raise ValueError("список закрытых путей пуст")
    return sorted(closed)


def deny_rules(closed: list[str]) -> list[str]:
    # Файл это или каталог, правило не знает, а пути может ещё не быть: нужны обе формы.
    return [f"Read(/{path}{tail})" for path in closed for tail in ("", "/**")]


class Judge:
    def __init__(self, closed: list[str], values: dict):
        self.closed = closed
        self.values = values
        # Поиск по проекту и журналам — работа демона; закрытое внутри них убирают правила deny.
        self.work = [os.path.realpath(values[k]) for k in ("PROJECT_DIR", "LOG_DIR")]

    def inside(self, path: str) -> bool:
        return any(secret_read.inside(path, c) for c in self.closed)

    def above(self, path: str) -> bool:
        return (any(c.startswith(path.rstrip("/") + "/") for c in self.closed)
                and not any(secret_read.inside(path, w) for w in self.work))

    def real_paths(self, text: str, cwd: str) -> list[str]:
        """Настоящие пути за словом; шаблон раскрыт, как его раскрыла бы оболочка."""
        path = os.path.join(cwd, os.path.expanduser(text))
        return [os.path.realpath(p) for p in [path, *(glob.glob(path) if MAGIC.search(path) else [])]]

    def tool(self, name: str, tool_input: dict, cwd: str) -> bool:
        if name == "Read":
            return any(map(self.inside, self.real_paths(str(tool_input.get("file_path") or ""), cwd)))
        where = os.path.join(cwd, os.path.expanduser(str(tool_input.get("path") or "")))
        found = [os.path.realpath(where)]
        if name == "Glob":
            pattern = str(tool_input.get("pattern") or "")
            # Каталог до первого шаблона — откуда начнётся обход.
            fixed = os.path.dirname(MAGIC.split(pattern)[0]) if MAGIC.search(pattern) else pattern
            found = [os.path.realpath(os.path.join(where, os.path.expanduser(fixed)))]
        return any(self.inside(p) or self.above(p) for p in found)

    def bash(self, command: str, cwd: str) -> bool:
        for name in ("HOME", "SECRETS_DIR", "PROJECT_DIR", "LOG_DIR"):
            value = os.environ.get(name) or self.values.get(name) or ""
            command = re.sub(rf"\$(?:{name}\b|{{{name}}})", lambda _: value, command)
        outer, inner = secret_read.split_substitutions(command)
        if any(self.bash(part, cwd) for part in inner):
            return True
        words = secret_read.to_words(outer)
        if words is None:
            return self.mentioned(command)
        for argv, reads_from in secret_read.split_links(words):
            if any(self.word(w, cwd, argv) for w in argv + reads_from):
                return True
            if argv[:1] == ["cd"] and len(argv) > 1:
                cwd = self.real_paths(argv[1], cwd)[0]
            elif argv and self.script_names_closed(argv, cwd):
                return True
        return False

    def word(self, word: str, cwd: str, argv: list[str]) -> bool:
        """Слово целиком и куски пути внутри него: код python -c, bash -c, ключ=путь."""
        whole = self.real_paths(word, cwd)
        pieces = [p for piece in secret_read.PATH_PIECE.findall(word) if "/" in piece
                  for p in self.real_paths(piece, cwd)]
        if any(map(self.inside, whole + pieces)):
            return True
        return bool(argv) and os.path.basename(argv[0]) in WALKERS and any(map(self.above, whole))

    def script_names_closed(self, argv: list[str], cwd: str) -> bool:
        """Запускаемый скрипт называет закрытый путь буквально: в команде его нет, он в файле.
        /proc не в счёт: его читают обычные пробы, а чужого секрета он сам не называет."""
        script = secret_read.launched_script(argv, os.path.basename(argv[0]), cwd)
        if script is None:
            return False
        try:
            text = Path(cwd, script).read_bytes()[:secret_read.SCRIPT_TEXT_LIMIT]
        except OSError:
            return False
        return (self.mentioned(text.decode("utf-8", errors="ignore"))
                and not secret_read.is_mechanism(script, self.closed[0], cwd,
                                                 lambda: str(config.katalog_paketa())))

    def mentioned(self, text: str) -> bool:
        return any(c in text for c in self.closed if c != "/proc")


def denied(event: dict) -> bool:
    values = settings()
    judge = Judge(closed_paths(values), values)
    name, tool_input = event["tool_name"], event.get("tool_input") or {}
    cwd = event.get("cwd") or os.getcwd()
    if name == "Bash":
        return judge.bash(str(tool_input.get("command") or ""), cwd)
    return judge.tool(name, tool_input, cwd)


def main() -> int:
    if sys.argv[1:] == ["--deny-rules"]:
        try:
            print(json.dumps(deny_rules(closed_paths(settings())), ensure_ascii=False))
        except Exception as error:  # noqa: BLE001 — любая причина значит одно: запрета нет
            print(f"demon_read_guard: список не собран: {type(error).__name__}", file=sys.stderr)
            return 1
        return 0
    try:
        refuse = denied(json.loads(sys.stdin.read()))
    except Exception as error:  # noqa: BLE001 — сбой сторожа обязан быть отказом
        print(f"Чтение секретов: сторож не смог судить ({type(error).__name__}) — отказ.", file=sys.stderr)
        return 2
    if refuse:
        print(DENY, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--help"]:
        print(__doc__)
        sys.exit(0)
    sys.exit(main())
