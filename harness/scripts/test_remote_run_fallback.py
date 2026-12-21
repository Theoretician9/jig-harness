#!/usr/bin/env python3
"""test_remote_run_fallback.py — клиент runner не уходит в fallback из-за чужой версии и не прячет причину отказа.

Замер 21.12 (runner.jsonl, 24 ч): 18 событий runner.fallback, и все — от самотеста publish.sh
(проверка «публикация»): ход поезда в его процессе читал RUNNER_KINDS машины и звал настоящий
remote-run.py с sha своего двора. Двор не проект машины: push падал «bad object» (15 раз), sha пакета
двора не находился в пакете машины (3 раза). Runner был доступен, работа не терялась — терялась мера.

Случаи (стенд — тот же, что у test_remote_run.py: копия клиента вне PROJECT_DIR, подставной ssh,
настоящий вход runner, голые репозитории стенда):
  (а) ворота с sha основы/предмета, которого нет в проекте — runner не зовётся (ни одного ssh),
      причина называет sha и место, события runner.fallback нет, код 10 (вызывающий идёт здесь);
  (б) ворота с --пакет, которого нет в пакете — так же;
  (в) runner отказал в push (хук стенда) — причина в fallback несёт строку отказа, а не только
      «failed to push some refs»;
  (г) самотест publish.sh гасит RUNNER_KINDS до хода поезда в своём процессе;
  (д) контроль: годные sha — прогон на runner, код 0.

Механизм — из двери HARNESS_REMOTE_RUN (путь копии под мутацией), иначе рядом с пробой.

    python3 scripts/test_remote_run_fallback.py
Код возврата: 0 — все случаи ок, 1 — есть ПЛОХО.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
PUBLISH = Path(os.environ.get("HARNESS_PUBLISH") or SCRIPTS / "publish.sh")


def load_stand_module():
    spec = importlib.util.spec_from_file_location("test_remote_run", SCRIPTS / "test_remote_run.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


trr = load_stand_module()
git = trr.git
from selftest_cases import Cases  # noqa: E402  (путь lib дал test_remote_run)


def foreign_commit(root: Path) -> str:
    """Коммит чужого репозитория: в проекте и пакете стенда его нет (двор самотеста publish.sh)."""
    other = root / "чужой-двор"
    other.mkdir()
    git(other, "init", "-q", "-b", "master")
    (other / "двор.txt").write_text("двор\n", encoding="utf-8")
    git(other, "add", "-A")
    git(other, "commit", "-q", "-m", "двор")
    return git(other, "rev-parse", "HEAD")


def gates_run(st, **sha):
    out = st.root / "итог"
    args = ["ворота", "--основа", sha.get("основа", st.shas["основа"]),
            "--предмет", sha.get("предмет", st.shas["предмет"]), "--база", st.shas["база"],
            "--ступени", json.dumps(trr.GATE_STEPS, ensure_ascii=False), "--итог-в", str(out)]
    if "пакет" in sha:
        args += ["--пакет", sha["пакет"]]
    return st.run(*args)


def fallbacks(st) -> list[str]:
    return [e.get("data", {}).get("причина", "") for e in st.events() if e.get("event") == "runner.fallback"]


def foreign_view(st, done, sha: str) -> tuple:
    """(код, ssh-вызовов, событий fallback, stderr называет sha) — что видят вызывающий и журнал."""
    return (done.returncode, len(st.calls()), len(fallbacks(st)), sha[:12] in done.stderr)


def case_foreign_subject(check, roots: list) -> None:
    # Поломка: клиент сперва спрашивает «готов» и шлёт push, а чужую версию узнаёт по отказу git —
    # ssh на runner, событие fallback в журнале runner и немая причина «failed to push some refs».
    root, st = trr.with_server()
    roots.append(root)
    sha = foreign_commit(root)
    done = gates_run(st, основа=sha, предмет=sha)
    check("(а) чужой sha основы/предмета — код 10, ssh 0, fallback 0, sha назван",
          (10, 0, 0, True), foreign_view(st, done, sha))


def case_foreign_package(check, roots: list) -> None:
    # Поломка: sha пакета ищется после «готов» и уходит в fallback «Needed a single revision».
    root, st = trr.with_server()
    roots.append(root)
    sha = foreign_commit(root)
    done = gates_run(st, пакет=sha)
    check("(б) чужой sha пакета — код 10, ssh 0, fallback 0, sha назван",
          (10, 0, 0, True), foreign_view(st, done, sha))


def case_push_refused_reason(check, roots: list) -> None:
    # Поломка: в причину идёт только последняя строка git push — «failed to push some refs»,
    # а чем отказал runner (хук, место, распаковка), журнал не знает.
    root, st = trr.with_server()
    roots.append(root)
    hook = st.server / "repo" / "project.git" / "hooks" / "pre-receive"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho 'отказ стенда: места нет' >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    done = gates_run(st)
    reasons = fallbacks(st)
    check("(в) отказ runner в push — код 10, причина fallback несёт строку отказа хука",
          (10, True), (done.returncode, bool(reasons) and "отказ стенда: места нет" in reasons[-1]))


def case_publish_selftest_blanks_kinds(check) -> None:
    # Поломка: самотест publish.sh держит RUNNER_KINDS машины, и ход поезда в его процессе
    # (train_gates → выбор на runner) шлёт sha двора на настоящий runner.
    text = PUBLISH.read_text(encoding="utf-8")
    start = text.find('if [ "${1:-}" = "--selftest" ]; then')
    block = text[start:] if start >= 0 else ""
    blank = re.search(r'^\s*RUNNER_KINDS=""', block, re.MULTILINE)
    train = re.search(r"^\s*train_gates ", block, re.MULTILINE)
    check("(г) самотест publish.sh гасит RUNNER_KINDS до первого хода поезда в своём процессе",
          (True, True), (bool(blank), bool(blank and train and blank.start() < train.start())))


def case_control(check, roots: list) -> None:
    root, st = trr.with_server()
    roots.append(root)
    done = gates_run(st)
    check("(д) контроль: свои sha — прогон на runner, код 0, fallback 0",
          (0, 0), (done.returncode, len(fallbacks(st))))


def main() -> int:
    cases = Cases()
    roots: list = []
    try:
        print("клиент runner: чужая версия и причина отказа")
        case_foreign_subject(cases.check, roots)
        case_foreign_package(cases.check, roots)
        case_push_refused_reason(cases.check, roots)
        case_publish_selftest_blanks_kinds(cases.check)
        case_control(cases.check, roots)
    finally:
        for root in roots:
            shutil.rmtree(root, ignore_errors=True)
    print(f"test_remote_run_fallback: {'зелёный' if cases.ok else 'КРАСНЫЙ'} "
          f"({cases.paths} случаев, ПЛОХО {cases.failures})")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
