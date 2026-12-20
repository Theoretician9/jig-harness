#!/usr/bin/env python3
"""pre-commit-runner.py — тяжёлая часть проверки коммита на втором сервере, когда эта машина занята.

    python3 scripts/pre-commit-runner.py --порог <нагрузка на ядро> --потолок <с> [--нагрузка <число>]
    python3 scripts/pre-commit-runner.py --здесь

Зовёт его pre-commit-gate.sh раньше места тяжёлого пула. Путь тот же, что у ворот очереди слияния:
клиент remote-run.py `ворота` со ступенью pre-commit; коробка runner собирает дерево «HEAD = основа,
индекс = предмет» и гонит в нём pre-commit-gate.sh без гейтов runner.yaml → здесь_pre_commit.
Предмет — коммит дерева ИНДЕКСА поверх HEAD: коммитится индекс, а не рабочее дерево.

Коды: 0 — runner судил зелёным; 1 — красным (вывод коробки напечатан); 10 — идти здешним путём:
порог пуст или не превышен, дверь закрыта, runner недоступен, потолок вышел. Предел (11 клиента)
здесь тоже 10: коммит без вердикта не проходит, и здешний прогон — единственный, кто его даст.

--здесь печатает гейты, которые судит только эта машина (runner.yaml → здесь_pre_commit): их
pre-commit-gate.sh гонит сам после зелёного runner.
--нагрузка — дверь пробы: стенд не может поднять нагрузку машины.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
CLIENT = HERE / "remote-run.py"
GREEN, RED, LOCAL = 0, 1, 10
STAGE = "pre-commit"
IDENTITY = {"GIT_AUTHOR_NAME": "runner-commit", "GIT_AUTHOR_EMAIL": "runner-commit@localhost",
            "GIT_COMMITTER_NAME": "runner-commit", "GIT_COMMITTER_EMAIL": "runner-commit@localhost"}


def here_gates() -> list:
    import yaml
    conf = yaml.safe_load((HERE.parent / "harness" / "config" / "runner.yaml").read_text(encoding="utf-8"))
    return list(conf.get("здесь_pre_commit") or [])


def busy(threshold: str, load: float | None) -> bool:
    """Порог — нагрузка за минуту на одно ядро; пусто — коммит всегда судится здесь."""
    if not threshold:
        return False
    if load is None:
        load = os.getloadavg()[0] / (os.cpu_count() or 1)
    return load > float(threshold)


def git(*args: str, env: dict | None = None) -> str:
    """Окружение вызывающего целиком: GIT_INDEX_FILE обёртки коммита оркестратора — его индекс."""
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True,
                          env={**os.environ, **(env or {})}).stdout.strip()


def index_commit() -> tuple[str, str]:
    """(основа, предмет): HEAD и коммит дерева индекса поверх него, ни на какой ветке."""
    base = git("rev-parse", "HEAD")
    tree = git("write-tree")
    return base, git("commit-tree", tree, "-p", base, "-m", "индекс коммита для runner", env=IDENTITY)


def ask_runner(base: str, subject: str, ceiling: int, out: Path) -> dict | None:
    """Ответ клиента или None — идти здешним путём; причина недоступности печатается как есть."""
    stages = json.dumps([{"имя": STAGE, "потолок_с": ceiling}], ensure_ascii=False)
    done = subprocess.run([sys.executable, str(CLIENT), "ворота", "--основа", base, "--предмет", subject,
                           "--база", base, "--ступени", stages, "--итог-в", str(out)],
                          stdin=subprocess.DEVNULL, capture_output=True, text=True)
    sys.stderr.write("".join(f"{line}\n" for line in done.stderr.splitlines()
                             if line.startswith("runner недоступен")))
    if done.returncode != 0:
        if done.returncode not in (LOCAL, 11):
            print(f"runner недоступен: клиент вышел с кодом {done.returncode} — проверка здесь", file=sys.stderr)
        return None
    try:
        return json.loads(done.stdout)
    except ValueError:
        return None


def verdict(answer: dict, out: Path) -> int:
    step = next((s for s in answer.get("ступени", []) if s.get("имя") == STAGE), {})
    code = step.get("код")
    if not isinstance(code, int):
        print("[pre-commit] итог runner без ступени pre-commit — проверка здесь", file=sys.stderr)
        return LOCAL
    log = out / f"вывод-{STAGE}.log"
    sys.stdout.write(log.read_text(encoding="utf-8", errors="replace") if log.is_file() else "")
    word = "зелёный" if code == 0 else f"красный (код {code})"
    print(f"[pre-commit] runner: pre-commit {word}, {round(step.get('секунд', 0))} с")
    return GREEN if code == 0 else RED


def main() -> int:
    parser = argparse.ArgumentParser(prog="pre-commit-runner.py")
    parser.add_argument("--здесь", action="store_true")
    parser.add_argument("--порог", default="")
    parser.add_argument("--потолок", type=int, default=5400)
    parser.add_argument("--нагрузка", type=float)
    args = vars(parser.parse_args())
    if args["здесь"]:
        print(" ".join(here_gates()))
        return 0
    if not busy(args["порог"], args["нагрузка"]):
        return LOCAL
    print(f"[pre-commit] машина занята (нагрузка на ядро выше {args['порог']}) — тяжёлая часть на runner")
    base, subject = index_commit()
    with tempfile.TemporaryDirectory(prefix="pre-commit-runner-") as tmp:
        answer = ask_runner(base, subject, args["потолок"], Path(tmp))
        return LOCAL if answer is None else verdict(answer, Path(tmp))


if __name__ == "__main__":
    sys.exit(main())
