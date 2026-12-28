#!/usr/bin/env python3
"""Проба истории задачи (`scripts/lib/task_history.py`): ответ равен живому git.

Доска раньше отвечала на `git log --grep … -- <путь>` за git, разбирая его доводы.
Равенство живому git держала разовая сверка, поэтому расхождение на каталоге или
слиянии прошло бы молча. Здесь каждый ответ сверяется с git на своём временном
репозитории: файлы, каталог, имя с пробелом и кириллицей, удалённый файл, слияния.

    python3 scripts/test_task_history.py
Двери мутаций: TASK_HISTORY_UNDER_TEST, BUILD_BOARD_UNDER_TEST. Последняя строка: «ИСТОРИЯ ЗАДАЧИ: путей N, неудач M».
"""
import contextlib
import functools
import importlib.util
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import stand  # noqa: E402

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location(
    "task_history", os.environ.get("TASK_HISTORY_UNDER_TEST") or HERE / "lib" / "task_history.py")
history = importlib.util.module_from_spec(spec)
spec.loader.exec_module(history)

board_spec = importlib.util.spec_from_file_location(
    "build_board", os.environ.get("BUILD_BOARD_UNDER_TEST") or HERE / "build-board.py")
board = importlib.util.module_from_spec(board_spec)
board_spec.loader.exec_module(board)

paths = failures = 0
ENV = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
       "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
NAMES = {"inner": "dir/inner.txt", "sibling": "dir-2/x.txt", "spaced": "каталог/имя с пробелом.txt",
         "hidden": "hidden.txt", "gone": "gone.txt", "evil": "evil.txt",
         "moved": "old/moved.txt"}


def check(what: str, want, got) -> None:
    global paths, failures
    paths += 1
    failures += want != got
    print(f"ок  · {what}" if want == got else f"ПЛОХО · {what}: ждали {want!r}, получили {got!r}")


