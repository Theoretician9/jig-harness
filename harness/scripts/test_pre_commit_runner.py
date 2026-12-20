#!/usr/bin/env python3
"""test_pre_commit_runner.py — проверка коммита помощника на runner, когда машина занята.

Стенд: свой git-репозиторий и каталог tool/ с копией scripts/pre-commit-runner.py, рядом подставной
клиент remote-run.py (пишет свои доводы в calls.jsonl, отвечает по FAKE_MODE: зелёный, красный,
недоступен — 10, предел — 11) и копия harness/config/runner.yaml. Боевой runner не зовётся.

Что проба ждёт (контракт):
  * порог пуст или нагрузка не выше порога — код 10, клиент не зван (здешний путь как прежде);
  * нагрузка выше — клиент `ворота` с одной ступенью pre-commit, основа = HEAD, база = HEAD,
    предмет — коммит с деревом ИНДЕКСА (не рабочего дерева) и родителем HEAD; свой
    GIT_INDEX_FILE вызывающего соблюдён;
  * зелёный — код 0 и вывод коробки; красный — код 1 и вывод коробки; 10 и 11 клиента — код 10;
  * --здесь — ровно runner.yaml → здесь_pre_commit;
  * pre-commit-gate.sh --selftest-runner: после зелёного runner гейт вне «здесь» не валит, гейт
    «здесь» валит; RUNNER_JUDGED из окружения не действует.

    python3 scripts/test_pre_commit_runner.py
Код возврата: 0 — все случаи ок, 1 — есть ПЛОХО.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
# Дверь пробы мутаций: проверяемая копия помощника вместо живого файла.
HELPER = Path(os.environ.get("HARNESS_PRE_COMMIT_RUNNER") or SCRIPTS / "pre-commit-runner.py")
GATE = Path(os.environ.get("HARNESS_PRE_COMMIT_GATE") or SCRIPTS / "pre-commit-gate.sh")

FAKE_CLIENT = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
argv = sys.argv[1:]
with open(os.environ["FAKE_CALLS"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps(argv, ensure_ascii=False) + "\n")
mode = os.environ.get("FAKE_MODE", "green")
if mode == "unavailable":
    print("runner недоступен: стенд — прогон локально", file=sys.stderr)
    sys.exit(10)
out = Path(argv[argv.index("--итог-в") + 1])
code = {"green": 0, "red": 1}.get(mode, 0)
(out / "вывод-pre-commit.log").write_text(f"вывод коробки {mode}\n", encoding="utf-8")
answer = {"машина": "runner", "исход": "предел" if mode == "limit" else "готов",
          "ступени": [{"имя": "pre-commit", "код": code, "секунд": 3.0}]}
print(json.dumps(answer, ensure_ascii=False))
sys.exit(11 if mode == "limit" else 0)
'''

failures: list[str] = []
paths = 0


def check(name: str, expected, actual) -> None:
    global paths
    paths += 1
    if expected == actual:
        print(f"  ок    {name}")
    else:
        failures.append(name)
        print(f"  ПЛОХО {name}: ждали «{expected}», вышло «{actual}»")


def git(repo: Path, *args: str, env: dict | None = None) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True,
                          env={**os.environ, **(env or {})}).stdout.strip()


class Stand:
    def __init__(self, base: Path):
        self.tool = base / "tool"
        (self.tool / "scripts").mkdir(parents=True)
        (self.tool / "harness" / "config").mkdir(parents=True)
        shutil.copy2(HELPER, self.tool / "scripts" / "pre-commit-runner.py")
        (self.tool / "scripts" / "remote-run.py").write_text(FAKE_CLIENT, encoding="utf-8")
        shutil.copy2(ROOT / "harness" / "config" / "runner.yaml", self.tool / "harness" / "config" / "runner.yaml")
        self.calls = base / "calls.jsonl"
        self.repo = base / "repo"
        os.environ.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        subprocess.run(["git", "init", "-q", "-b", "master", str(self.repo)], check=True)
        ident = ["-c", "user.name=стенд", "-c", "user.email=stand@localhost"]
        (self.repo / "a.txt").write_text("основа\n", encoding="utf-8")
        git(self.repo, "add", "a.txt")
        git(self.repo, *ident, "commit", "-q", "-m", "основа")
        (self.repo / "a.txt").write_text("в индексе\n", encoding="utf-8")
        git(self.repo, "add", "a.txt")
        (self.repo / "a.txt").write_text("только в дереве\n", encoding="utf-8")

    def run(self, *args: str, mode: str = "green", env: dict | None = None) -> subprocess.CompletedProcess:
        self.calls.unlink(missing_ok=True)
        return subprocess.run([sys.executable, str(self.tool / "scripts" / "pre-commit-runner.py"), *args],
                              cwd=self.repo, capture_output=True, text=True,
                              env={**os.environ, "FAKE_CALLS": str(self.calls), "FAKE_MODE": mode, **(env or {})})

    def called(self) -> list:
        if not self.calls.is_file():
            return []
        return [json.loads(line) for line in self.calls.read_text(encoding="utf-8").splitlines()]


def value(argv: list, key: str) -> str:
    return argv[argv.index(key) + 1] if key in argv else ""


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        stand = Stand(Path(tmp))
        head = git(stand.repo, "rev-parse", "HEAD")
        index_tree = git(stand.repo, "write-tree")

        done = stand.run("--порог", "", "--нагрузка", "9")
        # ловит: пустой порог отправляет всё на runner — ключ не выключает путь.
        check("порог пуст: код 10, клиент не зван", (10, []), (done.returncode, stand.called()))
        done = stand.run("--порог", "2", "--нагрузка", "1.5")
        # ловит: порог не сравнивается — свободная машина ждала бы runner.
        check("нагрузка ниже порога: код 10, клиент не зван", (10, []), (done.returncode, stand.called()))

        done = stand.run("--порог", "2", "--нагрузка", "4.4", "--потолок", "900")
        calls = stand.called()
        argv = calls[0] if calls else []
        check("занята, зелёный: код 0", 0, done.returncode)
        check("клиент зван один раз видом «ворота»", (1, "ворота"), (len(calls), argv[0] if argv else ""))
        check("ступени: одна pre-commit с потолком", [{"имя": "pre-commit", "потолок_с": 900}],
              json.loads(value(argv, "--ступени") or "null"))
        check("основа и база — HEAD", (head, head), (value(argv, "--основа"), value(argv, "--база")))
        subject = value(argv, "--предмет")
        tree = git(stand.repo, "rev-parse", f"{subject}^{{tree}}") if subject else ""
        parent = git(stand.repo, "rev-parse", f"{subject}^") if subject else ""
        # ловит: предмет — снимок рабочего дерева: судилось бы не то, что коммитится.
        check("предмет: дерево индекса, родитель HEAD", (index_tree, head), (tree, parent))
        check("зелёный: вывод коробки напечатан", True, "вывод коробки green" in done.stdout)

        done = stand.run("--порог", "2", "--нагрузка", "4.4", mode="red")
        check("красный: код 1 и вывод коробки", (1, True), (done.returncode, "вывод коробки red" in done.stdout))
        done = stand.run("--порог", "2", "--нагрузка", "4.4", mode="unavailable")
        check("недоступен: код 10, причина вслух", (10, True),
              (done.returncode, "runner недоступен" in done.stderr))
        done = stand.run("--порог", "2", "--нагрузка", "4.4", mode="limit")
        check("предел runner: код 10 — коммит судится здесь", 10, done.returncode)

        own_index = Path(tmp) / "own-index"
        git(stand.repo, "read-tree", "HEAD", env={"GIT_INDEX_FILE": str(own_index)})
        done = stand.run("--порог", "2", "--нагрузка", "4.4", env={"GIT_INDEX_FILE": str(own_index)})
        calls = stand.called()
        subject = value(calls[0], "--предмет") if calls else ""
        tree = git(stand.repo, "rev-parse", f"{subject}^{{tree}}") if subject else ""
        # ловит: индекс берётся общий — оркестратор со своим индексом коммитил бы одно, а судилось другое.
        check("свой GIT_INDEX_FILE: дерево предмета — из него", git(stand.repo, "rev-parse", "HEAD^{tree}"), tree)

        import yaml
        wanted = (yaml.safe_load((ROOT / "harness" / "config" / "runner.yaml").read_text(encoding="utf-8"))
                  or {}).get("здесь_pre_commit") or []
        done = stand.run("--здесь")
        check("--здесь: runner.yaml → здесь_pre_commit", (0, wanted), (done.returncode, done.stdout.split()))

    gate = subprocess.run(["bash", str(GATE), "--selftest-runner"], capture_output=True, text=True,
                          env={**os.environ, "RUNNER_JUDGED": "1", "HEAVY_SLOT_HELD": "1"})
    check("pre-commit-gate.sh --selftest-runner: код 0", 0, gate.returncode)
    if gate.returncode:
        print((gate.stdout + gate.stderr)[-1500:])

    print(f"ИТОГ test_pre_commit_runner: {'зелёный' if not failures else 'КРАСНЫЙ'} "
          f"(путей {paths}, ПЛОХО {len(failures)})")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
