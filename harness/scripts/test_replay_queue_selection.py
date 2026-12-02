#!/usr/bin/env python3
"""Проба: повтор выбора очереди по слияниям меряет рост суммы проверок честно.

    python3 scripts/test_replay_queue_selection.py

Почему. Правка правил выбора (`scripts/select-checks.py`) меняет, сколько проверок очередь
гонит на каждое слияние. Мера — повтор старых и новых правил на одних и тех же слияниях
(спека «master всегда зелёный» §4.4, ревью Н-8): файлы слияния восстанавливаются по полю
`дерево` журнала очереди и трейлеру `Dev-Map:` истории master, запись годна, только если
число файлов совпало с полем `файлов`. Ошибка любого шага — код 2, а не «рост 0».

Стенд свой: временный git-репозиторий с веткой master, журнал-образец и подставные выборы.
Боевой журнал очереди проба не читает: его записи меняются каждый час.

    init   (без трейлера) scripts/select-checks.py «старый», scripts/stand_helper.py
    A      Dev-Map: t.one    a.txt
    B, C   Dev-Map: t.two    b.txt, c.txt          — одно слияние из двух коммитов
    D      (без трейлера)    d.txt                 — группа пуста, запись негодна
    E      Dev-Map: t.three  .tasks/т/спека.md     — путь с кириллицей
    G      Dev-Map: t.four   g1.txt, g2.txt        — журнал говорит «файлов: 3», негодна

«Старый» выбор печатает по имени на файл и грузит соседа `stand_helper.py` из СВОЕГО
каталога (как настоящий грузит gates_cache.py и check-who-calls.py); в рабочем дереве он
после коммита испорчен — печатает по два имени, так что сумма «старых» по рабочему файлу
выйдет 8, а по ревизии — 4. «Новый» — то же плюс имя `x` на `c.txt`: сумма 5, рост 25,0 %.

Дверь мутаций: REPLAY_SELECTION_UNDER_TEST — путь судимого replay-queue-selection.py
(мутировать КОПИЮ). Код возврата: 0 — зелёная, 1 — красная.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SUBJECT = Path(os.environ.get("REPLAY_SELECTION_UNDER_TEST") or HERE / "replay-queue-selection.py")
CALLS_ENV = "REPLAY_STAND_CALLS"
CYRILLIC = ".tasks/т/спека.md"

# Подставной выбор: разбирает доводы так же, как очередь зовёт настоящий
# (`--корень R --очередь --имена --файлы f…`), и пишет, что получил, в журнал вызовов.
SELECT_HEAD = r'''import os, sys
from pathlib import Path
args = sys.argv[1:]
at = args.index("--файлы") + 1
files = []
for a in args[at:]:
    if a.startswith("--"):
        break
    files.append(a)
calls = os.environ.get("REPLAY_STAND_CALLS")
if calls:
    with open(calls, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"кто": WHO, "каталог": str(Path(__file__).parent), "файлы": files},
                            ensure_ascii=False) + "\n")
'''
OLD_SELECT = ("import json\nWHO = 'старый'\n" + SELECT_HEAD + r'''
helper = {}
exec((Path(__file__).parent / "stand_helper.py").read_text(encoding="utf-8"), helper)
names = [helper["PREFIX"] + Path(f).name for f in files]
''' + "COPIES\nprint('|'.join(names))\n")
OLD_COMMITTED = OLD_SELECT.replace("COPIES\n", "")
OLD_WORKING = OLD_SELECT.replace("COPIES\n", "names = names + [n + '-2' for n in names]\n")
NEW_SELECT = ("import json\nWHO = 'новый'\n" + SELECT_HEAD + r'''
names = ["n-" + Path(f).name for f in files] + (["x"] if "c.txt" in files else [])
print("|".join(names))
''')
BROKEN_SELECT = "import sys\nprint('выбор: разбор проверок пуст', file=sys.stderr)\nsys.exit(2)\n"

checked = failed = 0


def check(name: str, expected, actual) -> None:
    global checked, failed
    checked += 1
    if expected == actual:
        print(f"  ок    {name}")
    else:
        failed += 1
        print(f"  ПЛОХО {name}: ждали «{expected}», вышло «{actual}»")


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "core.quotepath=false", "-C", str(repo), *args],
                          capture_output=True, text=True, check=True).stdout.strip()


def commit(repo: Path, files: dict[str, str], message: str) -> str:
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        git(repo, "add", "--", rel)
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def tree(repo: Path, rev: str) -> str:
    return git(repo, "rev-parse", f"{rev}^{{tree}}")


def side_tree(repo: Path) -> str:
    """Дерево, которого нет ни в одном коммите master: слияние «в чужую ветку»."""
    extra = repo / "side.txt"
    extra.write_text("side\n", encoding="utf-8")
    git(repo, "add", "--", "side.txt")
    written = git(repo, "write-tree")
    git(repo, "rm", "-q", "--cached", "--", "side.txt")
    extra.unlink()
    return written


def make_repo(repo: Path) -> dict[str, str]:
    repo.mkdir()
    git(repo, "init", "-q", "-b", "master")
    git(repo, "config", "user.email", "proba@stand")
    git(repo, "config", "user.name", "proba")
    sha = {"init": commit(repo, {"scripts/select-checks.py": OLD_COMMITTED,
                                 "scripts/stand_helper.py": "PREFIX = 'n-'\n"}, "init")}
    sha["A"] = commit(repo, {"a.txt": "a\n"}, "A\n\nDev-Map: t.one")
    sha["B"] = commit(repo, {"b.txt": "b\n"}, "B\n\nDev-Map: t.two")
    sha["C"] = commit(repo, {"c.txt": "c\n"}, "C\n\nDev-Map: t.two")
    sha["D"] = commit(repo, {"d.txt": "d\n"}, "D без трейлера")
    sha["E"] = commit(repo, {CYRILLIC: "спека\n"}, "E\n\nDev-Map: t.three")
    sha["G"] = commit(repo, {"g1.txt": "g\n", "g2.txt": "g\n"}, "G\n\nDev-Map: t.four")
    # Рабочий файл расходится с ревизией: повтор обязан брать старый выбор из git show.
    (repo / "scripts/select-checks.py").write_text(OLD_WORKING, encoding="utf-8")
    return sha


def record(ts: str, task: str, files: int, tree_sha: str | None) -> str:
    data = {"код": 0, "итог": "слито", "ветка": "<СКРЫТО>", "sha_до": "<СКРЫТО>",
            "sha_после": "<СКРЫТО>", "файлов": files, "выбор": []}
    if tree_sha is not None:
        data["дерево"] = tree_sha
    return json.dumps({"v": 1, "ts": ts, "src": "scripts/merge-queue.py", "event": "mq.слито",
                       "outcome": "ok", "task": task, "data": data}, ensure_ascii=False)


def make_journal(path: Path, repo: Path, sha: dict[str, str]) -> None:
    lines = [
        record("2026-11-19T23:59:00+05:00", "t.one", 1, tree(repo, sha["A"])),   # до диапазона
        record("2026-11-21T10:00:00+05:00", "t.two", 2, tree(repo, sha["C"])),   # годна: B+C
        record("2026-11-21T11:00:00+05:00", "t.one", 1, tree(repo, sha["A"])),   # годна
        record("2026-11-22T10:00:00+05:00", "t.d", 1, tree(repo, sha["D"])),     # группа пуста
        record("2026-11-25T23:10:00+05:00", "t.three", 1, tree(repo, sha["E"])), # годна, кириллица
        record("2026-11-23T10:00:00+05:00", "t.four", 3, tree(repo, sha["G"])),  # 2 ≠ 3
        record("2026-11-23T11:00:00+05:00", "t.side", 1, side_tree(repo)),       # не в master
        record("2026-11-24T10:00:00+05:00", "t.nodtree", 1, None),               # без дерева
        record("2026-11-26T00:05:00+05:00", "t.one", 1, tree(repo, sha["A"])),   # после диапазона
        json.dumps({"v": 1, "ts": "2026-11-22T12:00:00+05:00", "event": "mq.красно",
                    "task": "t.red", "data": {"файлов": 1}}, ensure_ascii=False),
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def run(repo: Path, journal: Path, new: Path, calls: Path, *extra: str) -> tuple:
    """(код, stdout, stderr); субъекта нет — код None: код 2 питона «нет файла» не должен
    сойти за честный отказ повтора."""
    if not SUBJECT.is_file():
        return None, "", f"нет субъекта {SUBJECT}"
    env = dict(os.environ, **{CALLS_ENV: str(calls)})
    proc = subprocess.run([sys.executable, "-I", str(SUBJECT), "--журнал", str(journal),
                           "--с", "2026-11-20", "--по", "2026-11-25", "--старый", "master",
                           "--новый", str(new), "--корень", str(repo), *extra],
                          capture_output=True, text=True, timeout=120, env=env)
    return proc.returncode, proc.stdout, proc.stderr


def lines_starting(text: str, head: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip().startswith(head)]


def read_calls(calls: Path) -> list[dict]:
    if not calls.is_file():
        return []
    return [json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines() if line]


def main() -> int:
    if not SUBJECT.is_file():
        print(f"ПЛОХО: нет {SUBJECT} — повтор судить нечем, все случаи ниже красные")
    with tempfile.TemporaryDirectory(prefix="proba-replay-") as raw:
        base = Path(raw)
        repo = base / "repo"
        sha = make_repo(repo)
        journal = base / "merge-queue.jsonl"
        make_journal(journal, repo, sha)
        new, broken = base / "new-select.py", base / "broken-select.py"
        new.write_text(NEW_SELECT, encoding="utf-8")
        broken.write_text(BROKEN_SELECT, encoding="utf-8")
        calls = base / "calls.jsonl"

        print("── стенд ──")
        first_parent = git(repo, "log", "--first-parent", "--format=%H", "master").split()
        check("стенд: в master 7 коммитов", 7, len(first_parent))
        check("стенд: рабочий «старый» расходится с ревизией", True,
              git(repo, "show", "master:scripts/select-checks.py")
              != (repo / "scripts/select-checks.py").read_text(encoding="utf-8"))

        print("── выборка и сумма ──")
        code, out, err = run(repo, journal, new, calls, "--порог", "10", "--минимум", "1")
        c9 = sha["C"][:9]
        check("БОЛЬНОЙ: группа коммитов с одним трейлером — файлы объединены (C: b.txt и c.txt), "
              "запись годна", [f"t.two {c9}: +1 x"], lines_starting(out, "t.two "))
        check("строка выборки: годных 3 из 7 в датах (с деревом 6, в master 5, сверка 3)",
              ["выборка: 3 из 7 (с деревом 6, дерево в master 5, сверка числа файлов 3)"],
              lines_starting(out, "выборка:"))
        check("сумма: старые 4, новые 5, рост 25,0 % (порог 10 %)",
              ["сумма: старые 4, новые 5, рост 25,0 % (порог 10 %)"], lines_starting(out, "сумма:"))
        check("рост выше порога — код 1", 1, code)
        check("строки слияний — только с ростом (t.one, t.three без строки)", [],
              lines_starting(out, "t.one ") + lines_starting(out, "t.three "))
        code_hi, out_hi, _ = run(repo, journal, new, calls, "--порог", "30", "--минимум", "1")
        check("рост не выше порога 30 — код 0, та же сумма",
              (0, ["сумма: старые 4, новые 5, рост 25,0 % (порог 30 %)"]),
              (code_hi, lines_starting(out_hi, "сумма:")))

        print("── выборка мала ──")
        code, out, err = run(repo, journal, new, calls, "--порог", "50", "--минимум", "4")
        check("--минимум 4 при выборке 3 — код 2 и слово «выборка»", (2, True),
              (code, "выборка" in out + err))
        code, out, err = run(repo, journal, new, calls, "--порог", "50")
        check("минимум по умолчанию 40 — выборка 3: код 2 и слово «выборка»", (2, True),
              (code, "выборка" in out + err))

        print("── старый выбор из ревизии ──")
        calls.unlink(missing_ok=True)
        code, out, _ = run(repo, journal, new, calls, "--порог", "50", "--минимум", "1")
        old_calls = [c for c in read_calls(calls) if c["кто"] == "старый"]
        check("--старый master: сумма старых по ревизии (4), а не по рабочему файлу (8)",
              (0, True), (code, any(line.startswith("сумма: старые 4,") for line in out.splitlines())))
        check("старый выбор зовётся не из рабочего scripts/ корня", (True, False),
              (bool(old_calls), any(c["каталог"] == str(repo / "scripts") for c in old_calls)))

        print("── счёт файлов и кириллица ──")
        given = sorted({f for c in read_calls(calls) for f in c["файлы"]})
        check("выбор получил ровно файлы годных слияний", sorted(["a.txt", "b.txt", "c.txt", CYRILLIC]),
              given)
        check(f"путь с кириллицей ({CYRILLIC}) — буквами, не байтами", (True, False),
              (CYRILLIC in given, any("\\" in f or f.startswith('"') for f in given)))

        print("── отказы — код 2, не сумма 0 ──")
        code, out, err = run(repo, journal, broken, calls, "--порог", "50", "--минимум", "1")
        check("подставной выбор с кодом 2 — повтор код 2, строки «сумма:» нет", (2, []),
              (code, lines_starting(out, "сумма:")))
        code, out, err = run(repo, base / "нет-журнала.jsonl", new, calls, "--минимум", "1")
        check("журнал не читается — код 2 и слово «журнал»", (2, True), (code, "журнал" in out + err))
        not_repo = base / "не-репозиторий"
        not_repo.mkdir()
        code, out, err = run(not_repo, journal, new, calls, "--минимум", "1")
        check("корень не git — код 2, строки «сумма:» нет", (2, []), (code, lines_starting(out, "сумма:")))

    print(f"итог: {'зелёный' if failed == 0 else 'КРАСНЫЙ'} ({checked} проверок, неудач {failed})")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
