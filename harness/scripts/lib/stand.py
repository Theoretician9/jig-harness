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
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import config


class GitError(subprocess.CalledProcessError, RuntimeError):
    """Отказ git: текст называет команду стенда и stderr git, а не полный список доводов -c/-C.

    RuntimeError — потому что личные git() тестов бросали его, и тесты ловят отказ стенда
    (`except RuntimeError`) как «нет такого объекта», а не как падение пробы."""

    def __init__(self, done: subprocess.CompletedProcess, args: tuple) -> None:
        super().__init__(done.returncode, done.args, done.stdout, done.stderr)
        self.git_args = args

    def __str__(self) -> str:
        stderr = self.stderr if isinstance(self.stderr, str) else (self.stderr or b"").decode(errors="replace")
        return f"git {' '.join(self.git_args)}: {stderr.strip()}"


def _text(raw: bytes, errors: str) -> str:
    """Байты git → текст, как text=True у subprocess: UTF-8 и переводы строк к \\n."""
    return raw.decode("utf-8", errors).replace("\r\n", "\n").replace("\r", "\n")


def git_run(repo, *args: str, config: tuple = (), env: dict | None = None, check: bool = True,
            timeout: float | None = None, input=None, text: bool = True, exe: str = "git",
            date: str | None = None, index=None, inherit_env: bool = True,
            errors: str = "strict") -> subprocess.CompletedProcess:
    """git в каталоге repo (None — в текущем). config — строки для `-c`.

    env дополняет окружение, а при inherit_env=False заменяет его целиком (стенд, которому
    чужие GIT_* и HOME зовущего ломают условие). date — дата автора и коммиттера; index —
    свой GIT_INDEX_FILE; exe — настоящий git, когда в PATH стенда подставная обёртка.
    input — str или bytes; text=True отдаёт str (errors — как декодировать), False — bytes."""
    cmd = [exe]
    for item in config:
        cmd += ["-c", item]
    if repo is not None:
        cmd += ["-C", str(repo)]
    cmd += args
    extra = dict(env or {})
    if date:
        extra.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    if index is not None:
        extra["GIT_INDEX_FILE"] = str(index)
    if not inherit_env:
        full_env = extra
    else:
        full_env = {**os.environ, **extra} if extra else None
    done = subprocess.run(cmd, capture_output=True, timeout=timeout, env=full_env,
                          input=input.encode("utf-8") if isinstance(input, str) else input)
    if text:
        done.stdout, done.stderr = _text(done.stdout, errors), _text(done.stderr, errors)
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


def utf8_locale() -> str:
    """UTF-8-локаль, которая есть на машине (как _stand_locale в probe_stand.sh); нет — отказ стенда.
    Без неё кириллица в `git grep -i` и в именах слепнет молча, и проба судит не то."""
    names = subprocess.run(["locale", "-a"], capture_output=True, text=True).stdout.split()
    preferred = sorted(n for n in names if n.lower().replace("-", "") in ("c.utf8", "en_us.utf8"))
    found = preferred or [n for n in names if n.lower().replace("-", "").endswith(".utf8")]
    if not found:
        raise RuntimeError("стенд: на машине нет UTF-8-локали (locale -a)")
    return found[0]


def with_imports(root, files) -> list:
    """files и всё, что они импортируют из дерева root: пути от root. Стенд, который кладёт файлы
    поимённо своим списком, падал на первом новом импорте положенного файла."""
    from stand_copies import imported_names  # нужен одним стендам с копиями
    root, found = Path(root), list(files)
    for name in found:                      # список растёт по ходу обхода
        source = root / name
        for module in imported_names(source.read_text(encoding="utf-8"), ".py") if source.suffix == ".py" else ():
            folders = (Path(name).parent, Path("scripts/lib"), Path("scripts"))
            near = next((str(folder / module) for folder in folders if (root / folder / module).is_file()), None)
            if near and near not in found:
                found.append(near)
    return found


def host_isolated_env(base: dict | None = None) -> dict:
    """Окружение без машины — python-двойник git- и локальной части stand_init: глобальный и
    системный конфиг git сняты (цвет, patternType, quotepath машины меняют вывод git grep),
    автор — стенда, локаль — проверенная UTF-8. base — исходное окружение (по умолчанию своё)."""
    return {**(os.environ if base is None else base),
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "LC_ALL": utf8_locale(),
            "GIT_AUTHOR_NAME": "проба", "GIT_AUTHOR_EMAIL": "proba@stend",
            "GIT_COMMITTER_NAME": "проба", "GIT_COMMITTER_EMAIL": "proba@stend"}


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


def quiet_passport(yard: Path) -> Path:
    """Паспорт машины, но журналы — в yard/log: сбои судимого сторожа сводка не сочтёт сбоями живого.

    Каталог yard — только для хозяина: в паспорте места секретов."""
    source = Path(config.путь_install_conf())
    text = source.read_text(encoding="utf-8") if source.is_file() else ""
    passport = yard / "install.conf"
    passport.write_text(f'{text}\nLOG_DIR="{yard / "log"}"\n', encoding="utf-8")
    return passport


