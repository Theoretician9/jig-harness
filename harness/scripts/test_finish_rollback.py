#!/usr/bin/env python3
"""Проба двери scripts/finish-rollback.py: возвращённый откат ложится в историю, прочее не тронуто.

Стенд на случай — свой каталог: проект git с настоящей обёрткой git-commit-locked.sh, опись и
журналы раскладки, как их пишет дверь укладки. Хук стенда — настоящий суд layout_journal.py
«--коммит-отката»: коммит мимо подтверждения отката хук отвергает. Дверь зовётся процессом.

Какая поломка оставит пробу зелёной: красный гейт полного pre-commit на коммите отката — его
судит test_pre_commit_snapshot.sh, случаи 12б и 12в.
Дверь мутации: FINISH_ROLLBACK_UNDER_TEST — путь к судимой копии (модули берутся из дерева пробы).

    python3 scripts/test_finish_rollback.py      # 0 — неудач нет
"""
import fcntl
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE / "lib")]
import update  # noqa: E402
from selftest_cases import Cases  # noqa: E402
from stand import git_run_with, host_isolated_env  # noqa: E402

DOOR = Path(os.environ.get("FINISH_ROLLBACK_UNDER_TEST") or HERE / "finish-rollback.py")
STAMP = "20261225-081624-7"
LATER = "20261225-091624-8"
BEFORE = {"scripts/a.sh": "a v1\n", "scripts/old.sh": "old v1\n", "harness/b.txt": "b v1\n"}
AFTER = {"scripts/a.sh": "a v2\n", "scripts/new.sh": "new v2\n", "harness/b.txt": "b v2\n"}
RETURNED = sorted({*BEFORE, *AFTER})
OWN = "scripts/own-probe.sh"        # свой файл копии: откат его вернул, в истории его не было
FOREIGN = "dev-map.yaml"            # живая правка смены
SUBJECT = "Откат укладки bbbbbbb → aaaaaaa"

ENV = {k: v for k, v in host_isolated_env().items()
       if not k.startswith(("GIT_DIR", "GIT_INDEX", "GIT_WORK", "GIT_OBJECT", "GIT_COMMON", "HARNESS_"))
       and k not in ("PROJECT_DIR", "PROJECT_NAME", "BACKUP_DIR", "STATE_DIR", "LOG_DIR")}
git = git_run_with(check=False, timeout=60, env=ENV, inherit_env=False, config=("core.quotepath=false",))
cases = Cases()
check = cases.check


def blob(text: str) -> str:
    data = text.encode("utf-8")
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def lay(project: Path, files: dict, gone=()) -> None:
    for rel, text in files.items():
        (project / rel).parent.mkdir(parents=True, exist_ok=True)
        (project / rel).write_text(text, encoding="utf-8")
    for rel in gone:
        (project / rel).unlink(missing_ok=True)


def journal(archive: Path, mode: str, actions: list, total: bool = True) -> None:
    archive.mkdir(parents=True, exist_ok=True)
    lines = [f"# прогон 7 {mode} план={len(actions)} перекрыть=0"]
    for kind, was, now, rel in actions:
        lines += [f"{kind}\t{was}\t{now}\t{rel}", f"готово\t-\t-\t{rel}"]
    lines += [f"итог\t-\t-\t{len(actions)}"] if total else []
    (archive / "journal.tsv").write_text("\n".join(lines) + "\n", encoding="utf-8")


