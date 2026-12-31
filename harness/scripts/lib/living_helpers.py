"""Кто из помощников работает сейчас: один ответ судье скорости, живой карте и отбору задач.

Признак живого — его журнал (<сессия>/subagents/agent-*.jsonl): Claude пишет в него, пока помощник
работает. Записи вызовы-агентов только дополняют его задачей, моделью и концом: хук, который их
пишет, на занятой машине снимается по сроку, и запуск, конец или продолжение остаются без записи.
Помощник, чьего запуска в записях нет, описан по meta.json и первой строке своего журнала.
"""
from __future__ import annotations

import datetime as dt
import functools
import glob
import importlib.util
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

JOURNAL = "вызовы-агентов"
EVENTS = ("agent.launch", "agent.finish", "agent.resume")
# Последняя строка журнала помощника ложится до 5 с после записи о конце; позже минуты пишет
# только продолженный. Замер по 2770 концам: между 5 и 106 с нет ни одного.
AFTER_FINISH_S = 60
META = ".meta.json"
FIRST_LINE_MAX = 1 << 20        # поручение помощнику: длиннее не читается, помощник остаётся с описанием из meta
PART = re.compile(r"Часть:\s*([^\s#]+(?:#\d+)?)")
WORK_KIND = re.compile(r"Вид работы:[ \t]*(\w[^\s,.;:()]*)", re.IGNORECASE)
ROW_DAY = re.compile(r'"ts":\s*"(\d{4}-\d\d-\d\d)T')
ROW_CALLS = re.compile(r'"(?:вызов|родитель)":\s*"([^"]+)"')


@dataclass
class Call:
    """Что о вызове говорят записи: строка запуска, последний старт и последний конец (секунды)."""
    row: dict | None = None
    session: str | None = None
    started: float = 0.0
    finished: float = 0.0


@dataclass
class Helper:
    """Живой помощник; agent пуст, пока журнала ещё нет."""
    call: str
    agent: str
    row: dict


def read_tail_rows(path: Path, needles: tuple, max_bytes: int = 8 << 20, select=None) -> list:
    """Строки журнала с одной из подстрок; хвост файла — старше горизонта судье не нужно.
    select отбирает строки до разбора JSON: он дороже чтения на порядок."""
    try:
        with open(path, "rb") as stream:
            size = stream.seek(0, os.SEEK_END)
            stream.seek(max(0, size - max_bytes))
            text = stream.read().decode("utf-8", "replace")
    except OSError:
        return []
    lines = text.splitlines()
    if size > max_bytes:
        lines = lines[1:]
    lines = [line for line in lines if any(needle in line for needle in needles)]
    rows = []
    for line in select(lines) if select else lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def lines_of_open_launches(since: float):
    """Отбор строк журнала вызовов: свежее since — все, старше — только запуски, на которые свежие
    ссылаются (продолженный помощник, цепочка родителей). День сверяется текстом, сутки запаса — на пояс."""
    first_day = dt.date.fromtimestamp(since - 86400).isoformat()

    def select(lines: list) -> list:
        kept, old = set(), {}
        for number, line in enumerate(lines):
            day = ROW_DAY.search(line)
            if not day or day[1] >= first_day:
                kept.add(number)
            elif '"agent.launch"' in line:
                for call in ROW_CALLS.findall(line):
                    old.setdefault(call, []).append(number)
        fresh = kept
        while fresh:
            named = {call for number in fresh for call in ROW_CALLS.findall(lines[number])}
            fresh = {number for call in named for number in old.get(call, ())} - kept
            kept |= fresh
        return [lines[number] for number in sorted(kept)]
    return select


def epoch(text) -> float | None:
    try:
        return dt.datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def note(calls: dict, row: dict) -> None:
    """Запись журнала вызовов — в учёт; повтор той же записи ничего не меняет."""
    data, at = row.get("data") or {}, epoch(row.get("ts"))
    call, event = data.get("вызов"), row.get("event")
    # skipped — потолок не определён, запуск пропущен дальше; refused — помощника не было.
    if not call or at is None or event not in EVENTS or row.get("outcome") not in ("ok", "skipped"):
        return
    known = calls.setdefault(call, Call())
    known.session = row.get("session") or known.session
    if event == "agent.finish":
        known.finished = max(known.finished, at)
        return
    known.started = max(known.started, at)
    if event == "agent.launch":
        known.row = row


