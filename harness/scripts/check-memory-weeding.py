#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Гейт прополки без потерь: строка приказов не исчезает молча.

Файлы «без_потерь» из memory-layers.yaml (память/ORDERS.md, дословные слова владельца)
модель дописывает и пропалывает, но каждая ушедшая строка обязана лечь в каталог
«архив_прополки». Гейт берёт эти файлы из HEAD~, сверяет с рабочим деревом и краснеет
на каждой строке, которой нет ни в прежнем файле, ни в архиве. В рабочем дереве потерю
не видно: удалённая строка выглядит как обычная правка (спека личности и политики §5.3).

Строка — это текст без хвостовых пробелов; пустые строки не считаются, порядок тоже.
Сокращённая строка — это уход прежнего текста: без архива он потерян.
Метка `<!-- inbox:<id> -->`, чей id лежит в спутнике память/.orders-processed, — не
потеря: её снимает orders.py. Само правило — lost_lines в scripts/lib/patterns.py, одно
на гейт и на писателя.

    python3 scripts/check-memory-weeding.py     0 — потерь нет; 1 — потеря, строки в выводе
    python3 scripts/check-memory-weeding.py --staged   то же для pre-commit: HEAD против индекса

Без --staged (ворота после коммита) база — HEAD~, а сверяется рабочее дерево: так
видна потеря последнего коммита. В pre-commit та же мерка отстаёт на коммит и смотрит
в общее дерево: 14.11 23:51 панель сократила строку ORDERS коммитом 9244c9cb, а
остановлен был СЛЕДУЮЩИЙ коммит памяти — и чужая неиндексированная правка тоже
краснила бы чужой коммит. Поэтому хук судит индекс против HEAD: только свою потерю.

Двери проб: MEMORY_WEEDING_ROOT (корень репозитория), MEMORY_LAYERS (файл слоёв).
"""
from __future__ import annotations

import fnmatch
import os
import subprocess
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import patterns as forms  # noqa: E402
from roots import project_root  # noqa: E402

ROOT = Path(os.environ.get("MEMORY_WEEDING_ROOT") or project_root(Path(__file__).resolve().parent.parent))
LAYERS = Path(os.environ.get("MEMORY_LAYERS") or ROOT / "harness" / "config" / "memory-layers.yaml")
STAGED = "--staged" in sys.argv[1:]
BASE = "HEAD" if STAGED else "HEAD~"
SHOWN_LIMIT = 20


def git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, timeout=60)


def lines_of(text: str) -> set[str]:
    return {line.rstrip() for line in text.splitlines() if line.strip()}


def base_files(patterns: list[str]) -> list[str]:
    done = git("ls-tree", "-r", "--name-only", "-z", BASE)
    names = done.stdout.decode("utf-8").split("\0")
    return sorted(n for n in names if n and any(fnmatch.fnmatchcase(n, p) for p in patterns))


def base_text(name: str) -> str:
    return git("show", f"{BASE}:{name}").stdout.decode("utf-8")


def index_text(name: str) -> str:
    done = git("show", f":{name}")
    return done.stdout.decode("utf-8", errors="replace") if done.returncode == 0 else ""


def current_text(name: str) -> str:
    if STAGED:
        return index_text(name)
    path = ROOT / name
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def archived_lines(archive: str) -> set[str]:
    if STAGED:
        names = git("ls-files", "-z", "--", archive).stdout.decode("utf-8").split("\0")
        return set().union(*(lines_of(index_text(n)) for n in names if n))
    folder = ROOT / archive
    found: set[str] = set()
    for path in sorted(folder.rglob("*")) if folder.is_dir() else []:
        if path.is_file():
            found |= lines_of(path.read_text(encoding="utf-8", errors="replace"))
    return found


def lost_lines(layers: dict) -> list[tuple[str, str]]:
    patterns = [str(p) for p in layers.get("без_потерь") or []]
    archived = archived_lines(str(layers.get("архив_прополки") or "память/archive/"))
    processed = forms.satellite_ids(current_text(forms.INBOX_SATELLITE))
    lost = []
    for name in base_files(patterns):
        kept = lines_of(current_text(name)) | archived
        lost += [(name, line) for line in forms.lost_lines(base_text(name), kept, processed)]
    return lost


def main() -> int:
    if git("rev-parse", "--verify", "-q", BASE).returncode != 0:
        print(f"[прополка] нет {BASE}: сверять не с чем")
        return 0
    try:
        layers = yaml.safe_load(LAYERS.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as error:
        print(f"[прополка] ОТКАЗ: файл слоёв {LAYERS} не прочитан: {error}")
        return 1
    lost = lost_lines(layers)
    if not lost:
        print("[прополка] потерь нет: каждая строка «без потерь» на месте или в архиве")
        return 0
    archive = layers.get("архив_прополки") or "память/archive/"
    print(f"[прополка] КРАСНЫЙ: строк «без потерь» ушло без переноса в {archive}: {len(lost)}")
    for name, line in lost[:SHOWN_LIMIT]:
        print(f"  {name}: {line}")
    print("  Перенеси ушедшие строки в архив прополки (тот же коммит) или верни их.")
    if any(forms.inbox_ids(line) for _, line in lost):
        print(f"  Снятой метке inbox нужен её id в {forms.INBOX_SATELLITE} — в том же коммите.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
