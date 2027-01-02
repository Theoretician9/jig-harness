#!/usr/bin/env python3
"""Гейт «остатки в пакете»: заглушки памяти, мёртвые файлы, ссылки в пустоту.

Запись пакета обязана иметь тёзку в памяти проекта: прибор набора
(memory-to-package.py) переносит запись под тем же именем, и запись под другим
именем он не обновит никогда. Тёзка в архиве памяти годится: имя сходится, а
обновлять архивную запись нечем. Что ехать копиям, решает набор, не архив. Файл конфига пакета, которого не зовёт ни одна
строка кода, — мёртвый груз раскладки.

    check-package-leftovers.py [--package <корень пакета>] [--project <корень проекта>]
Код возврата: 0 — чисто; 1 — находки, по строке на находку «путь: причина»;
2 — пакета нет: «пакет не прочитан: <путь>».
"""
import argparse
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import config  # noqa: E402
from roots import project_root  # noqa: E402

STUB_MARK = "Полная запись с уликами в этот харнес не приехала"
LINK = re.compile(r"\[\[([^\]|#]+)")
# Указатель MEMORY.md ссылается ещё и файлом: `[…](путь/имя.md)` и `путь/имя.md`.
# В остальных записях «имя.md» в кавычках — чаще всего не ссылка (STATE.md, *.md).
INDEX_LINK = re.compile(r"\]\(([^)\s]+)\.md\)|`([^`\s]+)\.md`")
INDEX_NAME = "MEMORY.md"
# Заготовки пакета не копируют записи проекта: их содержимое обязано отличаться.
TEMPLATES = {"MEMORY.md", "ORDERS.md", "TONE.md"}
# Прополка памяти уносит запись в архив под тем же именем.
MEMORY_HOMES = ("память", "память/archive")


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="ignore")


def code_lines(package: Path):
    """Строки кода пакета без комментариев и без документов: комментарий и
    документ имя файла упоминают, но не зовут. `.git` — не код: его индекс
    называет каждый файл пакета, и мёртвых не нашлось бы никогда."""
    for path in package.rglob("*"):
        if not path.is_file() or path.suffix == ".md" or {"__pycache__", ".git"} & set(path.parts):
            continue
        for line in read(path).splitlines():
            if not line.lstrip().startswith("#"):
                yield path, line


def memory_findings(package: Path, project: Path) -> list[str]:
    memory = package / "harness" / "память"
    names = {p.stem for p in memory.glob("*.md")}
    found = []
    for path in sorted(memory.glob("*.md")):
        rel = path.relative_to(package)
        text = read(path)
        if path.name not in TEMPLATES:
            if STUB_MARK in text:
                found.append(f"{rel}: заглушка вместо полной записи")
            if not any((project / home / path.name).is_file() for home in MEMORY_HOMES):
                found.append(f"{rel}: нет в памяти проекта")
        links = set(LINK.findall(text))
        if path.name == INDEX_NAME:
            links |= {Path(a or b).name for a, b in INDEX_LINK.findall(text)}
        for link in sorted(links - names):
            found.append(f"{rel}: [[{link}]] — ссылка в пустоту")
    return found


def layer_registries(config_dir: Path) -> set[str]:
    """Реестры слоя копии: copy_layer.py собирает имя файла из `имя` записи, без расширения."""
    path = config_dir / "copy-layer.yaml"
    entries = (yaml.safe_load(read(path)) or {}).get("реестры") or [] if path.is_file() else []
    return {f"{entry['имя']}.yaml" for entry in entries}


def names_config(name: str) -> re.Pattern:
    """Зов файла конфига: имя целиком, не хвост чужого («old-rules.yaml» не зовёт «rules.yaml»);
    каталог перед именем назван словом — только config: «fixtures/rules.yaml» — другой файл."""
    return re.compile(rf"(?<![\w./-])(?:[^\s\"'`]*(?:config|[}})\]]|\$\w+)/)?{re.escape(name)}(?![\w-]|\.\w)")


def dead_file_findings(package: Path) -> list[str]:
    config_dir = package / "harness" / "config"
    called_by_stem = layer_registries(config_dir)
    candidates = [p for p in sorted(config_dir.iterdir()) if p.is_file() and p.name not in called_by_stem]
    lines = list(code_lines(package))
    return [f"{path.relative_to(package)}: мёртвый — ни одна строка кода пакета не зовёт его по имени"
            for path in candidates
            if not any(path.name in line and other != path and names_config(path.name).search(line)
                       for other, line in lines)]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--package", type=Path, default=config.katalog_paketa())
    parser.add_argument("--project", type=Path, default=project_root(config.корень_дерева(__file__)))
    args = parser.parse_args()
    # Без harness/память проверка памяти молча находила «ничего» и отвечала кодом 0.
    for needed in (args.package, args.package / "harness/config", args.package / "harness/память"):
        if not needed.is_dir():
            print(f"пакет не прочитан: {needed}")
            return 2
    found = memory_findings(args.package, args.project) + dead_file_findings(args.package)
    if not found:
        # Число судимого в приговоре отличает «проверено» от «ничего не судили».
        records = len(list((args.package / "harness" / "память").glob("*.md")))
        files = sum(1 for p in (args.package / "harness" / "config").iterdir() if p.is_file())
        print(f"чисто: записей памяти {records}, файлов конфига {files}")
        return 0
    print("\n".join(found))
    return 1


if __name__ == "__main__":
    sys.exit(main())
