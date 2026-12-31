"""Почасовой свод расхода токенов для экрана панели.

Журнал tokens-<месяц>.jsonl весит десятки мегабайт, разбирать его на каждый запрос нельзя. Свод копит суммы по часам
(два месяца: тридцать дней и столько же до них) и по минутам (сутки) и дочитывает из журнала только новое. Пишет его
tokens-collector следом за журналом, своей службы нет.

В своде — числа, описания запусков и названия карточек. Поручений и ответов помощников в нём нет.
"""
import datetime as dt
import gzip
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import append_reader  # noqa: E402
import living_helpers  # noqa: E402
import process_load  # noqa: E402
import yaml  # noqa: E402

NAME = "tokens-totals.json"
VERSION = 1
HOUR, DAY = 3600, 86400
KEEP_S = 62 * DAY
MINUTES_KEEP_S = 26 * HOUR      # прошлые сутки режутся до минуты: им нужен час запаса
PAUSE_S = 600                   # молчание дольше — помощник стоял, а не работал
NAME_WAIT_S = 2 * DAY           # запись о запуске и журнал служб отстают; позже имени уже не будет
FIELDS = ("in", "out", "cache_w", "cache_r")
MERGES, MERGED = "merge-queue.jsonl", "mq.слито"
UNNAMED = "service:"
CARD = re.compile(r"[\w-]+\.[\w.-]+")
CARD_START = re.compile(r"^( *)- id: [\"']?([^\s\"'#]+)", re.M)
MAPS = ("dev-map.yaml", "docs/dev-map-archive.yaml")


def _empty() -> dict:
    return {"v": VERSION, "taken": 0, "marks": {}, "who": {}, "hours": {}, "minutes": {}, "merges": {}, "merged_last": 0, "cards": {}}


def _read(path: Path) -> dict:
    """Накопленное; нет, битое или прежней версии — начать с пустого."""
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        return state if state["v"] == VERSION else _empty()
    except (OSError, ValueError, KeyError, TypeError):
        return _empty()


def _write(path: Path, state: dict) -> None:
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=".")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(state, ensure_ascii=False, separators=(",", ":")))      # dump пишет по кускам и вдесятеро дольше
        os.chmod(name, 0o644)       # читает служба панели под своим пользователем
        os.replace(name, path)
    except OSError:
        os.unlink(name)
        raise


# ── журнал → суммы ──────────────────────────────────────────────────────────

def _months(now: float) -> list:
    """Месяцы, чьи журналы могут нести события срока; сутки запаса — на пояс."""
    days = range(int(now - KEEP_S - DAY), int(now + 2 * DAY), DAY)
    return sorted({dt.date.fromtimestamp(day).strftime("%Y-%m") for day in days})


def _fresh(logs: Path, state: dict, now: float) -> list | None:
    """Новые строки журналов. None — журнал переписан или начат заново, и накопленное уже не про него."""
    lines = []
    for month in _months(now):
        name = f"tokens-{month}.jsonl"
        known = state["marks"].get(name)
        try:
            got = append_reader.appended(logs / name, known)
        except FileNotFoundError:
            continue                # месяц ушёл в архив, а его суммы уже здесь
        if known and known["position"] and got.restarted:
            return None
        state["marks"][name] = got.mark
        lines += got.lines
    return lines


def _archived(logs: Path, now: float) -> list:
    return [line for month in _months(now) for path in sorted((logs / "archive").glob(f"tokens-{month}-*.jsonl.gz"))
            for line in gzip.decompress(path.read_bytes()).splitlines()]


def _events(lines: list, since: float) -> list:
    """[(момент, событие)] по времени: файлы сессий читаются по очереди, а паузы судят по порядку."""
    found = []
    for line in lines:
        try:
            event = json.loads(line)
            at = living_helpers.epoch(event["ts"])
        except (ValueError, KeyError, TypeError):
            continue
        if at is not None and at >= since:
            found.append((at, event))
    return sorted(found, key=lambda pair: pair[0])


