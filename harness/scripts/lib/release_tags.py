#!/usr/bin/env python3
"""Прошлый выпуск публичной сборки: единственное место, где код читает теги выпусков.

Выпуск — тег vX.Y.Z, который (а) есть у удалённого, (б) стоит на коммите публичной ветки,
(в) на коммите, чей VERSION равен номеру тега. Чужой тег (backup-*), ручной тег на правке,
не отправленный и тег мимо ветки выпуском не считаются: иначе поезд, номер версии, чек-лист и
отчёт назвали бы разные «прошлые выпуски».

CLI:
  release_tags.py last <сборка> <удалённый> <ветка>   печатает «тег|коммит|пакет»; выпуска нет — код 1
  release_tags.py unpushed <сборка> <удалённый> <опубликованный коммит>   местные теги-следы, по строке
"""
from __future__ import annotations

import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import patterns  # noqa: E402

RELEASE_TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
# Вопрос удалённому: поезд зовёт прошлый выпуск в начале хода и после предела publish.sh, а предел
# часто срабатывает оттого, что висит удалённый. Живой ls-remote отвечает за 1–2 с.
REMOTE_QUERY_SEC = 10


def _git(build: Path | str, *args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(build), *args], capture_output=True, text=True, timeout=timeout,
                          stdin=subprocess.DEVNULL)


def _remote_tags(build: Path | str, remote: str) -> subprocess.CompletedProcess | None:
    try:
        return _git(build, "ls-remote", "--tags", remote, timeout=REMOTE_QUERY_SEC)
    except subprocess.TimeoutExpired:
        return None


def _tag_commits(build: Path | str, remote: str) -> dict[str, str]:
    """{тег: коммит}. Спрашивается удалённый: тег, не уехавший наружу, для человека не существует
    (улика 12.09: после упавшей отправки локальный тег пропускал номер). Удалённого нет или он
    молчит — локальные теги: на стенде и при первом выпуске сравнивать не с чем."""
    listed = _remote_tags(build, remote) if remote else None
    if listed is not None and listed.returncode == 0 and listed.stdout.strip():
        commits = {}
        for line in listed.stdout.splitlines():
            sha, _, ref = line.partition("\t")
            # Аннотированный тег стоит двумя строками: сам тег и «^{}» — его коммит; «^{}» идёт позже.
            commits[ref.removeprefix("refs/tags/").removesuffix("^{}")] = sha
        return commits
    names = _git(build, "tag", "--list", "v*").stdout.split()
    return {name: _git(build, "rev-parse", "--verify", "-q", f"{name}^{{commit}}").stdout.strip() for name in names}


def last_release(build: Path | str, remote: str, branch: str) -> dict | None:
    """Наибольший по номеру годный выпуск: {"тег", "коммит", "пакет"} или None."""
    top = "/".join(filter(None, (remote, branch))) or "HEAD"
    found = []
    for name, commit in _tag_commits(build, remote).items():
        number = RELEASE_TAG.fullmatch(name)
        if not number or not commit:
            continue
        on_branch = _git(build, "merge-base", "--is-ancestor", commit, top).returncode == 0
        version = _git(build, "show", f"{commit}:VERSION").stdout.strip()
        if on_branch and version == name[1:]:
            found.append((tuple(map(int, number.groups())), name, commit))
    if not found:
        return None
    _, name, commit = max(found)
    header = patterns.ЗАГОЛОВОК_РЕЛИЗА.fullmatch(_git(build, "log", "-1", "--format=%s", commit).stdout.strip())
    return {"тег": name, "коммит": commit, "пакет": header.group(1) if header else ""}


def tags_newest_first(build: Path | str) -> list[str]:
    """Местные теги vX.Y.Z по убыванию номера: для страниц Releases, их сценарий идёт на свежем клоне."""
    listed = _git(build, "tag", "--list", "v*")
    listed.check_returncode()
    numbers = {}
    for tag in listed.stdout.split():
        number = RELEASE_TAG.fullmatch(tag)
        if number:
            numbers[tag] = tuple(map(int, number.groups()))
    return sorted(numbers, key=numbers.get, reverse=True)


def local_tag_commits(build: Path | str) -> dict[str, str]:
    """{местный тег vX.Y.Z: коммит} одним вызовом git: страница плана спрашивает часто, удалённый ей не нужен."""
    if not build:  # как у created_tags: пустой путь — чужой репозиторий
        return {}
    # У тега с подписью свой объект: сборку называет тот, на который он указывает.
    form = "--format=%(refname:lstrip=2) %(if)%(*objectname)%(then)%(*objectname)%(else)%(objectname)%(end)"
    rows = (line.split() for line in _git(build, "for-each-ref", form, "refs/tags/v*").stdout.splitlines())
    return {name: sha for name, sha in rows if RELEASE_TAG.fullmatch(name)}


def created_tags(build: Path | str) -> list[tuple[str, datetime]]:
    """Все теги сборки с временем создания, по времени: для отчёта «что вышло с прошлого среза»."""
    if not build:  # `git -C ""` молча берёт текущий каталог — чужой репозиторий
        return []
    refs = _git(build, "for-each-ref", "refs/tags", "--sort=creatordate",
                "--format=%(refname:short)%09%(creatordate:unix)").stdout
    return [(name, datetime.fromtimestamp(int(stamp), timezone.utc))
            for name, _, stamp in (line.partition("\t") for line in refs.splitlines()) if stamp.isdigit()]


def unpushed_tags(build: Path | str, remote: str, published: str) -> list[str]:
    """Местные теги v* вне опубликованного коммита и без пары у удалённого — след оборванной
    отправки. Удалённый молчит — пусто: судить, уехал ли тег, не с чем."""
    listed = _remote_tags(build, remote)
    if listed is None or listed.returncode != 0:
        return []
    there = {line.partition("\t")[2].removeprefix("refs/tags/") for line in listed.stdout.splitlines()}
    local = _git(build, "tag", "--list", "v*", "--no-merged", published).stdout.split()
    return [name for name in local if name not in there]


def main(argv: list[str]) -> int:
    if len(argv) != 5 or argv[1] not in ("last", "unpushed"):
        print(__doc__)
        return 2
    if argv[1] == "unpushed":
        print("\n".join(unpushed_tags(argv[2], argv[3], argv[4])))
        return 0
    release = last_release(argv[2], argv[3], argv[4])
    if release is None:
        return 1
    print("|".join(release[key] for key in ("тег", "коммит", "пакет")))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
