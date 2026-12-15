#!/usr/bin/env python3
"""test_runner_entry_alarm.py — тревога устаревшего входа runner в клиенте (scripts/remote-run.py, `готов`).

Вход runner обновляет только root на втором сервере (runner-setup.sh): клиент, увидев sha_якоря ≠
master, обязан завести тревогу runner-entry:stale с хешем master и попросить кнопку «обновление-runner»
на этот хеш (не root-команду владельцу: спека-обновление-runner.md, S-01), а увидев свежий вход —
снять тревогу. Исход «готов» тревога не меняет: устаревший — код 10 и прогон локально,
свежий — код 0; отсутствующий или падающий писатель тревог исхода тоже не меняет.

Стенд — Stand пробы test_remote_run.py (копия клиента вне PROJECT_DIR, свой паспорт, подставной ssh
с ответом «готов» по договору входа). Писатель тревог подставлен дверью RUNNER_ENTRY_ALERT_TASK:
пишет свои доводы строкой JSON в файл стенда. Проситель кнопки — дверью RUNNER_ENTRY_ASK, тем же
подставным. Журнал тревог стенда — $LOG_DIR стенда.

Механизм — из двери HARNESS_REMOTE_RUN (путь копии под мутацией), иначе рядом с пробой.

    python3 scripts/test_runner_entry_alarm.py
Код возврата: 0 — все случаи ок, 1 — есть ПЛОХО.
"""
from __future__ import annotations

import importlib.util
import json
import shutil
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS / "lib"))
import cards  # noqa: E402
from selftest_cases import Cases  # noqa: E402

_spec = importlib.util.spec_from_file_location("test_remote_run", SCRIPTS / "test_remote_run.py")
stand_lib = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(stand_lib)

KEY = "runner-entry:stale"
STALE_SHA = "0" * 64

# Подставной писатель тревог: доводы — в alert-calls.jsonl рядом с собой; метка writer-fails — падает.
FAKE_WRITER = r'''#!/usr/bin/env python3
import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(here, "alert-calls.jsonl"), "a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\n")
if os.path.exists(os.path.join(here, "writer-fails")):
    raise RuntimeError("писатель тревог упал")
'''


def stand(writer: str = "ok"):
    """writer: ok — подставной пишет доводы; fails — пишет и падает; missing — файла нет."""
    root, st = stand_lib.with_stand()
    alert_dir = root / "alert"
    alert_dir.mkdir()
    if writer != "missing":
        (alert_dir / "alert-task.py").write_text(FAKE_WRITER, encoding="utf-8")
    if writer == "fails":
        (alert_dir / "writer-fails").touch()
    st.env["RUNNER_ENTRY_ALERT_TASK"] = str(alert_dir / "alert-task.py")
    # Проситель кнопки всегда подставной: настоящий ask-consent писал бы в журнал запросов машины.
    ask_dir = root / "ask"
    ask_dir.mkdir()
    (ask_dir / "alert-task.py").write_text(FAKE_WRITER, encoding="utf-8")
    st.env["RUNNER_ENTRY_ASK"] = str(ask_dir / "alert-task.py")
    return root, st


def ask_calls(root: Path) -> list[list[str]]:
    path = root / "ask" / "alert-calls.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def alert_calls(root: Path) -> list[list[str]]:
    path = root / "alert" / "alert-calls.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def stale(st) -> None:
    st.scenario(stdout=json.dumps(st.ready(sha_якоря=STALE_SHA)))


def open_alarm(st, how: str) -> bool:
    """Тревога открыта журналом (заведена) или очередью доноса; возврат — открыта ли по судье карт."""
    if how == "журнал":
        row = {"ts": "2026-12-02T12:00:00+05:00", "ключ": KEY, "событие": "заведена",
               "id": "hr.stand", "сторож": "runner-entry", "почему": ""}
        (st.log / cards.JOURNAL_NAME).write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
        return cards.key_state([json.dumps(row, ensure_ascii=False)], KEY) == "открыта"
    row = {"ts": "2026-12-02T12:00:00+05:00", "key": KEY, "title": "т", "text": "т",
           "line": "harness", "watcher": "runner-entry"}
    (st.log / cards.QUEUE_NAME).write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
    return True


