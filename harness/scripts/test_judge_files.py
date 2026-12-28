#!/usr/bin/env python3
"""Проба полноты списка суда: release-train.yaml → файлы_суда.

Очередь слияния судит версией master ту ветку, что правит файл из этого списка. Файл, который
pre-commit-gate.sh зовёт или подключает, а список не называет, ветка правит без второго суда.
Предмет выводится разбором: пути в тексте хука, дальше — import, соседи по пути и `. lib/x.sh`.

Дверь мутаций: JUDGE_FILES_ROOT — корень проверяемого дерева.
Прогон: python3 scripts/test_judge_files.py
"""
from __future__ import annotations

import ast
import os
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(os.environ.get("JUDGE_FILES_ROOT") or Path(__file__).resolve().parent.parent)
GATE = "scripts/pre-commit-gate.sh"
CALLED = re.compile(r'(?:SNAP_DIR/scripts|SCRIPT_DIR|BASH_SOURCE\[0\]\}"\)"\))/([\w./-]+\.(?:py|sh))')
SOURCED = re.compile(r"(?:\.|source) [^\n]*?(lib/[\w-]+\.sh)")
LOADER = re.compile(r"spec_from_file_location|_sibling|_load|import_module")
FILE_NAME = re.compile(r"""["'/]([\w/-]+\.py)["']""")
# Сборщик судит только свежесть своего документа. Ветка, меняющая вид документа, несёт и сборщик, и
# документ: прежний сборщик из master был бы красен на ней всегда.
BUILDERS = {"harness/BUILD-SKILLS.py", "scripts/build-architecture-page.py", "scripts/build-system-jobs.py"}
# Хук их не исполняет: второй суд гнал бы тот же код второй раз.
NOT_RUN_BY_HOOK = {"scripts/gates.sh", "scripts/lib/gates_check.sh", "scripts/judge-slice.sh"}
LOADER_CALL_MAX = 400  # длиннее — не вызов загрузчика, а выражение, где он внутри


def loaded_by(path: Path) -> set[str]:
    """Имена от scripts/, которые файл подключает; существование проверяет вызывающий."""
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".sh":
        return set(SOURCED.findall(text))
    names = set()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            modules = [node.module or ""]
        else:
            modules = []
        names |= {f"{folder}{module}.py" for module in modules for folder in ("lib/", "")}
        if isinstance(node, ast.Call) and LOADER.search(ast.unparse(node.func)):
            call = ast.unparse(node)
            names |= set(FILE_NAME.findall(call)) if len(call) < LOADER_CALL_MAX else set()
    return names


def judge_files(root: Path) -> set[str]:
    scripts = root / "scripts"
    todo = set(CALLED.findall((root / GATE).read_text(encoding="utf-8")))
    seen: set[str] = set()
    while todo:
        name = todo.pop()
        if name in seen or not (scripts / name).is_file():
            continue
        seen.add(name)
        todo |= loaded_by(scripts / name)
    return {(scripts / name).resolve().relative_to(root.resolve()).as_posix() for name in seen}


def main() -> int:
    train = yaml.safe_load((ROOT / "harness/config/release-train.yaml").read_text(encoding="utf-8"))
    listed = train.get("файлы_суда") or []
    found = judge_files(ROOT)
    cases = [
        ("разбор хука не пуст: видит check-secrets.sh и lib/config.py", True,
         {"scripts/check-secrets.sh", "scripts/lib/config.py"} <= found),
        ("каждый файл суда назван в списке", [], sorted(found - BUILDERS - NOT_RUN_BY_HOOK - set(listed))),
        ("хук назван", True, GATE in listed),
        ("сборщиков и файлов, которые хук не исполняет, в списке нет", [],
         sorted((BUILDERS | NOT_RUN_BY_HOOK) & set(listed))),
        ("файлы списков существуют", [], [n for n in listed if not (ROOT / n).is_file()]),
    ]
    bad = 0
    for name, want, got in cases:
        ok = want == got
        bad += not ok
        print(f"  ок    {name}" if ok else f"  ПЛОХО {name}: ждали {want}, вышло {got}")
    print(f"{'САМОТЕСТ ПРОВАЛЕН' if bad else 'САМОТЕСТ ПРОЙДЕН'}: проверок {len(cases)}, неудач {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
