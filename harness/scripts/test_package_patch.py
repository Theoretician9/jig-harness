#!/usr/bin/env python3
"""Проба двери заплат пакета (scripts/package-patch.py) на своём стенде: проект, пакет, каталог журналов.

Случаи: заплата 26.12 (второе место текста мутации) отвергнута, с веткой — только --сухо; файл с парой,
сломанный, сменившийся, правленый — отказ, пакет цел; оборванная укладка докладывается; замок очереди берётся
в первый же промежуток и держится до конца укладки, замок хода не мешает; пакет, сдвинувшийся за ожидание,
судится заново. Дверь мутаций: PACKAGE_PATCH_UNDER_TEST (копия рядом с lib/).
Итог: «итог: N проверок, плохо M», код 0/1.
"""
from __future__ import annotations

import fcntl
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from stand import git  # noqa: E402

DOOR = Path(os.environ.get("PACKAGE_PATCH_UNDER_TEST") or HERE / "package-patch.py")
INSTALLER = "USTANOVIT.sh"
BASE = "#!/usr/bin/env bash\nwrite one <<'EOF'\nx\nEOF\necho end\n"
SECOND = BASE.replace("echo end\n", "write two <<'EOF'\ny\nEOF\necho end\n")
HARMLESS = BASE.replace("echo end\n", "echo more\necho end\n")
LOOSE, EXACT = "s@<<'EOF'$@<<EOF@", "s@one <<'EOF'$@one <<EOF@"
RUN_CAP_SEC = 120
LAYOUT = "harness/razlozhit-harnes.sh"
QUEUE_LOCK, DAY_LOCK = "merge-queue.lock", "release-train-day.lock"
checked = failed = 0


def check(name: str, want, got) -> None:
    global checked, failed
    checked += 1
    failed += want != got
    print(f"  ок    {name}" if want == got else f"  ПЛОХО {name}: ждали {want!r}, получили {got!r}")


def commit(repo: Path, files: dict, message: str = "правка") -> str:
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def table(text: str, files: str = "${STARTER_DIR}/" + INSTALLER) -> dict:
    return {"harness/config/probe-mutations.yaml":
            f"пробы:\n  scripts/test_installer.sh:\n    механизм: {files}\n    мутация:\n    - \"{text}\"\n"
            "    мутация_случай:\n    - 'подстановка в файле'\n"}


def invariant(text: str) -> dict:
    return {"harness/config/invariants.yaml":
            "инварианты:\n- id: И-9\n  мутация_файл: ${STARTER_DIR}/" + INSTALLER
            + f'\n  мутация: "{text}"\n  мутация_случай: подстановка по инварианту\n'}


