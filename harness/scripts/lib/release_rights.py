#!/usr/bin/env python3
"""Замок 6д: выпуск не меняет молча службы systemd, sudoers и права root.

Папка версии ставится у копии без root, поэтому файл службы или правило sudoers с ней не доедет: код
станет новым, а служба останется старой. Такой выпуск краснеет у нас, с именем файла.

Судится то, что ставит root: файлы по маскам целиком и, у сценариев оболочки, вложенные тексты для
/etc и юнитов, строки sudoers и установки с владельцем root. Прочие правки тех же сценариев — не права.
Дверь — запись в harness/config/release-rights.yaml: файл, отпечаток нового содержания и как права
доедут до копий. Меняется содержание ещё раз — запись больше не годна.

    release_rights.py <репозиторий сборки> <прошлый выпуск> <новое дерево или коммит>

Код 0 — прав выпуск не меняет или все правки записаны, 1 — отказ, 2 — кривые доводы.
"""
from __future__ import annotations

import hashlib
import re
import sys
from fnmatch import fnmatchcase
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_inventory  # noqa: E402
import release_signature  # noqa: E402
from release_inventory import Broken  # noqa: E402

DATA = "harness/config/release-rights.yaml"
WHOLE = ("*.service", "*.service.in", "*.timer", "*.timer.in", "*.socket", "*.socket.in", "*.slice", "*sudoers*")
SHELL = ("*.sh",)
PROBE = re.compile(r"(^|/)(test_[^/]*|fixtures/.*)$")
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1")
UNIT_SECTION = re.compile(r"^\[(Unit|Service|Timer|Socket|Slice)\]$", re.M)
RIGHTS_LINE = re.compile(r"NOPASSWD:|/etc/sudoers|\binstall\b.*-o root|\bchown\b.*\broot\b")
ROOT_PLACE = re.compile(r"/etc/(systemd|sudoers)")


def tree_texts(repo, tree: str) -> dict:
    """{путь: текст} файлов дерева, где бывают права."""
    taken = [(sha, path) for _, sha, path in release_inventory.tree_entries(repo, tree)
             if not PROBE.search(path) and _named(path, WHOLE + SHELL)]
    texts = release_inventory.blobs(repo, [sha for sha, _ in taken])
    return {path: release_signature._text(text) for (_, path), text in zip(taken, texts)}


def _named(path: str, masks: tuple) -> bool:
    return any(fnmatchcase(path.rsplit("/", 1)[-1], mask) for mask in masks)


def _statements(text: str) -> list:
    """Строки без комментариев и пустых: правка пояснения прав не меняет."""
    return [line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]


def _script_rights(text: str) -> list:
    """Из сценария — только то, что он ставит под root."""
    found, lines, at = [], text.splitlines(), 0
    while at < len(lines):
        line, at = lines[at], at + 1
        if line.lstrip().startswith("#"):
            continue
        opened = HEREDOC.search(line)
        end = next((i for i in range(at, len(lines)) if lines[i].strip() == opened[2]), None) if opened else None
        if end is None:
            found += [line.strip()] if RIGHTS_LINE.search(line) else []
            continue
        body = "\n".join(lines[at:end])
        if ROOT_PLACE.search(line) or UNIT_SECTION.search(body) or "NOPASSWD:" in body:
            found += [line.strip(), *_statements(body)]
        at = end + 1
    return found


def rights(texts: dict) -> dict:
    """{путь: отпечаток того, что ставит root}; файла без прав в словаре нет."""
    prints = {}
    for path, text in texts.items():
        lines = _statements(text) if _named(path, WHOLE) else _script_rights(text)
        if lines:
            prints[path] = hashlib.sha256("\n".join(lines).encode("utf-8", "surrogateescape")).hexdigest()
    return prints


GONE = "снят"


def changed(repo, old: str, new: str) -> dict:
    """{путь: отпечаток новых прав или «снят»} — только разошедшееся с прошлым выпуском."""
    before, after = rights(tree_texts(repo, old)), rights(tree_texts(repo, new))
    if not after:
        raise Broken("в новом выпуске не нашлось ни службы, ни прав: разбор промахнулся")
    return {path: after.get(path, GONE) for path in sorted(set(before) | set(after))
            if before.get(path) != after.get(path)}


def allowed(repo, tree: str) -> set:
    """Записанные правки прав: {(путь, отпечаток)}. Запись без «как доедет» не годна."""
    blob = release_signature._git(repo, "cat-file", "blob", f"{tree}:{DATA}")
    if blob.returncode != 0:
        return set()
    rows = (yaml.safe_load(release_signature._text(blob.stdout)) or {}).get("записано") or []
    return {(row["файл"], str(row["отпечаток"])) for row in rows if str(row.get("как_доедет") or "").strip()}


def main(argv: list) -> int:
    if len(argv) != 4:
        print(__doc__, file=sys.stderr)
        return 2
    repo, old, new = argv[1:]
    try:
        moved, known = changed(repo, old, new), allowed(repo, new)
    except (Broken, yaml.YAMLError, KeyError, TypeError, AttributeError) as why:
        print(f"ОТКАЗ: права выпуска не сверены: {why}")
        return 1
    left = {path: mark for path, mark in moved.items() if (path, mark) not in known}
    if not left:
        print(f"службы и права выпуска: изменено {len(moved)}, все записаны" if moved
              else "служб и прав выпуск не меняет")
        return 0
    print(f"ОТКАЗ: выпуск меняет службы или права: {', '.join(left)}")
    print(f"без root они до копий не доедут. Верните прежнее или запишите в {DATA}, как доедут:")
    for path, mark in left.items():
        print(f"  - {{файл: {path}, отпечаток: {mark}, как_доедет: …}}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
