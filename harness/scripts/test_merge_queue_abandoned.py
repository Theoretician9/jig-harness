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

  б11 тревоги переноса: метка слитой снята, отказанной — ждёт места;
  б12 открытая тревога держит суд ветки и за окном;
  б13 дежурный не гасит тревоги и метки за окном; карта не разобралась — гашения нет;
  б14 настоящий alert-task.py: рядом с неслитой веткой появилась rb-ветка (прежняя цела или
     снята) — тревога прежнего имени открыта, пока rb-ветка не слита;
  б16 каталога очереди ещё нет (свежая копия): дежурный пишет снимок, а не падает;
  б17 держится из-за замка индекса — брошена, по падению — нет;
  б18 rb-ветка слита и не удалена, в прежней новая отказанная работа — брошена прежняя, тревога
     открыта;
  б19 темы ветки запомнены: без перемен git log по веткам не зовётся, новая вершина ветки, сдвиг и
     переписанный master судятся заново, испорченная память и сбой git приговора не меняют;
  б15 настоящий alert-task.py: карта пуста, без lines, не словарь или её нет — тревога открыта.

Двери мутаций: HARNESS_ABANDONED_BRANCHES — путь библиотеки (мутировать КОПИЮ);
HARNESS_STATUS_REPORT — путь status-report.py; HARNESS_MERGE_QUEUE — очереди (б10).
Прогон: python3 scripts/test_merge_queue_abandoned.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
from functools import partial
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_alert_task as alert_writer  # noqa: E402
import test_merge_queue as mq  # noqa: E402
from stand import git_with  # noqa: E402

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


def stamp(hours: float) -> str:
    """Дата git коммита возрастом hours часов от начала пробы."""
    return f"@{int(NOW - hours * HOUR)} +0500"


class Repo:
    """Свой git: master и ветки с коммитами нужного возраста; свои каталоги очереди и карта."""

    def __init__(self, base: Path):
        self.root, self.queue, self.journal = base / "proj", base / "merge-queue", base / "merge-queue.jsonl"
        self.devmap = base / "dev-map.yaml"
        self.root.mkdir(parents=True)
        self.git = partial(git_with(env=mq.GIT_ENV, strip=False), self.root, date=stamp(0))
        for sub in ("итоги", *ab.QUEUED_DIRS):
            (self.queue / sub).mkdir(parents=True)
        self.git("init", "-q", "-b", "master")
        self.commit("начало", "a.txt", hours=50)
        self.devmap.write_text("lines: []\n", encoding="utf-8")

    def commit(self, subject: str, name: str, hours: float) -> None:
        (self.root / name).write_text(subject + "\n", encoding="utf-8")
        self.git("add", name)
        self.git("commit", "-qm", subject, date=stamp(hours))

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
    r.outcome("worktree-agent-aa1", "ворота", 5, красные=["пайплайн"], хвост=["слова гейта"])
    found = r.find()
    check("б1: брошена ровно одна", ["worktree-agent-aa1"], list(found))
    item = found.get("worktree-agent-aa1", {})
    check("б1: причина — итог и красная", True, "ворота" in item.get("причина", "") and "пайплайн" in item.get("причина", ""))
    check("б1: слова красного гейта при ветке", ["слова гейта"], item.get("хвост"))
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


