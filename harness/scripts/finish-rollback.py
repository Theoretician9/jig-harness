#!/usr/bin/env python3
"""Докоммитить откат обновления, который уже вернул файлы, но не лёг в историю.

Обновление откатилось, прежние файлы на диске, а коммит отката отказал: в HEAD осталась
новая укладка, и гейты копии судят смесь двух версий (копия сети 25.12.2026). Руками это не
чинится: частичный коммит — та же смесь, а имя HARNESS_LAYOUT_ROLLBACK без архива ничего не
снимает.

Дверь файлов и настроек не пишет: она находит последний архив раскладки и, если это доведённый
откат, зовёт тот же коммит, что и обновление (update.commit_layout, хуки не обходятся). В коммит
идут только пути, которые унёс коммит укладки и вернул журнал отката, и только с содержимым
описи; правленное после отката остаётся и называется.

    python3 scripts/finish-rollback.py
Код: 0 — откат в истории (или докоммичивать нечего), 1 — не сделано, причина словами.
"""
import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import config            # noqa: E402
import layout_journal    # noqa: E402
import update            # noqa: E402

LAYOUT_SUBJECT = re.compile(r"Укладка харнеса (\S+) → (\S+)\Z")
STAMP = re.compile(r"-([0-9]{8}-[0-9]{6})-[0-9]+(-откат)?\Z")


class Refused(Exception):
    """Докоммитить нельзя; текст — причина для человека."""


def last_archive() -> Path:
    """Последний архив раскладки этого проекта; откат носит время своего прямого прогона."""
    own = layout_journal.archive_name_pattern(config.конфиг().get("PROJECT_NAME", ""))
    root = update._layout_root()
    archives = [path for path in (root.iterdir() if root.is_dir() else ()) if own.match(path.name)]
    if not archives:
        raise Refused(f"архивов раскладки в {root} нет")
    return max(archives, key=lambda path: (STAMP.search(path.name).group(1), path.name.endswith("-откат")))


def returned_paths(archive: Path) -> set:
    """Пути журнала доведённого отката; оборванный коммитить нельзя — на диске смесь версий."""
    if not archive.name.endswith("-откат"):
        raise Refused(f"последняя раскладка {archive.name} — не откат")
    journal, reason = layout_journal.read_journal(archive)
    if journal is None or journal.mode != "откат":
        raise Refused(f"журнал отката {archive.name} не прочитан: {reason or 'нет журнала отката'}")
    if not journal.has_total or journal.undone:
        raise Refused(f"откат {archive.name} не доведён до конца: действий без «готово» {journal.undone}")
    return {action.path for action in journal.actions}


def git(project: Path, *args: str) -> str:
    done = subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=project,
                          capture_output=True, text=True, errors="replace", timeout=120)
    if done.returncode != 0:
        raise Refused(f"git {args[0]}: {done.stderr.strip()}")
    return done.stdout


def layout_commit(project: Path, archive: Path) -> tuple | None:
    """(коммит, прежняя версия, новая) укладки, которую вернул этот откат; None — в истории её нет.

    Коммит старше архива уложен прошлым обновлением: коммита этой укладки не было, и HEAD прежний."""
    started = time.mktime(time.strptime(STAMP.search(archive.name).group(1), "%Y%m%d-%H%M%S"))
    for line in git(project, "log", "--format=%H%x09%s", f"--since={int(started)}").splitlines():
        commit, subject = line.split("\t", 1)
        named = LAYOUT_SUBJECT.match(subject)
        if named:
            return commit, named.group(1), named.group(2)
    return None


def finish() -> str:
    """Слова об исходе; Refused — не сделано."""
    if update._последняя_постановка()[1].get(update.UNFINISHED):
        raise Refused("постановка обновления оборвана: сперва её откатит само обновление")
    archive = last_archive()
    returned = returned_paths(archive)
    project, manifest = update._layout_project()
    layout = layout_commit(project, archive)
    if layout is None:
        return "коммита укладки в истории нет — докоммичивать нечего"
    commit, previous, new = layout
    laid = set(git(project, "show", "--name-only", "--no-renames", "--format=", "-z", commit).split("\0")) - {""}
    done = update.commit_layout(project, manifest, archive, f"Откат укладки {new} → {previous}",
                                rollback=True, only=(laid & returned).__contains__)
    if not done.ok:
        raise Refused(f"коммит отката не лёг: {done.failure}")
    # Судит git, не done.edited: снятого откатом и созданного заново пути в описи нет.
    status = git(project, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames")
    left = sorted({entry[3:] for entry in status.split("\0")} & laid & returned)
    if left:
        raise Refused(f"закоммичено путей: {len(done.paths)}; правлены после отката и остались вне истории: "
                      f"{', '.join(left)}")
    if not done.paths:
        return "откат уже в истории — докоммичивать нечего"
    return f"откат {new} → {previous} докоммичен, путей: {len(done.paths)}"


def main() -> int:
    argparse.ArgumentParser(description="Докоммитить уже возвращённый откат обновления.").parse_args()
    try:
        with update._замок_постановки() as free:
            if not free:
                raise Refused("идёт постановка обновления")
            print(f"[откат] {finish()}")
            return 0
    except (Refused, LookupError, OSError, subprocess.SubprocessError) as trouble:
        print(f"[откат] не сделано: {trouble}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
