"""Отпечатки кода всех версий бумаг безопасности — из истории всех веток, одним проходом.

Печать хранит только sha256 файла, а отпечаток кода — внутри бумаги той версии. Версии
берутся из ВСЕХ веток, не из HEAD: помощник печатает бумагу в своей ветке, а очередь и
доска судят с HEAD = master.

Внутри run_cache_scope история читается один раз на корень, вне её — один раз на бумагу.
`use_store` даёт место на диске: следующий прогон дочитывает только новые коммиты, а
коммиты, которых больше нет ни в одной ветке, из ответа убирает.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path

PAPERS = ":(glob).tasks/*/безопасность.yaml"
SCHEMA = 1

_store: Path | None = None
_fresh = False
# Память одного прогона: корень → {бумага: {sha256: отпечаток}}. None — области нет.
_by_root: dict | None = None


def use_store(directory, fresh: bool = False) -> None:
    """Каталог памяти между прогонами; None — каждый прогон читает историю целиком.
    `fresh` — прошлое не читать, а записать заново."""
    global _store, _fresh
    _store, _fresh = Path(directory) if directory is not None else None, fresh


@contextlib.contextmanager
def run_cache_scope():
    global _by_root
    before, _by_root = _by_root, {}
    try:
        yield
    finally:
        _by_root = before


def fingerprints(root, paper: str) -> dict[str, str]:
    """{sha256 версии бумаги: её code_fingerprint}; git молчит — пусто."""
    if _by_root is None:
        return _versions(root, _commits(root, paper) or {}, {}).get(paper, {})
    key = str(root)
    if key not in _by_root:
        answer = _all_papers(root)
        if answer is None:
            return {}
        _by_root[key] = answer
    return _by_root[key].get(paper, {})


def write_json(target: Path, data) -> None:
    """Файл памяти целиком или никак: оборванный прогон оставляет прежний."""
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp = tempfile.mkstemp(dir=target.parent, prefix=".")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", errors="surrogateescape") as handle:
            handle.write(json.dumps(data, ensure_ascii=False))   # dump пишет питоном, в разы дольше
        os.replace(temp, target)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def read_json(target: Path) -> dict:
    try:
        data = json.loads(target.read_text(encoding="utf-8", errors="surrogateescape"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _git(root, *args, **kwargs) -> bytes | None:
    try:
        done = subprocess.run(["git", "-C", str(root), "-c", "core.quotepath=false", *args],
                              capture_output=True, timeout=600, **kwargs)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def _commits(root, pathspec: str, exclude=()) -> dict[str, list] | None:
    """{коммит любой ветки: [[бумага, blob], …]}, кроме достижимых из `exclude`.

    --full-history: упрощение истории прячет ветку, чей итог слияние не взяло."""
    out = _git(root, "log", "--all", "--ignore-missing", "--stdin", "--full-history", "-m", "--raw",
               "--no-abbrev", "--no-renames", "--format=%x1e%H", "--", pathspec,
               input="".join(f"^{sha}\n" for sha in exclude).encode())
    if out is None:
        return None
    found: dict[str, list] = {}
    for record in os.fsdecode(out).split("\x1e")[1:]:
        sha, *rows = record.split("\n")
        for row in rows:
            if row.startswith(":"):
                meta, _, name = row.partition("\t")
                found.setdefault(sha, []).append([name, meta.split()[3]])
    return found


def _versions(root, commits: dict, blobs: dict) -> dict[str, dict[str, str]]:
    """Бумага → её версии. `blobs` — прочитанные содержимые; дополняется на месте."""
    pairs = {(name, blob) for rows in commits.values() for name, blob in rows if blob.strip("0")}
    unread = sorted({blob for _, blob in pairs} - set(blobs))
    if unread:
        blobs.update(_read_blobs(root, unread))
    versions: dict[str, dict[str, str]] = {}
    for name, blob in pairs:
        if blobs.get(blob):
            digest, signed = blobs[blob]
            versions.setdefault(name, {})[digest] = signed
    return versions


def _read_blobs(root, names: list[str]) -> dict[str, list | None]:
    """blob → [sha256, отпечаток кода]; None — не бумага (не YAML-словарь)."""
    import yaml
    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    out = _git(root, "cat-file", "--batch", input="".join(f"{name}\n" for name in names).encode()) or b""
    found: dict[str, list | None] = {}
    at = 0
    while at < len(out):
        end = out.index(b"\n", at)
        head = out[at:end].decode().split()
        at = end + 1
        if head[-1] == "missing":
            continue
        text = out[at:at + int(head[2])]
        at += int(head[2]) + 1
        try:
            data = yaml.load(text, Loader=loader)
        except yaml.YAMLError:
            data = None
        found[head[0]] = ([hashlib.sha256(text).hexdigest(), str(data.get("code_fingerprint"))]
                          if isinstance(data, dict) else None)
    return found


def _all_papers(root) -> dict[str, dict[str, str]] | None:
    """Все бумаги корня; None — git молчит."""
    place = _store and _store / f"papers-{hashlib.sha256(str(root).encode()).hexdigest()[:16]}.json"
    kept = read_json(place) if place and not _fresh else {}
    if kept.get("schema") != SCHEMA:
        kept = {"schema": SCHEMA, "tips": [], "commits": {}, "blobs": {}}
    tips = _git(root, "rev-list", "--no-walk", "--all")
    if tips is None:
        return None
    before, now = kept["tips"], sorted(tips.decode().split())
    if now != before:
        fresh = _commits(root, PAPERS, exclude=before)
        if fresh is None:
            return None
        kept["commits"].update(fresh)
        if set(before) - set(now):
            # Ветку удалили или переписали: её версий бумаги живой git уже не назвал бы.
            alive = _git(root, "rev-list", "--all")
            if alive is None:
                return None
            reachable = set(alive.decode().split())
            kept["commits"] = {sha: rows for sha, rows in kept["commits"].items() if sha in reachable}
        kept["tips"] = now
    known = len(kept["blobs"])
    versions = _versions(root, kept["commits"], kept["blobs"])
    if place and (now != before or len(kept["blobs"]) != known):
        write_json(place, kept)
    return versions