def _who(event: dict) -> str:
    if event.get("side"):
        return f"agent:{event.get('agent') or ''}"
    return f"head:{event.get('session')}" if event.get("headless") else "shift"


def hour_start(at: float) -> int:
    """Начало часа по местным часам: пояс бывает и с половиной часа."""
    offset = time.localtime(at).tm_gmtoff
    return int((at + offset) // HOUR * HOUR - offset)


def _put(buckets: dict, start, who: str, model: str, cell: list) -> None:
    into = buckets.setdefault(str(start), {}).setdefault(who, {}).setdefault(model, [0] * len(cell))
    into[:] = [old + new for old, new in zip(into, cell)]


def _count(state: dict, events: list, now: float) -> None:
    for at, event in events:
        who, model = _who(event), str(event.get("model") or "unknown")
        about = state["who"].setdefault(who, {"last": 0})
        gap = at - about["last"]
        cell = [*(int(event.get(name) or 0) for name in FIELDS), 1, round(gap) if 0 < gap <= PAUSE_S else 0]
        about["last"] = max(about["last"], round(at, 3))
        _put(state["hours"], hour_start(at), who, model, cell)
        if at >= now - MINUTES_KEEP_S:
            _put(state["minutes"], int(at // 60 * 60), who, model, cell)


def _merges(logs: Path, state: dict, since: float) -> None:
    try:
        got = append_reader.appended(logs / MERGES, state["marks"].get(MERGES))
    except OSError:
        return                      # очереди слияния у копии нет
    # Журнал, начатый заново, читается с начала: сосчитанное узнаётся по времени. Дописанное берётся всё: у пачки одно время.
    known = state["merged_last"] if got.restarted else 0
    state["marks"][MERGES] = got.mark
    for at, _ in _events([line for line in got.lines if f'"{MERGED}"'.encode() in line], since):
        if at > known:
            hour = str(hour_start(at))
            state["merges"][hour] = state["merges"].get(hour, 0) + 1
            state["merged_last"] = at


def _forget(state: dict, now: float) -> None:
    for name, keep in (("hours", KEEP_S), ("minutes", MINUTES_KEEP_S), ("merges", KEEP_S)):
        state[name] = {start: value for start, value in state[name].items() if int(start) >= now - keep}
    alive = {who for people in state["hours"].values() for who in people}
    state["who"] = {who: about for who, about in state["who"].items() if who in alive}


# ── имена ───────────────────────────────────────────────────────────────────

def _launches(logs: Path) -> dict:
    """{вызов: строка запуска}."""
    try:
        with open(logs / f"{living_helpers.JOURNAL}.jsonl", encoding="utf-8", errors="replace") as stream:
            rows = process_load.jsonl_rows(line for line in stream if '"agent.launch"' in line)
            return {row["data"]["вызов"]: row for row in rows if (row.get("data") or {}).get("вызов")}
    except OSError:
        return {}


def _card(row: dict) -> str | None:
    """Карточка запуска: из поля задачи, иначе из строки «Часть:». Подзадачу пишут путём «карточка/кусок»: берётся
    последнее звено, похожее на имя карточки."""
    part = living_helpers.PART.search(row["data"].get("часть") or "")
    for text in (str(row.get("task") or ""), part[1].partition("#")[0] if part else ""):
        named = [link for link in text.rstrip(".").split("/") if CARD.fullmatch(link)]
        if named:
            return named[-1]
    return None


def _told(agent: str, metas: dict, launches: dict, depth: int = 0) -> tuple | None:
    """(описание, карточка) помощника; своей карточки нет — у того, кто его запустил."""
    try:
        about = json.loads(metas[agent].read_text(encoding="utf-8"))
        call = about.get("toolUseId")
        row = launches.get(call) or living_helpers.row_from_log(call, metas[agent], about)
    except (KeyError, OSError, ValueError, AttributeError):
        return None
    card, parent = _card(row), about.get("parentAgentId")
    if not card and parent and depth < 5:
        card = (_told(parent, metas, launches, depth + 1) or (None, None))[1]
    return row["data"].get("описание") or about.get("description") or None, card


def _name_helpers(state: dict, logs: Path, sessions: Path, now: float) -> None:
    waiting = [who for who, about in state["who"].items() if who.startswith("agent:") and not about.get("known")]
    if not waiting:
        return
    metas = {path.name[len("agent-"):-len(living_helpers.META)]: path for path in sessions.glob(f"*/*/subagents/agent-*{living_helpers.META}")}
    launches = _launches(logs)
    for who in waiting:
        about, told = state["who"][who], _told(who.partition(":")[2], metas, launches)
        if told:
            about.update(name=told[0], card=told[1], known=True)
        elif about["last"] < now - NAME_WAIT_S:
            about["known"] = True


def _name_services(state: dict, logs: Path, sessions: Path, now: float) -> None:
    """Сессия без окна → служба, которая её звала. Имени всё нет — в общую строку безымянных."""
    waiting = [who for who in state["who"] if who.startswith("head:")]
    if not waiting:
        return
    names = {path.stem: "ask-the-model" for path in sessions.glob("*ask-model*/*.jsonl")}
    for row in process_load.jsonl_rows(process_load.read_text(logs / "demon-spend.jsonl").splitlines()):
        if row.get("демон") and row.get("session_id"):
            names[row["session_id"]] = process_load.DEMON_ALIASES.get(row["демон"], row["демон"])
    moved = {}
    for who in waiting:
        name = names.get(who.partition(":")[2])
        if name or state["who"][who]["last"] < now - NAME_WAIT_S:
            moved[who] = f"service:{name}" if name else UNNAMED
            last = state["who"].pop(who)["last"]
            about = state["who"].setdefault(moved[who], {"last": 0})
            about["last"] = max(about["last"], last)
    for buckets in (state["hours"], state["minutes"]):
        for start, people in buckets.items():
            for who in moved.keys() & people.keys():
                for model, cell in people.pop(who).items():
                    _put(buckets, start, moved[who], model, cell)


def _titles(text: str, cards: set) -> dict:
    """Названия карточек из текста карты: разбираются только их записи, а не семь мегабайт целиком."""
    found = {}
    for start in CARD_START.finditer(text):
        if start[2] not in cards:
            continue
        end = re.compile(rf"^ {{0,{len(start[1])}}}[^\s#]", re.M).search(text, start.end())
        try:
            found[start[2]] = str(yaml.safe_load(text[start.start():end.start() if end else len(text)])[0]["title"])
        except (yaml.YAMLError, LookupError, TypeError):
            continue
    return found


def _name_cards(state: dict, project: Path) -> None:
    used = {about["card"] for about in state["who"].values() if about.get("card")}
    titles = {card: title for card, title in state["cards"].items() if card in used and title}
    lost = used - titles.keys()
    for name in MAPS if lost else ():
        titles.update(_titles(process_load.read_text(project / name), lost - titles.keys()))
    state["cards"] = {card: titles.get(card) for card in used}


# ── проход ──────────────────────────────────────────────────────────────────

def update(logs, sessions, project, now: float | None = None) -> dict:
    logs, sessions, project = Path(logs), Path(sessions), Path(project)
    now = time.time() if now is None else now
    path, since = logs / NAME, now - KEEP_S
    state = _read(path)
    lines = _fresh(logs, state, now) if state["taken"] else None
    if lines is None:
        state = _empty()
        lines = _archived(logs, now) + _fresh(logs, state, now)
    _count(state, _events(lines, since), now)
    _merges(logs, state, since)
    _name_services(state, logs, sessions, now)
    _name_helpers(state, logs, sessions, now)
    _forget(state, now)
    _name_cards(state, project)
    state["taken"] = round(now)
    _write(path, state)
    return {"новых строк": len(lines), "часов": len(state["hours"]), "работ": len(state["who"])}


if __name__ == "__main__":
    done = update(*sys.argv[1:4])
    print("свод токенов: " + ", ".join(f"{name} {number}" for name, number in done.items()))