class Stand:
    def __init__(self, root: Path, name: str, mutation: str = LOOSE):
        self.yard, self.log = root / name, root / name / "log"
        self.proj, self.pkg = self.yard / "proj", self.yard / "pkg"
        for folder in (self.log, self.proj / "scripts", self.pkg):
            folder.mkdir(parents=True)
        for repo in (self.proj, self.pkg):
            git(repo, "init", "-q", "-b", "master")
            git(repo, "config", "user.name", "стенд")
            git(repo, "config", "user.email", "stand@localhost")
        shutil.copy(HERE / "mutation-probe.sh", self.proj / "scripts")
        shutil.copytree(HERE / "lib", self.proj / "scripts" / "lib", ignore=shutil.ignore_patterns("__pycache__"))
        commit(self.proj, {**table(mutation), "harness/config/invariants.yaml": "инварианты: []\n"})
        self.head = commit(self.pkg, {INSTALLER: BASE, "harness/scripts/tool.py": "x = 1\n", "README.md": "было\n",
                                      "harness/config/models.yaml": "вид: было\n", "razrabotka/tool.py": "x = 1\n",
                                      "razrabotka/data.yaml": "a: 1\n", "razrabotka/data.json": "{}\n"})
        (self.yard / "install.conf").write_text(
            f'PROJECT_DIR="{self.proj}"\nLOG_DIR="{self.log}"\n', encoding="utf-8")
        (self.yard / "harness.conf").write_text(f'STARTER_DIR="{self.pkg}"\n', encoding="utf-8")
        (self.yard / "message").write_text("Заплата\n", encoding="utf-8")
        self.env = {**os.environ, "HARNESS_INSTALL_CONF": str(self.yard / "install.conf"), "PROJECT_DIR": str(self.proj),
                    "HARNESS_CONF": str(self.yard / "harness.conf"), "HARNESS_LOG_DIR": str(self.log),
                    "LOG_DIR": str(self.log), "HARNESS_STARTER": str(self.pkg)}
        # Под прибором мутаций проба идёт на глубине 1, и сверка текстов стенда отказала бы как вложенная.
        self.env.pop("HARNESS_MUTPROBE_DEPTH", None)

    def patch(self, files: dict) -> Path:
        """Заплата «HEAD пакета → files»; рабочая копия пакета возвращается к HEAD."""
        for path, text in files.items():
            (self.pkg / path).write_text(text, encoding="utf-8")
        target = self.yard / "change.patch"
        target.write_text(git(self.pkg, "diff") + "\n", encoding="utf-8")
        for path in files:
            (self.pkg / path).write_text(git(self.pkg, "show", f"HEAD:{path}") + "\n", encoding="utf-8")
        return target

    def command(self, patch: Path, *args: str) -> list[str]:
        return [sys.executable, str(DOOR), str(patch), "--сообщение", str(self.yard / "message"), *args]

    def run(self, patch: Path, *args: str) -> tuple[int, str]:
        done = subprocess.run(self.command(patch, *args), env=self.env, cwd=self.yard, capture_output=True,
                              text=True, timeout=RUN_CAP_SEC)
        return done.returncode, done.stdout + done.stderr

    def lock(self, name: str):
        handle = open(self.log / name, "a")
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle

    def state(self) -> tuple[str, str]:
        return git(self.pkg, "rev-parse", "HEAD"), git(self.pkg, "status", "--porcelain")


def refused(s: Stand, name: str, patch: Path, words: tuple, *args: str, code: int = 1) -> None:
    before = s.state()
    got, out = s.run(patch, *args)
    check(f"{name}: отказ с причиной, пакет цел", (code, [], before),
          (got, [word for word in words if word not in out], s.state()))


