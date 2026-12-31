#!/usr/bin/env python3
"""Брошенные ветки очереди слияния: отказаны или выпали из очереди, и их никто не подал снова.

Брошена — последний итог ветки не «слито» (или карточка карты пишет, что ветка ждёт слияния),
ветки нет в заявках, взятых и держащихся (кроме держания из-за замка индекса), у неё есть коммиты, чьих тем нет в master (очередь
сливает rebase'ом, sha меняется), и с итога и вершины прошло больше порога часов. Ветку,
перенесённую в rb-ветку, судим по rb-ветке, пока та не слита. Пишет одну память (темы веток, разобранные
карточки): тревоги, событие и снимок для status-report.py — у дежурного очереди (merge-queue.py --дослужить).

    abandoned_branches.py [--часов N] [--json]   # что брошено сейчас
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import yaml

import parallel_tasks
import yaml_fast

# «готовы» — отметки: ветку подаст дежурный, а о непроходимой он говорит своей тревогой.
QUEUED_DIRS = ("заявки", "взяты", "держатся", "готовы")
# Держание, из которого заявка сама не выйдет: пока её не подали снова, ветка брошена.
WAITS_RESUBMIT = "замок-индекса"
MERGED = "слито"
REBASED_PREFIX = "rb-"
LEGACY_BRANCH_PREFIX = "worktree-agent-"
# Карточка, ждущая слияния ветки: «в очереди слияния (<sha>)», «ждёт слияния ветки …».
CARD_WAITS = "слияни"
SNAPSHOT = "брошены.json"
SUBJECTS_MEMORY = "темы-веток.json"
# Свой сторож у тревог: у merge-queue-duty потолок карточек занят тревогами переноса.
WATCHER = "merge-queue-abandoned"
KEY_PREFIX, REBASE_KEY_PREFIX = "merge-queue:abandoned:", "merge-queue:rebase:"
# Источник карточки тревоги и закрытые статусы — как в cards.py.
ALERT_SOURCE, CLOSED = "тревога:", ("done", "принято")


def git(project: Path, *args: str, check: bool = True) -> str:
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE")}
    return subprocess.run(["git", "-C", str(project), *args], capture_output=True, text=True,
                          env=env, check=check).stdout


def rebased_name(branch: str) -> str:
    return REBASED_PREFIX + branch.removeprefix(LEGACY_BRANCH_PREFIX)


def queued(queue_dir: Path) -> set[str]:
    names = set()
    for sub in QUEUED_DIRS:
        for path in (queue_dir / sub).glob("*.json"):
            if path.name.startswith("."):
                continue
            try:
                request = json.loads(path.read_text(encoding="utf-8"))
                if request.get("причина") != WAITS_RESUBMIT:
                    names.add(request["ветка"])
            except (FileNotFoundError, ValueError, KeyError):
                continue
    return names


def record(fields: dict, ts: float) -> dict:
    return {"итог": fields.get("итог"), "красные": fields.get("красные") or [],
            "конфликт": fields.get("конфликт") or [], "перенесено": fields.get("перенесено"),
            "хвост": fields.get("хвост") or [], "ts": ts}


def outcomes(queue_dir: Path, journal: Path) -> dict[str, dict]:
    """Последний итог каждой ветки: журнал очереди помнит дольше, каталог итогов — свежее
    (итог, который ещё не дошёл до журнала). mq.возврат и mq.держится — тоже «не слито»:
    заявка вернулась в очередь, и если её там нет, она выпала."""
    rows = []
    if journal.is_file():
        for line in journal.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                row = json.loads(line)
                data = row.get("data") or {}
                if row["event"].startswith("mq.") and data.get("ветка"):
                    data.setdefault("итог", row["event"][3:])
                    rows.append((data["ветка"], record(data, dt.datetime.fromisoformat(row["ts"]).timestamp())))
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
    for path in (queue_dir / "итоги").glob("*.json"):
        try:
            fields = json.loads(path.read_text(encoding="utf-8"))["отчёт"]
            rows.append((fields["ветка"], record(fields, path.stat().st_mtime)))
        except (FileNotFoundError, ValueError, KeyError, TypeError):
            continue
    last: dict[str, dict] = {}
    for branch, row in rows:
        if branch not in last or row["ts"] >= last[branch]["ts"]:
            last[branch] = row
    return last


def map_tasks(devmap: Path, memory: Path) -> list[dict]:
    """Карточки карты. Карты нет, она пуста, без lines или не разобралась — yaml.YAMLError звонящему:
    открытых тревог не видно, и суд погасил бы их все."""
    text = devmap.read_text(encoding="utf-8") if devmap.is_file() else ""
    data = yaml_fast.load_map(text, memory)
    if not isinstance(data, dict) or "lines" not in data:
        raise yaml.YAMLError(f"в карте {devmap} нет lines")
    return [task for line in data["lines"] or [] for task in line.get("tasks") or []]


def card_claims(tasks: list[dict]) -> dict[str, list[str]]:
    """Слова незакрытых карточек, чьё blocked ждёт слияния → id карточек. Какие слова — ветки,
    решает список веток (у карточек нет поля ветки, имя стоит в тексте)."""
    claims: dict[str, list[str]] = {}
    for task in tasks:
        text = task.get("blocked")
        if task.get("status") == "done" or not isinstance(text, str) or CARD_WAITS not in text:
            continue
        for word in set(re.findall(r"[\w./-]+", text)):
            claims.setdefault(word, []).append(task.get("id"))
    return claims


def alarmed_branches(tasks: list[dict], marks: set[str], tips: dict) -> set[str]:
    """Ветки с открытой карточкой тревоги или меткой, которую карта ещё не приняла. Прежнее имя
    rb-ветки судим и без самой ветки: снятая после переноса, она не слита, пока не слита rb-ветка."""
    keys = marks | {str(task.get("источник")).removeprefix(ALERT_SOURCE) for task in tasks
                    if task.get("status") not in CLOSED}
    moved = {prefix + tip.removeprefix(REBASED_PREFIX) for tip in tips if tip.startswith(REBASED_PREFIX)
             for prefix in ("", LEGACY_BRANCH_PREFIX)}
    return {branch for branch in moved | set(tips) if {alert_key(branch), REBASE_KEY_PREFIX + branch} & keys}


def branch_tips(project: Path) -> dict[str, tuple[str, int]]:
    """Ветка → (вершина, её время)."""
    out = git(project, "for-each-ref", "--format=%(refname:short)\t%(objectname)\t%(committerdate:unix)", "refs/heads")
    return {name: (tip, int(ts)) for name, tip, ts in (line.split("\t") for line in out.splitlines())}


def unmerged_subjects(project: Path, branch: str, master: set[str]) -> list[str]:
    """Ветку могли снять между списком веток и этим вызовом: тогда судить нечего, пусто."""
    out = git(project, "log", "--format=%s", f"master..refs/heads/{branch}", check=False)
    return [s for s in out.splitlines() if s not in master]


class SubjectsMemory:
    """Темы коммитов вершины, которых нет в master: {вершина: темы}, посчитанные при вершине master.

    Master двигается почти в половине заходов, и сдвиг — не повод обходить ветки: он только прирастает,
    и новый ответ — прежние темы без тех, что в нём появились. Master переписан (прежняя вершина ему
    не предок) или память не прочлась — всё считается заново."""

    def __init__(self, project: Path, path: Path, master_tip: str, master: set[str]):
        self.project, self.path, self.master_tip, self.master = project, path, master_tip, master
        self.stored = self._read()
        self.known = dict(self.stored["темы"]) if self._usable() else {}

    def _read(self) -> dict:
        try:
            stored = json.loads(self.path.read_text(encoding="utf-8"))
            whole = isinstance(stored["master"], str) and isinstance(stored["темы"], dict)
        except (OSError, ValueError, KeyError, TypeError):
            return {}
        return stored if whole else {}

    def _usable(self) -> bool:
        old = self.stored.get("master")
        return bool(old) and (old == self.master_tip or
                              git(self.project, "merge-base", old, self.master_tip, check=False).strip() == old)

    def unmerged(self, tip: str) -> list[str]:
        if tip not in self.known:
            try:
                self.known[tip] = git(self.project, "log", "--format=%s", f"{self.master_tip}..{tip}").splitlines()
            except subprocess.CalledProcessError:
                return []       # не запомнено: сбой git, принятый за «всё слито», скрыл бы ветку навсегда
        return [s for s in self.known[tip] if s not in self.master]

    def save(self, tips: set[str]) -> None:
        """Вершин, которых у веток больше нет, память не держит. Диск не дал — посчитается заново."""
        fresh = {"master": self.master_tip, "темы": {tip: self.unmerged(tip) for tip in self.known if tip in tips}}
        if fresh != self.stored:
            try:
                write_snapshot(self.path, fresh)
            except OSError:
                pass


def resubmit_command(branch: str) -> str:
    return f"python3 scripts/merge-queue.py {branch}"


def reason(row: dict | None) -> str:
    if row is None:
        return "итога нет: карточка или тревога держит ветку, заявки нет"
    detail = ", ".join(row["красные"] or row["конфликт"])
    return f"итог «{row['итог']}»" + (f": {detail}" if detail else "")


def suspects(last: dict, held: set[str], tips: dict, window_h: float, now: float,
             unmerged) -> dict[str, list[str]]:
    """Кого судить → кто его назвал. Ветка, перенесённая в rb-ветку, судится по rb-ветке, пока та не
    слита (`unmerged(ветка)` — темы не из master): дальше новая работа видна только в прежней. Отказ
    старше окна не судим: сотни веток прошлых недель давно заменены другими подачами (13.12 их
    228). `held` — карточка ждёт слияния или тревога открыта: судим всегда, иначе «вышла из окна»
    гасило бы тревогу, а с ней закрывалась карточка неслитой ветки."""
    fresh = {b for b, row in last.items() if row["итог"] != MERGED and now - row["ts"] <= window_h * 3600}
    named: dict[str, list[str]] = {}
    for branch in fresh | held:
        moved = rebased_name(branch)
        named.setdefault(moved if moved in tips and unmerged(moved) else branch, []).append(branch)
    return {target: names for target, names in named.items() if target in tips}


def find(queue_dir: Path, project: Path, journal: Path, devmap: Path, hours: float,
         window_h: float, now: float | None = None, marks: set[str] = frozenset()) -> list[dict]:
    """`marks` — ключи тревог, которые очередь записала, а карта ещё не приняла."""
    now = time.time() if now is None else now
    tips = branch_tips(project)
    last = outcomes(queue_dir, journal)
    tasks = map_tasks(devmap, queue_dir.parent / parallel_tasks.CARDS_MEMORY)
    claims = {b: ids for b, ids in card_claims(tasks).items() if b in tips}
    held = set(claims) | alarmed_branches(tasks, marks, tips)
    waiting = queued(queue_dir)
    master_tip = tips["master"][0]
    subjects = SubjectsMemory(project, queue_dir / SUBJECTS_MEMORY, master_tip,
                              set(git(project, "log", "--format=%s", master_tip).splitlines()))
    unmerged = lambda branch: subjects.unmerged(tips[branch][0])  # noqa: E731
    found = []
    for target, names in sorted(suspects(last, held, tips, window_h, now, unmerged).items()):
        rows = [last[b] for b in {target, *names} if b in last]
        row = max(rows, key=lambda r: r["ts"]) if rows else None
        since = max(tips[target][1], row["ts"] if row else 0)
        if ({target, *names} & waiting or now - since <= hours * 3600
                or not unmerged(target)):
            continue
        found.append({"ветка": target, "имена": sorted({target, *names}), "причина": reason(row),
                      "хвост": row["хвост"] if row else [], "ждёт_с": since,
                      "часов": round((now - since) / 3600, 1),
                      "карточки": sorted({i for b in {target, *names} for i in claims.get(b, [])}),
                      "команда": resubmit_command(target)})
    subjects.save({tip for tip, _ in tips.values()})
    # Ветку могли снять, пока шёл суд: её коммиты ещё читаются, но судить уже нечего.
    alive = set(git(project, "for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines())
    return [item for item in found if item["ветка"] in alive]


def alert_key(branch: str) -> str:
    """Ключ тревоги — строчная латиница: имя ветки чужого вида (заглавные, «/») приводится."""
    return KEY_PREFIX + re.sub(r"[^a-z0-9._-]+", "-", branch.lower())


def alert_text(item: dict) -> str:
    cards = f" Карточки: {', '.join(item['карточки'])}." if item["карточки"] else ""
    return (f"Ветка {item['ветка']} брошена {item['часов']} ч: {item['причина']}. Нет ни в заявках, "
            f"ни в master.{cards} Починить причину и подать снова: {item['команда']}")


def alert_argv(item: dict) -> list[str]:
    return [f"--key={alert_key(item['ветка'])}", "--watcher", WATCHER,
            "--title", f"Очередь слияния: ветка {item['ветка']} отказана и брошена", "--text", alert_text(item)]


def settings(values: dict) -> tuple[float, float]:
    """(порог часов, окно часов) из harness.conf."""
    return (float(values.get("MERGE_QUEUE_ABANDONED_H") or 3),
            float(values.get("MERGE_QUEUE_ABANDONED_WINDOW_H") or 72))


def write_snapshot(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)     # у свежей копии очередь ещё не ходила
    temp = path.with_name(f".tmp-{path.name}-{os.getpid()}")
    temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, path)


def watch(queue_dir: Path, found: list[dict], alert, emit, rejected: list[dict] = ()) -> None:
    """Дежурный: новой брошенной — событие; брошенной без принятой тревоги — тревога-карточка
    (потолок сторожа отказывает — повторим следующим прогоном); вернувшейся — тревога гасится.
    Гасим по нынешнему списку, а не по переходу: зов, дошедший после гашения, рождал карточку,
    которую снять было уже некому. `rejected` — отказанные моложе порога: новой тревоги им рано, но и
    открытая не гаснет — свежий коммит в ветке не слияние.
    Снимок — для строки статуса. alert(argv) → код alert-task.py, emit(item) пишет событие."""
    path = queue_dir / SNAPSHOT
    try:
        before = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        before = {}
    seen = {item["ветка"] for item in before.get("ветки", [])}
    raised = set(before.get("заведены", []))
    now = {item["ветка"] for item in found}
    for item in found:
        if item["ветка"] not in seen:
            emit(item)
    # Свежие — первыми. Первый отказ (потолок сторожа) кончает заход: иначе каждые 10 минут
    # alert-task.py и доска звались бы по разу на каждую из десятков брошенных.
    for item in sorted((i for i in found if i["ветка"] not in raised), key=lambda i: i["часов"]):
        if alert(alert_argv(item)) != 0:
            break
        raised.add(item["ветка"])
    # Все имена записи: тревога, открытая до rb-ветки, стоит на прежнем имени.
    red = {alert_key(name) for item in (*found, *rejected) for name in item["имена"]}
    alert(["--settle", KEY_PREFIX, "--red", *sorted(red)])
    write_snapshot(path, {"ts": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                          "ветки": found, "заведены": sorted(raised & now)})


def main(argv: list[str]) -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import config  # noqa: E402
    parser = argparse.ArgumentParser(prog="abandoned_branches.py", description=__doc__.splitlines()[0])
    parser.add_argument("--часов", dest="hours", type=float)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    project = Path(config.конфиг()["PROJECT_DIR"])
    log_dir = Path(config.log_dir())
    hours, window = settings(config.конфиг(config.путь_harness_conf()))
    found = find(log_dir / "merge-queue", project, log_dir / "merge-queue.jsonl", project / "dev-map.yaml",
                 hours if args.hours is None else args.hours, window)
    if args.as_json:
        print(json.dumps(found, ensure_ascii=False, indent=1))
        return 0
    for item in found:
        print(f"{item['ветка']}\t{item['часов']} ч\t{item['причина']}")
        for line in item["хвост"]:
            print(f"  | {line}")
    print(f"брошено веток: {len(found)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