def case_held_by_index_lock(tmp: Path) -> None:
    # Поломка: заявка, лежащая из-за занятого индекса, считается очередью — сама она не поедет, а
    # сторож молчит о ветке до срока держания.
    print("б17) держится из-за замка индекса — брошена; держится по падению — нет")
    for why, want in (("замок-индекса", ["w1"]), ("падение", [])):
        r = Repo(tmp / f"б17-{why}")
        r.branch("w1", "работа 1")
        r.outcome("w1", "master-не-стоит", hours=5)
        (r.queue / "держатся/1-1.json").write_text(
            json.dumps({"ветка": "w1", "причина": why}, ensure_ascii=False), encoding="utf-8")
        check(f"б17: {why}", want, list(r.find()))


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
    queue = tmp / "b8"      # каталога нет: у свежей копии очередь ещё не ходила
    calls, events = [], []
    codes = {"worktree-agent-a8": 0, "worktree-agent-b8": 5}

    def alert(argv):
        calls.append(argv)
        key = argv[0].partition("=")[2]
        return next((code for b, code in codes.items() if key.endswith(b)), 0)

    item = lambda b, hours=5.0: {"ветка": b, "имена": [b], "причина": "итог «ворота»: пайплайн", "часов": hours,  # noqa: E731
                                 "карточки": [], "команда": f"python3 scripts/merge-queue.py {b}"}
    three = [item("worktree-agent-c8", 9.0), item("worktree-agent-b8", 6.0), item("worktree-agent-a8")]
    ab.watch(queue, three, alert, events.append)
    red_three = [f"merge-queue:abandoned:worktree-agent-{b}" for b in ("a8", "b8", "c8")]
    check("б8: гашение — последним зовом, брошенные названы красными",
          ["--settle", "merge-queue:abandoned:", "--red", *red_three], calls[-1])
    keys = [a[0] for a in calls[:-1]]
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
          [a[0] for a in calls[:-1]])
    check("б8: повтор — событий нет", [], events)
    calls.clear()
    ab.watch(queue, [item("worktree-agent-b8"), item("worktree-agent-c8")], alert, events.append)
    check("б8: вернувшаяся — тревога гасится", 
          [["--settle", "merge-queue:abandoned:", "--red", *red_three[1:]]], calls)
    # Поломка: гашение по переходу — зов, дошедший после него, рождал карточку навсегда.
    calls.clear()
    ab.watch(queue, [], alert, events.append)
    ab.watch(queue, [], alert, events.append)
    check("б8: брошенных нет — гашение на каждом прогоне",
          [["--settle", "merge-queue:abandoned:", "--red"]] * 2, calls)
    ab.watch(queue, [item("worktree-agent-b8"), item("worktree-agent-c8")], alert, events.append)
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


def case_rebase_alarms(tmp: Path) -> None:
    # Поломка: метка переноса слитой ветки живёт вечно и зовёт писателя каждые 10 минут; тревоги
    # переноса под общим сторожем не пускают в карту «master красен»; отказ потолка не кончает заход.
    print("б11) тревоги переноса: слитая — метка снята, отказанная — держится, потолок кончает заход")
    s = mq.Stand(tmp / "b11")
    mq.commit_files(s.proj, {"scripts/alert-task.py": FAKE_ALERT + "sys.exit(5 if 'rebase' in sys.argv[1] else 0)\n"},
                    "заглушка писателя тревог")
    queue = s.logs / "merge-queue"
    for folder in ("итоги", "тревоги"):
        (queue / folder).mkdir(parents=True)
    keys = ["merge-queue:master-red", "merge-queue:rebase:worktree-agent-gone"]
    live = []
    for name in ("ab11", "ab12"):
        branch, wt = s.tree(name)
        s.change(wt, f"{name}.txt", "помощник\n", f"работа {name}")
        (queue / "итоги" / f"{name}.json").write_text(json.dumps(
            {"отчёт": {"ветка": branch, "итог": "конфликт", "красные": [], "конфликт": ["a.txt"]}},
            ensure_ascii=False), encoding="utf-8")
        live.append(f"merge-queue:rebase:{branch}")
    for key in keys + live:
        (queue / "тревоги" / f"{key.replace(':', '_')}.json").write_text(json.dumps(
            {"ключ": key, "заголовок": "беда", "текст": "беда"}, ensure_ascii=False), encoding="utf-8")
    (s.base / "beats").mkdir()
    code, _, out = s.queue("--дослужить", HEARTBEAT_DIR=str(s.base / "beats"))
    check("б11: дежурный — код 0", 0, code)
    path = s.logs / "alert-calls.jsonl"
    calls = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
    check("б11: писатель гасит всё, кроме отказанных", [["--settle", "merge-queue:rebase:", "--red", *sorted(live)]],
          [c for c in calls if c[:2] == ["--settle", "merge-queue:rebase:"]])
    left = {json.loads(p.read_text(encoding="utf-8"))["ключ"] for p in (queue / "тревоги").glob("*.json")}
    check("б11: метка ветки, которой нет, снята; отказанные ждут места", set(live), left)
    raised = [c for c in calls if c[0].startswith("--key=merge-queue:rebase:")]
    check("б11: отказ потолка — второй зов сторожа переноса в этом заходе не идёт", 1, len(raised))
    check("б11: у переноса свой сторож", True, bool(raised) and "merge-queue-rebase" in raised[0])
    check("б11: красный master позван своим сторожем", 1,
          len([c for c in calls if c[0] == "--key=merge-queue:master-red" and "merge-queue-duty" in c]))
    if mq.failed:
        print(out[-2000:])


