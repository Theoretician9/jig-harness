"""Факты вкладки «Ветки и выпуски»: что случилось с ветками и выпусками, из журналов очереди и поезда.

Журналы читаются с места остановки (append_reader): место и накопленное лежат в состоянии
сборщика. Здесь только факты под своими служебными именами; словами их говорит branch_flow.py.
Только чтение: ни журналов, ни каталога очереди модуль не меняет.
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import append_reader

QUEUE_JOURNAL, TRAIN_JOURNAL, DEPLOY_JOURNAL = "merge-queue.jsonl", "release-train.jsonl", "deploy-results.jsonl"
KEEP_DAYS = 7
DAY = 86400
WALLS_KEPT = 30
MERGED = ("слито", "пакет-не-закоммичен", "ключи-не-дописаны")
# Отбор правок своей записи train.stage не имеет: начало — train.cut, конец — train.notes.
CUT_STAGE = "отбор"
NOT_GOING = "не поехал"
NO_FILE, NO_RIGHTS = "нет", "нет прав"


def empty_state() -> dict:
    return {"marks": {}, "seen": {}, "torn": {}, "history": {}, "walls": {}, "verdict": None, "sent_back": {},
            "run": None, "skip": None, "refusal": None, "release": None, "arrival": None,
            "texts": {}, "pack": None, "cargo": None, "deploy": None, "fresh": {}}


def epoch(text) -> float:
    return dt.datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()


def json_file(path: Path) -> dict | None:
    """Запись очереди; файл мог уйти между списком и чтением или лежать недописанным — None."""
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None


# ── очередь слияния ──────────────────────────────────────────────────────────────


def last_outcome(state: dict, branch: str) -> tuple:
    """(ключ, запись) последнего итога ветки; итогов не было — (None, None)."""
    past = [(key, item) for key, item in state["history"].items() if item.get("ветка") == branch]
    return max(past, key=lambda pair: pair[1]["ts"], default=(None, None))


def note_outcome(state: dict, at: float, data: dict) -> None:
    """Итог подачи одной ветки. Та же ветка с той же бедой подряд — одна строка со счётом."""
    branch, outcome = data.get("ветка"), data.get("итог")
    if not branch or not outcome or outcome == "держится":
        return
    # Без пачки — отказ до очереди: автор сам прогнал предпроверку или ошибся в команде. Ветка не
    # подавалась, и возвращаться ей неоткуда.
    if outcome not in MERGED and not isinstance(data.get("пачка"), dict):
        return
    state["sent_back"].pop(branch, None)
    reds = data.get("красные") or data.get("конфликт") or data.get("мешают") or []
    item = {"ts": at, "вид": "слита" if outcome in MERGED else "вернулась", "ветка": branch, "итог": outcome,
            "причина": data.get("причина"), "что": [str(name) for name in reds][:6],
            "находки": [f.get("класс") for f in data.get("предпроверка") or [] if isinstance(f, dict)][:6],
            "дерево": data.get("дерево") or "", "раз": 1}
    key, last = last_outcome(state, branch)
    same = last and all(last.get(field) == item[field] for field in ("вид", "итог", "причина", "что", "находки"))
    if same and 0 < at - last["ts"] < DAY:
        item["раз"] = last["раз"] + 1
        del state["history"][key]
    state["history"][f"{at:.0f}|{branch}|{outcome}"] = item


def note_wall(state: dict, at: float, data: dict) -> None:
    """Стена пачки: по ней судится «дольше обычного». Ожидание поезда — не работа, в неё не входит."""
    pack = data.get("пачка")
    steps = pack.get("шаги_с") if isinstance(pack, dict) else None
    if isinstance(steps, dict) and steps.get("ворота") and steps.get("всего"):
        state["walls"][str(pack.get("id"))] = [at, steps["всего"] - (steps.get("ждёт поезд") or 0)]
        for old in sorted(state["walls"], key=lambda k: state["walls"][k][0])[:-WALLS_KEPT]:
            del state["walls"][old]


def take_queue(state: dict, at: float, event: str, row: dict) -> None:
    data = row["data"]
    if event == "mq.префикс":
        state["verdict"] = {"ts": at, "ветки": data.get("ветки") or [], "итог": data.get("итог"),
                            "красные": data.get("красные") or []}
    elif event == "mq.возврат" and data.get("ветка"):
        state["sent_back"][data["ветка"]] = {"ts": at, "причина": data.get("причина_возврата")}
    elif event.startswith("mq."):
        note_outcome(state, at, data)
        note_wall(state, at, data)


# ── поезд выпусков ───────────────────────────────────────────────────────────────


def open_run(state: dict, at: float, data: dict) -> dict:
    """Идущий ход; первой строки хода ещё не было — новый."""
    if state["run"] is None:
        state["run"] = {"с": epoch(data["на"]) if data.get("на") else at, "стадии": [], "срез": ""}
    return state["run"]


def note_stage(run: dict, at: float, name: str, phase: str, code=None) -> None:
    stages = run["стадии"]
    current = next((s for s in reversed(stages) if s["имя"] == name and s["до"] is None), None)
    if phase == "начало" or (phase == "конец" and current is None):
        current = {"имя": name, "с": at, "до": None, "код": None}
        stages.append(current)
    if phase == "конец":
        current.update({"до": at, "код": code})


def end_run(state: dict, at: float, data: dict) -> None:
    """Конец хода: выпуск или отказ — в историю; стадия отказа — последняя с ненулевым кодом."""
    run = state["run"] or {"с": at, "стадии": [], "срез": ""}
    state["run"] = None
    if data.get("решение") == "выпуск":
        shipped = {"ts": at, "тег": data.get("тег"), "срез": data.get("срез_проекта") or run["срез"],
                   "прошлый": (state["release"] or {}).get("срез") or ""}
        state["release"], state["refusal"], state["skip"] = shipped, None, None
        state["history"][f"{at:.0f}|выпуск"] = {"вид": "выпуск", "с": run["с"], **shipped}
    elif data.get("решение") == NOT_GOING:
        bad = next((s["имя"] for s in reversed(run["стадии"]) if s["код"]), None)
        state["refusal"] = {"ts": at, "стадия": bad, "причина": data.get("причина"),
                            "состояние": data.get("состояние"), "что": data.get("красные") or ""}
        state["history"][f"{at:.0f}|отказ"] = {"вид": "отказ", "с": run["с"], **state["refusal"]}
    if data.get("состояние") is not None:
        state["arrival"] = at


def take_train(state: dict, at: float, event: str, row: dict) -> None:
    data = row["data"]
    if event == "train.stage":
        note_stage(open_run(state, at, data), at, str(data.get("стадия")), data.get("фаза"), data.get("код"))
    elif event == "train.cut":
        run = open_run(state, at, data)
        run["срез"] = data.get("срез_проекта") or ""
        note_stage(run, at, CUT_STAGE, "начало")
    elif event == "train.notes" and state["run"]:
        note_stage(state["run"], at, CUT_STAGE, "конец", 0)
    elif event == "train.day":
        end_run(state, at, data)
    elif event == "train.skip":
        state["run"], state["skip"] = None, {"ts": at, "причина": data.get("причина")}


def take_deploy(state: dict, at: float, _event: str, row: dict) -> None:
    data = row["data"]
    state["deploy"] = {"ts": at, "успех": row.get("outcome") == "ok", "тег": data.get("тег"), "итог": data.get("итог")}
    state["history"][f"{at:.0f}|выкат"] = {"вид": "выкат", **state["deploy"]}


# ── чтение ───────────────────────────────────────────────────────────────────────

TAKERS = {QUEUE_JOURNAL: take_queue, TRAIN_JOURNAL: take_train, DEPLOY_JOURNAL: take_deploy}


def take_line(state: dict, name: str, line: bytes) -> None:
    """Одна строка журнала — в состояние; нечитаемая считается вместе со временем соседки до неё."""
    try:
        row = json.loads(line)
        if isinstance(row, dict) and "event" not in row:      # записи до общего вида журнала: старые, а не сломанные
            return
        at = epoch(row["ts"])
        TAKERS[name](state, at, row["event"], row)
        state["seen"][name] = at
    except (ValueError, KeyError, TypeError, AttributeError):
        torn = state["torn"].get(name) or {"число": 0}
        state["torn"][name] = {"число": torn["число"] + 1, "после": state["seen"].get(name, 0)}


def read_journal(state: dict, log_dir: Path, name: str) -> str | None:
    """Новые строки журнала — в состояние. Возврат — беда чтения: NO_FILE, NO_RIGHTS или None."""
    try:
        got = append_reader.appended(log_dir / name, state["marks"].get(name))
    except FileNotFoundError:
        return NO_FILE
    except OSError:
        return NO_RIGHTS
    state["marks"][name] = got.mark
    for line in got.lines:
        take_line(state, name, line)
    return None


def expire(state: dict, now: float) -> None:
    edge = now - KEEP_DAYS * DAY
    state["history"] = {key: item for key, item in state["history"].items() if item["ts"] >= edge}
    state["torn"] = {name: torn for name, torn in state["torn"].items() if now - torn["после"] < DAY}
    state["sent_back"] = {name: back for name, back in state["sent_back"].items() if back["ts"] >= edge}


def queue_folder(log_dir: Path, name: str) -> list[dict]:
    """Записи каталога очереди по порядку подачи: имя файла начинается с её времени."""
    found = []
    for path in sorted((log_dir / "merge-queue" / name).glob("*.json")):
        record = json_file(path)
        if record and record.get("ветка"):
            found.append({**record, "файл": path.stem})
    return found