class Stand:
    """Копия после автоотката: в HEAD новая укладка, на диске и в описи прежняя версия."""

    def __init__(self, layout_committed: bool = True, layout_date: str | None = None) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="proba-finish-rollback-"))
        self.project, self.logs = self.root / "проект", self.root / "журналы"
        self.archives = self.root / "копии" / "раскладка"
        self.conf, self.hook_log = self.root / "harness.conf", self.root / "хук.log"
        (self.logs / "locks").mkdir(parents=True)
        self.conf.write_text(f'BACKUP_DIR="{self.root / "копии"}"\nСВОЙ_КЛЮЧ="владельца"\n', encoding="utf-8")
        (self.root / "install.conf").write_text(
            f'PROJECT_NAME="стенд"\nPROJECT_DIR="{self.project}"\nLOG_DIR="{self.logs}"\n', encoding="utf-8")
        lay(self.project, {**BEFORE, FOREIGN: "задачи: []\n"})
        shutil.copy2(HERE / "git-commit-locked.sh", self.project / "scripts" / "git-commit-locked.sh")
        git(self.project, "init", "-q", ".")
        (self.project / ".git/info/exclude").write_text("/.layout-manifest\n", encoding="utf-8")
        self.commit("начало")
        lay(self.project, AFTER, gone=["scripts/old.sh"])
        if layout_committed:
            self.commit("Укладка харнеса aaaaaaa → bbbbbbb", date=layout_date)
        lay(self.project, {**BEFORE, OWN: "своё\n", FOREIGN: "задачи: [живая]\n"}, gone=["scripts/new.sh"])
        body = {**BEFORE, OWN: "своё\n"}
        (self.project / ".layout-manifest").write_text(
            "# layout-manifest 2\n# пакет " + "c" * 40 + "\n"
            + "".join(f"{blob(text)}\tharness\t{rel}\n" for rel, text in sorted(body.items()))
            + "# оставлено\n", encoding="utf-8")
        self.rollback = self.archives / f"стенд-{STAMP}-откат"
        journal(self.archives / f"стенд-{STAMP}", "обновление", [("снят", blob("своё\n"), "-", OWN)])
        self.write_rollback()
        hook = self.project / ".git/hooks/pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(f'#!/bin/bash\necho "${{HARNESS_LAYOUT_ROLLBACK:-}}" >> "{self.hook_log}"\n'
                        f'exec python3 "{HERE / "lib" / "layout_journal.py"}" --коммит-отката '
                        '"${HARNESS_LAYOUT_ROLLBACK:-}" >&2\n', encoding="utf-8")
        hook.chmod(0o755)
        self.start = self.head()

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def write_rollback(self, total: bool = True) -> None:
        journal(self.rollback, "откат", [
            ("перекрыт", blob(AFTER["scripts/a.sh"]), blob(BEFORE["scripts/a.sh"]), "scripts/a.sh"),
            ("перекрыт", blob(AFTER["harness/b.txt"]), blob(BEFORE["harness/b.txt"]), "harness/b.txt"),
            ("положен-новый", "-", blob(BEFORE["scripts/old.sh"]), "scripts/old.sh"),
            ("положен-новый", "-", blob("своё\n"), OWN),
            ("снят", blob(AFTER["scripts/new.sh"]), "-", "scripts/new.sh")], total)

    def commit(self, subject: str, *paths: str, date: str | None = None) -> None:
        git(self.project, "add", "-A", "--", *(paths or ["."]))
        done = git(self.project, "commit", "-q", "--no-verify", "-m", subject, *(("--", *paths) if paths else ()),
                   date=date)
        if done.returncode != 0:
            raise RuntimeError(f"стенд: коммит «{subject}» не лёг: {done.stderr}")

    def head(self) -> str:
        return git(self.project, "rev-parse", "HEAD").stdout.strip()

    def in_head(self) -> list:
        return sorted(git(self.project, "show", "--name-only", "--no-renames", "--format=", "HEAD").stdout.split())

    def dirty(self) -> list:
        listed = git(self.project, "status", "--porcelain", "--untracked-files=all").stdout
        return sorted(line[3:] for line in listed.splitlines())

    def bytes_outside_git(self) -> dict:
        """Всё, чего дверь писать не вправе: рабочее дерево, настройки, архивы."""
        return {str(path.relative_to(self.root)): path.read_bytes() for path in sorted(self.root.rglob("*"))
                if path.is_file() and ".git" not in path.parts and self.logs not in path.parents
                and path != self.hook_log}

    def door(self) -> tuple:
        env = {**ENV, "HARNESS_HOME": str(self.root), "HARNESS_INSTALL_CONF": str(self.root / "install.conf"),
               "HARNESS_CONF": str(self.conf), "LOG_DIR": str(self.logs), "HARNESS_SELFTEST": "1",
               "HARNESS_TG_SEND": "", "HARNESS_COMMIT_LOCK_WAIT": "30", "PYTHONDONTWRITEBYTECODE": "1",
               "PYTHONPATH": f"{HERE}{os.pathsep}{HERE / 'lib'}"}
        done = subprocess.run([sys.executable, str(DOOR)], env=env, cwd=self.project,
                              capture_output=True, text=True, timeout=120)
        return done.returncode, (done.stdout + done.stderr).strip()