def alarm_card(kind: str, branch: str, status: str) -> str:
    return (f"  - id: hr.alert-{kind}-{branch}\n    status: {status}\n"
            f"    источник: тревога:merge-queue:{kind}:{branch}\n")


def case_alarm_outlives_window(tmp: Path) -> None:
    # Поломка: отказ старше окна выпадает из суда, тревога гаснет, а карточка уходит в «принято»
    # при неслитой ветке (22.12: a1fab98dd1efbc47a, a214f813efa4017b7, a539d3c0eebafba47).
    print("б12) открытая тревога держит суд ветки и за окном")
    r = Repo(tmp / "b12")
    names = ("open12", "rebase12", "closed12", "merged12", "queued12", "bare12")
    for name in names:
        r.branch(name, f"работа {name}", hours=100)
        r.outcome(name, "ворота", 90, красные=["пайплайн"])
    r.commit("работа merged12", "merged.txt", 1)
    r.request("заявки", "queued12")
    r.devmap.write_text("lines:\n- id: hr\n  tasks:\n" + alarm_card("abandoned", "open12", "plan")
                        + alarm_card("rebase", "rebase12", "plan") + alarm_card("abandoned", "closed12", "принято")
                        + "".join(alarm_card("abandoned", n, "plan") for n in ("merged12", "queued12", "gone12")),
                        encoding="utf-8")
    check("б12: за окном судятся только ветки с открытой тревогой; слитая, поданная, снятая — нет",
          ["open12", "rebase12"], sorted(r.find()))


def case_duty_keeps_old_alarms(tmp: Path) -> None:
    # Поломка: дежурный гасит тревогу или снимает метку ветки, которую перестал судить по окну;
    # на битой карте открытых тревог не видно, и гаснет всё.
    print("б13) дежурный: тревоги и метки за окном держатся, битая карта гашения не даёт")
    s = mq.Stand(tmp / "b13")
    mq.commit_files(s.proj, {"scripts/alert-task.py": FAKE_ALERT + "sys.exit(5)\n"}, "заглушка писателя тревог")
    queue = s.logs / "merge-queue"
    for folder in ("итоги", "тревоги"):
        (queue / folder).mkdir(parents=True)
    branches = []
    for name in ("ab13", "ac13"):
        branch, wt = s.tree(name)
        s.change(wt, f"{name}.txt", "помощник\n", f"работа {name}")
        path = queue / "итоги" / f"{name}.json"
        path.write_text(json.dumps({"отчёт": {"ветка": branch, "итог": "конфликт", "красные": [],
                                              "конфликт": ["a.txt"]}}, ensure_ascii=False), encoding="utf-8")
        os.utime(path, (NOW - 90 * HOUR,) * 2)
        branches.append(branch)
    carded, marked = branches
    mark = queue / "тревоги" / f"merge-queue_rebase_{marked}.json"
    mark.write_text(json.dumps({"ключ": f"merge-queue:rebase:{marked}", "заголовок": "беда", "текст": "беда"},
                               ensure_ascii=False), encoding="utf-8")
    devmap = s.proj / "dev-map.yaml"
    devmap.write_text("version: 1\nlines:\n- id: hr\n  tasks:\n" + alarm_card("rebase", carded, "plan")
                      + alarm_card("abandoned", carded, "plan"), encoding="utf-8")
    (s.base / "beats").mkdir()
    path = s.logs / "alert-calls.jsonl"

    def settles() -> dict:
        path.unlink(missing_ok=True)
        code, _, out = s.queue("--дослужить", HEARTBEAT_DIR=str(s.base / "beats"))
        check("б13: дежурный — код 0", 0, code)
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        return {c[1]: c[3:] for c in map(json.loads, lines) if c[0] == "--settle"}

    calls = settles()
    check("б13: переносы за окном — красные", sorted(f"merge-queue:rebase:{b}" for b in branches),
          calls.get("merge-queue:rebase:"))
    check("б13: брошенная за окном — красная", True,
          f"merge-queue:abandoned:{carded}" in calls.get("merge-queue:abandoned:", []))
    check("б13: непринятая метка неслитой ветки цела", True, mark.exists())
    devmap.write_text("lines: [\n", encoding="utf-8")
    check("б13: карта не разобралась — гашения нет", {}, settles())
    check("б13: и метка цела", True, mark.exists())


