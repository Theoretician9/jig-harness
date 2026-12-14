#!/usr/bin/env python3
"""Брошенные ветки очереди слияния: отказаны или выпали из очереди, и их никто не подал снова.

Брошена — последний итог ветки не «слито» (или карточка карты пишет, что ветка ждёт слияния),
ветки нет в заявках, взятых и держащихся, у неё есть коммиты, чьих тем нет в master (очередь
сливает rebase'ом, sha меняется), и с итога и вершины прошло больше порога часов. Ветку,
перенесённую в rb-ветку, судим по rb-ветке. Только читает: тревоги и событие — у дежурного
очереди (merge-queue.py --дослужить), снимок для status-report.py — тоже у него.

    abandoned_branches.py [--часов N] [--json]   # что брошено сейчас, ничего не меняет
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

QUEUED_DIRS = ("заявки", "взяты", "держатся")
MERGED = "слито"
REBASED_PREFIX = "rb-"
LEGACY_BRANCH_PREFIX = "worktree-agent-"
# Карточка, ждущая слияния ветки: «в очереди слияния (<sha>)», «ждёт слияния ветки …».
CARD_WAITS = "слияни"
SNAPSHOT = "брошены.json"
# Свой сторож у тревог: у merge-queue-duty потолок карточек занят тревогами переноса.
WATCHER = "merge-queue-abandoned"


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
                names.add(json.loads(path.read_text(encoding="utf-8"))["ветка"])
            except (FileNotFoundError, ValueError, KeyError):
                continue
    return names


def record(fields: dict, ts: float) -> dict:
    return {"итог": fields.get("итог"), "красные": fields.get("красные") or [],
            "конфликт": fields.get("конфликт") or [], "перенесено": fields.get("перенесено"), "ts": ts}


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


def card_claims(devmap: Path) -> dict[str, list[str]]:
    """Слова незакрытых карточек, чьё blocked ждёт слияния → id карточек. Какие слова — ветки,
    решает список веток (у карточек нет поля ветки, имя стоит в тексте)."""
    try:
        data = yaml.load(devmap.read_text(encoding="utf-8"), Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    except (OSError, yaml.YAMLError):
        return {}
    claims: dict[str, list[str]] = {}
    for line in (data or {}).get("lines") or []:
        for task in line.get("tasks") or []:
            text = task.get("blocked")
            if task.get("status") == "done" or not isinstance(text, str) or CARD_WAITS not in text:
                continue
            for word in set(re.findall(r"[\w./-]+", text)):
                claims.setdefault(word, []).append(task.get("id"))
    return claims


def branch_tips(project: Path) -> dict[str, int]:
    out = git(project, "for-each-ref", "--format=%(refname:short)\t%(committerdate:unix)", "refs/heads")
    return {name: int(ts) for name, ts in (line.split("\t") for line in out.splitlines())}


def unmerged_subjects(project: Path, branch: str, master: set[str]) -> list[str]:
    """Ветку могли снять между списком веток и этим вызовом: тогда судить нечего, пусто."""
    out = git(project, "log", "--format=%s", f"master..refs/heads/{branch}", check=False)
    return [s for s in out.splitlines() if s not in master]


def resubmit_command(branch: str) -> str:
    return f"python3 scripts/merge-queue.py {branch}"


def reason(row: dict | None) -> str:
    if row is None:
        return "итога нет: карточка ждёт слияния, заявки нет"
    detail = ", ".join(row["красные"] or row["конфликт"])
    return f"итог «{row['итог']}»" + (f": {detail}" if detail else "")


def suspects(last: dict, claims: dict, tips: dict, window_h: float, now: float) -> dict[str, list[str]]:
    """Кого судить → кто его назвал. Ветка, перенесённая в rb-ветку, судится по rb-ветке. Отказ
    старше окна не судим: сотни веток прошлых недель давно заменены другими подачами (13.12 их
    228), а карточка, ждущая слияния, — живое намерение, её судим всегда."""
    fresh = {b for b, row in last.items() if row["итог"] != MERGED and now - row["ts"] <= window_h * 3600}
    named: dict[str, list[str]] = {}
    for branch in fresh | set(claims):
        moved = rebased_name(branch)
        named.setdefault(moved if moved in tips else branch, []).append(branch)
    return {target: names for target, names in named.items() if target in tips}


def find(queue_dir: Path, project: Path, journal: Path, devmap: Path, hours: float,
         window_h: float, now: float | None = None) -> list[dict]:
    now = time.time() if now is None else now
    tips = branch_tips(project)
    last = outcomes(queue_dir, journal)
    claims = {b: ids for b, ids in card_claims(devmap).items() if b in tips}
    waiting = queued(queue_dir)
    master = set(git(project, "log", "--format=%s", "master").splitlines())
    found = []
    for target, names in sorted(suspects(last, claims, tips, window_h, now).items()):
        rows = [last[b] for b in {target, *names} if b in last]
        row = max(rows, key=lambda r: r["ts"]) if rows else None
        since = max(tips[target], row["ts"] if row else 0)
        if ({target, *names} & waiting or now - since <= hours * 3600
                or not unmerged_subjects(project, target, master)):
            continue
        found.append({"ветка": target, "причина": reason(row), "часов": round((now - since) / 3600, 1),
                      "карточки": sorted({i for b in {target, *names} for i in claims.get(b, [])}),
                      "команда": resubmit_command(target)})
    return found


def alert_key(branch: str) -> str:
    """Ключ тревоги — строчная латиница: имя ветки чужого вида (заглавные, «/») приводится."""
    return "merge-queue:abandoned:" + re.sub(r"[^a-z0-9._-]+", "-", branch.lower())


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
    temp = path.with_name(f".tmp-{path.name}-{os.getpid()}")
    temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, path)


def watch(queue_dir: Path, found: list[dict], alert, emit) -> None:
    """Дежурный: новой брошенной — событие; брошенной без принятой тревоги — тревога-карточка
    (потолок сторожа отказывает — повторим следующим прогоном); вернувшейся — тревога гасится.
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
    for branch in sorted((seen | raised) - now):
        alert([f"--resolve={alert_key(branch)}"])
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
    print(f"брошено веток: {len(found)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
