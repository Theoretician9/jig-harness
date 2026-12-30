#!/usr/bin/env python3
"""typical-sandbox.py — тело коробки runner для вида «типовая»: ссылки прогона → деревья → судья типовой копии.

Ступень задания вида «пробы» зовёт его как есть (`python3 scripts/typical-sandbox.py`). Клиент (remote-run.py
типовая) положил в project.git коммит-носитель refs/runs/<id>/база: его ссылки.json называет версии —
старое, копии, сборка/head (снимок файлов сборки), сборка/tags/*, сборка/remotes/*. Здесь они становятся тем, чего ждёт scripts/check-typical-copy.py: каталог старого
выпуска, каталог выжимки копий и git сборки с метками и публичной веткой под родными именами.
Код судьи — код тела: ступень runner перенесёт его в итог. Продукт-игрушку судит publish.sh на своей
машине: docker в коробке нет, и здешний суд молча пропустил бы выкат.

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


def extract_tree(ref: str, dest: Path) -> None:
    dest.mkdir()
    archive = git("--git-dir", str(REPO), "archive", ref, binary=True).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(dest, filter="data")


def clone_build(versions: dict[str, str], dest: Path) -> None:
    """Git сборки: объекты — из общего project.git (alternates), ссылки возвращены под родные имена."""
    git("init", "-q", "-b", "master", str(dest))
    (dest / ".git" / "objects" / "info" / "alternates").write_text(f"{REPO}/objects\n", encoding="utf-8")
    for name, sha in versions.items():
        if name.startswith("сборка/"):
            ref = name.removeprefix("сборка/")
            git("update-ref", "refs/heads/master" if ref == "head" else f"refs/{ref}", sha, cwd=dest)
    git("reset", "-q", "--hard", "master", cwd=dest)


def judged_tree(build: Path) -> str:
    """Дерево git из файлов, которые получит судья: клиент сверит его с файлами своей сборки."""
    git("add", "-A", cwd=build)
    return git("write-tree", cwd=build).stdout.strip()


def main() -> int:
    run = json.loads(JOB.read_text(encoding="utf-8"))["id"]
    versions = json.loads(git("--git-dir", str(REPO), "show", f"refs/runs/{run}/база:ссылки.json").stdout)
    work = Path(tempfile.mkdtemp(prefix="typical-sandbox-"))
    old, new, copies = work / "старое", work / "новое", work / "копии"
    extract_tree(versions["старое"], old)
    clone_build(versions, new)
    print(f"типовая копия: судится дерево {judged_tree(new)}", flush=True)
    argv = [sys.executable, str(JUDGE), "--старое", str(old), "--новое", str(new), "--игрушка", "нет"]
    if "копии" in versions:
        extract_tree(versions["копии"], copies)
        argv += ["--копии", str(copies)]
    return subprocess.run(argv).returncode


NOT_JUDGED = 3  # вне кодов судьи: клиент назовёт итог неполным, и судить будут на своей машине


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (subprocess.CalledProcessError, OSError, KeyError, ValueError) as trouble:
        # Код 1 трассировки прочли бы «новой красной», и поезд встал бы на чужой беде.
        print(f"типовая копия: тело коробки не дошло до судьи — {trouble}", file=sys.stderr)
        sys.exit(NOT_JUDGED)
