"""Ответы git, которые не меняются между сборками доски, — на диске.

Сборка доски судит каждую карточку живым git: на 672 задачах это ~4500
вызовов и ~200 с из 260 (замер 01.12), а крон зовёт сборку раз в 5 минут.
Почти все ответы между сборками те же. Хранится только то, чей ответ
определён ключом целиком:

- `show <полный sha>…` без пути и `blame <полный sha> -- <файл>` — коммит
  неизменен, ответ вечный;
- `log`/`blame`/`diff`/`show` с ОДНИМ файлом после `--` и ревизиями вида
  `<sha>`, `<sha>^`, `HEAD`, `<…>..HEAD` — ответ задают коммиты, менявшие
  файл (их список из одного прохода истории), запись файла в индексе и его
  содержимое в рабочем дереве. Всё это входит в ключ.

Остальное (без пути, несколько путей, иные ревизии, относительные даты,
каталог вместо файла) идёт мимо хранилища живым git.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import zlib
from pathlib import Path

SCHEMA = "1"
SUBCOMMANDS = {"show", "log", "blame", "diff"}
SHA_REV = re.compile(r"[0-9a-f]{40}(?:\^|~\d+)?")
SHOW_REV = re.compile(r"[0-9a-f]{40}(?:\^|~\d+)?(?::.*)?", re.S)
FILE_REV = re.compile(r"(?:[0-9a-f]{40}(?:\^|~\d+)?|HEAD)(?:\.\.(?:[0-9a-f]{40}(?:\^|~\d+)?|HEAD))?")
# Ответ зависит от часов, ссылок или ввода — не от ключа.
UNSTABLE = re.compile(r"%[acr]r|relative|human|--since|--until|--after|--before|--all|--branches|"
                      r"--tags|--remotes|--glob|--stdin|--reflog|--walk-reflogs|--no-index|--cached|"
                      r"--staged|--follow")


class AnswerStore:
    """Хранилище одной сборки: что спросили — помечено, остальное `prune` удалит."""

    def __init__(self, directory, real_run):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.real_run = real_run
        self.used: set[str] = set()
        self.roots: dict[str, dict | None] = {}
        self.files: dict[tuple[str, str], list | None] = {}
        self.version = real_run(["git", "--version"], capture_output=True, text=True).stdout.strip()

    def key(self, args, kwargs, fresh: bool = False) -> str | None:
        """Ключ ответа или None — ответ не определён тем, что ключ видит. fresh — файл перечитать."""
        if not (kwargs.get("text") or kwargs.get("encoding")):
            return None
        call = parse(args, kwargs)
        if call is None:
            return None
        root, command, tokens = call
        if command not in SUBCOMMANDS or any(UNSTABLE.search(t) for t in tokens):
            return None
        # Ввод входит в ключ со всеми доводами запуска; ждём его только у
        # `blame --contents -`: он и есть судимое содержимое файла.
        if kwargs.get("input") is not None and (command != "blame" or "--contents" not in tokens):
            return None
        before, paths = split_paths(tokens)
        revs = [t for t in before if not t.startswith("-")]
        parts = [SCHEMA, self.version, list(args), sorted((k, repr(v)) for k, v in kwargs.items()
                                                          if k != "timeout")]
        if paths is None:
            if command != "show" or not revs or not all(SHOW_REV.fullmatch(r) for r in revs):
                return None
        elif command == "blame" and len(revs) == 1 and len(paths) == 1 and SHA_REV.fullmatch(revs[0]):
            pass                     # судится файл того коммита: дерево и новые коммиты ответа не меняют
        elif len(paths) == 1 and all(FILE_REV.fullmatch(r) for r in revs):
            file_part = self.file_facts(root, paths[0], fresh)
            if file_part is None:
                return None
            parts.append(file_part)
        else:
            return None
        return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode("utf-8", "surrogateescape")).hexdigest()

    def file_facts(self, root: str, name: str, fresh: bool = False) -> list | None:
        # Файл читается и хешируется раз на сборку, а не на каждый вызов; смену посреди неё ловит `put`.
        if fresh or (root, name) not in self.files:
            self.files[root, name] = self.read_file_facts(root, name)
        return self.files[root, name]

    def read_file_facts(self, root: str, name: str) -> list | None:
        facts = self.root_facts(root)
        if facts is None or not name or name.startswith(":") or any(c in name for c in "*?[\\") \
                or name in facts["dirs"] or name != os.path.normpath(name):
            return None
        place = Path(root) / name
        if place.is_symlink():
            content = "ссылка:" + os.readlink(place)
        elif place.is_dir():
            return None
        elif place.exists():
            content = f"{place.stat().st_mode:o}:" + hashlib.sha256(place.read_bytes()).hexdigest()
        else:
            content = "нет"
        return [facts["by_name"].get(name, []), facts["merges"], facts["index"].get(name), content]

    def file_commits(self, args, kwargs) -> str | None:
        """Ответ `log --reverse --format=%H -- <файл>` из общего прохода истории; None — не наш запрос."""
        root, command, tokens = parse(args, kwargs) or ("", "", [])
        if command != "log" or tokens[:-1] != ["--reverse", "--format=%H", "--"] or not kwargs.get("text"):
            return None
        facts = self.file_facts(root, tokens[-1])
        return None if facts is None else "".join(sha + "\n" for sha in reversed(facts[0]))

    def root_facts(self, root: str) -> dict | None:
        """Один проход истории и индекса на корень: кто менял каждый файл."""
        if root not in self.roots:
            self.roots[root] = self.read_root(root)
        return self.roots[root]

    def read_root(self, root: str) -> dict | None:
        def git(*args):
            return self.real_run(["git", "-C", root, *args], capture_output=True, timeout=120)
        top = git("rev-parse", "--show-toplevel")
        # Пути в ответах истории — от верха репо: другой корень сверял бы чужие имена.
        if top.returncode != 0 or os.path.realpath(os.fsdecode(top.stdout.strip())) != os.path.realpath(root):
            return None
        history = git("log", "-z", "--no-renames", "--name-only", "--format=%x1e%H%x1f%P")
        index = git("ls-files", "-s", "-z")
        if history.returncode != 0 or index.returncode != 0:
            return None
        by_name: dict[str, list[str]] = {}
        dirs: set[str] = set()
        merges, commits = [], []
        for record in history.stdout.split(b"\x1e")[1:]:
            head, _, names = record.partition(b"\0")
            sha, _, parents = os.fsdecode(head).partition("\x1f")
            commits.append(sha)
            if len(parents.split()) > 1:
                merges.append(sha)
            for raw in names.lstrip(b"\n").split(b"\0"):
                if raw:
                    name = os.fsdecode(raw)
                    by_name.setdefault(name, []).append(sha)
                    dirs.update(_parents(name))
        entries: dict[str, str] = {}
        for raw in index.stdout.split(b"\0"):
            if raw:
                meta, _, name = os.fsdecode(raw).partition("\t")
                entries[name] = entries.get(name, "") + meta + ";"
                dirs.update(_parents(name))
        return {"by_name": by_name, "dirs": dirs, "merges": merges, "index": entries, "commits": set(commits)}

    def path(self, key: str) -> Path:
        return self.directory / key[:2] / key

    def get(self, key: str, args) -> subprocess.CompletedProcess | None:
        try:
            code, out, err = json.loads(zlib.decompress(self.path(key).read_bytes()))
        except (OSError, ValueError, zlib.error):
            return None
        self.used.add(key)
        return subprocess.CompletedProcess(args, code, out, err)

    def put(self, key: str, done: subprocess.CompletedProcess, args, kwargs) -> None:
        # Отказ git (код не 0) не храним: он бывает и от нагрузки, а не от ключа.
        if done.returncode != 0 or not isinstance(done.stdout, str):
            return
        # Строки blame вне коммита несут текущее время git: ответ зависит от часов.
        if "Not Committed Yet" in done.stdout or "External file (--contents)" in done.stdout:
            return
        # Git ответил по живому файлу, а ключ взят из памяти сборки: файл с тех пор сменился —
        # ответ лёг бы под чужой ключ и пережил сборку.
        if self.key(args, kwargs, fresh=True) != key:
            return
        target = self.path(key)
        target.parent.mkdir(exist_ok=True)
        data = zlib.compress(json.dumps([done.returncode, done.stdout, done.stderr or ""],
                                        ensure_ascii=False).encode("utf-8", "surrogateescape"))
        descriptor, temp = tempfile.mkstemp(dir=target.parent, prefix=".")
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
        os.replace(temp, target)
        self.used.add(key)

    def prune(self) -> int:
        """Убрать ответы, которых эта сборка не спросила: устаревший ключ не спросят никогда."""
        gone = 0
        for entry in self.directory.glob("*/*"):
            if entry.name not in self.used:
                entry.unlink(missing_ok=True)
                gone += 1
        return gone


def parse(args, kwargs) -> tuple[str, str, list[str]] | None:
    """(корень, подкоманда, доводы) из `git [-C корень] [-c ключ=значение]… подкоманда …`."""
    if not isinstance(args, list) or args[:1] != ["git"] or not all(isinstance(a, str) for a in args):
        return None
    root, i = str(kwargs.get("cwd") or os.getcwd()), 1
    while i + 1 < len(args) and args[i] in ("-C", "-c"):
        if args[i] == "-C":
            root = os.path.join(root, args[i + 1])
        i += 2
    if i >= len(args):
        return None
    return root, args[i], args[i + 1:]


def split_paths(tokens: list[str]) -> tuple[list[str], list[str] | None]:
    if "--" not in tokens:
        return tokens, None
    at = tokens.index("--")
    return tokens[:at], tokens[at + 1:]


def _parents(name: str):
    parts = name.split("/")
    return ("/".join(parts[:n]) for n in range(1, len(parts)))