def outcome(st, done) -> tuple:
    """(код, строка «— прогон локально» есть, причина начинается с «вход устарел», трассировки нет)."""
    line, reason, code = stand_lib.fallback_reason(st, done)
    return (code, line, bool(reason) and reason.startswith("вход устарел"), "Traceback" not in done.stderr)


STALE_OUTCOME = (10, True, True, True)


def value(argv: list[str], flag: str) -> str:
    return argv[argv.index(flag) + 1] if flag in argv[:-1] else ""


def main() -> int:
    cases = Cases()
    check = cases.check
    roots: list[Path] = []
    master = stand_lib.expected_anchor_sha()
    try:
        # (а) вход устарел: ровно одна тревога с ключом и хешем master, кнопка вместо root-команды; исход — локально.
        root, st = stand()
        roots.append(root)
        stale(st)
        done = st.run("готов")
        check("(а) устаревший вход — код 10, «прогон локально», причина «вход устарел»",
              STALE_OUTCOME, outcome(st, done))
        calls = alert_calls(root)
        check("(а) ровно один зов писателя, ключ runner-entry:stale, снятия нет",
              (1, KEY, False), (len(calls), value(calls[0], "--key") if calls else "",
                                any("--resolve" in c for c in calls)))
        text = value(calls[0], "--text") if calls else ""
        # Тревога называет работу, а не просьбу к владельцу: владельцу уходит кнопка, не команда.
        check("(а) текст тревоги: хеш master, кнопка «обновление-runner», ни root-команды, ни «Команда владельцу»",
              (True, True, False, False),
              (master[:12] in text, "обновление-runner" in text, "ssh root@" in text,
               "Команда владельцу" in text))
        check("(а) ровно одна просьба кнопки «обновление-runner» на коммит master (якорь выводится из него)",
              [("обновление-runner", stand_lib.git("rev-parse", "master", cwd=st.project))],
              [(value(a, "--вид"), value(a, "--предмет-двери")) for a in ask_calls(root)])

        # (б) свежий вход, тревоги нет — писатель не зовётся вовсе.
        root, st = stand()
        roots.append(root)
        done = st.run("готов")
        check("(б) свежий вход, тревога не открыта — код 0, sha_якоря master, писатель и проситель не звались",
              (0, master, [], []), (done.returncode, stand_lib.answer_sha(done.stdout), alert_calls(root),
                                    ask_calls(root)))

        # (б2, б3) свежий вход, тревога открыта журналом или ждёт доноса — ровно одно снятие.
        for label, how in (("б2", "журнал"), ("б3", "очередь")):
            root, st = stand()
            roots.append(root)
            opened = open_alarm(st, how)
            done = st.run("готов")
            check(f"({label}) свежий вход, тревога открыта ({how}) — код 0, один зов --resolve {KEY}",
                  (True, 0, [["--resolve", KEY]]), (opened, done.returncode, alert_calls(root)))

        # (в, г) писателя нет / писатель падает — исход тот же, что с живым писателем.
        for label, writer in (("в", "missing"), ("г", "fails")):
            root, st = stand(writer)
            roots.append(root)
            stale(st)
            check(f"({label}) писатель {writer}: устаревший вход — исход тот же",
                  STALE_OUTCOME, outcome(st, st.run("готов")))
            root, st = stand(writer)
            roots.append(root)
            open_alarm(st, "журнал")
            done = st.run("готов")
            check(f"({label}) писатель {writer}: свежий вход при открытой тревоге — код 0, ответ входа",
                  (0, master, True), (done.returncode, stand_lib.answer_sha(done.stdout),
                                      "Traceback" not in done.stderr))
    finally:
        for root in roots:
            shutil.rmtree(root, ignore_errors=True)

    print(f"test_runner_entry_alarm: {'зелёный' if cases.ok else 'КРАСНЫЙ'} ({cases.paths} случаев, "
          f"ПЛОХО {cases.failures})")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