def case_rebased_twin_keeps_alarm(tmp: Path) -> None:
    # Поломка: рядом с x1 сделана и не подана rb-x1, красным назван один rb-ключ — тревога x1
    # гаснет, карточка уходит в «принято», а у rb-x1 тревоги нет (сверка 23.12, Б1).
    print("б14) rb-ветка рядом с неслитой тревогу прежнего имени не гасит")
    old, moved = "worktree-agent-ab14", "rb-ab14"
    for tag, removed in (("прежняя цела", False), ("прежняя снята", True)):
        r = Repo(tmp / f"b14-{removed}")
        writer = alert_writer.Stand(tmp / f"b14-writer-{removed}", per_watcher="9", lock_wait="30")
        r.devmap = writer.map
        r.branch(old, "работа ab14", hours=100)
        r.outcome(old, "ворота", 100, красные=["пайплайн"])
        key = ab.alert_key(old)
        code, _, _ = writer.raise_alert(key)
        check(f"б14: {tag}: стенд — тревога заведена", (0, [key]), (code, writer.open_keys()))
        r.branch(moved, "работа ab14", hours=1)
        if removed:
            r.git("branch", "-qD", old)

        def duty() -> tuple[list, list]:
            rejected = list(r.find(hours=0).values())
            found = [item for item in rejected if NOW - item["ждёт_с"] > 3 * HOUR]
            ab.watch(r.queue, found, lambda argv: writer.run(*argv)[0], lambda _item: None, rejected)
            writer.run("--drain")
            return writer.open_keys(), [card["status"] for card in writer.by_source(key)]

        check(f"б14: {tag}: rb-ветка не слита — тревога открыта, карточка в plan", ([key], ["plan"]), duty())
        r.commit("работа ab14", "merged.txt", 0)
        check(f"б14: {tag}: rb-ветка слита — тревога гаснет, карточка принята", ([], ["принято"]), duty())


