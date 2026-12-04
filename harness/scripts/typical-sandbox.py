#!/usr/bin/env python3
"""typical-sandbox.py — тело коробки runner для вида «типовая»: ссылки прогона → деревья → судья типовой копии.

Ступень задания вида «пробы» зовёт его как есть (`python3 scripts/typical-sandbox.py`). Клиент (remote-run.py
типовая) положил в project.git ссылки refs/runs/<id>/…: старое, копии, сборка/head, сборка/tags/*,
сборка/remotes/*. Здесь они становятся тем, чего ждёт scripts/check-typical-copy.py: каталог старого
выпуска, каталог выжимки копий и git сборки с метками и публичной веткой под родными именами.
Код судьи — код тела: ступень runner перенесёт его в итог.

Двери (для стенда): TYPICAL_SANDBOX_JOB — файл задания, TYPICAL_SANDBOX_REPO — project.git,
TYPICAL_SANDBOX_JUDGE — судья.
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
JOB = Path(os.environ.get("TYPICAL_SANDBOX_JOB") or "/etc/harness/задание.json")
REPO = Path(os.environ.get("TYPICAL_SANDBOX_REPO") or "/srv/runner/repo/project.git")
JUDGE = Path(os.environ.get("TYPICAL_SANDBOX_JUDGE") or HERE / "check-typical-copy.py")

# Репозиторий принадлежит runner, читает его пользователь коробки: без этого git отказал бы «dubious ownership».
GIT_ENV = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_COUNT": "1",
           "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": "*"}


def git(*args: str, cwd: Path | None = None, binary: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, env=GIT_ENV, capture_output=True, check=True, text=not binary)


def has_ref(ref: str) -> bool:
    return subprocess.run(["git", "--git-dir", str(REPO), "rev-parse", "-q", "--verify", ref],
                          env=GIT_ENV, capture_output=True).returncode == 0


def extract_tree(ref: str, dest: Path) -> None:
    dest.mkdir()
    archive = git("--git-dir", str(REPO), "archive", ref, binary=True).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(dest, filter="data")


def clone_build(run: str, dest: Path) -> None:
    """Git сборки: объекты — из общего project.git (alternates), ссылки возвращены под родные имена."""
    git("init", "-q", "-b", "master", str(dest))
    (dest / ".git" / "objects" / "info" / "alternates").write_text(f"{REPO}/objects\n", encoding="utf-8")
    prefix = f"refs/runs/{run}/сборка"
    git("fetch", "-q", "--no-tags", "--update-head-ok", str(REPO), f"{prefix}/head:refs/heads/master",
        f"+{prefix}/tags/*:refs/tags/*", f"+{prefix}/remotes/*:refs/remotes/*", cwd=dest)
    git("checkout", "-q", "master", cwd=dest)


def main() -> int:
    run = json.loads(JOB.read_text(encoding="utf-8"))["id"]
    work = Path(tempfile.mkdtemp(prefix="typical-sandbox-"))
    old, new, copies = work / "старое", work / "новое", work / "копии"
    extract_tree(f"refs/runs/{run}/старое", old)
    clone_build(run, new)
    argv = [sys.executable, str(JUDGE), "--старое", str(old), "--новое", str(new)]
    if has_ref(f"refs/runs/{run}/копии"):
        extract_tree(f"refs/runs/{run}/копии", copies)
        argv += ["--копии", str(copies)]
    return subprocess.run(argv).returncode


if __name__ == "__main__":
    sys.exit(main())
