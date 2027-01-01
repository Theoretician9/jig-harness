#!/usr/bin/env python3
"""Коммит ссылок на папку версии: переезд, переключение и возврат переезда в истории проекта копии.

Рабочие папки помощников берут файлы из истории. Пока ссылок в ней нет, помощник работал бы на прежних
файлах, а сотни изменённых путей закрывали бы копии её собственные коммиты.

В коммит идут только пути харнеса, индекс собирается от HEAD отдельно: незакоммиченное копии остаётся
как было. Хук судит такой коммит одними секретами, но верит не слову, а содержимому: ссылка обязана вести
в .harness/current, а возврат — повторять коммит до переезда, который есть в истории ветки. Ссылка уводит код
из-под git, поэтому без RELEASE_DIR=1 в harness.conf машины её судят полные гейты; окружению тут веры нет.

    release_commit.py --судить links|return      зовёт pre-commit; 0 — коммит ровно такой
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402
import release_links as links  # noqa: E402

COMMIT_KEY = "HARNESS_RELEASE_COMMIT"
MOVE_STATE = "move.json"
LINK_MODE, NOTHING = "120000", "0" * 40


class CommitFailed(links.ReleaseRefused):
    """Ссылки в историю не легли; текст — причина."""


def _git(project: Path, *args: str, env=None, given: str | None = None) -> str:
    done = subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=project, env=env, input=given,
                          capture_output=True, text=True, errors="surrogateescape", timeout=120)
    if done.returncode != 0:
        raise CommitFailed(f"git {args[0]}: {(done.stderr or done.stdout).strip()[-300:]}")
    return done.stdout


def _blob(text: str) -> str:
    raw = os.fsencode(text)
    return hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest()


def _tree(project: Path, commit: str, env=None) -> dict:
    """{путь: (право, blob)} каталогов харнеса в коммите."""
    listed = _git(project, "ls-tree", "-r", "-z", commit, "--", *links.CODE_ROOTS, env=env)
    rows = (row.split("\t", 1) for row in listed.split("\0") if row)
    return {path: (meta.split()[0], meta.split()[2]) for meta, path in rows}


def _link_row(project: Path, path: str) -> tuple:
    return LINK_MODE, _blob(links.link_target(project, path))


def _move_state(project: Path) -> dict:
    try:
        return json.loads((links.harness_dir(project) / MOVE_STATE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def wanted_links(project: Path, committed: dict) -> dict:
    """Что должно измениться в HEAD, чтобы там лежали ссылки проекта: {путь: (право, blob) | None — снять}."""
    now = {path: _link_row(project, path) for path in links.project_links(project)}
    before = links.before_move(project)
    replaced = set(links.files_under(before)) if before.is_dir() else set()
    gone = {path: None for path, row in committed.items() if path not in now and not os.path.lexists(project / path)
            and (row == _link_row(project, path) or path in replaced)}
    return {path: row for path, row in {**now, **gone}.items() if committed.get(path) != row}


def wanted_return(project: Path, committed: dict, env=None) -> dict:
    """Пути харнеса — какими их знал коммит до переезда. Переезд в историю не лёг — возвращать нечего."""
    base = _move_state(project).get("до переезда")
    if not base:
        return {}
    old = _tree(project, base, env)
    moved = {path for path, row in committed.items() if row == _link_row(project, path)}
    # Файл, которого в выпуске не было, переезд снял: он есть в сохранённом, а в HEAD его нет.
    saved = links.before_move(project)
    moved |= {path for path in (links.files_under(saved) if saved.is_dir() else ()) if path in old and path not in committed}
    return {path: old.get(path) for path in moved}


def _store_links(project: Path, paths: list, folder: str, env: dict) -> None:
    """Содержимое ссылок — в хранилище git одним вызовом: в индекс вписался бы и отсутствующий blob."""
    names = [os.path.join(folder, str(number)) for number in range(len(paths))]
    for name, path in zip(names, paths):
        Path(name).write_bytes(os.fsencode(links.link_target(project, path)))
    _git(project, "hash-object", "-w", "--no-filters", "--stdin-paths", env=env, given="".join(f"{n}\n" for n in names))


def _commit(door, project: Path, changes: dict, word: str, message: str, base: str) -> str:
    env = door._git_env()
    with tempfile.TemporaryDirectory(prefix="release-commit-") as folder:
        env.update(GIT_INDEX_FILE=os.path.join(folder, "index"), **{COMMIT_KEY: word})
        _git(project, "read-tree", base, env=env)
        rows = "".join(f"{' '.join(row or ('0', NOTHING))}\t{path}\0" for path, row in sorted(changes.items()))
        _store_links(project, [path for path, row in changes.items() if row == _link_row(project, path)], folder, env)
        _git(project, "update-index", "-z", "--index-info", env=env, given=rows)
        done = door._commit_through_door(project, [], message, env, base)
    if done.returncode not in (0, 3):       # 3 — коммит в истории, сообщение не то
        raise CommitFailed(door._first_line(done.stderr or done.stdout) or f"код {done.returncode}")
    listed = "\0".join(sorted(changes))
    _git(project, "reset", "-q", "--pathspec-from-file=-", "--pathspec-file-nul", env=door._git_env(), given=listed)
    return head(door, project)


def head(door, project: Path) -> str:
    return _git(project, "rev-parse", "HEAD", env=door._git_env()).strip()


def commit_links(door, project: Path, message: str) -> str | None:
    """Коммит ссылок проекта; None — в истории они уже такие."""
    base = head(door, project)
    changes = wanted_links(project, _tree(project, base, door._git_env()))
    return _commit(door, project, changes, "links", message, base) if changes else None


def commit_return(door, project: Path, message: str) -> str | None:
    """До возврата файлов: хук прежней версии этого вида коммита не знает и судил бы сотни путей полностью."""
    env, base = door._git_env(), head(door, project)
    changes = wanted_return(project, _tree(project, base, env), env)
    return _commit(door, project, changes, "return", message, base) if changes else None


def uncommitted(door, project: Path) -> list:
    """Незакоммиченное копии: в коммит переезда оно не входит, его называют."""
    dirty, refused = door._dirty_paths(project, door._git_env())
    if refused:
        raise CommitFailed(refused)
    return sorted(dirty)


def _in_history(project: Path, commit: str) -> bool:
    return subprocess.run(["git", "merge-base", "--is-ancestor", commit, "HEAD"], cwd=project,
                          capture_output=True, timeout=120).returncode == 0


def refusal(project: Path, word: str) -> str:
    """Пусто — в индексе ровно ссылки на версию или ровно возврат; иначе — почему это не он."""
    if word not in ("links", "return"):
        return f"вид коммита «{word}» не знаком"
    if word == "links" and not config.release_dir_on(__file__):
        return "RELEASE_DIR не 1 в harness.conf машины: ссылки на папку версии судят полные гейты"
    base = _move_state(project).get("до переезда")
    if word == "return" and base and not _in_history(project, base):
        return f"коммита до переезда {base[:12]} нет в истории ветки"
    committed = _tree(project, "HEAD")
    expected = wanted_links(project, committed) if word == "links" else wanted_return(project, committed)
    fields = _git(project, "diff", "--cached", "--raw", "--no-renames", "--no-abbrev", "-z").split("\0")
    staged = {path: None if meta.split()[4] == "D" else (meta.split()[1], meta.split()[3])
              for meta, path in zip(fields[::2], fields[1::2])}
    wrong = sorted(path for path, row in staged.items() if path not in expected or expected[path] != row)
    if not staged or wrong:
        return f"пути коммита не ссылки на папку версии: {', '.join(wrong[:5]) or 'коммит пуст'}"
    return ""


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "--судить":
        sys.exit(__doc__)
    try:
        why = refusal(Path(_git(Path.cwd(), "rev-parse", "--show-toplevel").strip()), sys.argv[2])
    except (CommitFailed, OSError, ValueError, subprocess.SubprocessError) as error:
        why = str(error)
    print(why or f"коммит папки версии {sys.argv[2]}")
    sys.exit(1 if why else 0)
