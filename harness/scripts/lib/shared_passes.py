"""Проходы по всему репозиторию, которые доска делает раз на сборку, — с памятью между сборками.

`SharedPasses.run` — тот же subprocess.run, но на два вида запусков отвечает дочитыванием:

- `git log` по всей истории HEAD (без ревизий и путей): прошлый вывод верен для прошлого
  HEAD, поэтому читаются только коммиты после него. Дописывается лишь прямая цепочка от
  прошлого HEAD: слияние или переписанная история — чтение целиком;
- `check-secrets.sh <корень>`: находка по образцу зависит от одного файла индекса, поэтому
  сканируются только файлы, чья запись в индексе сменилась.

Не ответил git или память битая — живой запуск, как без памяти.
"""
from __future__ import annotations

import hashlib
import io
import os
import subprocess
import tempfile
import zlib
from pathlib import Path

import git_store
from paper_versions import read_json, write_json

SCHEMA = "1"
FOUND = "СЕКРЕТ? "
APP_KIND = "пароль-приложения"
UNCHECKED = "НЕ проверены"
# Ключи, при которых вывод — не «вся история подряд»: дописывать к нему нельзя.
SELECTIVE = ("--grep", "-n", "--max-count", "--skip", "--reverse", "--graph", "--no-walk", "--author")


