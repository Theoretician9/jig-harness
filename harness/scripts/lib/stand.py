"""Общий стенд тестов: обёртка git и счёт проверок «ок/ПЛОХО».

Каждый тест раньше заводил свой `def git(...)` и свой `check(...)`; различались они
только личностью автора, окружением и тем, возвращать ли вывод. Здесь это параметры.

Имя не test_*.py: так ворота проб (check-probe-mutations.py) судили бы библиотеку как пробу.

Подключение из теста (как у остальных помощников scripts/lib):
    sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
    from stand import git_with
    git = git_with(config=("user.name=t", "user.email=t@t"))
Самотест: python3 scripts/lib/stand.py --selftest
"""
from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
import tempfile
from pathlib import Path


class GitError(subprocess.CalledProcessError):
    """Отказ git: текст называет команду стенда и stderr git, а не полный список доводов -c/-C."""

    def __init__(self, done: subprocess.CompletedProcess, args: tuple) -> None:
        super().__init__(done.returncode, done.args, done.stdout, done.stderr)
        self.git_args = args

    def __str__(self) -> str:
        stderr = self.stderr if isinstance(self.stderr, str) else (self.stderr or b"").decode(errors="replace")
        return f"git {' '.join(self.git_args)}: {stderr.strip()}"


def git_run(repo, *args: str, config: tuple = (), env: dict | None = None, check: bool = True,
            timeout: float | None = None, input=None, text: bool = True) -> subprocess.CompletedProcess:
    """git в каталоге repo (None — в текущем). config — строки для `-c`; env дополняет окружение."""
    cmd = ["git"]
    for item in config:
        cmd += ["-c", item]
    if repo is not None:
        cmd += ["-C", str(repo)]
    cmd += args
    done = subprocess.run(cmd, capture_output=True, text=text, input=input, timeout=timeout,
                          env={**os.environ, **env} if env else None)
    if check and done.returncode != 0:
        raise GitError(done, args)
    return done


def git(repo, *args: str, strip: bool = True, **options) -> str:
    """Вывод git (по умолчанию без крайних пробелов); ненулевой код — исключение."""
    out = git_run(repo, *args, **options).stdout
    return out.strip() if strip else out


def git_with(*, strip: bool = True, **defaults):
    """git со своими настройками стенда: config, env, check, timeout, strip. Вызов может их переопределить."""
    def bound(repo, *args: str, **options) -> str:
        return git(repo, *args, **{"strip": strip, **defaults, **options})
    return bound


def git_run_with(**defaults):
    """git_run со своими настройками стенда: тесты, которым нужен код возврата и stderr, а не только вывод."""
    def bound(repo, *args: str, **options) -> subprocess.CompletedProcess:
        return git_run(repo, *args, **{**defaults, **options})
    return bound


class Judge:
    """Счёт проверок «имя, истина, подробность»: печатает «ок»/«ПЛОХО» и считает пути и провалы."""

    def __init__(self) -> None:
        self.paths = 0
        self.failures = 0

    def check(self, name: str, ok: bool, detail: str = "") -> None:
        self.paths += 1
        if ok:
            print(f"  ок    {name}")
        else:
            self.failures += 1
            print(f"  ПЛОХО {name}" + (f": {detail}" if detail else ""))


def selftest() -> int:
    judge = Judge()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        ident = git_with(config=("user.name=t", "user.email=t@t"))
        ident(root, "init", "-q", "-b", "main")
        (root / "a").write_text("x\n", encoding="utf-8")
        ident(root, "add", "a")
        ident(root, "commit", "-q", "-m", "m")
        judge.check("вывод без крайних пробелов", ident(root, "log", "-1", "--format=%an") == "t")
        judge.check("strip=False оставляет перевод строки", git(root, "rev-parse", "HEAD", strip=False).endswith("\n"))
        judge.check("автор из config", ident(root, "log", "-1", "--format=%ae") == "t@t")
        dated = git_with(config=("user.name=t", "user.email=t@t"), env={"GIT_COMMITTER_DATE": "@100 +0000"})
        dated(root, "commit", "-q", "--allow-empty", "-m", "d")
        judge.check("env попадает в git", dated(root, "log", "-1", "--format=%ct") == "100")
        try:
            git(root, "no-such-subcommand")
            raised = ""
        except subprocess.CalledProcessError as error:
            raised = str(error)
        judge.check("ненулевой код — исключение с доводами и stderr git",
                    raised.startswith("git no-such-subcommand: ") and "no-such-subcommand" in raised[24:], raised)
        judge.check("check=False отдаёт код", git_run(root, "no-such-subcommand", check=False).returncode != 0)
        proc = git_run_with(check=False)(root, "no-such-subcommand")
        judge.check("git_run_with отдаёт процесс", proc.returncode != 0 and bool(proc.stderr))
    broken = Judge()
    with contextlib.redirect_stdout(io.StringIO()) as sink:
        broken.check("x", False, "d")
    judge.check("Judge считает провал", (broken.paths, broken.failures) == (1, 1) and "ПЛОХО x: d" in sink.getvalue())
    print(f"итого: путей {judge.paths}, провалов {judge.failures}")
    return 0 if judge.failures == 0 else 1


if __name__ == "__main__":
    sys.exit(selftest() if sys.argv[1:] == ["--selftest"] else 2)