def waiting(s: Stand, patch: Path, *args: str) -> subprocess.Popen:
    """Дверь, прошедшая первую проверку: дальше она ждёт замок очереди, который держит проба."""
    door = subprocess.Popen(s.command(patch, *args), env=s.env, cwd=s.yard, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    first = door.stdout.readline()
    if "проверено на пакете" not in first:
        raise AssertionError(f"дверь не дошла до замка: {first}{door.communicate(timeout=RUN_CAP_SEC)[0]}")
    return door


def case_mutation_text(root: Path) -> None:
    # 26.12: заплата дала тексту мутации второе место, красную нашёл поезд через час.
    s = Stand(root, "второе-место")
    patch = s.patch({INSTALLER: SECOND})
    refused(s, "второе-место", patch, ("test_installer.sh", "2 раза", "--ветка"))
    git(s.proj, "checkout", "-q", "-b", "fix")
    commit(s.proj, table(EXACT))
    git(s.proj, "checkout", "-q", "master")
    refused(s, "ветка-без-сухо", patch, ("едут вместе", "--сухо"), "--ветка", "fix", code=2)
    code, _ = s.run(patch, "--ветка", "fix", "--сухо")
    check("второе-место: с веткой, чинящей текст, --сухо чисто, пакет цел", (0, (s.head, "")), (code, s.state()))
    git(s.proj, "merge", "-q", "--ff-only", "fix")
    code, _ = s.run(patch)
    check("второе-место: ветка слита — уложена", (0, SECOND), (code, (s.pkg / INSTALLER).read_text()))

    v = Stand(root, "инвариант", mutation=EXACT)
    commit(v.proj, invariant(LOOSE))
    refused(v, "инвариант", v.patch({INSTALLER: SECOND}), ("И-9", "2 раза"))

    k = Stand(root, "беда-прежняя", mutation="s@нет такого текста@x@")
    code, out = k.run(k.patch({INSTALLER: HARMLESS}))
    check("беда-прежняя: отставший до заплаты текст назван и не держит", (0, True), (code, "и до заплаты" in out))


def case_lands(root: Path) -> None:
    s = Stand(root, "укладка")
    patch = s.patch({INSTALLER: HARMLESS, "harness/config/models.yaml": "вид: стало\n"})
    code, _ = s.run(patch, "--сухо")
    check("укладка: --сухо пакета не трогает", (0, (s.head, "")), (code, s.state()))
    (s.pkg / "README.md").write_text("чужая правка\n", encoding="utf-8")
    # Хук зовётся посреди укладки: замок очереди в этот миг обязан быть занят.
    hook = s.pkg / ".git" / "hooks" / "post-merge"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\nflock -n '{s.log / QUEUE_LOCK}' true && echo свободен > '{s.yard}/held' "
                    f"|| echo занят > '{s.yard}/held'\n", encoding="utf-8")
    hook.chmod(0o755)
    with s.lock(DAY_LOCK):
        code, _ = s.run(patch)
    check("укладка: поезд в ходу — один коммит поверх HEAD, сообщение своё, чужая правка цела",
          (0, HARMLESS, s.head, "Заплата", "M README.md"),
          (code, (s.pkg / INSTALLER).read_text(), git(s.pkg, "rev-parse", "HEAD^"),
           git(s.pkg, "log", "-1", "--format=%s"), git(s.pkg, "status", "--porcelain")))
    check("укладка: замок очереди держится до конца укладки", "занят\n", (s.yard / "held").read_text())

    t = Stand(root, "обрыв")
    patch = t.patch({INSTALLER: HARMLESS})
    (t.pkg / INSTALLER).write_text(HARMLESS, encoding="utf-8")
    code, out = t.run(patch)
    check("обрыв: файл уже новый, коммита нет — доложено и названо", (0, "", True, t.head),
          (code, t.state()[1], "оборвана" in out, git(t.pkg, "rev-parse", "HEAD^")))


def case_unfit(root: Path) -> None:
    s = Stand(root, "негодная")
    refused(s, "пара-в-проекте", s.patch({"harness/scripts/tool.py": "x = 2\n"}), ("очередь слияния", "tool.py"))
    for name, path, text in (("sh", INSTALLER, BASE + "if true; then\n"), ("py", "razrabotka/tool.py", "x = (\n"),
                             ("yaml", "razrabotka/data.yaml", "a: [1\n"), ("json", "razrabotka/data.json", "{\n")):
        refused(s, f"не-разбирается-{name}", s.patch({path: text}), ("не разбирается", path))
    patch = s.patch({INSTALLER: HARMLESS})
    (s.pkg / INSTALLER).write_text(BASE + "# чужая правка\n", encoding="utf-8")
    with s.lock(QUEUE_LOCK):
        refused(s, "файл-правят", patch, ("правят", INSTALLER), "--ждать-мин", "0")
    (s.pkg / INSTALLER).write_text(BASE, encoding="utf-8")
    # Обрыв git оставил свой замок: git merge отказал бы лишь после ожидания очереди.
    index_lock = s.pkg / ".git" / "index.lock"
    index_lock.touch()
    with s.lock(QUEUE_LOCK):
        refused(s, "замок-индекса", patch, ("index.lock", "оборван"), "--ждать-мин", "0")
    index_lock.unlink()
    # Файл сменился в другом месте: заплата легла бы со сдвигом строк, молча.
    commit(s.pkg, {INSTALLER: BASE.replace("bash\n", "bash\n# новая версия\n")})
    refused(s, "сменился", patch, ("сменился", INSTALLER, "--на-сменившийся"))
    code, _ = s.run(patch, "--на-сменившийся")
    check("сменился: осознанно, ключом — уложена", (0, True, True),
          (code, *(line in (s.pkg / INSTALLER).read_text() for line in ("# новая версия", "echo more"))))
    refused(s, "без-строки-index", bare(s, patch), ("index",))
    commit(s.pkg, {INSTALLER: "#!/usr/bin/env bash\necho other\n"})
    refused(s, "не-легла", patch, ("apply",), "--на-сменившийся")