def read_calls(path: Path, since: float) -> dict:
    calls: dict = {}
    for row in read_tail_rows(path, EVENTS, select=lines_of_open_launches(since)):
        note(calls, row)
    return calls


@functools.cache
def stall_judge():
    """Судья зависших: каталог журналов проекта и срок молчания живут у него."""
    spec = importlib.util.spec_from_file_location("stall_in_log", Path(__file__).resolve().parent.parent / "stall-in-log.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def last_write(meta: str) -> float:
    try:
        return os.stat(meta.removesuffix(META) + ".jsonl").st_mtime
    except OSError:
        return os.stat(meta).st_mtime    # журнал ещё не начат


def written_since(folder: Path | None, edge: float) -> dict:
    """{вызов: (meta-файл, его данные, последняя запись)} помощников, писавших после edge.
    Пути строками: помощников в проекте тысячи, а карта смотрит их раз в пять секунд."""
    found = {}
    for path in glob.iglob(f"{glob.escape(str(folder))}/*/subagents/agent-*{META}") if folder else ():
        try:
            written = last_write(path)
            if written < edge:
                continue
            meta = Path(path)
            about = json.loads(meta.read_text(encoding="utf-8"))
            found[about["toolUseId"]] = (meta, about, written)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return found


def known_to_session(folder: Path | None, call: str, session) -> bool:
    """Помощник стартовал: его meta лежит в каталоге сессии, пусть журнал и молчит."""
    return any(f'"{call}"' in meta.read_text(encoding="utf-8", errors="replace")
               for meta in (folder / str(session) / "subagents").glob(f"agent-*{META}")) if folder else False


def row_from_log(call: str, meta: Path, about: dict) -> dict:
    """Строка запуска, которой в записях нет, — по meta и поручению из первой строки журнала."""
    try:
        with open(meta.with_name(meta.name.removesuffix(META) + ".jsonl"), encoding="utf-8", errors="replace") as log:
            first = json.loads(log.readline(FIRST_LINE_MAX))
        prompt = str((first.get("message") or {}).get("content") or "")
    except (OSError, ValueError, AttributeError):
        first, prompt = {}, ""
    data = {"вызов": call, "описание": about.get("description") or "", "тип": about.get("agentType") or "",
            "модель": about.get("model") or ""}
    part, kind = PART.search(prompt), WORK_KIND.search(prompt)
    if part:
        data["часть"] = f"Часть: {part[1]}"
    if kind:
        data["вид"] = kind[1].lower()
    parent = meta.with_name(f"agent-{about.get('parentAgentId')}{META}")
    if about.get("parentAgentId") and parent.is_file():
        data["родитель"] = json.loads(parent.read_text(encoding="utf-8")).get("toolUseId")
    started = first.get("timestamp") or dt.datetime.fromtimestamp(meta.stat().st_mtime, dt.timezone.utc).isoformat()
    return {"ts": started, "task": "-", "session": meta.parent.parent.name, "data": data}


def living(calls: dict, now: float, limits: dict) -> tuple[list, int]:
    """(живые помощники, фантомы). Фантом — запуск записан, а помощник не стартовал: его отменил соседний хук.
    limits — данные speed-modes.yaml: старт_ждать_с и открытый_запуск_макс_мин."""
    stall = stall_judge()
    folder = stall.project_transcripts()
    logs = written_since(folder, now - stall.hung_minutes() * 60)
    helpers, phantoms = [], 0
    for call, (meta, about, written) in logs.items():
        known = calls.get(call) or Call()
        if known.finished >= known.started and written <= known.finished + AFTER_FINISH_S:
            continue
        agent = meta.name.removeprefix("agent-").removesuffix(META)
        helpers.append(Helper(call, agent, known.row or row_from_log(call, meta, about)))
    for call, known in calls.items():
        age = now - known.started
        if (call in logs or not known.row or known.finished >= known.started
                or age > limits["открытый_запуск_макс_мин"] * 60 or known_to_session(folder, call, known.session)):
            continue
        if age < limits["старт_ждать_с"]:
            helpers.append(Helper(call, "", known.row))
        else:
            phantoms += 1
    # Порядок запуска: каталог отдаёт файлы как попало, и строки на карте прыгали бы от снимка к снимку.
    order = {call: number for number, call in enumerate(calls)}
    helpers.sort(key=lambda helper: (epoch(helper.row["ts"]) or 0, order.get(helper.call, len(order))))
    return helpers, phantoms