class SharedPasses:
    """Память одной сборки. `fresh` — прошлое не читать, а записать заново."""

    def __init__(self, directory, real_run, fresh: bool = False):
        self.directory = Path(directory)
        self.real_run = real_run
        self.fresh = fresh
        self.heads: dict[str, tuple | None] = {}

    def run(self, args, *rest, **kwargs):
        if not rest and isinstance(args, list) and all(isinstance(a, str) for a in args):
            answer = self.whole_log(args, kwargs) or self.secrets(args, kwargs)
            if answer is not None:
                return answer
        return self.real_run(args, *rest, **kwargs)

    def git(self, root: str, *args, **kwargs) -> bytes | None:
        done = self.real_run(["git", "-C", root, *args], capture_output=True, timeout=600, **kwargs)
        return done.stdout if done.returncode == 0 else None

    # ── история HEAD ────────────────────────────────────────────────────────
    def head(self, root: str) -> tuple[str, int] | None:
        """(HEAD, длина короткого sha): короткие sha в выводе удлиняются с ростом репозитория."""
        if root not in self.heads:
            full, short = self.git(root, "rev-parse", "HEAD"), self.git(root, "rev-parse", "--short", "HEAD")
            self.heads[root] = (full.decode().strip(), len(short.strip())) if full and short else None
        return self.heads[root]

    def whole_log(self, args: list, kwargs: dict) -> subprocess.CompletedProcess | None:
        root, command, tokens = git_store.parse(args, kwargs) or ("", "", [])
        if command != "log" or not tokens or kwargs.get("input") is not None or not kwargs.get("capture_output") \
                or not all(t.startswith("-") and t != "--" for t in tokens) \
                or any(git_store.UNSTABLE.search(t) or t.startswith(SELECTIVE) for t in tokens):
            return None
        head = self.head(root)
        if head is None:
            return None
        place = self.directory / f"log-{_digest([root, *args])}"
        kept = None if self.fresh else self.read_log(place)
        if kept and kept[:2] == head:
            text = kept[2]
        else:
            text = self.grown_log(root, args, kept, head)
            if text is None:
                return None
            self.write_log(place, head, text)
        if kwargs.get("text") or kwargs.get("encoding"):
            # Как у subprocess: декодирование и перевод строк — по доводам вызвавшего.
            text = io.TextIOWrapper(io.BytesIO(text), kwargs.get("encoding") or "utf-8",
                                    kwargs.get("errors")).read()
        return subprocess.CompletedProcess(args, 0, text, "" if isinstance(text, str) else b"")

    def grown_log(self, root: str, args: list, kept, head: tuple) -> bytes | None:
        grows = kept is not None and kept[1] == head[1] and self.chain(root, kept[0], head[0])
        done = self.real_run([*args, f"{kept[0]}..{head[0]}" if grows else head[0]],
                             capture_output=True, timeout=600)
        if done.returncode != 0:
            return None
        return done.stdout + kept[2] if grows else done.stdout

    def chain(self, root: str, old: str, new: str) -> bool:
        """Новое — прямая цепочка поверх старого: только тогда оно стоит в выводе целиком перед прежним."""
        out = self.git(root, "rev-list", "--parents", f"{old}..{new}")
        expected = new
        for row in (out or b"").decode().splitlines():
            sha, *parents = row.split()
            if sha != expected or len(parents) != 1:
                return False
            expected = parents[0]
        return expected == old

    @staticmethod
    def read_log(place: Path) -> tuple[str, int, bytes] | None:
        try:
            schema, head, short, digest, packed = place.read_bytes().split(b"\n", 4)
            text = zlib.decompress(packed)
        except (OSError, ValueError, zlib.error):
            return None
        if schema.decode() != SCHEMA or hashlib.sha256(text).hexdigest() != digest.decode():
            return None
        return head.decode(), int(short), text

    @staticmethod
    def write_log(place: Path, head: tuple, text: bytes) -> None:
        place.parent.mkdir(parents=True, exist_ok=True)
        lines = (SCHEMA, head[0], str(head[1]), hashlib.sha256(text).hexdigest())
        descriptor, temp = tempfile.mkstemp(dir=place.parent, prefix=".")
        with os.fdopen(descriptor, "wb") as handle:
            handle.write("".join(line + "\n" for line in lines).encode() + zlib.compress(text, 1))
        os.replace(temp, place)

    # ── секреты по образцу ──────────────────────────────────────────────────
    def secrets(self, args: list, kwargs: dict) -> subprocess.CompletedProcess | None:
        """Строки «СЕКРЕТ? …» всего индекса. Прочее, что печатает скан (точные значения ключей,
        предупреждения), судья безопасности не читает, и в этом ответе его нет."""
        if len(args) != 3 or args[0] != "bash" or not args[1].endswith("check-secrets.sh") or not kwargs.get("text"):
            return None
        script, root = Path(args[1]), args[2]
        listing = self.git(root, "ls-files", "-s", "-z")
        if listing is None:
            return None
        index = {name: meta for meta, _, name in
                 (os.fsdecode(row).partition("\t") for row in listing.split(b"\0") if row)}
        code = _digest([_content(script), _content(script.parent / "lib" / "patterns.py")])
        place = self.directory / f"secrets-{_digest([root])}.json"
        kept = {} if self.fresh else read_json(place)
        if (kept.get("schema"), kept.get("code")) != (SCHEMA, code):
            kept = {"index": {}, "found": {}}
        changed = {name: meta for name, meta in index.items() if kept["index"].get(name) != meta}
        found = {name: rows for name, rows in kept["found"].items() if name in index and name not in changed}
        if changed:
            rows = self.scan(args, kwargs, changed)
            if rows is None:
                return None
            for row in rows:
                found.setdefault(row[len(FOUND):].partition(":")[0], []).append(row)
        if index != kept["index"]:
            write_json(place, {"schema": SCHEMA, "code": code, "index": index, "found": found})
        # Порядок полного скана: сперва образцы по всем файлам, затем пароли приложений.
        ordered = sorted((row for name in index for row in found.get(name, [])), key=lambda row: APP_KIND in row)
        return subprocess.CompletedProcess(args, 1 if ordered else 0, "".join(row + "\n" for row in ordered), "")

    def scan(self, args: list, kwargs: dict, entries: dict) -> list[str] | None:
        """Тот же скрипт по временному индексу из одних `entries`; None — не проверил."""
        with tempfile.TemporaryDirectory(prefix="board-index-") as place:
            env = {**os.environ, "GIT_INDEX_FILE": str(Path(place) / "index")}
            lines = b"".join(os.fsencode(f"{meta}\t{name}") + b"\0" for name, meta in entries.items())
            if self.git(args[2], "update-index", "-z", "--index-info", input=lines, env=env) is None:
                return None
            done = self.real_run(args, **{**kwargs, "env": env})
        if done.returncode not in (0, 1) or UNCHECKED in done.stdout:
            return None
        return [row for row in done.stdout.splitlines() if row.startswith(FOUND)]


def _digest(parts: list) -> str:
    return hashlib.sha256("\0".join(parts).encode("utf-8", "surrogateescape")).hexdigest()[:32]


def _content(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return "нет"
