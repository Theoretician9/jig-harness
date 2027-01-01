#!/usr/bin/env python3
"""Указатель экрана «Агенты»: все сессии и их помощники — имя, задача, модель, время, конец, токены.

Живая карта зовёт turn() каждый оборот. Журналов тысячи и гигабайты, поэтому оборот смотрит время каталогов и
размер только недавних журналов и дочитывает новое. Давно молчащие лежат отдельным файлом (архив): его
открывают, лишь когда туда уходит пачка или оттуда просят. Первый сбор всего — разовым отдельным процессом:

    python3 scripts/lib/agents_index.py --собрать

Своё состояние — в каталоге агента (пути и места чтения), показываемое — в <состояние панели>/agents/ под маской.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import agents_mask
import append_reader
import config
import events
import living_helpers

FOLDER, ARCHIVE, ACTIVE = "agents", "archive.json", "active.json"
SETTLED, LIVE, WANT, OPEN = "index.json", "live.json", ".want", "screen.want"
KEY = re.compile(r"[0-9a-z][0-9a-z-]{7,63}")
NAME_MAX = 160
QUIET_S = 3600              # молчит дольше — уходит в архив
PACK_S = 1800               # архив переписывается не чаще: он большой
SESSION_ALIVE_S = 900       # сессия, ждущая помощников или владельца, пишет реже помощника
WATCHED_S = 60              # отметка «смотрят» без повтора живёт столько
LEFT_S = 600                # файлы ленты без отметки и без процесса: он был убит
FEED_RETRY_S = 5
MASTER = ("master", "main", "HEAD")
SHOWN = ("id", "вид", "сессия", "родитель", "имя", "задача", "модель", "тип", "с", "до", "токены", "ответов", "конец")


def panel_dir() -> Path:
    return Path(events.panel_state_dir()) / FOLDER


def own_dir() -> Path:
    """Рядом с состоянием живой карты, 0700: по путям отсюда открываются журналы, и группе панели сюда нельзя."""
    return Path(os.environ.get("LIVE_MAP_STATE_DIR") or Path(events.log_dir()) / "live-map-state") / FOLDER


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save(path: Path, value, mode: int = 0o600) -> None:
    events.atomic_write(str(path), json.dumps(value, ensure_ascii=False, separators=(",", ":")), mode)


def fresh(path: Path) -> dict:
    """Запись журнала, который ещё не читали."""
    helper = path.name.startswith("agent-")
    key = path.stem.removeprefix("agent-")
    parts = path.parts
    return {"id": key, "вид": "помощник" if helper else "сессия", "сессия": parts[parts.index("subagents") - 1] if helper else key,
            "родитель": None, "имя": "", "задача": None, "модель": None, "тип": None, "с": None, "до": None, "токены": 0, "ответов": 0,
            "конец": None, "место": None, "ответ": None, "ветки": [], "папка": None, "названо": None}


def about(record: dict, path: Path) -> None:
    """Описание помощника из его meta-файла: он появляется вместе с журналом."""
    meta = read_json(path.with_name(path.stem + living_helpers.META), {})
    record.update({"родитель": meta.get("parentAgentId"), "тип": meta.get("agentType"), "модель": meta.get("model") or record["модель"],
                   "название": str(meta.get("description") or "")})


def note_line(record: dict, line: bytes) -> None:
    """Одна строка журнала — в запись. Разбираются только нужные виды: остальное — две трети объёма."""
    if b'"type":"assistant"' in line:
        kind = "assistant"
    elif b'"type":"ai-title"' in line:
        kind = "ai-title"
    elif record["с"] is None and b'"type":"user"' in line:
        kind = "user"
    else:
        return
    try:
        row = json.loads(line)
    except ValueError:
        return
    if row.get("type") != kind:
        return
    if kind == "ai-title":
        record["название"] = str(row.get("aiTitle") or row.get("title") or "")
        return
    record["с"] = record["с"] or row.get("timestamp")
    if record["вид"] == "сессия" and row.get("entrypoint") not in (None, "cli"):
        record["вид"] = "служба"
    message = row.get("message") if isinstance(row.get("message"), dict) else {}
    if kind == "user":
        text = message.get("content")
        part = living_helpers.PART.search(text) if isinstance(text, str) and record["вид"] == "помощник" else None
        record["задача"] = part[1].partition("#")[0] if part else None
        return
    note_answer(record, row, message)


def note_answer(record: dict, row: dict, message: dict) -> None:
    record["до"] = row.get("timestamp") or record["до"]
    record["папка"] = row.get("cwd") or record["папка"]
    branch = row.get("gitBranch")
    if branch and branch not in MASTER and branch not in record["ветки"]:
        record["ветки"] = [*record["ветки"], branch][-8:]
    if row.get("isApiErrorMessage"):
        record["конец"] = "связь"
        return
    model, usage = message.get("model"), message.get("usage") or {}
    if model and not model.startswith("<"):
        record["модель"] = model
    # Блоки одного ответа ложатся отдельными строками, и каждая несёт расход всего ответа.
    spent = sum(usage.get(name) or 0 for name in ("input_tokens", "output_tokens", "cache_creation_input_tokens"))
    ident, counted = record["ответ"] or (None, 0)
    if ident == message.get("id"):
        record["токены"] -= counted
    else:
        record["ответов"] += 1
    record["токены"] += spent
    record["ответ"] = [message.get("id"), spent]
    record["конец"] = "закончил" if message.get("stop_reason") == "end_turn" else "оборвался"


def read_on(record: dict, path: Path) -> bool:
    """Дочитать журнал. Подменённый или усечённый считается заново."""
    try:
        got = append_reader.appended(path, record["место"])
    except OSError:
        return False
    if got.restarted:
        record.update(fresh(path))
        if record["вид"] == "помощник":
            about(record, path)
    elif not got.lines:
        return False
    for line in got.lines:
        note_line(record, line)
    record["место"] = got.mark
    return True


class Index:
    def __init__(self, transcripts: Path, panel: Path, own: Path):
        self.transcripts, self.panel, self.own = transcripts, panel, own
        for folder, mode in ((panel, 0o2770), (own, 0o700)):
            if not folder.is_dir():
                folder.mkdir(parents=True)
                folder.chmod(mode)
        kept = read_json(own / ACTIVE, {})
        self.folders, self.active = kept.get("каталоги") or {}, kept.get("живые") or {}
        self.mask, self.shown, self.opened, self.saved, self.renamed = None, None, None, len(self.active), False

    # ── что нового ──

    def changed_folders(self):
        """(каталог, прежнее время) там, где появился файл. Каталог помощников заводится внутри сессии, и время
        верхнего каталога его не выдаёт, поэтому спрашивается каждый."""
        root, sessions = str(self.transcripts), self.folders.setdefault("сессии", [])
        # Строками, а не Path: каталогов сотни, оборотов — двенадцать в минуту.
        places = [root, *(f"{root}/{name}/subagents" for name in sessions), *(name for name in self.folders if "/workflows/" in name)]
        for place in places:
            try:
                stamp = os.stat(place).st_mtime_ns
            except OSError:
                continue
            before = self.folders.get(place)
            if stamp != before:
                self.folders[place] = stamp
                yield Path(place), before or 0

    def discover(self) -> bool:
        found = False
        for place, before in list(self.changed_folders()):
            found = True
            for entry in os.scandir(place):
                if place == self.transcripts and entry.is_dir():
                    if entry.name not in self.folders["сессии"]:
                        self.folders["сессии"].append(entry.name)
                elif entry.name == "workflows" and entry.is_dir():
                    for nested in os.scandir(entry.path):
                        self.folders.setdefault(nested.path, 0)
                elif entry.name.endswith(".jsonl") and (place == self.transcripts or entry.name.startswith("agent-")):
                    self.meet(Path(entry.path), entry.stat().st_mtime_ns, before)
        return found

    def meet(self, path: Path, written: int, before: int) -> None:
        """Файл, писавшийся после прошлого взгляда на каталог, — новый или ожил. Секунда запаса: времена ставят разные часы ядра."""
        key = path.stem.removeprefix("agent-")
        if key not in self.active and written >= before - 1_000_000_000:
            self.revive(key, path)

    def revive(self, key: str, path: Path | None = None) -> None:
        if self.opened is None:
            self.opened = read_json(self.own / ARCHIVE, {})
        kept = self.opened.get(key)
        path = path or (self.transcripts / kept["файл"] if kept else None)
        if path is None:
            path = next(iter(self.transcripts.glob(f"*/subagents/agent-{key}.jsonl")), None)
        if path is not None:
            self.active[key] = kept or {**fresh(path), "файл": str(path.relative_to(self.transcripts))}

    # ── оборот ──

    def turn(self, launches: dict, now: float) -> bool:
        """Один оборот карты; True — показываемое изменилось."""
        tasks = {row["агент"]: row.get("task") for row in launches.values() if row.get("агент")}
        found = self.discover()
        for key in tasks.keys() - self.active.keys():
            if KEY.fullmatch(key):
                self.revive(key)
        self.opened = None              # архив велик: на один оборот, не на жизнь процесса
        news = [key for key, record in self.active.items() if self.look(record)]
        for key, task in tasks.items():
            if key in self.active and task not in (None, "-", self.active[key]["задача"]):
                self.active[key]["задача"] = task
                news.append(key)
        moved = self.settle(now, set(tasks))
        rows = [self.row(record, self.is_alive(record, tasks, now)) for record in self.active.values()]
        if found or news or moved or self.renamed or len(self.active) != self.saved:
            self.saved, self.renamed = len(self.active), False
            save(self.own / ACTIVE, {"каталоги": self.folders, "живые": self.active})
        if rows == self.shown:
            return False
        self.shown = rows
        self.show(LIVE, rows)
        return True

    def show(self, name: str, rows: list) -> None:
        save(self.panel / name, {"v": 1, "строки": rows}, 0o640)

    def look(self, record: dict) -> bool:
        path = self.transcripts / record["файл"]
        try:
            size = os.stat(path).st_size
        except OSError:
            return False
        return size != record.get("размер") and self.reread(record, path, size)

    @staticmethod
    def reread(record: dict, path: Path, size: int) -> bool:
        read = read_on(record, path)
        record["размер"] = size
        return read

    @staticmethod
    def is_alive(record: dict, tasks: dict, now: float) -> bool:
        if record["вид"] == "помощник":
            return record["id"] in tasks
        return now - (living_helpers.epoch(record["до"]) or 0) < SESSION_ALIVE_S

    def row(self, record: dict, alive: bool) -> dict:
        """Показываемая строка. Имя закрывается один раз на каждое своё значение."""
        raw = [record.get("название") or "", record["задача"] or "", record["с"]]
        if record["названо"] is None or record["названо"][0] != raw:
            self.mask = self.mask or agents_mask.Mask(agents_mask.known_values())
            self.renamed = True         # имя закрывается с чтением хранилища: следующему процессу карты оно нужно готовым
            record["названо"] = [raw, [self.title(record, raw[0])[:NAME_MAX], self.mask.text(raw[1])[:NAME_MAX]]]
        name, task = record["названо"][1]
        return {**{key: record[key] for key in SHOWN}, "имя": name, "задача": task or None, "идёт": alive}

    def title(self, record: dict, raw: str) -> str:
        """Смену узнают по дню и часу начала. Имя, от которого маска откусила кусок, рядом с ними только путает."""
        shown, start = self.mask.text(raw), living_helpers.epoch(record["с"]) if record["вид"] == "сессия" else None
        if not start:
            return shown
        shift = f"Смена {datetime.fromtimestamp(start):%d.%m в %H:%M}"
        return f"{shift} · {shown}" if shown and shown == raw else shift

    @staticmethod
    def is_quiet(record: dict, now: float) -> bool:
        return now - (living_helpers.epoch(record["до"] or record["с"]) or 0) > QUIET_S

    def awaken(self, now: float) -> None:
        """Продолженная сессия: её журнал растёт, а каталоги молчат. Помощника в этом случае называет судья живых."""
        for entry in os.scandir(self.transcripts):
            key = entry.name.removesuffix(".jsonl")
            if entry.name.endswith(".jsonl") and key not in self.active and now - entry.stat().st_mtime < SESSION_ALIVE_S:
                self.revive(key, Path(entry.path))

    def settle(self, now: float, living: set) -> bool:
        """Замолчавшие — пачкой в архив и в большой показываемый файл."""
        quiet = [key for key, record in self.active.items() if key not in living and self.is_quiet(record, now)]
        archive = self.own / ARCHIVE
        if not quiet or archive.exists() and now - archive.stat().st_mtime < PACK_S:
            return False
        self.archive({key: self.active.pop(key) for key in quiet})
        return True

    def archive(self, records: dict) -> None:
        kept, self.opened = {**read_json(self.own / ARCHIVE, {}), **records}, None
        rows = [self.row(record, False) for key, record in kept.items() if key not in self.active and record["с"]]
        self.show(SETTLED, rows)
        save(self.own / ARCHIVE, kept)

    def fill(self) -> int:
        """Первый сбор: всё, что есть, одним проходом."""
        list(self.discover_all())
        for record in self.active.values():
            self.look(record)
        count, now = len(self.active), time.time()
        # Недавние остаются под присмотром: рост их журнала времени каталога не меняет.
        self.archive({key: self.active.pop(key) for key in list(self.active) if self.is_quiet(self.active[key], now)})
        save(self.own / ACTIVE, {"каталоги": self.folders, "живые": self.active})
        return count

    def discover_all(self):
        # Каталоги сессий и вложенных процессов становятся известны по ходу: два прохода после первого их добирают.
        for _ in range(3):
            yield self.discover()


# ── вход живой карты ─────────────────────────────────────────────────────────

_state: dict = {"указатель": None, "сбор": 0.0, "лента": 0.0, "оборот": 0.0}


def turn(launches: dict, period: float) -> None:
    """Один вызов из цикла карты, пять раз в секунду: отметку «смотрят» видно сразу, указатель — раз в период карты.
    Сбой экрана карту не роняет: причина в журнале."""
    now = time.time()
    try:
        panel = panel_dir()
        if not panel.parent.is_dir():
            return
        call_feed(panel, now)
        if now - _state["оборот"] < period:
            return
        _state["оборот"] = now
        step(panel, launches, now)
    except Exception as err:  # noqa: BLE001 — экран не роняет живую карту
        _state["оборот"] = now + 60
        events.emit("scripts/lib/agents_index.py", "agents.index", "error", journal="live-map",
                    data={"ошибка": f"{type(err).__name__}: {err}"[:300]})


def step(panel: Path, launches: dict, now: float) -> None:
    if _state["указатель"] is None:
        folder = living_helpers.stall_judge().project_transcripts()
        if folder is None:
            return
        if not (own_dir() / ARCHIVE).exists():
            # Первый сбор идёт минуты, срок жизни карты — минута: он в своём процессе, второй такой не начнёт замок.
            if now - _state["сбор"] > 60:
                _state["сбор"] = now
                detached("agents_index.py", "--собрать")
            return
        _state["указатель"] = Index(folder, panel, own_dir())
        _state["указатель"].awaken(now)
        tidy(panel, now)
    _state["указатель"].turn(launches, now)


def detached(name: str, *arguments: str) -> None:
    # Первый сбор читает гигабайты: диск, как и процессор, — после всех остальных.
    subprocess.Popen(["nice", "-n", "10", "ionice", "-c", "2", "-n", "7", sys.executable, str(Path(__file__).with_name(name)), *arguments], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def wanted(panel: Path, now: float) -> list:
    """Номера, которые смотрят сейчас, свежие первыми. Имя файла пишет служба панели: негодное не берётся."""
    found = []
    for entry in os.scandir(panel):
        key = entry.name.removesuffix(WANT)
        if entry.name.endswith(WANT) and KEY.fullmatch(key) and entry.is_file(follow_symlinks=False):
            age = now - mark_time(entry.path)
            if age < WATCHED_S:
                found.append((age, key))
    return [key for _, key in sorted(found)]


def is_open(panel: Path, now: float) -> bool:
    """Открыт сам экран: процесс ленты греется заранее, загрузка маски — две трети ожидания."""
    return now - mark_time(panel / OPEN) < WATCHED_S


def mark_time(path) -> float:
    """Чужую отметку служба панели заводит заново, и на миг её нет."""
    try:
        return os.lstat(path).st_mtime
    except OSError:
        return 0.0


def call_feed(panel: Path, now: float) -> None:
    """Экран открыт — процесс ленты должен идти. Живой держит замок, и новый не нужен."""
    if now - _state["лента"] < FEED_RETRY_S or not panel.is_dir() or not (is_open(panel, now) or wanted(panel, now)):
        return
    _state["лента"] = now
    held = lock("feed.lock")
    if held is not None:
        held.close()
        detached("agents_feed.py")


def lock(name: str):
    """Открытый файл под замком или None: занят. Закрытие отпускает замок."""
    own_dir().parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    own_dir().mkdir(mode=0o700, exist_ok=True)
    handle = open(own_dir() / name, "a", encoding="utf-8")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def tidy(panel: Path, now: float) -> None:
    """Ленты, за которыми никто не вернулся: процесс убирает свои сам, это — за убитым."""
    watched = set(wanted(panel, now))
    for entry in list(os.scandir(panel)):
        key = entry.name.partition(".")[0]
        if entry.name not in (SETTLED, LIVE) and key not in watched and now - mark_time(entry.path) > LEFT_S:
            Path(entry.path).unlink(missing_ok=True)


def find(key: str) -> dict | None:
    """Запись по номеру — своя, из каталога агента."""
    if not KEY.fullmatch(key):
        return None
    active = read_json(own_dir() / ACTIVE, {}).get("живые") or {}
    return active.get(key) or read_json(own_dir() / ARCHIVE, {}).get(key)


def main() -> int:
    held = lock("fill.lock")
    folder = living_helpers.stall_judge().project_transcripts()
    if held is None or folder is None or (own_dir() / ARCHIVE).exists():
        return 0
    started = time.process_time()
    count = Index(folder, panel_dir(), own_dir()).fill()
    print(f"собрано журналов {count}, процессора {time.process_time() - started:.1f} с")
    return 0


if __name__ == "__main__":
    sys.exit(main())