def case_empty_map_keeps_alarm(tmp: Path) -> None:
    # Поломка: пустая карта читается как «открытых тревог нет», отказ старше окна выпадает из суда,
    # и тревога неслитой ветки гаснет (сверка 23.12, З2); карта-список роняет дежурного.
    print("б15) пустая карта, как и оборванная, тревогу не гасит")
    s = mq.Stand(tmp / "b15")
    writer = alert_writer.Stand(tmp / "b15-writer", per_watcher="9", lock_wait="30")
    door = s.proj / "scripts" / "alert-task.py"
    writer.write_door(door, s.logs / "alert-calls.jsonl")
    mq.commit_files(s.proj, {"scripts/alert-task.py": door.read_text(encoding="utf-8")}, "дверь к писателю тревог")
    branch, wt = s.tree("ab15")
    s.change(wt, "a.txt", "помощник\n", "работа помощника")
    outcome = s.logs / "merge-queue" / "итоги" / "1-1.json"
    outcome.parent.mkdir(parents=True)
    outcome.write_text(json.dumps({"отчёт": {"ветка": branch, "итог": "ворота", "красные": ["пайплайн"],
                                             "конфликт": []}}, ensure_ascii=False), encoding="utf-8")
    os.utime(outcome, (NOW - 90 * HOUR,) * 2)
    keys = [ab.alert_key(branch), f"merge-queue:rebase:{branch}"]
    for key in keys:
        writer.raise_alert(key)
    (s.base / "beats").mkdir()
    devmap = s.proj / "dev-map.yaml"
    for tag, text in (("пустая", ""), ("без lines", "version: 1\n"), ("список", "- hr\n"), ("нет файла", None)):
        devmap.unlink(missing_ok=True)
        if text is not None:
            devmap.write_text(text, encoding="utf-8")
        code, _, _ = s.queue("--дослужить", HEARTBEAT_DIR=str(s.base / "beats"))
        check(f"б15: карта {tag}: дежурный — код 0, обе тревоги открыты", (0, keys), (code, writer.open_keys()))
        for key in set(keys) - set(writer.open_keys()):
            writer.raise_alert(key)
    devmap.write_text("version: 1\nlines: []\n", encoding="utf-8")
    s.queue("--дослужить", HEARTBEAT_DIR=str(s.base / "beats"))
    check("б15: карта цела, тревожных карточек в ней нет — гашение работает", [], writer.open_keys())


def case_no_queue_dir(tmp: Path) -> None:
    # Поломка: на свежей копии (CRM Эрист 21.12) снимок писался в каталог, которого нет, — дежурный rc 1.
    print("б16) каталога очереди нет — снимок ложится")
    queue = tmp / "b16" / "merge-queue"
    try:
        ab.watch(queue, [], lambda argv: 0, lambda item: None)
    except FileNotFoundError as exc:
        print(f"    {exc}")
    check("б16: снимок записан", True, (queue / ab.SNAPSHOT).is_file())


def case_merged_twin_keeps_new_work(tmp: Path) -> None:
    # Поломка: rb-ветка слита и не удалена, прежняя судится по ней — новая работа прежней ветки
    # не видна, тревога гаснет, карточка уходит в «принято».
    print("б18) rb-ветка слита и не удалена, в прежней новая работа — тревога открыта")
    old, moved = "worktree-agent-ab18", "rb-ab18"
    r = Repo(tmp / "b18")
    writer = alert_writer.Stand(tmp / "b18-writer", per_watcher="9", lock_wait="30")
    r.devmap = writer.map
    r.branch(old, "работа ab18", hours=30)
    r.branch(moved, "работа ab18", hours=20)
    r.commit("работа ab18", "merged.txt", 19)
    r.outcome(moved, "слито", 19)
    r.outcome(old, "конфликт", 25, конфликт=["x"], перенесено=moved)
    check("б18: новой работы нет — не брошена", [], list(r.find()))
    r.git("checkout", "-q", old)
    r.commit("новая работа ab18", "new.txt", 10)
    r.git("checkout", "-q", "master")
    r.outcome(old, "ворота", 5, красные=["пайплайн"])
    key = ab.alert_key(old)
    writer.raise_alert(key)
    found = r.find()
    check("б18: брошена прежняя", [old], list(found))
    check("б18: причина — её последний отказ", True, "пайплайн" in found.get(old, {}).get("причина", ""))
    ab.watch(r.queue, list(found.values()), lambda argv: writer.run(*argv)[0], lambda _item: None)
    writer.run("--drain")
    check("б18: тревога открыта, карточка в plan", ([key], ["plan"]),
          (writer.open_keys(), [card["status"] for card in writer.by_source(key)]))