def wait_until(condition, limit: float, step: float = 0.05, what: str = ""):
    """Значение condition(), как только оно истинно; не наступило за limit секунд — TimeoutError
    с текстом условия. Порядок в пробах задаёт событие (заявка легла, строка в журнале), а не
    пауза: пауза под нагрузкой машины не закрывает гонку старта процессов, событие — закрывает."""
    deadline = time.monotonic() + limit
    while True:
        value = condition()
        if value:
            return value
        if time.monotonic() >= deadline:
            raise TimeoutError(f"не дождались за {limit:g} с: {what or getattr(condition, '__name__', condition)}")
        time.sleep(step)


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
        try:
            git(root, "no-such-subcommand")
            runtime = False
        except RuntimeError:
            runtime = True
        judge.check("отказ git ловится и как RuntimeError", runtime)
        dated = git_with(config=("user.name=t", "user.email=t@t"))
        dated(root, "commit", "-q", "--allow-empty", "-m", "d2", date="@200 +0000")
        judge.check("date= ставит дату коммиттера и автора",
                    dated(root, "log", "-1", "--format=%ct %at") == "200 200")
        blob = git(root, "hash-object", "-w", "--stdin", input=b"\xff\r\n")
        judge.check("bytes на вход, text=False — bytes на выход",
                    git(root, "cat-file", "blob", blob, text=False) == b"\xff")
        judge.check("errors=surrogateescape не падает на не-UTF-8",
                    git(root, "cat-file", "blob", blob, errors="surrogateescape") == "\udcff")
        judge.check("str на вход кодируется", git(root, "hash-object", "--stdin", input="x\n")
                    == git(root, "hash-object", "a"))
        index = root / "own-index"
        git(root, "read-tree", "HEAD", index=index)
        judge.check("index= — свой GIT_INDEX_FILE", index.is_file()
                    and git(root, "ls-files", index=index) == "a")
        own_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(root)}
        os.environ["GIT_AUTHOR_NAME"] = "caller"
        try:
            inherited = ident(root, "var", "GIT_AUTHOR_IDENT", env=own_env)
            pure = ident(root, "var", "GIT_AUTHOR_IDENT", env=own_env, inherit_env=False)
        finally:
            del os.environ["GIT_AUTHOR_NAME"]
        judge.check("inherit_env=False не берёт окружение зовущего",
                    inherited.startswith("caller ") and pure.startswith("t <t@t>"), f"{inherited} | {pure}")
        judge.check("exe= зовёт заданный исполнимый файл",
                    git(root, "--version", exe=shutil.which("git")).startswith("git version"))
        hung = root / "hung-git"
        hung.write_text("#!/bin/sh\nexec sleep 5\n", encoding="utf-8")
        hung.chmod(0o755)
        try:
            git_with(timeout=0.3)(root, "status", exe=str(hung))
            stopped = False
        except subprocess.TimeoutExpired:
            stopped = True
        judge.check("timeout= обрывает зависший git", stopped)
        (root / ".gitconfig").write_text("[color]\n\tui = always\n[grep]\n\tlineNumber = true\n", encoding="utf-8")
        host = {**os.environ, "HOME": str(root), "LC_ALL": "C"}
        machine = git(root, "grep", "x", "HEAD", env=host)
        isolated_env = host_isolated_env(host)
        isolated = git(root, "grep", "x", "HEAD", env=isolated_env)
        judge.check("host_isolated_env: конфиг git машины не читается, локаль — UTF-8",
                    "\x1b[" in machine and isolated == "HEAD:a:x"
                    and isolated_env["LC_ALL"].lower().replace("-", "").endswith(".utf8"),
                    f"{machine!r} | {isolated!r} | {isolated_env['LC_ALL']}")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name, text in {"scripts/gate.py": "import os\nfrom deep import x\n", "scripts/data.yaml": "import far\n",
                           "scripts/lib/deep.py": "def x():\n    import far, gate\n", "scripts/lib/far.py": "",
                           "scripts/lib/other.py": ""}.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text, encoding="utf-8")
        laid = with_imports(root, ("scripts/gate.py", "scripts/data.yaml"))
        judge.check("with_imports: импорт импорта едет в стенд, посторонний файл — нет", sorted(laid) == [
            "scripts/data.yaml", "scripts/gate.py", "scripts/lib/deep.py", "scripts/lib/far.py"], str(laid))
    broken = Judge()
    with contextlib.redirect_stdout(io.StringIO()) as sink:
        broken.check("x", False, "d")
    judge.check("Judge считает провал", (broken.paths, broken.failures) == (1, 1) and "ПЛОХО x: d" in sink.getvalue())
    ready_at = time.monotonic() + 0.3
    judge.check("wait_until отдаёт значение, когда условие наступило",
                wait_until(lambda: time.monotonic() >= ready_at and "есть", 5) == "есть")
    started = time.monotonic()
    try:
        wait_until(lambda: False, 1, what="событие, которого нет")
        raised = ""
    except TimeoutError as error:
        raised = str(error)
    took = time.monotonic() - started
    judge.check("wait_until: условие не наступило — исключение с текстом условия за предел ±1 с, а не висение",
                "событие, которого нет" in raised and 1 <= took <= 2, f"{took:.2f} с: {raised!r}")
    print(f"итого: путей {judge.paths}, провалов {judge.failures}")
    return 0 if judge.failures == 0 else 1


if __name__ == "__main__":
    sys.exit(selftest() if sys.argv[1:] == ["--selftest"] else 2)