def refused(name: str, stand: Stand, words: str) -> None:
    code, said = stand.door()
    check(f"{name}: отказ, HEAD прежний, причина названа", (1, stand.start, True),
          (code, stand.head(), words in said))


def finished_cases() -> None:
    with Stand() as s:
        check("стенд: пути отката расходятся с HEAD", sorted([*RETURNED, OWN, FOREIGN]), s.dirty())
        before = s.bytes_outside_git()
        code, said = s.door()
        check("откат докоммичен, код 0", (0, True), (code, "докоммичен" in said))
        check("в коммите ровно пути укладки, вернувшиеся откатом", RETURNED, s.in_head())
        check("тема коммита — как у обновления", SUBJECT, git(s.project, "log", "-1", "--format=%s").stdout.strip())
        check("родитель — коммит укладки: история не переписана", s.start,
              git(s.project, "rev-parse", "HEAD^").stdout.strip())
        check("правка смены и свой файл копии не взяты", sorted([FOREIGN, OWN]), s.dirty())
        check("файлы, настройки и архивы побайтно те же", True, before == s.bytes_outside_git())
        check("хук звался и видел архив отката", [str(s.rollback)], s.hook_log.read_text(encoding="utf-8").split("\n")[:-1])
        done = s.head()
        code, said = s.door()
        check("повтор: докоммичивать нечего, код 0, коммита нет", (0, done, True),
              (code, s.head(), "докоммичивать нечего" in said))
    with Stand() as s:
        s.commit("руками часть", "scripts/a.sh")
        code, _ = s.door()
        check("после частичного коммита руками ложится остаток", (0, sorted(set(RETURNED) - {"scripts/a.sh"})),
              (code, s.in_head()))
    with Stand(layout_committed=False) as s:
        code, said = s.door()
        check("коммита укладки не было — HEAD не тронут, код 0", (0, s.start, True),
              (code, s.head(), "докоммичивать нечего" in said))
    with Stand(layout_date="2026-12-20T10:00:00+00:00") as s:
        code, _ = s.door()
        check("укладка в истории старше архива — это прошлое обновление, HEAD не тронут", (0, s.start), (code, s.head()))


def refusal_cases() -> None:
    with Stand() as s:
        lay(s.project, {"scripts/new.sh": "свой после отката\n"})
        code, said = s.door()
        check("снятое откатом и созданное заново не взято, названо, код 1", (1, False, True, "свой после отката\n"),
              (code, "scripts/new.sh" in s.in_head(), "scripts/new.sh" in said,
               (s.project / "scripts/new.sh").read_text(encoding="utf-8")))
    with Stand() as s:
        lay(s.project, {"harness/b.txt": "правка после отката\n"})
        code, said = s.door()
        check("правленное после отката не взято, названо, код 1", (1, False, True),
              (code, "harness/b.txt" in s.in_head(), "harness/b.txt" in said))
    with Stand() as s, open(s.logs / "locks" / "update.lock", "a+", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        refused("идёт постановка", s, "идёт постановка")
    with Stand() as s:
        s.write_rollback(total=False)
        refused("откат оборван", s, "не доведён")
    with Stand() as s:
        journal(s.archives / f"стенд-{LATER}", "обновление", [])
        refused("после отката была новая раскладка", s, "не откат")
    with Stand() as s:
        # Нечитаемая запись оборванной постановки — тоже оборванная.
        (s.archives / f"стенд-{STAMP}{update.UNFINISHED_SUFFIX}").write_text("{", encoding="utf-8")
        refused("постановка оборвана", s, "оборвана")
    with Stand() as s:
        shutil.rmtree(s.archives)
        refused("архивов нет", s, "архивов раскладки")
    with Stand() as s:
        (s.project / ".git/hooks/pre-commit").write_text("#!/bin/bash\necho гейт-стенда >&2\nexit 1\n", encoding="utf-8")
        refused("хук отказал", s, "гейт-стенда")
        check("хук отказал: в индексе не осталось заготовок", "",
              git(s.project, "diff", "--cached", "--name-only").stdout)


def main() -> int:
    finished_cases()
    refusal_cases()
    print(f"докоммит отката: путей {cases.paths}, неудач {cases.failures}")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
