#!/usr/bin/env python3
"""Поручения прежних смен, которые преемник должен увидеть на старте.

Поручение и итог помощника принадлежат задаче, а не сессии (С9, принцип 4). Смена
ушла на ротации — её помощник ещё идёт, или его итог пришёл в сессию, которая
его уже не прочтёт. Печатается каждое такое поручение за сутки с путём транскрипта
помощника:
  * не закончено — запуск без конца (возобновление открывает его снова);
  * ведёт прежняя смена — то же, но она ещё дорабатывает: дублировать нельзя;
  * итог не прочитан — конец позже последней записи транскрипта сессии-владельца.
Журналу одному верить нельзя: строка конца теряется, когда хук SubagentStop не уложился
в срок, а отказанный запуск стоит в нём удачным. Поэтому подозреваемого судит реестр
помощников (stall-in-log.py): уведомление дошло до смены — итог прочитан; транскрипта
помощника нет — помощника не было.
Владелец поручения — сессия последнего возобновления, иначе запустившая: кто
возобновил, тот итог и прочтёт. Поручения своей сессии не печатаются; вложенные
запуски (есть родитель) отдельной строкой не идут — их итог читает родитель.

Пару launch/finish/resume журнала `вызовы-агентов` разбирает status-report.py
(`parse_launches`, `helper_transcripts`); здесь только отбор.

    delegations.py [--сессия ID] [--журнал-вызовов F]   список; пусто — ничего не печатает
    delegations.py --помощников <tmux>   число помощников дорабатывающей смены этой tmux-сессии
                                         (поле флага, его ведёт сторож сессий); нет флага — «?»
    delegations.py --дерево <путь>       кто из идущих помощников работает в этом дереве;
                                         код 1 и пусто — никто
Окружение: LOG_DIR, PROJECT_DIR, CLAUDE_PROJECTS_DIR. Код 0, если не сказано иное.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import config                                             # noqa: E402
import rotation_flag                                      # noqa: E402

WINDOW = timedelta(hours=24)
SHOWN_MAX = 4           # с заголовком — пять строк отчёта о старте
NOT_FINISHED = "не закончено"
NOT_READ = "итог не прочитан"
RUNNING = "ведёт прежняя смена"
TREES = ".claude/worktrees/"
ROW_DAY = re.compile(r'"ts":\s*"(\d{4}-\d\d-\d\d)')


def load_script(file_name: str):
    spec = importlib.util.spec_from_file_location(file_name.removesuffix(".py").replace("-", "_"),
                                                  HERE.parent / file_name)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module         # dataclass ищет свой модуль по имени
    spec.loader.exec_module(module)
    return module


def recent_rows(journal: Path, now: datetime) -> list:
    """Строки журнала вызовов за окно с запасом в сутки на часовые пояса. День виден до разбора
    JSON: журнал копится месяцами, и разбор его целиком не укладывался в срок хука старта."""
    oldest = (now - WINDOW - timedelta(days=1)).date().isoformat()
    try:
        lines = journal.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    rows = []
    for line in lines:
        day = ROW_DAY.search(line)
        if day is None or day[1] < oldest:
            continue
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return [row for row in rows if isinstance(row, dict)]


def helper_meta(body: Path) -> dict:
    try:
        meta = json.loads(body.with_name(f"{body.stem}.meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return meta if isinstance(meta, dict) else {}


def tree_holder(tree: str) -> dict | None:
    """Идущий помощник, для которого создано дерево (каталог назван его id); иначе None."""
    stall = load_script("stall-in-log.py")
    folder, agent = stall.project_transcripts(), Path(tree).name.removeprefix("agent-")
    if folder is None:
        return None
    for body in folder.glob(f"*/subagents/agent-{agent}.jsonl"):
        session = body.parent.parent.name
        if stall.helper_running(folder / f"{session}.jsonl", agent, time.time()):
            return {"агент": agent, "сессия": session, "описание": helper_meta(body).get("description") or ""}
    return None


def owners(rows: list) -> dict:
    """Вызов → сессия последнего возобновления."""
    found = {}
    for row in rows:
        data = row.get("data")
        if row.get("event") == "agent.resume" and isinstance(data, dict) and data.get("вызов"):
            found[data["вызов"]] = str(row.get("session") or "")
    return found


def session_end(report, project: str, session: str) -> datetime | None:
    """Последняя запись транскрипта сессии; транскрипта нет — None (сессия итог не читала)."""
    for folder in report.project_folders(project):
        try:
            return datetime.fromtimestamp((folder / f"{session}.jsonl").stat().st_mtime, timezone.utc)
        except OSError:
            continue
    return None


def suspects(report, rows: list, own_session: str, project: str, now: datetime) -> list:
    """[(запуск, сессия-владелец)] поручений прежних сессий за сутки, конца которых смена, судя
    по журналу, не видела; по времени запуска."""
    conf = config.из_файла(config.путь_harness_conf())
    launches = report.parse_launches(rows, "", report.Cut(now - WINDOW, None), report.lost_threshold(conf))
    resumed_by = owners(rows)
    found = []
    for launch in sorted(launches.values(), key=lambda n: n.ts):
        owner = resumed_by.get(launch.call, launch.session)
        if launch.parent or owner == own_session or launch.ts < now - WINDOW:
            continue
        end = session_end(report, project, owner) if launch.done else None
        if end is None or launch.finished_at > end:
            found.append((launch, owner))
    return found


def agent_of(body: Path) -> str:
    return body.stem.removeprefix("agent-")


def owner_transcript(body: Path, owner: str) -> Path:
    """Главный транскрипт смены-владельца: рядом с каталогом смены, где лежит помощник."""
    return body.parent.parent.parent / f"{owner}.jsonl"


def pending(report, rows: list, own_session: str, project: str, now: datetime) -> list:
    """[(запуск, состояние, транскрипт помощника)] поручений, которых прежняя смена не закрыла."""
    candidates = suspects(report, rows, own_session, project, now)
    if not candidates:
        return []
    stall = load_script("stall-in-log.py")
    bodies = report.helper_transcripts(project, [launch for launch, _ in candidates])
    finishing = rotation_flag.finishing_sessions()
    known = [(launch, owner, bodies[launch.call]) for launch, owner in candidates if launch.call in bodies]
    wanted = {}             # транскрипт смены-владельца → её помощники из списка
    for _, owner, body in known:
        wanted.setdefault(owner_transcript(body, owner), set()).add(agent_of(body))
    ledgers = {main: stall.helper_ledger(main, agents=agents) for main, agents in wanted.items()}
    found = []
    for launch, owner, body in known:
        entry = ledgers[owner_transcript(body, owner)].get(agent_of(body))
        if entry is not None and entry.notified_at is not None:
            continue
        state = NOT_READ if launch.done else RUNNING if owner in finishing else NOT_FINISHED
        found.append((launch, state, body))
    return found


def render(found: list) -> list:
    if not found:
        return []
    states = [state for _, state, _ in found]
    counts = ", ".join(f"{name} {states.count(name)}" for name in (NOT_FINISHED, NOT_READ, RUNNING))
    lines = [f"⚠ поручения прежних смен: {len(found)} ({counts}) — что ведёт прежняя смена, "
             f"не дублируй и в его дерево не пиши; остальное доведи или перезапусти"]
    for launch, state, body in found[-SHOWN_MAX:]:
        local = launch.ts.astimezone().strftime("%d.%m %H:%M")
        tree = str(helper_meta(body).get("worktreePath") or "")
        where = f"дерево {TREES}{Path(tree).name}" if TREES in tree else "общее дерево"
        lines.append(f"  • {launch.desc} — {state}, с {local}; {where}; {body}")
    return lines


def helpers_of(tmux: str) -> str:
    for session in rotation_flag.finishing_sessions():
        flag = rotation_flag.finishing_flag(session) or {}
        if flag.get("tmux") == tmux:
            return str(flag.get("помощников", "?"))
    return "?"


def main(argv: list) -> int:
    parser = argparse.ArgumentParser(prog="delegations.py")
    parser.add_argument("--сессия", dest="session", default="")
    parser.add_argument("--журнал-вызовов", dest="journal")
    parser.add_argument("--помощников", dest="helpers_tmux")
    parser.add_argument("--дерево", dest="tree")
    args = parser.parse_args(argv)
    if args.helpers_tmux is not None:
        print(helpers_of(args.helpers_tmux))
        return 0
    if args.tree is not None:
        holder = tree_holder(args.tree)
        if holder:
            print(f"{holder['описание']} — помощник {holder['агент']}, смена {holder['сессия'][:8]}")
        return 0 if holder else 1
    log_dir = os.environ.get("LOG_DIR") or config.log_dir()
    project = os.environ.get("PROJECT_DIR") or config.конфиг().get("PROJECT_DIR", "")
    report = load_script("status-report.py")
    now = datetime.now(timezone.utc)
    rows = recent_rows(Path(args.journal or f"{log_dir}/вызовы-агентов.jsonl"), now)
    found = pending(report, rows, args.session, project, now)
    for line in render(found):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
