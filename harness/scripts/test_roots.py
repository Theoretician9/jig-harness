#!/usr/bin/env python3
"""Проба двух корней: scripts/lib/roots.py и roots.sh отвечают одинаково и верно.

Стенд — проект с папкой версии за ссылками, рабочая папка помощника и прежняя раскладка.
Каждый случай спрашивает обе половины запуском сценария, как его зовёт cron или хук.

Двери мутаций: ROOTS_PY, ROOTS_SH — проверяемые файлы.
Прогон: python3 scripts/test_roots.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

LIB = Path(__file__).resolve().parent / "lib"
sys.path.insert(0, str(LIB))
import release_links  # noqa: E402
from stand import Judge, git_with  # noqa: E402

ROOTS_PY = Path(os.environ.get("ROOTS_PY") or LIB / "roots.py")
ROOTS_SH = Path(os.environ.get("ROOTS_SH") or LIB / "roots.sh")
git = git_with(config=("user.name=t", "user.email=t@t"))

ASK_PY = '''import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
from roots import code_root, project_root
print(code_root(), project_root(), project_root(Path(__file__).resolve().parent.parent), sep="\\n")
'''
ASK_SH = '''#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
. "$HERE/lib/roots.sh"
code_root; project_root; project_root "$(dirname "$HERE")"
'''


# Сосед зовётся по настоящему пути, как HERE у большинства сценариев, и другой половиной.
VIA_PY = '''import subprocess, sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import roots
sys.exit(subprocess.run(["bash", str(HERE / "ask.sh")]).returncode)
'''
VIA_SH = '''#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
. "$HERE/lib/roots.sh"
python3 "$HERE/ask.py"
'''


def put_code(root: Path) -> None:
    lib = root / "scripts" / "lib"
    lib.mkdir(parents=True)
    shutil.copy(ROOTS_PY, lib / "roots.py")
    shutil.copy(ROOTS_SH, lib / "roots.sh")
    (root / "scripts" / "ask.py").write_text(ASK_PY, encoding="utf-8")
    (root / "scripts" / "ask.sh").write_text(ASK_SH, encoding="utf-8")
    (root / "scripts" / "via.py").write_text(VIA_PY, encoding="utf-8")
    (root / "scripts" / "via.sh").write_text(VIA_SH, encoding="utf-8")
    (root / "harness").mkdir()


def link_folders(project: Path, _version: Path) -> None:
    for name in ("scripts", "harness"):
        (project / name).symlink_to(project / ".harness" / "current" / name)


def versioned(project: Path, link=link_folders) -> Path:
    """Проект с одной включённой версией; отдаёт папку версии."""
    version = project / ".harness" / "versions" / "v1"
    put_code(version)
    (project / ".harness" / "current").symlink_to("versions/v1")
    link(project, version)
    (project / ".gitignore").write_text("/.harness/\n", encoding="utf-8")
    git(project, "init", "-q", "-b", "master")
    git(project, "add", "-A")
    git(project, "commit", "-qm", "init")
    return version


def ask(path: str, cwd: Path, **named) -> dict:
    """{половина: [код, проект, проект от прежнего корня]}; named — переменные деревьев."""
    env = {key: value for key, value in os.environ.items() if key not in ("HARNESS_CALLED_TREE", "HARNESS_INDEX_SNAPSHOT")}
    answers = {}
    for tool, suffix in (("python3", ".py"), ("bash", ".sh")):
        done = subprocess.run([tool, path + suffix], cwd=cwd, capture_output=True, text=True, env={**env, **named})
        answers[suffix] = done.stdout.split("\n")[:-1] if done.returncode == 0 else done.stderr[-300:]
    return answers


def main() -> int:
    judge = Judge()
    with tempfile.TemporaryDirectory(prefix="proba-two-roots-") as raw:
        base = Path(raw).resolve()
        plain, project, foreign = base / "plain", base / "my project", base / "foreign"
        put_code(plain)
        version = versioned(project)
        worktree = project / ".claude" / "worktrees" / "w1"
        git(project, "worktree", "add", "-q", str(worktree), "-b", "w1")
        # Переезд ставит ссылками файлы поштучно: рядом в scripts лежат свои файлы копии.
        moved = base / "moved"
        moved_version = versioned(moved, release_links.sync_links)
        moved_worktree = moved / ".claude" / "worktrees" / "w1"
        git(moved, "worktree", "add", "-q", str(moved_worktree), "-b", "w1")
        waiting = project / ".harness" / "versions" / "v2"
        put_code(waiting)
        unswitched = base / "unswitched" / ".harness" / "versions" / "v1"
        put_code(unswitched)
        foreign.mkdir()
        (foreign / "scripts").symlink_to(version / "scripts")

        def case(name: str, path: Path, code: Path, data: Path, cwd: Path = base, call: str = "",
                 script: str = "ask", **named) -> None:
            want = [str(code), str(data), str(data)]
            for half, got in ask(call or str(path / "scripts" / script), cwd, **named).items():
                judge.check(f"{name} ({half})", got == want, f"ждали {want}, вышло {got}")

        case("прежняя раскладка: оба корня прежние", plain, plain, plain)
        case("версия через ссылку проекта", project, version, project)
        case("версия напрямую, без ссылки", version, version, project)
        case("версия через .harness/current", project / ".harness/current", version, project)
        case("рабочая папка помощника: данные её, а не главного дерева", worktree, version, worktree)
        case("относительный путь из рабочей папки", worktree, version, worktree, worktree, "scripts/lib/../ask")
        case("ссылки поштучно: проект", moved, moved_version, moved)
        case("ссылки поштучно: рабочая папка помощника", moved_worktree, moved_version, moved_worktree)
        case("новая версия рядом с включённой судит тот же проект", waiting, waiting, project)
        case("нет .harness/current: оба корня прежние", unswitched, unswitched, unswitched)
        case("чужой каталог со ссылкой на версию корнем проекта не становится", foreign, version, project)
        for name, tree, code, data in (("проект", project, version, project), ("рабочая папка", worktree, version, worktree),
                                       ("рабочая папка, ссылки поштучно", moved_worktree, moved_version, moved_worktree)):
            case(f"сосед по настоящему пути: {name}", tree, code, data, script="via")
        case("главное дерево, позванное из рабочей папки: данные главного", project, version, project,
             script="via", HARNESS_CALLED_TREE=str(worktree))
        # Гейты коммита зовутся из снимка индекса: git-дерева у него нет, его называет сам хук.
        snapshot = base / "snapshot"
        git(moved, "checkout-index", "-a", f"--prefix={snapshot}/")
        for script in ("ask", "via"):
            case(f"снимок индекса, {script}", snapshot, moved_version, snapshot, script=script,
                 HARNESS_INDEX_SNAPSHOT=str(snapshot))
        case("снимок, которого хук не назвал, корнем не становится", snapshot, moved_version, moved)
        case("каталог над проектом, названный снимком, корнем не становится", moved_version, moved_version, moved,
             HARNESS_INDEX_SNAPSHOT=str(base))
        # Снятый из индекса или подменённый roots уводил гейты на главное дерево, и чужой коммит судился чистым.
        for half in ("py", "sh"):
            (snapshot / f"scripts/lib/roots.{half}").unlink()
        for script in ("ask", "via"):
            case(f"снимок без roots, {script}", snapshot, moved_version, snapshot, script=script,
                 HARNESS_INDEX_SNAPSHOT=str(snapshot))
        # Рабочая папка от времени до переезда: файлы в ней обычные, а хук коммита уже из папки версии.
        old_tree = moved / ".claude" / "worktrees" / "old"
        git(moved, "worktree", "add", "-q", str(old_tree), "-b", "old")
        for half in ("py", "sh"):
            (old_tree / f"scripts/lib/roots.{half}").unlink()
        case("гейт судит рабочую папку от времени до переезда", moved_version, moved_version, old_tree,
             HARNESS_CALLED_TREE=str(old_tree))
        case("дерево чужого проекта корнем не становится", version, version, project, HARNESS_CALLED_TREE=str(old_tree))
    print(f"{'САМОТЕСТ ПРОВАЛЕН' if judge.failures else 'САМОТЕСТ ПРОЙДЕН'}: "
          f"проверок {judge.paths}, неудач {judge.failures}")
    return 1 if judge.failures else 0


if __name__ == "__main__":
    sys.exit(main())
