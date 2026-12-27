#!/usr/bin/env python3
"""Проба гейта истории в комментариях: что останавливает, что пропускает.

Каждый случай — коммит в своём временном репозитории: хук берёт отсев и вызов гейта из боевого.
Двери мутаций: COMMENT_HISTORY_GATE, COMMENT_HISTORY_HOOK — испорченная копия файла.

    python3 scripts/test_comment_history.py
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from stand import Judge, git_run_with, git_with, host_isolated_env  # noqa: E402

GATE = Path(os.environ.get("COMMENT_HISTORY_GATE") or HERE / "check-comment-history.py")
HOOK = Path(os.environ.get("COMMENT_HISTORY_HOOK") or HERE / "pre-commit-gate.sh")

OLD = "# старое 26.12\nx = 1\n"
REFUSED = (  # имя, прежние файлы, новые файлы, слова отказа
    ("дата в комментарии python", {}, {"a.py": "x = 1\n# замер 26.12: медленно\n"}, ("a.py:2:", "«26.12»")),
    ("дата в хвосте строки bash", {}, {"a.sh": "x=1  # с 11.09.2026 так\n"}, ("a.sh:1:", "«11.09.2026»")),
    ("дата ISO", {}, {"a.py": "# since 2026-09-11\n"}, ("«2026-09-11»",)),
    ("дата в docstring", {}, {"a.py": 'def f():\n    # почему\n    """Делает.\n\n    Владелец 26.12.\n    """\n'}, ("a.py:5:",)),
    ("дата в docstring модуля", {}, {"a.py": '#!/usr/bin/env python3\n"""Проба. Улика 26.12."""\n'}, ("a.py:2:",)),
    ("дата после имени копии", {}, {"a.py": "# Находка sample-35 04.12\n"}, ("«04.12»",)),
    ("дата с годом после программы", {}, {"a.py": "# Docker 26.12.2026 упал\n"}, ("«26.12.2026»",)),
    ("дата и предлог", {}, {"a.py": "# 21.11 с 14:57 стояло\n"}, ("«21.11»",)),
    ("дата, стоящая в файле значением", {}, {"a.py": 'X = "2019-12-26"\n# владелец велел 26.12.2026\n'}, ("a.py:2:",)),
    ("номер задачи", {}, {"a.py": "# задача hr.some-old-task\n"}, ("«hr.some-old-task»",)),
    ("номер с приставкой карты копии", {"dev-map.yaml": "lines:\n  - id: shop.first-task\n"},
     {"a.py": "# см. shop.pay-by-card\n"}, ("«shop.pay-by-card»",)),
    ("номер сообщения", {}, {"a.py": "# слово inbox:1798244063.729835604\n"}, ("«inbox:1798244063.729835604»",)),
    ("рассказ «было — стало»", {}, {"a.py": "# было 40 с, стало 2.5 с\n"}, ("«было 40 с, стало 2",)),
    ("код продукта, // и /* */", {}, {"shop/a.ts": "const a = 1 // fixed 26.12\n/* с\n 25.12 */\n"},
     ("shop/a.ts:1:", "shop/a.ts:3:")),
    ("комментарий sql", {}, {"shop/a.sql": "select 1; -- добавлено 26.12\n"}, ("shop/a.sql:1:",)),
    ("вторая такая же дата, названа новая строка", {"a.py": OLD}, {"a.py": OLD + "# новое 26.12\n"}, ("a.py:3:",)),
    ("новая дата вместо прежней", {"a.py": OLD}, {"a.py": "# старое 27.12\nx = 1\n"}, ("«27.12»",)),
    ("копия комментария без снятия", {"a.py": OLD}, {"b.py": OLD}, ("b.py:1:",)),
    ("одна снятая строка не покрывает две новые", {"a.py": OLD}, {"a.py": "x = 1\n", "b.py": OLD, "c.py": OLD}, (":1:",)),
    ("отказ говорит, куда деть и как законно", {}, {"a.py": "# 26.12\n"}, ("сообщение коммита", "Ubuntu 24.04", "ГГГГ-ММ-ДД")),
)
PASSED = (
    ("версии программ", {}, {"a.py": "# Ubuntu 22.04 и 24.04, Docker версии 20.10, Ubuntu (24.04), docker >= 20.10,\n"
                                     "# Claude Code 2.1.193\n"}),
    ("дата в строке кода", {}, {"a.py": 'x = "26.12.2026"\ny = {"when": "2026-12-26"}  # срок\n', "b.sh": 'x="# 26.12"\n'}),
    ("дата в примере команды", {}, {"a.py": '"""Прогон.\n\n    a.py --день 2026-12-26 --с=2026-12-01\n"""\n'}),
    ("имя файла с датой", {}, {"a.py": "# разбор: docs/specs/2026-12-26-code-debt.md\n"}),
    ("имя файла вида номера", {}, {"a.py": "# читает hr.pipeline-old.json\n"}),
    ("число с единицей и доля", {}, {"a.py": "# ждать 10.12 с, порог 12.05%\n"}),
    ("документ и данные", {}, {"docs/a.md": "Замер 26.12, hr.some-task\n", "a.yaml": "# заведено 26.12\n"}),
    ("собранный файл", {".gitattributes": "api.ts linguist-generated\n"}, {"api.ts": "// built 26.12\n"}),
    ("правка рядом со старым", {"a.py": OLD}, {"a.py": OLD.replace("x = 1", "x = 2")}),
    ("правка кода перед старым хвостом", {"a.py": "x = 1  # с 26.12\n"}, {"a.py": "x = 2  # с 26.12\n"}),
    ("переезд с отступом в другой файл", {"a.py": OLD + "y = 1\n"},
     {"a.py": "y = 1\n", "b.py": "def f():\n    # старое 26.12\n    x = 1\n"}),
)


def commit_case(home: Path, before: dict, after: dict, first: bool = False) -> tuple[bool, str]:
    """Коммит after поверх before. → (лёг ли, вывод)."""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        env = {**host_isolated_env(), "PYTHONDONTWRITEBYTECODE": "1"}
        env.pop("GIT_INDEX_FILE", None)
        git, try_git = git_with(env=env), git_run_with(env=env, check=False)

        def put(files: dict) -> None:
            for name, text in files.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text, encoding="utf-8")
            git(root, "add", "-A")

        git(root, "init", "-q", "-b", "main")
        if not first:
            put({"README.md": "", **before})
            git(root, "commit", "-q", "-m", "base")
        hook = root / ".git/hooks/pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(f'#!/bin/sh\nexec bash "{home / "hook.sh"}"\n', encoding="utf-8")
        hook.chmod(0o755)
        put(after)
        done = try_git(root, "commit", "-m", "change")
        return done.returncode == 0, done.stdout + done.stderr


def hook_part(home: Path) -> str:
    """Функция гейта из боевого хука и её вызов, без остальных гейтов."""
    found = re.search(r"^comment_history_gate\(\) \{.*?^\}\n", HOOK.read_text(encoding="utf-8"), re.S | re.M)
    body = found[0] if found else 'comment_history_gate() { гейт нет python3 "$SCRIPT_DIR/check-comment-history.py"; }\n'
    return f'set -euo pipefail\nSCRIPT_DIR="{home}"\nгейт() {{ shift; "$@"; }}\n{body}comment_history_gate\n'


def queue_tree_case(home: Path, message: str, text: str | None) -> tuple[bool, str]:
    """Суд ветки как в очереди: HEAD на базе, индекс — вершина ветки. text None — ветка с git revert."""
    with tempfile.TemporaryDirectory() as folder:
        root, tree = Path(folder) / "repo", Path(folder) / "tree"
        root.mkdir()
        env = {**host_isolated_env(), "PYTHONDONTWRITEBYTECODE": "1"}
        env.pop("GIT_INDEX_FILE", None)
        git = git_with(env=env)
        git(root, "init", "-q", "-b", "main")
        for one in (OLD, "x = 1\n"):
            (root / "a.py").write_text(one, encoding="utf-8")
            git(root, "add", "-A")
            git(root, "commit", "-q", "-m", message)
        git(root, "checkout", "-q", "-b", "side")
        if text is None:
            git(root, "revert", "--no-edit", "HEAD")
        else:
            (root / "a.py").write_text(text, encoding="utf-8")
            git(root, "commit", "-q", "-am", message)
        git(root, "worktree", "add", "-q", "--detach", str(tree), "main")
        git(tree, "read-tree", "--reset", "-u", "side")
        done = subprocess.run(["bash", str(home / "hook.sh")], cwd=tree, env=env, capture_output=True, text=True)
        return done.returncode == 0, done.stdout + done.stderr


def main() -> int:
    judge = Judge()
    with tempfile.TemporaryDirectory() as folder:
        home = Path(folder)       # испорченная копия судится рядом с целыми соседями
        shutil.copy(GATE, home / "check-comment-history.py")
        (home / "hook.sh").write_text(hook_part(home), encoding="utf-8")
        for name in ("lib", "check-file-names.py"):
            (home / name).symlink_to(HERE / name)
        for name, before, after, words in REFUSED:
            ok, out = commit_case(home, before, after)
            judge.check(f"отказ: {name}", not ok and all(word in out for word in words), out[-400:])
        for name, before, after in PASSED:
            ok, out = commit_case(home, before, after)
            judge.check(f"проходит: {name}", ok, out[-400:])
        ok, out = commit_case(home, {}, {"a.py": OLD}, first=True)
        judge.check("проходит: первый коммит установки", ok, out[-400:])
        ok, out = queue_tree_case(home, "чистка", None)
        judge.check("проходит: возврат чистки в дереве очереди", ok, out[-400:])
        ok, out = queue_tree_case(home, "чистка", "# новое 26.12\nx = 1\n")
        judge.check("отказ: новая дата в дереве очереди", not ok and "a.py:1:" in out, out[-400:])
    calls = len(re.findall(r"(?:^ +|\|\| )comment_history_gate$", HOOK.read_text(encoding="utf-8"), re.M))
    judge.check("хук зовёт гейт на полном пути и на пути черновика", calls == 2, f"вызовов {calls}")
    print(f"итог: проверок {judge.paths}, провалов {judge.failures}")
    return 1 if judge.failures or not judge.paths else 0


if __name__ == "__main__":
    sys.exit(main())
