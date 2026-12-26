# -*- coding: utf-8 -*-
"""Неразбираемый YAML, который пишет человек: где он сломан и как взять значение в кавычки.

Зовут self-set.py (дверь instance.yaml чинит файл) и self-prompt.py (отказ называет поле):
«mapping values are not allowed here» без имени поля не говорит, что чинить.
"""
from __future__ import annotations

import re

import yaml

TOP_KEY = re.compile(r"^([^\s#][^:]*?)\s*:(?:\s|$)")
# «ключ: значение # комментарий», где значение без кавычек и не блок, список, словарь, якорь.
PLAIN_VALUE = re.compile(r"^(\s*[^\s#][^:]*:\s+)([^\s\"'\[{|>&*!#].*?)(\s+#.*)?$")


def error_line(text: str) -> int | None:
    """Номер строки (с нуля) первой ошибки разбора; None — текст разбирается.
    Ошибка без места (недопустимый знак) относится к началу файла."""
    try:
        yaml.safe_load(text)
    except yaml.YAMLError as error:
        return getattr(getattr(error, "problem_mark", None), "line", 0)
    return None


def broken_place(text: str) -> str | None:
    """«поле «роль», строка 5» — где текст перестал разбираться; None — разбирается."""
    at = error_line(text)
    if at is None:
        return None
    keys = [found.group(1) for line in text.split("\n")[:at + 1] if (found := TOP_KEY.match(line))]
    return f"поле «{keys[-1]}», строка {at + 1}" if keys else f"строка {at + 1}"


def quote_broken_values(text: str) -> tuple[str, list[int]]:
    """→ (текст, номера взятых в кавычки строк). Правится только строка, на которой встал
    разбор: слова внутри блоков «>» и «|» похожи на «ключ: значение», но ошибки не дают."""
    lines, quoted = text.split("\n"), []
    while (at := error_line("\n".join(lines))) is not None:
        found = PLAIN_VALUE.match(lines[at]) if at < len(lines) and at + 1 not in quoted else None
        if not found:
            break
        value = yaml.safe_dump(found[2], allow_unicode=True, width=10 ** 9, default_style='"').rstrip("\n")
        lines[at] = f"{found[1]}{value}{found[3] or ''}"
        quoted.append(at + 1)
    return "\n".join(lines), quoted
