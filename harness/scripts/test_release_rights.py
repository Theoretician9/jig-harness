#!/usr/bin/env python3
"""Проба замка 6д: выпуск, меняющий службу systemd, sudoers или права root, краснеет с именем файла.

Судится release_rights.py на своём репозитории и сам замок lock_release_rights из publish_seals.sh:
ключ RELEASE_DIR выключен — замок молчит, включён — отказ доходит до публикации.

    python3 scripts/test_release_rights.py      # 0 — неудач нет, 1 — есть
"""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from stand import git_with  # noqa: E402

JUDGE = HERE / "lib" / "release_rights.py"
DATA = "harness/config/release-rights.yaml"
UNIT, SUDOERS, SETUP = "harness/panel/panel.service.in", "harness/panel/sudoers-panel.in", "USTANOVIT.sh"
FILES = {
    UNIT: "[Unit]\nDescription=x\n[Service]\nExecStart=/bin/true\n",
    SUDOERS: "agent ALL=(root) NOPASSWD: /bin/true\n",
    SETUP: ("#!/bin/bash\necho начало\ncat > /etc/systemd/system/agent.service <<EOF\n[Service]\nUser=agent\nEOF\n"
            "install -o root -m 755 a /usr/local/sbin/a\necho конец\n"),
    "harness/scripts/plain.sh": "echo обычный\n",
    "harness/scripts/test_unit.sh": "cat > /etc/systemd/system/t.service <<EOF\n[Service]\nUser=a\nEOF\n",
}
LOCK = r"""
SCRIPTS_REAL="$1"; RELEASE_DIR="$3"
. "$1/lib/publish_seals.sh"
say() { printf '%s\n' "$*"; }
release_commit() { [ -n "$PREVIOUS" ] && printf '%s\n' "$PREVIOUS"; }
lock_release_rights "$2"
"""
failed = 0
git = git_with(config=("user.name=stand", "user.email=stand@example.invalid"),
               env={"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})


def case(name: str, expected, got) -> None:
    global failed
    good = expected == got
    failed += not good
    print(f"  ок    {name}" if good else f"  ПЛОХО {name}: ждали {expected!r}, вышло {got!r}")


class Build:
    """Сборка с прошлым выпуском; каждая правка судится от него."""

    def __init__(self, root: Path) -> None:
        self.root = root
        for rel, text in FILES.items():
            self.write(rel, text)
        git(root, "init", "-q", "-b", "master")
        self.stage()
        git(root, "commit", "-q", "-m", "прошлый")
        self.previous = git(root, "rev-parse", "HEAD")

    def write(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def stage(self) -> str:
        git(self.root, "add", "-A")
        return git(self.root, "write-tree")

    def judge(self, changes: dict) -> tuple:
        """(код, вывод) выпуска, где файлы changes изменены; None — файл снят."""
        for rel, text in FILES.items():
            self.write(rel, text)
        for extra in set(git(self.root, "ls-files").splitlines()) - set(FILES):
            (self.root / extra).unlink()
        for rel, text in changes.items():
            if text is None:
                (self.root / rel).unlink()
            else:
                self.write(rel, text)
        done = subprocess.run([sys.executable, str(JUDGE), str(self.root), self.previous, self.stage()],
                              capture_output=True, text=True)
        return done.returncode, done.stdout + done.stderr

    def lock(self, key: str, previous: str) -> tuple:
        done = subprocess.run(["bash", "-c", LOCK, "lock", str(HERE), str(self.root), key],
                              capture_output=True, text=True, env={**os.environ, "PREVIOUS": previous})
        return done.returncode, done.stdout.strip()


def judge_cases(build: Build) -> None:
    code, words = build.judge({})
    case("прав никто не менял", (0, "служб и прав выпуск не меняет"), (code, words.strip()))
    quiet = {
        "обычный сценарий": {"harness/scripts/plain.sh": "echo другой\n"},
        "установщик, но не права": {SETUP: FILES[SETUP].replace("echo начало", "echo старт")},
        "пояснение в службе": {UNIT: "# почему так\n" + FILES[UNIT]},
        "служба из пробы": {"harness/scripts/test_unit.sh": FILES["harness/scripts/test_unit.sh"].replace("=a", "=b")},
    }
    for name, changes in quiet.items():
        case(f"{name} — выпуск идёт", 0, build.judge(changes)[0])
    loud = {
        "файл службы": (UNIT, FILES[UNIT].replace("/bin/true", "/bin/false")),
        "sudoers": (SUDOERS, FILES[SUDOERS].replace("/bin/true", "ALL")),
        "служба внутри установщика": (SETUP, FILES[SETUP].replace("User=agent", "User=root")),
        "файл root": (SETUP, FILES[SETUP].replace("-m 755", "-m 4755")),
        "снятая служба": (UNIT, None),
        "новый таймер": ("harness/panel/new.timer", "[Timer]\nOnCalendar=daily\n"),
    }
    for name, (path, text) in loud.items():
        code, words = build.judge({path: text})
        case(f"{name} — отказ с именем файла", (1, f"ОТКАЗ: выпуск меняет службы или права: {path}"),
             (code, words.splitlines()[0]))


def door_cases(build: Build) -> None:
    changed = {UNIT: FILES[UNIT].replace("/bin/true", "/bin/false")}
    mark = re.search(r"отпечаток: (\w{64})", build.judge(changed)[1])[1]
    row = "записано:\n  - {файл: " + UNIT + ", отпечаток: " + mark + ", как_доедет: %s}\n"
    case("записанная правка идёт", 0, build.judge({**changed, DATA: row % "root-акт хозяина"})[0])
    case("запись без «как доедет» не годна", 1, build.judge({**changed, DATA: row % "''"})[0])
    case("запись открывает одно содержание", 1, build.judge(
        {UNIT: FILES[UNIT].replace("/bin/true", "/bin/sh"), DATA: row % "root-акт хозяина"})[0])
    case("кривой файл записей — отказ", 1, build.judge({**changed, DATA: "записано: [\n"})[0])


def lock_cases(build: Build) -> None:
    build.judge({UNIT: FILES[UNIT].replace("/bin/true", "/bin/false")})
    case("ключ выключен — замок молчит", (0, ""), build.lock("0", build.previous))
    code, words = build.lock("1", build.previous)
    case("ключ включён — публикация остановлена", (1, True), (code, UNIT in words))
    case("прошлого выпуска нет — сравнивать не с чем", (0, True),
         (lambda done: (done[0], "прошлого выпуска нет" in done[1]))(build.lock("1", "")))


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="release-rights-") as scratch:
        build = Build(Path(scratch))
        judge_cases(build)
        door_cases(build)
        lock_cases(build)
    print(f"неудач {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
