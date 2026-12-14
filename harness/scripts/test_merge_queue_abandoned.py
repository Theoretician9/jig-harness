#!/usr/bin/env python3
"""Проба: сторож «отказано и брошено» — ветки, которые очередь слияния отказала или потеряла,
а снова их никто не подал.

Откуда взята. 13.12 за день нашлись пять веток, лежавших сутками: три отказаны воротами
(«пайплайн»), две выпали из очереди — нет ни заявки, ни итога, ни коммитов в master, а карта
считала их «в очереди слияния». Автоперенос лечит только конфликт.

Что доказывает (свой git, свои каталоги итогов, заявок и журнал очереди, своя карта):
  б1 отказ воротами старше порога, заявки нет, коммиты не в master — брошена, причина называет
     красную проверку, команда переподачи — с именем ветки;
  б2 та же ветка в заявках, во взятых, в держащихся — не брошена;
  б3 последний итог «слито» (в журнале позже отказа из каталога итогов) — не брошена;
  б4 очередь слила ветку rebase'ом (sha другие, темы те же) — не брошена;
  б5 отказ моложе порога — не брошена; отказ старше окна — не брошена;
  б6 карточка карты ждёт слияния ветки, итога нет, заявки нет — брошена с id карточки;
     карточка done — нет;
  б7 ветка перенесена в rb-ветку — брошена одна rb-ветка, а не обе;
  б8 watch: первая встреча — событие и тревога с ключом merge-queue:abandoned:<ветка>; повтор —
     ни события, ни тревоги; отказ тревоги (потолок) — повтор в следующий прогон; вернувшаяся
     ветка — тревога гасится; снимок пишет список;
  б9 строка статуса «брошено веток: N» из снимка; снимка нет или пуст — строки нет;
  б10 дежурный очереди (merge-queue.py --дослужить) на стенде test_merge_queue: тревога,
     событие mq.брошена в журнале дежурного и снимок.

Двери мутаций: HARNESS_ABANDONED_BRANCHES — путь библиотеки (мутировать КОПИЮ);
HARNESS_STATUS_REPORT — путь status-report.py; HARNESS_MERGE_QUEUE — очереди (б10).
Прогон: python3 scripts/test_merge_queue_abandoned.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_merge_queue as mq  # noqa: E402

LIB = Path(os.environ.get("HARNESS_ABANDONED_BRANCHES") or HERE / "lib" / "abandoned_branches.py")
STATUS = Path(os.environ.get("HARNESS_STATUS_REPORT") or HERE / "status-report.py")
HOUR = 3600
NOW = time.time()
check = mq.check


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ab = load("abandoned_branches_probe", LIB)


class Repo:
    """Свой git: master и ветки с коммитами нужного возраста; свои каталоги очереди и карта."""

    def __init__(self, base: Path):
        self.root, self.queue, self.journal = base / "proj", base / "merge-queue", base / "merge-queue.jsonl"
        self.devmap = base / "dev-map.yaml"
        self.root.mkdir(parents=True)
        for sub in ("итоги", *ab.QUEUED_DIRS):
            (self.queue / sub).mkdir(parents=True)
        self.git("init", "-q", "-b", "master")
        self.commit("начало", "a.txt", hours=50)
        self.devmap.write_text("lines: []\n", encoding="utf-8")

    def git(self, *args: str, hours: float = 0) -> str:
        stamp = f"@{int(NOW - hours * HOUR)} +0500"
        env = {**os.environ, **mq.GIT_ENV, "GIT_COMMITTER_DATE": stamp, "GIT_AUTHOR_DATE": stamp}
        return subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, text=True,
                              env=env, check=True).stdout

    def commit(self, subject: str, name: str, hours: float) -> None:
        (self.root / name).write_text(subject + "\n", encoding="utf-8")
        self.git("add", name)
        self.git("commit", "-qm", subject, hours=hours)

    def branch(self, name: str, subject: str, hours: float = 10) -> None:
        self.git("checkout", "-q", "-b", name, "master")
        self.commit(subject, f"{name}.txt", hours)
        self.git("checkout", "-q", "master")

    def outcome(self, branch: str, verdict: str, hours: float, **fields) -> None:
        path = self.queue / "итоги" / f"{time.time_ns()}-1.json"
        path.write_text(json.dumps({"отчёт": {"ветка": branch, "итог": verdict, "красные": [],
                                              "конфликт": [], **fields}}, ensure_ascii=False), encoding="utf-8")
        os.utime(path, (NOW - hours * HOUR,) * 2)

    def journal_row(self, branch: str, verdict: str, hours: float) -> None:
        ts = time.strftime("%Y-%m-%dT%H:%M:%S+05:00", time.localtime(NOW - hours * HOUR))
        row = {"ts": ts, "event": f"mq.{verdict}", "data": {"ветка": branch, "итог": verdict}}
        with self.journal.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    def request(self, sub: str, branch: str) -> Path:
        path = self.queue / sub / f"{time.time_ns()}-1.json"
        path.write_text(json.dumps({"ветка": branch}, ensure_ascii=False), encoding="utf-8")
        return path

    def find(self, hours: float = 3, window: float = 72) -> dict:
        found = ab.find(self.queue, self.root, self.journal, self.devmap, hours, window, now=NOW)
        return {item["ветка"]: item for item in found}


def case_refused_abandoned(tmp: Path) -> None:
    # Поломка: отказ воротами не судится; причина без красных; команда без имени ветки.
    print("б1) отказ воротами, заявки нет — брошена")
    r = Repo(tmp / "b1")
    r.branch("worktree-agent-aa1", "работа помощника")
    r.outcome("worktree-agent-aa1", "ворота", 5, красные=["пайплайн"])
    found = r.find()
    check("б1: брошена ровно одна", ["worktree-agent-aa1"], list(found))
    item = found.get("worktree-agent-aa1", {})
    check("б1: причина — итог и красная", True, "ворота" in item.get("причина", "") and "пайплайн" in item.get("причина", ""))
    check("б1: команда переподачи", "python3 scripts/merge-queue.py worktree-agent-aa1", item.get("команда"))
    check("б1: часов с итога", 5.0, item.get("часов"))
    r2 = Repo(tmp / "b1k")
    r2.branch("worktree-agent-ak1", "работа с конфликтом")
    r2.outcome("worktree-agent-ak1", "конфликт", 5, конфликт=["dev-map.yaml"])
    check("б1: конфликт называет файл", True, "dev-map.yaml" in r2.find().get("worktree-agent-ak1", {}).get("причина", ""))


def case_queued_not_abandoned(tmp: Path) -> None:
    # Поломка: заявки/взяты/держатся не читаются (или читается один каталог).
    print("б2) ветка в очереди — не брошена")
    for sub in ab.QUEUED_DIRS:
        r = Repo(tmp / f"b2-{sub}")
        r.branch("worktree-agent-aa2", "работа помощника")
        r.outcome("worktree-agent-aa2", "ворота", 5, красные=["пайплайн"])
        r.request(sub, "worktree-agent-aa2")
        check(f"б2: в {sub}/ — не брошена", [], list(r.find()))


def case_merged_last(tmp: Path) -> None:
    # Поломка: берётся первый итог, а не последний; журнал не читается.
    print("б3) последний итог «слито» — не брошена")
    r = Repo(tmp / "b3")
    r.branch("worktree-agent-aa3", "работа помощника")
    r.outcome("worktree-agent-aa3", "ворота", 8, красные=["пайплайн"])
    r.journal_row("worktree-agent-aa3", "слито", 6)
    check("б3: слито в журнале позже отказа — не брошена", [], list(r.find()))
    r.journal_row("worktree-agent-aa3", "ворота", 5)
    check("б3: отказ в журнале позже слития — брошена", ["worktree-agent-aa3"], list(r.find()))


def case_rebased_into_master(tmp: Path) -> None:
    # Поломка: «в master» судится по sha (is-ancestor) — rebase'нутая ветка числится брошенной.
    print("б4) слита rebase'ом, sha другие — не брошена")
    r = Repo(tmp / "b4")
    r.branch("worktree-agent-aa4", "работа помощника")
    r.outcome("worktree-agent-aa4", "ворота", 5, красные=["пайплайн"])
    r.commit("правка master между", "m.txt", 4)
    r.commit("работа помощника", "copy.txt", 3)
    check("б4: тема в master — не брошена", [], list(r.find()))


def case_age_bounds(tmp: Path) -> None:
    # Поломка: порог не судится или судится по одной вершине; окно не судится.
    print("б5) порог и окно")
    r = Repo(tmp / "b5")
    r.branch("worktree-agent-aa5", "свежая работа", hours=10)
    r.outcome("worktree-agent-aa5", "ворота", 1, красные=["пайплайн"])
    check("б5: отказ час назад, порог 3 — не брошена", [], list(r.find()))
    r.branch("worktree-agent-ab5", "новая вершина", hours=1)
    r.outcome("worktree-agent-ab5", "ворота", 5, красные=["пайплайн"])
    check("б5: вершина моложе порога — не брошена", [], list(r.find()))
    check("б5: порог 0.5 — обе брошены", ["worktree-agent-aa5", "worktree-agent-ab5"], sorted(r.find(hours=0.5)))
    r.branch("worktree-agent-ac5", "старая работа", hours=100)
    r.outcome("worktree-agent-ac5", "ворота", 90, красные=["пайплайн"])
    check("б5: отказ старше окна 72 ч — не брошена", False, "worktree-agent-ac5" in r.find())
    check("б5: окно 100 ч — брошена", True, "worktree-agent-ac5" in r.find(window=100))


def card(card_id: str, status: str, blocked: str) -> str:
    return f"  - id: {card_id}\n    status: {status}\n    blocked: '{blocked}'\n"


def case_card_claims(tmp: Path) -> None:
    # Поломка: карта не читается; done-карточка тоже судится; id карточки теряется.
    print("б6) карточка ждёт слияния, итога нет — брошена")
    r = Repo(tmp / "b6")
    r.branch("worktree-agent-aa6", "работа без итога")
    r.branch("worktree-agent-ab6", "закрытая работа")
    r.devmap.write_text("lines:\n- id: hr\n  tasks:\n"
                        + card("hr.x", "wip", "ветка worktree-agent-aa6 в очереди слияния (abc123)")
                        + card("hr.y", "done", "ветка worktree-agent-ab6 в очереди слияния"),
                        encoding="utf-8")
    found = r.find()
    check("б6: брошена только ветка открытой карточки", ["worktree-agent-aa6"], list(found))
    check("б6: id карточки в находке", ["hr.x"], found.get("worktree-agent-aa6", {}).get("карточки"))
    check("б6: причина — итога нет", True, "итога нет" in found.get("worktree-agent-aa6", {}).get("причина", ""))


def case_rebased_branch(tmp: Path) -> None:
    # Поломка: rb-ветка не подменяет исходную — брошены обе.
    print("б7) перенесённая в rb-ветку — одна rb-ветка")
    r = Repo(tmp / "b7")
    r.branch("worktree-agent-aa7", "работа помощника")
    r.branch("rb-aa7", "работа помощника, перенос")
    r.outcome("worktree-agent-aa7", "конфликт", 9, конфликт=["x"], перенесено="rb-aa7")
    r.outcome("rb-aa7", "ворота", 5, красные=["пайплайн"])
    found = r.find()
    check("б7: брошена rb-ветка, исходная — нет", ["rb-aa7"], list(found))
    check("б7: причина — последний итог rb-ветки", True, "пайплайн" in found.get("rb-aa7", {}).get("причина", ""))
    r.request("заявки", "rb-aa7")
    check("б7: rb-ветка в заявках — не брошены обе", [], list(r.find()))


def case_watch(tmp: Path) -> None:
    # Поломка: тревога на каждом прогоне; событие повторяется; отказ потолка не повторяется;
    # вернувшаяся ветка не гасит тревогу; снимок не пишется.
    print("б8) watch: тревога, событие, гашение, снимок")
    queue = tmp / "b8"
    queue.mkdir()
    calls, events = [], []
    codes = {"worktree-agent-a8": 0, "worktree-agent-b8": 5}

    def alert(argv):
        calls.append(argv)
        key = argv[0].split("=", 1)[1]
        return next((code for b, code in codes.items() if key.endswith(b)), 0)

    item = lambda b, hours=5.0: {"ветка": b, "причина": "итог «ворота»: пайплайн", "часов": hours,  # noqa: E731
                                 "карточки": [], "команда": f"python3 scripts/merge-queue.py {b}"}
    three = [item("worktree-agent-c8", 9.0), item("worktree-agent-b8", 6.0), item("worktree-agent-a8")]
    ab.watch(queue, three, alert, events.append)
    keys = [a[0] for a in calls]
    check("б8: первый прогон — свежая первой, отказ потолка кончает заход",
          ["--key=merge-queue:abandoned:worktree-agent-a8", "--key=merge-queue:abandoned:worktree-agent-b8"], keys)
    check("б8: тревога — свой сторож и команда в тексте", True,
          bool(calls) and "merge-queue-abandoned" in calls[0] and "merge-queue.py worktree-agent-a8" in calls[0][-1])
    check("б8: три события", ["worktree-agent-c8", "worktree-agent-b8", "worktree-agent-a8"],
          [e["ветка"] for e in events])
    calls.clear(); events.clear()
    codes["worktree-agent-b8"] = 0
    ab.watch(queue, three, alert, events.append)
    check("б8: повтор — тревоги только не заведённым", ["--key=merge-queue:abandoned:worktree-agent-b8",
                                                        "--key=merge-queue:abandoned:worktree-agent-c8"],
          [a[0] for a in calls])
    check("б8: повтор — событий нет", [], events)
    calls.clear()
    ab.watch(queue, [item("worktree-agent-b8"), item("worktree-agent-c8")], alert, events.append)
    check("б8: вернувшаяся — тревога гасится", [["--resolve=merge-queue:abandoned:worktree-agent-a8"]], calls)
    snap = json.loads((queue / ab.SNAPSHOT).read_text(encoding="utf-8"))
    check("б8: снимок — две ветки, обе заведены", (["worktree-agent-b8", "worktree-agent-c8"],
                                                   ["worktree-agent-b8", "worktree-agent-c8"]),
          ([i["ветка"] for i in snap["ветки"]], snap["заведены"]))
    check("б8: ключ тревоги — строчная латиница", "merge-queue:abandoned:p7-shared_data",
          ab.alert_key("P7/Shared_data"))


def case_status_line(tmp: Path) -> None:
    # Поломка: строки нет; число не из снимка; строка при нуле.
    print("б9) строка статуса из снимка")
    # Нет функции — проба краснеет своими проверками, а не падает до б10.
    line = getattr(load("status_report_probe", STATUS), "abandoned_line", lambda _logs: None)
    logs = tmp / "b9"
    check("б9: снимка нет — строки нет", "", line(str(logs)))
    (logs / "merge-queue").mkdir(parents=True)
    snap = logs / "merge-queue" / ab.SNAPSHOT
    snap.write_text(json.dumps({"ветки": [{"ветка": "a"}, {"ветка": "b"}]}), encoding="utf-8")
    check("б9: две брошенные", "брошено веток: 2", line(str(logs)))
    snap.write_text(json.dumps({"ветки": []}), encoding="utf-8")
    check("б9: ноль — строки нет", "", line(str(logs)))


FAKE_ALERT = """#!/usr/bin/env python3
import json, os, sys
with open(os.path.join(os.environ["LOG_DIR"], "alert-calls.jsonl"), "a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\\n")
"""


def case_duty(tmp: Path) -> None:
    # Поломка: дежурный не зовёт сторожа; событие не пишется; снимка нет.
    print("б10) дежурный очереди зовёт сторожа")
    s = mq.Stand(tmp / "b10")
    mq.commit_files(s.proj, {"scripts/alert-task.py": FAKE_ALERT}, "заглушка писателя тревог")
    branch, wt = s.tree("ab10")
    s.change(wt, "a.txt", "помощник\n", "работа помощника")
    with s.conf.open("a", encoding="utf-8") as fh:
        fh.write('MERGE_QUEUE_ABANDONED_H="0"\n')
    (s.logs / "merge-queue" / "итоги").mkdir(parents=True)
    (s.logs / "merge-queue" / "итоги" / "1-1.json").write_text(json.dumps(
        {"отчёт": {"ветка": branch, "итог": "ворота", "красные": ["пайплайн"], "конфликт": []}},
        ensure_ascii=False), encoding="utf-8")
    (s.base / "beats").mkdir()
    code, _, out = s.queue("--дослужить", HEARTBEAT_DIR=str(s.base / "beats"))
    check("б10: дежурный — код 0", 0, code)
    calls_path = s.logs / "alert-calls.jsonl"
    calls = [json.loads(line) for line in calls_path.read_text(encoding="utf-8").splitlines()] if calls_path.exists() else []
    check("б10: тревога по ветке", True, any(f"--key=merge-queue:abandoned:{branch}" in c for c in calls))
    duty = s.logs / "merge-queue-duty.jsonl"
    rows = [json.loads(line) for line in duty.read_text(encoding="utf-8").splitlines()] if duty.exists() else []
    check("б10: событие mq.брошена", True,
          any(r.get("event") == "mq.брошена" and (r.get("data") or {}).get("ветка") == branch for r in rows))
    snap = s.logs / "merge-queue" / ab.SNAPSHOT
    check("б10: снимок с веткой", True, snap.exists() and branch in snap.read_text(encoding="utf-8"))
    if mq.failed:
        print(out[-2000:])


CASES = (case_refused_abandoned, case_queued_not_abandoned, case_merged_last, case_rebased_into_master,
         case_age_bounds, case_card_claims, case_rebased_branch, case_watch, case_status_line, case_duty)


def main() -> int:
    base = Path(tempfile.mkdtemp(prefix="mq-abandoned-"))
    print(f"стенд: {base}; механизм: {LIB}")
    try:
        for case in CASES:
            case(base)
    finally:
        shutil.rmtree(base, ignore_errors=True)
    print(f"проверок {mq.checked}, провалов {mq.failed}")
    print("ПРОБА ЗЕЛЁНАЯ" if not mq.failed and mq.checked else "ПРОБА КРАСНАЯ")
    return 1 if mq.failed or not mq.checked else 0


if __name__ == "__main__":
    sys.exit(main())