def case_remembered_subjects(tmp: Path) -> None:
    # Поломка: git log на каждую ветку в каждом заходе (две трети его процессора); память
    # пережила новую вершину ветки, слияние или переписанный master; сбой git запомнен как «слита».
    print("б19) темы веток запомнены, приговор прежний")
    r = Repo(tmp / "b19")
    for name in ("m1", "m2"):
        r.branch(name, f"работа {name}")
        r.outcome(name, "ворота", 5, красные=["пайплайн"])
    real, walks = ab.git, []

    def counted(project, *args, **kw):
        if args[0] == "log" and any(".." in arg for arg in args):
            walks.append(args[-1])
        return real(project, *args, **kw)

    def judged() -> tuple[list, int]:
        walks.clear()
        return sorted(r.find()), len(walks)

    ab.git = counted
    try:
        check("б19: первый заход — обе брошены, git log по разу на ветку", (["m1", "m2"], 2), judged())
        check("б19: без перемен — git log по веткам не зовётся", (["m1", "m2"], 0), judged())
        first = r.git("rev-parse", "master").strip()
        r.commit("работа m1", "m1-copy.txt", 4)
        check("б19: m1 слита — ушла, m2 названа, обхода веток нет", (["m2"], 0), judged())
        r.git("checkout", "-q", "m1")
        r.commit("новая работа m1", "m1-more.txt", 6)
        r.git("checkout", "-q", "master")
        check("б19: новая вершина m1 — посчитана заново и названа", (["m1", "m2"], 1), judged())
        r.commit("новая работа m1", "m1-more-copy.txt", 4)
        check("б19: m1 слита снова", (["m2"], 0), judged())
        r.git("reset", "-q", "--hard", first)
        check("б19: master переписан — всё заново, m1 снова названа", (["m1", "m2"], 2), judged())
        for broken in ("не json", "[]", '{"master": 1, "темы": 2}'):
            (r.queue / "темы-веток.json").write_text(broken, encoding="utf-8")
            check(f"б19: память «{broken}» — посчитано заново", (["m1", "m2"], 2), judged())
        r.branch("m3", "работа m3")
        r.outcome("m3", "ворота", 5, красные=["пайплайн"])

        def failing(project, *args, **kw):
            if args[0] == "log" and any(".." in arg for arg in args):
                raise ab.subprocess.CalledProcessError(128, "git log")
            return real(project, *args, **kw)

        ab.git = failing
        check("б19: сбой git на m3 — остальные названы", ["m1", "m2"], sorted(r.find()))
        ab.git = counted
        check("б19: сбой не запомнен — m3 названа следующим заходом", (["m1", "m2", "m3"], 1), judged())
    finally:
        ab.git = real


CASES = (case_refused_abandoned, case_queued_not_abandoned, case_held_by_index_lock, case_merged_last, case_rebased_into_master,
         case_age_bounds, case_card_claims, case_rebased_branch, case_watch, case_status_line, case_duty,
         case_rebase_alarms, case_alarm_outlives_window, case_duty_keeps_old_alarms, case_rebased_twin_keeps_alarm,
         case_empty_map_keeps_alarm, case_no_queue_dir, case_merged_twin_keeps_new_work, case_remembered_subjects)


def main() -> int:
    base = Path(tempfile.mkdtemp(prefix="mq-abandoned-"))
    print(f"стенд: {base}; механизм: {LIB}")
    try:
        for case in CASES:      # доводы — имена случаев без приставки case_; без доводов — все
            if not sys.argv[1:] or case.__name__.removeprefix("case_") in sys.argv[1:]:
                case(base)
    finally:
        shutil.rmtree(base, ignore_errors=True)
    print(f"проверок {mq.checked}, провалов {mq.failed}")
    print("ПРОБА ЗЕЛЁНАЯ" if not mq.failed and mq.checked else "ПРОБА КРАСНАЯ")
    return 1 if mq.failed or not mq.checked else 0


if __name__ == "__main__":
    sys.exit(main())
