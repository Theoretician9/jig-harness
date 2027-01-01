#!/usr/bin/env python3
"""Сборщик отметок долга кода docs/code-debt.yaml по дереву.

    build-code-debt.py               опустить отметки; файла нет — снять со всего кода
    build-code-debt.py --проверить   код 1, если отметки отстали от дерева

Зовут очередь слияния (после rebase и при конфликте) и обновление копии. Отметок не поднимает.
При конфликте очередь берёт файл ветки; HEAD тогда — сторона master, и её строки добавляются отсюда.
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
from code_debt import (  # noqa: E402
    MARKS, Limits, dump_marks, functions, lowered, measured, parse_marks, sizes)
from stand import git, git_run  # noqa: E402
import code_debt  # noqa: E402
import yaml_fast  # noqa: E402

REMEMBERED_MAX = 1000


def texts(paths):
    for path in paths:
        if Path(path).is_file():
            yield path, Path(path).read_text(encoding="utf-8", errors="replace")


def remembered_sizes(paths):
    """{ключ отметки: строк} всех файлов. Разбор питона — почти вся цена сборки: виденное не разбирается.

    В ключе памяти и код, который считает: память одна на все деревья, и чужой счёт сюда не попадёт.
    """
    home = yaml_fast.memory_home()
    memory = home / "code-sizes.json" if home else None
    known = yaml_fast.remembered_cards(memory) if memory else {}
    counters = [Path(module).read_bytes() for module in (__file__, code_debt.__file__, yaml_fast.__file__)]
    parser = yaml_fast.fingerprint(*counters, sys.version.encode()).encode()
    result, used = {}, {}
    for path in filter(os.path.isfile, paths):
        raw = Path(path).read_bytes()
        key = yaml_fast.fingerprint(parser, path.encode(), raw)
        used[key] = known.get(key)
        if used[key] is None:
            text = raw.decode("utf-8", errors="replace")
            used[key] = sizes(path, text, functions(path, text))
        result.update(used[key])
    if memory and used.keys() - known.keys():
        # Прежнее остаётся: соседние деревья очереди пишут сюда же и различаются парой файлов.
        yaml_fast.remember_cards(memory, {**known, **used} if len(known) <= REMEMBERED_MAX else used)
    return result


def build(limits):
    paths = [path for path in git(None, "ls-files", "-z", strip=False).split("\0") if limits.is_code(path)]
    marks_path = Path(MARKS)
    if not marks_path.exists():
        return measured(texts(paths), limits)
    marks = parse_marks(marks_path.read_text(encoding="utf-8"))
    for key, mark in parse_marks(git_run(None, "cat-file", "blob", f"HEAD:{MARKS}", check=False).stdout).items():
        marks[key] = min(mark, marks.get(key, mark))
    result = {}
    for key, now in remembered_sizes(sorted({key.split("::")[0] for key in marks} & set(paths))).items():
        if key in marks:
            result[key] = lowered(marks[key], now, key, limits)
    return {key: mark for key, mark in result.items() if mark}


def main():
    # Без доводов команда пишет: незнакомый ключ и --help не смеют сойти за полный проход.
    if unknown := set(sys.argv[1:]) - {"--проверить"}:
        print(f"ОТКАЗ: незнакомый ключ {' '.join(sorted(unknown))}, ничего не менялось; запуск — в шапке файла", file=sys.stderr)
        return 2
    os.chdir(git(None, "rev-parse", "--show-toplevel"))
    text = dump_marks(build(Limits()))
    path = Path(MARKS)
    if "--проверить" in sys.argv:
        fresh = path.exists() and path.read_text(encoding="utf-8") == text
        print("[долг кода] отметки " + ("свежие" if fresh else "отстали: python3 scripts/build-code-debt.py"))
        return 0 if fresh else 1
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