def main(root: Path) -> None:
    git = functools.partial(stand.git, root, config=("user.name=p", "user.email=p@p"), env=ENV,
                            inherit_env=False, strip=False)

    def commit(message: str, **files) -> str:
        for name, text in files.items():
            place = root / NAMES[name]
            place.parent.mkdir(parents=True, exist_ok=True)
            place.write_text(text, encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", message)
        return git("rev-parse", "HEAD").strip()

    def live(task_id: str, path: str, *how: str) -> list:
        return git("log", "--format=%H", "--extended-regexp", f"--grep=^Dev-Map: {task_id.replace('.', '[.]')}$",
                   *how, "--", path).split()

    def ours(task_id: str, path=None) -> list:
        return [c.sha for c in history.commits(root, task_id, path)]

    git("init", "-q", "-b", "main")
    commit("база", hidden="0\n", evil="0\n", gone="0\n", moved="строка\n" * 20)
    commit("первый\n\nDev-Map: t.a\nDev-Map: t.b", inner="1\n", sibling="1\n")
    commit("второй\n\nDev-Map: t.a", spaced="1\n")
    commit("похожее имя\n\nDev-Map: t.a-2", inner="2\n")
    commit("в тексте Dev-Map: t.a\n\n  Dev-Map: t.a", inner="3\n")
    commit("точка — не любой знак\n\nDev-Map: txa", inner="4\n")
    (root / NAMES["gone"]).unlink()
    commit("удаление\n\nDev-Map: t.a")
    (root / "new").mkdir()
    git("mv", NAMES["moved"], "new/moved.txt")
    commit("переименование\n\nDev-Map: t.a")
    # Коммит задачи за слиянием, итог которого равен другому родителю.
    git("checkout", "-qb", "side")
    behind = commit("за слиянием\n\nDev-Map: t.a", hidden="side\n")
    git("checkout", "-q", "main")
    commit("чужая правка", sibling="2\n")
    git("merge", "-q", "--no-ff", "-s", "ours", "-m", "слияние", "side")
    # Слияние, которое само пишет третий вариант файла.
    git("checkout", "-qb", "other")
    commit("ветка", evil="ветка\n")
    git("checkout", "-q", "main")
    commit("ствол", evil="ствол\n")
    git("merge", "-q", "other", check=False)
    merged = commit("слияние с правкой\n\nDev-Map: t.a", evil="третье\n")

    check("посылка: git прячет коммит задачи за слиянием", [], live("t.a", "hidden.txt"))
    check("посылка: у слияния с правкой два родителя", 2, len(git("log", "-1", "--format=%P", merged).split()))
    places = ("dir/inner.txt", "dir", "dir/", "каталог/имя с пробелом.txt", "gone.txt", "hidden.txt", "нет-такого",
              "old/moved.txt", "old", "new/moved.txt")
    answers = {}
    for scope, opened in (("поодиночке", contextlib.nullcontext), ("в прогоне", history.run_cache_scope)):
        with opened():
            for place in places:
                for task_id in ("t.a", "t.b", "t.a-2"):
                    check(f"{scope}: {task_id} по {place} — как у git со всей историей",
                          live(task_id, place, "--full-history", "--no-merges"), ours(task_id, place))
            check(f"{scope}: коммит за слиянием виден", [behind], ours("t.a", "hidden.txt"))
            check(f"{scope}: слияние со своей правкой — как у git", [merged], ours("t.a", "evil.txt"))
            check(f"{scope}: все коммиты задачи — как у git",
                  git("log", "--format=%H", "--grep=^Dev-Map: t[.]a$", "--extended-regexp").split(), ours("t.a"))
            check(f"{scope}: у чужого имени коммитов нет", [], ours("t.none"))
            answers[scope] = history.commits(root, "t.a")
    check("поля коммита в прогоне те же, что поодиночке", answers["поодиночке"], answers["в прогоне"])
    fields = git("log", "-1", "--date=short", "--format=%H%n%h%n%cs%n%ad%n%s", behind).splitlines()
    check("хеш, даты и тема — как у git", fields,
          [list(c[:5]) for c in answers["в прогоне"] if c.sha == behind][0])

    # Доска не отвечает за git: вопрос, заданный внутри сборки, доходит до него живым.
    question = ["git", "-C", str(root), "-c", "core.quotepath=false", "log", "--format=%H",
                "--grep=^Dev-Map: t.a$", "--extended-regexp", "--", NAMES["hidden"]]
    with board.run_caches():
        answered = subprocess.run(question, capture_output=True, text=True).stdout.split()
    check("`git log --grep … -- <файл>` внутри сборки — ответ живого git", [], answered)
    check("коммиты карточки на доске — новые первыми, поля git",
          [dict(zip(("хеш", "дата", "тема"), (c.short, c.authored, c.subject))) for c in answers["поодиночке"]],
          board.commits("t.a", root))

    asked = []

    def counting(place, *args):
        asked.append(args)
        return history.read_git(place, *args) if len(asked) > 1 else None

    with history.run_cache_scope():
        check("git молчит — None, а не «коммитов нет»", None, history.commits(root, "t.a", read=counting))
        check("молчание не запомнено: следующий спросил снова", len(answers["в прогоне"]),
              len(history.commits(root, "t.a", read=counting) or []))
        history.commits(root, "t.b", "dir", read=counting)
        check("дальше история не перечитывается", 2, len(asked))
        history.commits(root, "t.b", read=counting, shared=False)
        check("shared=False: запрос одной задачи мимо общей памяти", (3, True),
              (len(asked), "--grep=^Dev-Map: t.b$" in asked[-1]))
    fresh = commit("после прогона\n\nDev-Map: t.b", inner="9\n")
    with history.run_cache_scope():
        check("следующий прогон видит новый коммит", fresh, ours("t.b")[0])


with tempfile.TemporaryDirectory(prefix="test-task-history-") as base:
    main(Path(base))
print(f"ИСТОРИЯ ЗАДАЧИ: путей {paths}, неудач {failures}")
sys.exit(1 if failures else 0)
