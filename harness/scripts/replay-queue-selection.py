#!/usr/bin/env python3
"""Повтор выбора очереди: на сколько правка правил выбора раздувает проверки слияний.

    python3 scripts/replay-queue-selection.py --журнал /var/log/harness/merge-queue.jsonl \
        --с 2026-11-20 --по 2026-11-25 --старый master [--новый scripts/select-checks.py] \
        [--корень .] [--порог 10] [--минимум 40]

Зачем. Спека «master всегда зелёный» §4.4 и ревью Н-8: новое правило выбора нельзя
принимать на слово, его цену меряют на уже случившихся слияниях очереди. Правка правил
выбора судится этим повтором до подачи в очередь.

Что меряет. Разницу правил на ОДНОМ дереве (З-4): файлы каждого слияния восстанавливаются
по полю `дерево` журнала и трейлеру `Dev-Map:` в истории master, затем старый выбор (из
ревизии `--старый`, а не из рабочего файла) и новый (файл `--новый`) гоняются чёрным
ящиком на одних и тех же файлах. Запись годна, только если число восстановленных файлов
равно полю `файлов`: иначе слияние восстановлено неверно и в выборку не идёт.

Печатает `выборка: N из M (...)`, `сумма: старые X, новые Y, рост Z,Z % (порог P %)` и по
строке `<задача> <sha9>: +N <имена>` на каждое слияние, где новых проверок стало больше.

Коды: 0 — рост не выше порога; 1 — рост выше порога; 2 — выборка меньше минимума,
журнал не читается, git не ответил или выбор вернул не 0 (причина в stderr).
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import NamedTuple

GIT = ("git", "-c", "core.quotepath=false")
SELECT = "select-checks.py"


class Commit(NamedTuple):
    sha: str
    tree: str
    trailer: str


def fail(message: str) -> None:
    print(f"повтор: {message}", file=sys.stderr)
    sys.exit(2)


def git_out(root: Path, *args: str) -> str:
    done = subprocess.run([*GIT, "-C", str(root), *args], capture_output=True, text=True)
    if done.returncode != 0:
        fail(f"git не ответил ({' '.join(args)}): {done.stderr.strip()}")
    return done.stdout


def merges(journal: Path, since: str, until: str) -> list[dict]:
    """Записи `mq.слито` с датой ts в [since, until]."""
    try:
        text = journal.read_text(encoding="utf-8")
    except OSError as error:
        fail(f"журнал не читается: {error}")
    rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    return [row for row in rows
            if row.get("event") == "mq.слито" and since <= row.get("ts", "")[:10] <= until]


def first_parent(root: Path) -> list[Commit]:
    raw = git_out(root, "log", "--first-parent",
                  "--format=%H\x1f%T\x1f%(trailers:key=Dev-Map,valueonly)\x1e", "master")
    commits = []
    for chunk in raw.split("\x1e"):
        if chunk.strip():
            sha, tree, trailer = chunk.split("\x1f")
            commits.append(Commit(sha.strip(), tree, trailer.strip()))
    return commits


def merge_files(root: Path, history: list[Commit], start: int) -> list[str]:
    """Файлы слияния: подряд идущие коммиты с тем же `Dev-Map:`, считая назад от `start`."""
    trailer = history[start].trailer
    if not trailer:
        return []
    files: set[str] = set()
    for commit in history[start:]:
        if commit.trailer != trailer:
            break
        names = git_out(root, "diff-tree", "-r", "-m", "--first-parent", "--no-commit-id",
                        "--name-only", commit.sha)
        files |= {name for name in names.split("\n") if name}
    return sorted(files)


def materialize(rev: str, root: Path, tmp: Path) -> Path:
    """Старый выбор из ревизии рядом с символическими ссылками на соседей: он грузит
    gates_cache.py и check-who-calls.py из СВОЕГО каталога."""
    scripts = tmp / "scripts"
    scripts.mkdir()
    source = git_out(root, "show", f"{rev}:scripts/select-checks.py")
    (scripts / SELECT).write_text(source, encoding="utf-8")
    for item in sorted((root / "scripts").iterdir()):
        if item.name == SELECT:
            continue
        (scripts / item.name).symlink_to(item)
    return scripts / SELECT


def pick(select_path: Path, root: Path, files: list[str]) -> list[str]:
    picked = subprocess.run([sys.executable, "-I", str(select_path), "--корень", str(root),
                             "--очередь", "--имена", "--файлы", *files],
                            capture_output=True, text=True)
    if picked.returncode != 0:
        fail(f"выбор {select_path} вернул код {picked.returncode}: {picked.stderr.strip()}")
    return [name for name in picked.stdout.strip().split("|") if name]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--журнал", dest="journal", required=True)
    parser.add_argument("--с", dest="since", required=True)
    parser.add_argument("--по", dest="until", required=True)
    parser.add_argument("--старый", dest="old", required=True)
    parser.add_argument("--новый", dest="new", default="scripts/select-checks.py")
    parser.add_argument("--корень", dest="root", default=".")
    parser.add_argument("--порог", dest="limit", type=float, default=10)
    parser.add_argument("--минимум", dest="minimum", type=int, default=40)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    root = Path(args.root).resolve()
    records = merges(Path(args.journal), args.since, args.until)
    history = first_parent(root)
    position = {commit.tree: index for index, commit in enumerate(history)}
    with_tree = [r for r in records if r["data"].get("дерево")]
    in_master = [r for r in with_tree if r["data"]["дерево"] in position]
    fit = []
    for record in in_master:
        start = position[record["data"]["дерево"]]
        files = merge_files(root, history, start)
        if len(files) == record["data"].get("файлов"):
            fit.append((record, history[start].sha, files))
    print(f"выборка: {len(fit)} из {len(records)} (с деревом {len(with_tree)}, "
          f"дерево в master {len(in_master)}, сверка числа файлов {len(fit)})")
    if len(fit) < args.minimum:
        fail(f"выборка {len(fit)} меньше минимума {args.minimum}")
    old_total = new_total = 0
    grown = []
    with tempfile.TemporaryDirectory(prefix="replay-selection-") as raw:
        old_select = materialize(args.old, root, Path(raw))
        new_select = Path(args.new).resolve()
        for record, sha, files in fit:
            old, new = pick(old_select, root, files), pick(new_select, root, files)
            old_total += len(old)
            new_total += len(new)
            if len(new) > len(old):
                extra = [name for name in new if name not in old]
                grown.append(f"{record['task']} {sha[:9]}: +{len(new) - len(old)} {' '.join(extra)}")
    if old_total == 0:
        fail("сумма старых проверок 0 — рост не посчитать")
    growth = (new_total - old_total) / old_total * 100
    shown = f"{growth:.1f}".replace(".", ",")
    print(f"сумма: старые {old_total}, новые {new_total}, рост {shown} % (порог {args.limit:g} %)")
    for line in grown:
        print(line)
    return 1 if growth > args.limit else 0


if __name__ == "__main__":
    sys.exit(main())
