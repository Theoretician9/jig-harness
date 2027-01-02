#!/usr/bin/env python3
"""Проба гейта долга кода: что останавливает, что пропускает, как едут отметки.

Каждый случай — свой временный репозиторий, где хук pre-commit зовёт гейт так же, как боевой.
Двери мутаций: CODE_DEBT_GATE, CODE_DEBT_BUILDER, CODE_DEBT_LIB, CODE_DEBT_HOOK — испорченная копия файла.

    python3 scripts/test_code_debt.py
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from stand import Judge, git_run_with, git_with, host_isolated_env  # noqa: E402

DOORS = {"CODE_DEBT_GATE": "check-code-debt.py", "CODE_DEBT_BUILDER": "build-code-debt.py",
         "CODE_DEBT_LIB": "lib/code_debt.py", "CODE_DEBT_HOOK": "pre-commit-gate.sh"}
MUTANTS = {name: os.environ[door] for door, name in DOORS.items() if os.environ.get(door)}
# Испорченная копия судится рядом с целыми соседями: скрипты ищут библиотеку от своего места.
MUTANT_HOME = tempfile.TemporaryDirectory() if MUTANTS else None
SCRIPTS = Path(MUTANT_HOME.name) if MUTANT_HOME else HERE
if MUTANT_HOME:
    (SCRIPTS / "lib").mkdir()
    for source in [HERE / name for name in (*DOORS.values(), "check-file-names.py")] + [*HERE.glob("lib/*.py")]:
        shutil.copy(source, SCRIPTS / source.relative_to(HERE))
    for name, mutant in MUTANTS.items():
        shutil.copy(mutant, SCRIPTS / name)
GATE, BUILDER = SCRIPTS / "check-code-debt.py", SCRIPTS / "build-code-debt.py"
HOOK = SCRIPTS / "pre-commit-gate.sh"
WRAPPER = HERE / "git-commit-locked.sh"
MARKS = "docs/code-debt.yaml"


def function(name: str, lines: int) -> str:
    return f"def {name}():\n" + "    x = 1\n" * (lines - 1)


class Repo:
    def __init__(self, root: Path, conf: str = "") -> None:
        self.root = root / "repo"
        self.root.mkdir()
        (root / "harness.conf").write_text(conf, encoding="utf-8")
        self.env = {**host_isolated_env(), "HARNESS_CONF": str(root / "harness.conf"),
                    "PYTHONDONTWRITEBYTECODE": "1"}
        self.env.pop("GIT_INDEX_FILE", None)
        self.git = git_with(env=self.env)
        self.try_git = git_run_with(env=self.env, check=False)
        self.git(self.root, "init", "-q", "-b", "main")

    def put(self, path: str, text: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def base(self, files: dict[str, str]) -> None:
        """Прежний долг: лёг до гейта, отметки сняты по дереву."""
        for path, text in files.items():
            self.put(path, text)
        self.git(self.root, "add", "-A")
        self.run(BUILDER)
        self.git(self.root, "add", "-A")
        self.git(self.root, "commit", "-q", "-m", "base")
        self.install_hook()

    def lay(self, path: str, text: str) -> None:
        """Обновление копии положило файл: коммит мимо гейта и строка описи раскладки."""
        self.put(path, text)
        self.git(self.root, "commit", "-q", "--no-verify", "-am", "укладка обновления")
        blob = self.git(self.root, "rev-parse", f"HEAD:{path}")
        self.put(".layout-manifest", f"# layout-manifest 2\n# пакет -\n{blob}\tscripts\t{path}\n# оставлено\n")
        self.put(".git/info/exclude", "/.layout-manifest\n")

    def install_hook(self) -> None:
        hook = self.root / ".git/hooks/pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{GATE}" --stage\n', encoding="utf-8")
        hook.chmod(0o755)

    def run(self, script: Path, *args: str, **env: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(script), *args], cwd=self.root, env={**self.env, **env},
                              capture_output=True, text=True)

    def commit(self, files: dict[str, str | None], paths: tuple = (), cwd: Path | None = None,
               index: str = "") -> tuple[bool, str]:
        """Коммит обёрткой; None вместо текста — файл удалён. → (лёг ли, вывод)."""
        where, env = cwd or self.root, {**self.env, **({"GIT_INDEX_FILE": index} if index else {})}
        for path, text in files.items():
            target = where / path
            if text is None:
                target.unlink()
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
        subprocess.run(["git", "add", "-A", "--", *(files or ["."])], cwd=where, env=env, check=True)
        done = subprocess.run(["bash", str(WRAPPER), "-m", "change", *(("--", *paths) if paths else ())],
                              cwd=where, env=env, capture_output=True, text=True)
        return done.returncode == 0, done.stdout + done.stderr

    def marks(self, where: str = "HEAD:") -> dict[str, int]:
        done = self.try_git(self.root, "show", f"{where}{MARKS}")
        rows = [line.rsplit(": ", 1) for line in done.stdout.splitlines() if line[:1] != "#"]
        return {key: int(value) for key, value in rows}


def refusals(judge: Judge, repo) -> None:
    def refused(name: str, base: dict, files: dict, *words: str) -> None:
        with repo() as r:
            r.base(base)
            ok, out = r.commit(files)
            judge.check(f"отказ: {name}", not ok and all(word in out for word in words), out[-300:])

    refused("новый файл длиннее предела", {"a.py": ""}, {"b.py": "x\n" * 1201}, "b.py — 1201 строк", "можно 1200")
    refused("длинный файл сверх запаса", {"a.py": "x\n" * 2000}, {"a.py": "x\n" * 2101}, "можно 2100", "новый файл")
    refused("новая функция длиннее предела", {"a.py": ""}, {"a.py": function("f", 151)}, "функция f", "можно 150")
    refused("функция bash длиннее предела", {"a.sh": ""}, {"a.sh": "f() {\n" + "  :\n" * 150 + "}\n"}, "функция f")
    refused("длинная функция сверх запаса", {"a.py": function("f", 200)}, {"a.py": function("f", 231)}, "можно 230")
    refused("однофамилица длинной функции в соседнем файле", {"a.py": function("main", 400), "b.py": ""},
            {"a.py": function("main", 401), "b.py": function("main", 300)}, "b.py: функция main")
    refused("копия служебной функции bash", {"a.py": ""}, {"scripts/a.sh": "say() { echo; }\n"}, "scripts/lib/say.sh")
    refused("копия служебной функции python", {"a.py": ""}, {"harness/a.py": function("git", 2)}, "scripts/lib/stand.py")
    refused("копия под другим именем", {"a.py": ""}, {"scripts/a.py": function("run_git", 2)}, "scripts/lib/stand.py")
    refused("function без скобок", {"a.py": ""}, {"scripts/a.sh": "function say {\n  :\n}\n"}, "scripts/lib/say.sh")
    refused("скобка тела на следующей строке", {"a.py": ""}, {"scripts/a.sh": "say()\n{\n  :\n}\n"}, "say.sh")
    refused("одна уехавшая функция не покрывает две новые", {"a.py": function("f", 400)},
            {"a.py": "", "b.py": function("f", 400), "c.py": function("f", 400)}, "функция f", "можно 150")
    refused("новое русское имя", {"a.py": ""}, {"scripts/a.py": function("беда", 2)}, "беда", "по-английски")
    refused("файл отметок удалён", {"a.py": "x\n" * 2000}, {MARKS: None}, "удалён")
    refused("строка отметки пропала", {"a.py": "x\n" * 2000, "b.py": "x\n" * 2000}, {MARKS: "b.py: 2000\n"},
            "пропала отметка a.py")
    refused("файл продукта судится по размеру", {"a.py": ""}, {"shop/src/page.ts": "x\n" * 1201}, "shop/src/page.ts")
    refused("поднятая отметка", {"a.py": "x\n" * 2000}, {MARKS: "a.py: 9000\n"}, "отметка a.py поднята")
    refused("отметка коротким файлам впрок", {"a.py": "x\n" * 2000}, {MARKS: "a.py: 2000\nb.py: 9000\n"}, "b.py поднята")
    with repo() as r:
        r.base({"a.py": "x\n" * 2000})
        first, _ = r.commit({"a.py": "x\n" * 2090})
        second, out = r.commit({"a.py": "x\n" * 2180})
        judge.check("запас не копится: второй рост отказан", first and not second and "можно 2100" in out, out[-300:])
    with repo("CODE_FILE_LINES_MAX=\"10\"\nCODE_FUNCTION_LINES_MAX=\"5\"\n") as r:
        r.base({"a.py": ""})
        ok, out = r.commit({"b.py": function("f", 11)})
        judge.check("пределы берутся из harness.conf", not ok and "можно 10" in out and "можно 5" in out, out[-300:])


def passes(judge: Judge, repo) -> None:
    def passed(name: str, base: dict, files: dict) -> None:
        with repo() as r:
            r.base(base)
            ok, out = r.commit(files)
            judge.check(f"проходит: {name}", ok, out[-300:])

    long = function("старая", 400)
    passed("рост в запасе", {"a.py": "x\n" * 2000}, {"a.py": "x\n" * 2100})
    passed("правка без роста", {"a.py": "x\n" * 2000}, {"a.py": "y\n" * 2000})
    passed("перенос длинной функции с русским именем", {"a.py": long + "x\n" * 900}, {"a.py": "x\n" * 900, "b.py": long})
    passed("перенос служебной функции", {"scripts/a.py": function("git", 9), "scripts/b.py": ""},
           {"scripts/a.py": "", "scripts/b.py": function("git", 9)})
    passed("служебная функция в scripts/lib", {"a.py": ""}, {"scripts/lib/new.sh": "say() { echo; }\n"})
    passed("заглушка с отступом и метод", {"a.py": ""},
           {"scripts/t.sh": "(\n  say() { :; }\n)\n", "scripts/t.py": "class A:\n    def git(self):\n        pass\n"})
    passed("код продукта со своей git()", {"a.py": ""}, {"shop/a.py": function("git", 3)})
    with repo() as r:
        r.base({"a.py": ""})
        ok, out = r.commit({"shop/a.py": function("беда", 2)})
        judge.check("русское имя в продукте — предупреждение", ok and "предупреждение" in out and "беда" in out, out[-300:])
    with repo() as r:
        r.base({"a.py": long + "x\n" * 2000})
        split, _ = r.commit({"a.py": "x\n" * 900, "b.py": long})
        ok, out = r.commit({"a.py": long + "x\n" * 2000, "b.py": None})
        judge.check("проходит: возврат разреза, отметки вернулись", split and ok
                    and r.marks() == {"a.py": 2400, "a.py::старая": 400}, f"{r.marks()} {out[-300:]}")
    with repo() as r:
        r.base({"a.py": "x\n" * 4000})
        steps = [r.commit({"a.py": "x\n" * lines})[0] for lines in (4200, 3700, 4200)]
        marks = r.marks()
        ok, out = r.commit({"a.py": "x\n" * 4201})
        judge.check("возврат вернул прежнюю отметку, запас кругами не копится", all(steps)
                    and marks == {"a.py": 4000} and not ok, f"{steps} {marks} {out[-300:]}")
    with repo() as r:
        r.base({"a.py": "x\n" * 4000})
        r.commit({"a.py": "x\n" * 300})
        first, out = r.commit({"a.py": "x\n" * 4000}, paths=("a.py",))
        ok, _ = r.commit({}, paths=("a.py", MARKS))
        judge.check("возврат коммитом по путям: отказ с подсказкой, повтор лёг", not first and f"Добавь {MARKS}" in out
                    and ok and r.marks() == {"a.py": 4000}, f"{r.marks()} {out[-300:]}")
    with repo() as r:
        r.base({"scripts/a.py": "x\n" * 2000})
        r.lay("scripts/a.py", "x\n" * 2500)
        r.git(r.root, "worktree", "add", "-q", "-b", "side", str(r.root.parent / "tree"))
        in_tree, _ = r.commit({"scripts/a.py": "x\n" * 2501}, cwd=r.root.parent / "tree")
        judge.check("копия после обновления: коммит в отдельном дереве берёт опись проекта", in_tree
                    and r.marks("side:") == {"scripts/a.py": 2500}, str(r.marks("side:")))
        ok, out = r.commit({"scripts/a.py": "x\n" * 2501})
        marks = r.marks()
        more, _ = r.commit({"scripts/a.py": "x\n" * 2626})
        judge.check("копия после обновления: своя правка лежит, отметка — длина из пакета", ok
                    and marks == {"scripts/a.py": 2500} and not more, f"{marks} {out[-300:]}")
    with repo() as r:
        # Ветка после rebase на выросший master: HEAD длиннее отметки с запасом, но положил его не пакет.
        r.base({"scripts/a.py": "x\n" * 2000})
        r.lay("scripts/a.py", "x\n" * 2050)
        r.put("scripts/a.py", "x\n" * 2500)
        r.git(r.root, "commit", "-q", "--no-verify", "-am", "rebase")
        ok, out = r.commit({"scripts/a.py": "y\n" + "x\n" * 2499})
        marks = r.marks()
        more, _ = r.commit({"scripts/a.py": "x\n" * 2501})
        judge.check("ветка длиннее отметки с запасом: правка лежит, отметка прежняя, рост отказан", ok
                    and marks == {"scripts/a.py": 2000} and not more, f"{marks} {out[-300:]}")
    with repo() as r:
        r.put("a.py", function("беда", 1500))
        r.install_hook()
        ok, out = r.commit({})
        judge.check("проходит: первый коммит установки, отметки сняты", ok
                    and r.marks() == {"a.py": 1500, "a.py::беда": 1500}, f"{r.marks()} {out[-300:]}")
    passed("собранный файл", {".gitattributes": "api.ts linguist-generated\n"}, {"api.ts": "x\n" * 5000})
    passed("не код", {"a.py": ""}, {"data.yaml": "x: 1\n" * 5000, ".tasks/t/run.py": "x\n" * 5000})
    with repo() as r:
        r.base({"a.py": "x = 1\n" * 2000})
        ok, out = r.commit({"a.py": None, "b.py": "x = 1\n" * 2050})
        judge.check("проходит: переименование, отметка едет с файлом", ok and r.marks() == {"b.py": 2000},
                    f"{r.marks()} {out[-300:]}")


def marks_travel(judge: Judge, repo) -> None:
    """Отметка опускается и едет в том же коммите при любом виде коммита; чужое не задето."""
    def clean(r: Repo, where: Path, expected: str = "") -> bool:
        return r.git(where, "status", "--short") == expected

    with repo() as r:
        r.base({"a.py": "x\n" * 2000, "b.py": "1\n"})
        judge.check("отметки сняты по дереву", r.marks() == {"a.py": 2000}, str(r.marks()))
        ok, out = r.commit({"a.py": "x\n" * 1950})
        judge.check("сокращение в запасе отметку не трогает", ok and r.marks() == {"a.py": 2000}, out[-300:])
        r.put("b.py", "2\n")
        r.git(r.root, "add", "b.py")
        ok, out = r.commit({"a.py": "x\n" * 1700}, paths=("a.py",))
        judge.check("коммит путями: один отказ с подсказкой", not ok and f"Добавь {MARKS}" in out, out[-300:])
        ok, out = r.commit({}, paths=("a.py", MARKS))
        judge.check("повтор с отметками лёг, чужой файл ждёт", ok
                    and r.marks() == r.marks(":") == {"a.py": 1700} and clean(r, r.root, "M  b.py"),
                    f"{r.marks()} {r.marks(':')} {r.git(r.root, 'status', '--short')} {out[-200:]}")
        ok, out = r.commit({"a.py": "x\n" * 1500})
        judge.check("коммит индексом", ok and r.marks() == {"a.py": 1500} and clean(r, r.root), out[-300:])
        own = r.root / ".git/own-index"
        own.write_bytes((r.root / ".git/index").read_bytes())
        ok, out = r.commit({"a.py": "x\n" * 1400}, index=str(own))
        judge.check("коммит личным индексом", ok and r.marks() == {"a.py": 1400} and clean(r, r.root), out[-300:])
        tree = r.root.parent / "tree"
        r.git(r.root, "worktree", "add", "-q", "-b", "side", str(tree))
        ok, out = r.commit({"a.py": "x\n" * 1300}, cwd=tree)
        judge.check("коммит в отдельном дереве", ok and r.marks("side:") == {"a.py": 1300} and clean(r, tree),
                    out[-300:])
        ok, out = r.commit({"a.py": "x\n" * 1100})
        judge.check("файл в пределе — отметка снята", ok and r.marks() == {}, f"{r.marks()} {out[-300:]}")
    with repo() as r:
        r.base({"a.py": "x\n" * 2000, "b.py": "x\n" * 2000})
        r.git(r.root, "rm", "-q", MARKS)
        r.git(r.root, "commit", "-q", "--no-verify", "-m", "копия без отметок")
        r.run(BUILDER)       # обновление оставляет на диске полный список, в git его ещё нет
        ok, _ = r.commit({"a.py": "x\n" * 2010})
        judge.check("копия без файла отметок: первая правка заводит отметку", ok and r.marks() == {"a.py": 2000},
                    str(r.marks()))
        ok, out = r.commit({})
        judge.check("полный список сборщика ложится следующим git add -A", ok
                    and r.marks() == {"a.py": 2000, "b.py": 2000}, f"{r.marks()} {out[-300:]}")


def git_starts(repo, count: int) -> int:
    """Сколько раз гейт запустил git, отказывая коммиту из count длинных файлов; 0 — отказа не было."""
    with repo() as r:
        r.base({f"f{number}.py": "" for number in range(count)})
        for number in range(count):
            r.put(f"f{number}.py", f"x = {number}\n" * 1300)
        r.git(r.root, "add", "-A")
        trace = r.root.parent / "git-trace"
        done = r.run(GATE, GIT_TRACE=str(trace))
        return trace.read_text(encoding="utf-8").count("built-in: git ") if "1300 строк" in done.stdout else 0


def outside_commit(judge: Judge, repo) -> None:
    with repo() as r:
        r.base({"a.py": "x\n" * 2000})
        r.put("a.py", "x\n" * 1500)
        r.git(r.root, "add", "a.py")
        before = r.git(r.root, "write-tree")
        done = r.run(GATE, "--stage")
        judge.check("прогон очереди: отставшая отметка названа, индекс не тронут", done.returncode == 1
                    and "build-code-debt.py" in done.stdout
                    and r.git(r.root, "write-tree") == before, done.stdout + done.stderr)
        judge.check("--проверить: отметки отстали", r.run(BUILDER, "--проверить").returncode == 1)
        r.run(BUILDER)
        text = (r.root / MARKS).read_text(encoding="utf-8")
        judge.check("пересборка опускает отметку и повторяема", "a.py: 1500\n" in text
                    and r.run(BUILDER, "--проверить").returncode == 0, text)
        r.put("a.py", "x\n" * 1540)
        r.run(BUILDER)
        judge.check("пересборка отметку не поднимает", (r.root / MARKS).read_text(encoding="utf-8") == text)
    with repo() as r:
        # Обе стороны унесли длинную функцию в новый файл; строки отметок соседние — конфликт.
        first, second = function("f", 400), function("g", 400)
        r.base({"m.py": first, "n.py": second})
        r.git(r.root, "checkout", "-q", "-b", "side")
        side, _ = r.commit({"n.py": "", "n_part.py": second})
        r.git(r.root, "checkout", "-q", "main")
        main_ok, _ = r.commit({"m.py": "", "m_part.py": first})
        conflict = r.try_git(r.root, "rebase", "main", "side")
        r.git(r.root, "checkout", "--theirs", "--", MARKS)
        built = r.run(BUILDER).returncode == 0 and r.run(BUILDER, "--проверить").returncode == 0
        r.git(r.root, "add", MARKS)
        r.git(r.root, "-c", "core.editor=true", "rebase", "--continue")
        r.git(r.root, "reset", "-q", "--soft", "main")
        done = r.run(GATE)
        judge.check("конфликт отметок в очереди: строки обеих сторон целы", side and main_ok and conflict.returncode
                    and built and done.returncode == 0
                    and r.marks(":") == {"m_part.py::f": 400, "n_part.py::g": 400}, f"{r.marks(':')} {done.stdout}")
    started = {count: git_starts(repo, count) for count in (3, 12)}
    judge.check("отказ: запусков git столько же на 3 файла и на 12", started[3] == started[12] > 0, str(started))
    hook = HOOK.read_text(encoding="utf-8")
    calls = hook.count("|| code_debt_gate\n")
    judge.check("хук зовёт гейт на полном пути и на пути черновика", calls == 2, f"вызовов {calls}")


def main() -> int:
    judge = Judge()

    class repo:                                       # noqa: N801 — читается как with repo()
        def __init__(self, conf: str = "") -> None:
            self.conf = conf

        def __enter__(self) -> Repo:
            self.tmp = tempfile.TemporaryDirectory()
            return Repo(Path(self.tmp.name), self.conf)

        def __exit__(self, *_) -> None:
            self.tmp.cleanup()

    for case in (refusals, passes, marks_travel, outside_commit):
        case(judge, repo)
    print(f"итог: проверок {judge.paths}, провалов {judge.failures}")
    return 1 if judge.failures or not judge.paths else 0


if __name__ == "__main__":
    sys.exit(main())