def bare(s: Stand, patch: Path) -> Path:
    """Та же заплата без строк index: прежняя версия файла в ней не названа."""
    target = s.yard / "bare.patch"
    target.write_text("".join(line for line in patch.read_text(encoding="utf-8").splitlines(True)
                              if not line.startswith("index ")), encoding="utf-8")
    return target


def case_locks(root: Path) -> None:
    s = Stand(root, "замок-занят")
    with s.lock(QUEUE_LOCK):
        refused(s, "очередь занята", s.patch({INSTALLER: HARMLESS}), ("не освободился",), "--ждать-мин", "0", code=3)

    # Очередь под нагрузкой: пачка за пачкой, промежуток 20 мс, и каждая сдвигает пакет.
    q = Stand(root, "голодание")
    patch, stop, rounds = q.patch({INSTALLER: HARMLESS}), threading.Event(), []
    held = q.lock(QUEUE_LOCK)

    def packs() -> None:
        nonlocal held
        while not stop.is_set():
            time.sleep(1)
            rounds.append(commit(q.pkg, {"README.md": f"пачка {len(rounds)}\n"}, "пачка"))
            held.close()
            time.sleep(0.02)
            held = open(q.log / QUEUE_LOCK, "a")
            fcntl.flock(held, fcntl.LOCK_EX)
        held.close()

    door = waiting(q, patch)
    queue = threading.Thread(target=packs)
    queue.start()
    try:
        out, _ = door.communicate(timeout=60)
    except subprocess.TimeoutExpired:
        door.kill()
        out, _ = door.communicate()
    seen = len(rounds)
    stop.set()
    queue.join()
    check("голодание: уложена в первый же промежуток, поверх пачки, после второй проверки", (0, True, 1, True),
          (door.returncode, seen <= 2, out.count("проверено на пакете"),
           git(q.pkg, "log", "-1", "--format=%P", "--grep=Заплата") in rounds))

    # Заплата годна на прежнем пакете и ломает текст на сдвинувшемся: вторая проверка обязана судить тексты.
    m = Stand(root, "сдвиг-ломает")
    commit(m.proj, table("s@echo more$@echo less@", f"['${{STARTER_DIR}}/{INSTALLER}', '${{STARTER_DIR}}/{LAYOUT}']"))
    commit(m.pkg, {LAYOUT: "#!/usr/bin/env bash\n"})
    patch = m.patch({INSTALLER: HARMLESS})
    held = m.lock(QUEUE_LOCK)
    door = waiting(m, patch)
    commit(m.pkg, {LAYOUT: "#!/usr/bin/env bash\necho more\n"})
    moved = m.state()
    held.close()
    out, _ = door.communicate(timeout=RUN_CAP_SEC)
    check("сдвиг-ломает: на новом пакете текст мутации двоится — отказ, пакет цел", (1, True, moved),
          (door.returncode, "2 раза" in out, m.state()))


CASES = (case_mutation_text, case_lands, case_unfit, case_locks)


def main() -> int:
    global checked, failed
    with tempfile.TemporaryDirectory(prefix="package-patch-probe-") as raw:
        for case in CASES:
            print(f"— {case.__name__}")
            try:
                case(Path(raw))
            except Exception as error:  # noqa: BLE001 — падение случая — провал, а не обрыв пробы
                checked, failed = checked + 1, failed + 1
                print(f"  ПЛОХО {case.__name__}: {type(error).__name__}: {error}")
    print(f"итог: {checked} проверок, плохо {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
