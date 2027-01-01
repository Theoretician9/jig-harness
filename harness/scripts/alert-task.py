#!/usr/bin/env python3
"""Писатель задач по тревогам сторожей: весть владельцу становится карточкой.

Владелец 25.10.2026: сторож шлёт весть только ему, а работу должна делать
модель. Здесь весть сторожа (ключ `<сторож>:<род беды>`) превращается в
карточку карты, которую модель берёт сама. Спека: .tasks/hr.watchers-report-
must-create-model-task/spec.md (ред. 2), состояния зова — §3.2.

    alert-task.py --key K --title T --text X [--watcher W] [--line L]
    alert-task.py --resolve K        # сторож видит зелёное
    alert-task.py --settle P --red K…  # красны сейчас только K: прочие ключи под приставкой P зеленеют
    alert-task.py --drain            # донести отложенное, погасить тревоги снятых сторожей,
                                     # карточки погашенных тревог — из plan в «принято»,
                                     # открытой карточке без строк журнала — вернуть тревогу
    alert-task.py --is-green K       # приёмка: 0 и «ЗЕЛЁНОЕ K», иначе 1
    alert-task.py --open             # открытые ключи
    alert-task.py --sweep-orphans    # после отката: погасить тревоги сторожей вне описи раскладки
    alert-task.py --selftest
Коды: 0 заведена/повтор/зелёное/беклог/донос · 1 отказ (карта нечитаема) ·
2 кривой вызов · 3 не легло (замок очереди занят: намерения нет нигде) ·
4 отложено (лок занят, намерение в очереди) · 5 потолок сторожа · 6 зов из сессии.

Потолок сторожа: ALERT_TASKS_PER_WATCHER_<СТОРОЖ> (дефис и точка — подчёркивание, заглавные),
нет ключа — общий ALERT_TASKS_PER_WATCHER.

Состояние тревоги живёт в журнале $LOG_DIR/тревоги-сторожей.jsonl, а не в
карте: карта пишется один раз, при рождении карточки, повтор — строка журнала.
"""
from __future__ import annotations

import argparse
import datetime
import fcntl
import functools
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
# Дверь для мутаций: проба подставляет копию библиотеки карточек.
sys.path.insert(0, os.environ.get("HARNESS_CARDS_LIB") or str(HERE / "lib"))
import cards  # noqa: E402
import live_config  # noqa: E402
import patterns  # noqa: E402
from config import активная_линия, из_файла, конфиг, путь_harness_conf  # noqa: E402
from neighbor import модуль  # noqa: E402
from roots import project_root  # noqa: E402

# Форму ключа судит patterns.py (один судья); запасная нужна, пока форма не
# внесена туда, и совпадает с ней по смыслу.
KEY_FORM = getattr(patterns, "КЛЮЧ_ТРЕВОГИ", None) or re.compile(
    r"[a-z0-9][a-z0-9._-]*:[a-z0-9:._-]*")
KEY_MAX = 80
SESSION_REFUSED, BAD_CALL, NOT_QUEUED, DEFERRED, CEILING, REFUSED = 6, 2, 3, 4, 5, 1
JOURNAL_ROW_MAX = 4096


def setting(name: str, default: str) -> str:
    """Окружение старше файла: проба задаёт пороги своим стендом."""
    return os.environ.get(name) or из_файла(путь_harness_conf()).get(name) or default


class Paths:
    def __init__(self) -> None:
        passport = конфиг()
        self.log = Path(passport["LOG_DIR"])
        project = Path(passport.get("PROJECT_DIR") or project_root(HERE.parent))
        self.map = Path(os.environ.get("HARNESS_DEVMAP") or project / "dev-map.yaml")
        self.archive = Path(os.environ.get("DEVMAP_ARCHIVE")
                            or project / "docs" / "dev-map-archive.yaml")
        self.project = project
        self.journal = self.log / cards.JOURNAL_NAME
        self.queue = self.log / cards.QUEUE_NAME
        self.queue_lock = self.log / "locks" / "тревоги-ждут.lock"
        self.drain_lock = self.log / "locks" / "тревоги-донос.lock"
        self.journal_lock = self.log / "locks" / "тревоги-журнал.lock"
        self.failures = self.log / "tg_failures.log"


def claude_ancestors(stop: int = 0) -> list:
    """Предки процесса с именем `claude` ниже `stop`: окружение снимается одной
    командой (`env -u`), а родословную процесс сменить не может. Отрыв через
    `setsid` делает сироту — его ловит правило guard_bash по тексту команды."""
    found, pid = [], os.getppid()
    while pid > 1 and pid != stop:
        try:
            status = Path(f"/proc/{pid}/status").read_text(encoding="utf-8")
        except OSError:
            break
        fields = dict(line.split(":\t", 1) for line in status.splitlines() if ":\t" in line)
        if fields.get("Name", "").strip() == "claude":
            found.append(pid)
        pid = int(fields.get("PPid", "0").strip() or 0)
    return found


def stand_root(paths: Paths) -> int:
    """Дверь стенда пробы: ALERT_STAND_ROOT — PID пробы, выше него родословная не
    судится. Ворота выпуска гонит оркестратор из сессии, и `claude` — предок
    каждой пробы; без двери стенд получал 6 на каждый зов. Карта собственного
    дерева писателя (боевая) дверь не открывает: стенд пишет только в свою."""
    root = os.environ.get("ALERT_STAND_ROOT", "")
    own_tree = project_root(HERE.parent)
    if not root.isdigit() or paths.map.resolve().is_relative_to(own_tree):
        return 0
    return int(root)


# Дверь, а не сторож: ключ ей дал ЕЁ звонящий, судить надо его.
PASS_THROUGH = {"tg_send.sh"}


def script_of(pid: int) -> Path | None:
    """Файл, который исполняет процесс: `bash x.sh`, `python3 -u x.py`. Обёртка
    (`timeout 30 …`) и код в строке (`bash -c …`) файла не исполняют — None."""
    try:
        argv = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace").split("\0")
        cwd = Path(os.readlink(f"/proc/{pid}/cwd"))
    except OSError:
        return None
    for arg in argv[1:]:
        if arg and not arg.startswith("-"):
            path = (cwd / arg).resolve()
            return path if path.is_file() else None
    return None


def watcher_caller(stop: int) -> Path | None:
    """Ближайший скрипт над писателем (до `claude` или `stop`), если это сторож
    своего дерева: scripts/ или harness/demons/, не проба `test_*`. Сторож,
    которого запустила сессия (ворота помощника гонят remote-run.py), судит
    реальность сам, и его тревога не должна теряться; 29.11–06.12 так
    отказано 285 тревог (.tasks/hr.outcome-slo-watch/)."""
    # Сторож харнеса исполняется из папки версии, свой сторож копии — из проекта.
    project = project_root(HERE.parent)
    homes = {HERE, HERE.parent / "harness" / "demons", project / "scripts", project / "harness" / "demons"}
    pid = os.getppid()
    while pid > 1 and pid != stop:
        try:
            status = Path(f"/proc/{pid}/status").read_text(encoding="utf-8")
        except OSError:
            return None
        fields = dict(line.split(":\t", 1) for line in status.splitlines() if ":\t" in line)
        if fields.get("Name", "").strip() == "claude":
            return None
        script = script_of(pid)
        if script and script.name not in PASS_THROUGH:
            watcher = script.parent in homes and not script.name.startswith("test_")
            return script if watcher else None
        pid = int(fields.get("PPid", "0").strip() or 0)
    return None


def called_from_session(paths: Paths) -> bool:
    stop = stand_root(paths)
    in_session = bool(os.environ.get("CLAUDE_CODE_SESSION_ID")) or bool(claude_ancestors(stop))
    return in_session and watcher_caller(stop) is None


def refuse_session(paths: Paths, key: str, watcher: str | None) -> int:
    # Тревогу заводит и снимает демон: карточка или «зелёное» от смены накрутило
    # бы себе вес либо закрыло приёмку без починки.
    log_event(paths, "из-сессии", key, why="зов из сессии", watcher=watcher)
    print("alert-task: зов из сессии отказан — тревогой ведает сторож", file=sys.stderr)
    return SESSION_REFUSED


def now_stamp() -> str:
    # Микросекунды: «зелёное» и намерение отличаются порой долями секунды, а
    # снятие отложенного (Р-23) сравнивает их по времени.
    return datetime.datetime.now().astimezone().isoformat(timespec="microseconds")


def watcher_of(key: str, given: str | None = None) -> str:
    return given or key.split(":")[0]


def journal_lines(paths: Paths) -> list:
    try:
        return paths.journal.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []


def log_event(paths: Paths, event: str, key: str, card_id: str = "", why: str = "",
              watcher: str | None = None) -> None:
    row = {"ts": now_stamp(), "ключ": key, "событие": event, "id": card_id,
           "сторож": watcher_of(key, watcher), "почему": why[:500]}
    data = (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8")
    if len(data) >= JOURNAL_ROW_MAX:
        raise ValueError("строка журнала длиннее 4 КБ")
    paths.log.mkdir(parents=True, exist_ok=True)
    paths.journal_lock.parent.mkdir(parents=True, exist_ok=True)
    # Общий замок: сжатие журнала подменяет файл, и строка, дописанная в старый,
    # пропала бы. Между собой писатели не мешают — строка короче страницы под
    # O_APPEND пишется целиком.
    with open(paths.journal_lock, "a", encoding="utf-8") as guard:
        fcntl.flock(guard, fcntl.LOCK_SH)
        fd = os.open(paths.journal, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)


def compact_journal(paths: Paths) -> None:
    """Сжатие журнала, когда он вырос: повторы старше суток сливаются счётчиком.
    Без этого каждый прогон каждого сторожа растит файл, который читает осмотр
    очереди. Занятый замок — не беда: сожмёт следующий зов."""
    limit = int(setting("ALERT_JOURNAL_COMPACT_BYTES", "262144"))
    try:
        if paths.journal.stat().st_size < limit:
            return
    except OSError:
        return
    paths.journal_lock.parent.mkdir(parents=True, exist_ok=True)
    with open(paths.journal_lock, "a", encoding="utf-8") as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        lines = journal_lines(paths)
        rows = cards.compact_rows(cards.parse_journal(lines), time.time())
        if len(rows) == len(lines):
            return          # всё свежее: запись того же файла — лишняя работа каждого зова
        body = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
        tmp = paths.journal.with_suffix(".tmp")
        tmp.write_text(body, encoding="utf-8")
        os.replace(tmp, paths.journal)


def alert_states(rows: list) -> dict:
    """{ключ: {state, watcher, id, since, repeats}} за один проход журнала."""
    last: dict = {}
    for row in rows:
        if row.get("ключ"):
            last[row["ключ"]] = row
    states = {}
    for key, item in cards.fold_journal(rows).items():
        source = item["birth"] or last[key]
        states[key] = {"state": cards.state_of(item), "watcher": watcher_of(key, source.get("сторож")),
                       "id": source.get("id") or "", "since": source.get("ts"),
                       "repeats": item["repeats"]}
    return states


def alert_state(lines: list, key: str) -> str:
    found = alert_states(cards.parse_journal(x for x in lines if key in x)).get(key)
    return found["state"] if found else "нет"


def valid_key(key: str) -> bool:
    return len(key) <= KEY_MAX and ":" in key and bool(KEY_FORM.fullmatch(key))


def archive_ids(paths: Paths) -> set:
    try:
        return cards.task_ids(cards.parse_map(paths.archive.read_text(encoding="utf-8")))
    except OSError:
        return set()


@functools.lru_cache(maxsize=1)
def parsed_map(text: str) -> dict:
    """Разбор одного текста карты — один на процесс: донос судит строки очереди по одной,
    а карта между ними обычно та же. Результат общий, менять его нельзя."""
    return cards.parse_map(text)


# ── карточка ────────────────────────────────────────────────────────────────

def recheck_command(paths: Paths, watcher: str) -> str:
    demon = paths.project / "harness" / "demons" / f"{watcher}.sh"
    if demon.is_file():
        return f"bash harness/demons/{watcher}.sh"
    return f"дождаться следующего прогона сторожа {watcher}"


def build_summary(paths: Paths, watcher: str, text: str) -> str:
    """Не длиннее потолка прополки. В хвосте НАРОЧНО стоит «починить»: только по
    этому слову судья характера даёт `починка`, а не полный пайплайн."""
    ceiling = int(setting("DEVMAP_SUMMARY_MAX", "500"))
    head = f"Сторож {watcher} {datetime.datetime.now():%d.%m %H:%M}: "
    tail = f" Разобрать причину и починить. Перепроверить сторожем: {recheck_command(paths, watcher)}."
    if модуль("limit_mark").лимит_держится():
        tail += " Лимит подписки: держится."
    body = cards.без_ключей(text).strip().replace("\n", " ")
    room = max(0, ceiling - len(head) - len(tail))
    if len(body) > room:
        body = body[:max(0, room - 1)] + "…"
    return (head + body + tail)[:ceiling]


def for_builder(paths: Paths, key: str) -> bool:
    """Тревога о коде харнеса у копии: чинит её тот, кто строит харнес, а не смена копии."""
    if setting("EVOLUTION_ROLE", "") != "copy":
        return False
    try:
        data = live_config.load("queue", paths.project / "harness" / "config" / "queue.yaml")
    except (OSError, yaml.YAMLError):
        return False
    prefixes = data.get("тревоги_строителя") or []
    return key.startswith(tuple(prefixes))


def render_card(card_id: str, key: str, title: str, summary: str, builder: bool) -> str:
    today = datetime.date.today().isoformat()
    check = {"команда": f"python3 scripts/alert-task.py --is-green {key}",
             "ждём": f"ЗЕЛЁНОЕ {key}"}
    depth = cards.глубина_строкой(f"{title} {summary}", today)
    return "\n".join([
        f"      - id: {card_id}",
        "        status: plan",
        "        owner_testable: false",
        f"        источник: {cards.ALERT_SOURCE_PREFIX}{key}",
        f"        заведено: \"{today}\"",
        "        завёл: scripts/alert-task.py",
        *(["        исполнитель: строитель"] if builder else []),
        f"        глубина: {depth}",
        f"        title: {json.dumps(title, ensure_ascii=False)}",
        f"        summary: {json.dumps(summary, ensure_ascii=False)}",
        f"        проверка: {{ команда: {json.dumps(check['команда'], ensure_ascii=False)}, "
        f"ждём: {json.dumps(check['ждём'], ensure_ascii=False)} }}",
        "        volume: { loc: 30, complexity: 2, tokens_k: 30, estimated: true }",
        "        when: { started: null, done: null, tested: null, estimated: true }",
        "",
    ])


# ── зов: решение под локом ──────────────────────────────────────────────────

def open_keys_of(rows: list, data: dict, watcher: str, skip: str) -> list:
    """Открытые ключи сторожа: журнал говорит «открыта» И карточка ещё открыта.
    Только журнал держал бы место за карточкой, которую уже закрыли руками.
    Карта приходит разобранной: разбор живой карты стоит 15 с, а 16.12 его повторяли
    на каждый открытый ключ каждой строки очереди."""
    states = alert_states(rows)
    keys = {r["ключ"] for r in rows
            if r.get("сторож") == watcher and r.get("ключ") and r["ключ"] != skip}
    return sorted(k for k in keys if states[k]["state"] == "открыта"
                  and cards.open_card_in(data, cards.ALERT_SOURCE_PREFIX + k))


class Outcome:
    def __init__(self) -> None:
        self.kind = ""
        self.card_id = ""
        self.notice = ""
        self.open_count = 0
        self.refused_count = 0
        self.watcher = ""


def process(paths: Paths, intent: dict, wait: float, born_event: str) -> Outcome:
    """Один путь пп.2–5 §3.2 — и для живого зова, и для донесения очереди."""
    key, line_id = intent["key"], intent.get("line") or "harness"
    watcher = watcher_of(key, intent.get("watcher"))
    source = cards.ALERT_SOURCE_PREFIX + key
    result = Outcome()
    result.watcher = watcher
    chosen: dict = {}

    def decide(map_text: str) -> bool:
        # Зелёное судится и здесь, под локом карты: донос проверяет его до лока,
        # а ждёт лок секунды — «зелёное», легшее за это время, иначе получало
        # «повтор» поверх себя, и тревога оставалась красной (находка sample-11).
        lines = journal_lines(paths)
        if green_after(lines, key, str(intent.get("ts"))):
            result.kind = "снята-до-записи"
            log_event(paths, result.kind, key, watcher=watcher)
            return False
        data = chosen["data"] = parsed_map(map_text)
        found = cards.open_card_in(data, source)
        if found:
            result.kind = "беклог" if found.get("status") == "беклог" else "повтор"
            result.card_id = found["id"]
            log_event(paths, result.kind, key, found["id"], watcher=watcher)
            return False
        rows = cards.parse_journal(lines)
        opened = open_keys_of(rows, data, watcher, key)
        ceiling = setting(f"ALERT_TASKS_PER_WATCHER_{watcher.upper().replace('-', '_').replace('.', '_')}",
                          setting("ALERT_TASKS_PER_WATCHER", "3"))
        if len(opened) >= int(ceiling):
            result.kind = "потолок"
            result.open_count = len(opened)
            refused = {r["ключ"] for r in rows
                       if r.get("событие") == "потолок" and r.get("сторож") == watcher}
            result.refused_count = len(refused | {key})
            log_event(paths, "потолок", key, why=f"открыто {len(opened)}", watcher=watcher)
            return False
        line = next((x for x in data.get("lines") or [] if x.get("id") == line_id), None)
        if line is None:
            raise cards.MapRefused(f"ОТКАЗ: в карте нет линии «{line_id}»")
        chosen["line"] = line
        return True

    def build(_map_text: str) -> list:
        # Тот же текст под тем же замком карты: разбор из decide годится.
        taken = cards.task_ids(chosen["data"]) | archive_ids(paths)
        title = cards.без_ключей(intent.get("title") or key).strip()[:110] or key
        summary = build_summary(paths, watcher, intent.get("text") or title)
        prefix = cards.приставка_линии(chosen["line"])
        chosen["id"] = cards.идентификатор(prefix, title, taken, "alert-" + key.replace(":", "-"))
        chosen["title"], chosen["summary"] = title, summary
        return [render_card(chosen["id"], key, title, summary, for_builder(paths, key))]

    def committed() -> None:
        active = активная_линия()
        why = ""
        if active and active != line_id:
            why = f"линия {line_id} не активна — будильник её не назовёт"
            result.notice = why
        log_event(paths, born_event, key, chosen["id"], why, watcher=watcher)
        result.kind, result.card_id = born_event, chosen["id"]

    # Разбор — до лока: под ним его ждали бы все писатели карты, а текст там обычно тот же.
    parsed_map(paths.map.read_text(encoding="utf-8"))
    cards.write_cards_locked(paths.map, line_id, build, recheck=decide,
                             lock_wait_sec=wait, committed=committed)
    return result


# ── очередь отложенных намерений ───────────────────────────────────────────

class QueueBusy(Exception):
    """Замок очереди не взят за предел: держатель завис, а ждать его — встать всем."""


class QueueLock:
    """Короткий замок очереди: под ним только чтение и запись файла очереди. 16.12 донос
    держал его 63 мин, и за ним встали 124 зова; ожидание поэтому с пределом
    ALERT_QUEUE_LOCK_WAIT_SEC, дальше — QueueBusy."""

    def __init__(self, paths: Paths) -> None:
        paths.queue_lock.parent.mkdir(parents=True, exist_ok=True)
        self.handle = open(paths.queue_lock, "a", encoding="utf-8")
        self.wait = float(setting("ALERT_QUEUE_LOCK_WAIT_SEC", "30"))

    def __enter__(self):
        deadline = time.monotonic() + self.wait
        while True:
            try:
                fcntl.flock(self.handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    self.handle.close()
                    raise QueueBusy(f"замок очереди занят дольше {self.wait:g} с") from None
                time.sleep(0.1)

    def __exit__(self, *_exc) -> None:
        self.handle.close()


def queue_rows(paths: Paths) -> list:
    try:
        lines = paths.queue.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return [r for r in cards.parse_journal(lines) if isinstance(r.get("key"), str) and r["key"]]


def store_queue(paths: Paths, rows: list) -> None:
    body = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    tmp = paths.queue.with_suffix(".tmp")
    tmp.write_text(body, encoding="utf-8")
    os.replace(tmp, paths.queue)


def enqueue(paths: Paths, intent: dict) -> None:
    """Намерение по ключу одно: повторный зов при той же беде обновляет строку,
    а не растит очередь на каждом прогоне сторожа."""
    with QueueLock(paths):
        rows = [r for r in queue_rows(paths) if r.get("key") != intent["key"]]
        store_queue(paths, rows + [intent])


def green_after(lines: list, key: str, stamp: str) -> bool:
    # Разбираются только строки ключа: журнал — тысячи строк, а спрашивают на каждую строку очереди.
    return any(r.get("ключ") == key and r.get("событие") == cards.GREEN_EVENT
               and cards.epoch(r.get("ts")) > cards.epoch(stamp) for r in cards.parse_journal(x for x in lines if key in x))


def drain(paths: Paths) -> dict:
    """Донос очереди. Строки судятся ВНЕ замка очереди (каждая — разбор карты под замком
    карты), а под ним только снимок и запись: 16.12 суд шёл под замком, и зовы стояли час.
    Доносит один процесс: второй, увидев занятый замок доноса, уходит — строки донесёт тот."""
    stats = {"added": 0, "repeats": 0, "dropped": 0, "ceiling": 0, "left": 0, "reason": ""}
    if not paths.queue.exists() or paths.queue.stat().st_size == 0:
        return stats
    paths.drain_lock.parent.mkdir(parents=True, exist_ok=True)
    with open(paths.drain_lock, "a", encoding="utf-8") as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            stats["left"], stats["reason"] = len(queue_rows(paths)), "донос уже идёт"
            return stats
        return drain_held(paths, stats)


def row_id(row: dict) -> tuple:
    return row["key"], str(row.get("ts"))


def drain_held(paths: Paths, stats: dict) -> dict:
    with QueueLock(paths):
        rows = queue_rows(paths)
        broken = len([x for x in paths.queue.read_text(encoding="utf-8").splitlines()
                      if x.strip()]) - len(rows)
    if broken:
        print(f"alert-task: в очереди {broken} строк без ключа пропущено", file=sys.stderr)
    wait = float(setting("ALERT_LOCK_WAIT_SEC", "5"))
    lines = journal_lines(paths)
    handled, ceilings = set(), {}
    for row in rows:
        key = row["key"]
        if green_after(lines, key, str(row.get("ts"))):
            log_event(paths, "снята-до-записи", key, watcher=row.get("watcher"))
            stats["dropped"] += 1
            handled.add(row_id(row))
            continue
        try:
            outcome = process(paths, row, wait, "донесена")
        except cards.LockBusy:
            stats["reason"] = "лок карты занят"
            break
        except (yaml.YAMLError, OSError, cards.MapRefused) as error:
            stats["reason"] = f"карта не принимает: {error}"
            break
        handled.add(row_id(row))
        if outcome.kind == "донесена":
            stats["added"] += 1
        elif outcome.kind == "повтор":
            stats["repeats"] += 1
        elif outcome.kind == "потолок":
            stats["ceiling"] += 1
            ceilings[outcome.watcher] = outcome
        else:
            stats["dropped"] += 1
    for outcome in ceilings.values():       # доска — раз на сторожа, числа последней строки
        say_ceiling(outcome)
    # Строки, легшие за время суда, и новое намерение того же ключа (свежее ts) остаются.
    with QueueLock(paths):
        remaining = [r for r in queue_rows(paths) if row_id(r) not in handled]
        store_queue(paths, remaining)
    stats["left"] = len(remaining)
    return stats


# ── сообщения наружу ───────────────────────────────────────────────────────

def board_say(key: str, text: str, minutes: int) -> None:
    done = subprocess.run([sys.executable, str(HERE / "board.py"), "--сказать", key, text,
                           "--на", str(minutes)], capture_output=True, text=True, timeout=30)
    if done.returncode != 0:
        print(f"alert-task: доска не приняла «{key}»: {done.stderr.strip()[:150]}", file=sys.stderr)


def say_ceiling(outcome: Outcome) -> None:
    """Одна доска на оба пути: отложенная беда, упёршаяся в потолок при донесении,
    не должна исчезать тише, чем живой зов."""
    board_say("тревоги-выше-потолка",
              f"{outcome.watcher}: открыто {outcome.open_count}, отказано {outcome.refused_count}",
              1440)


def note_failure(paths: Paths, key: str, why: str) -> None:
    row = {"ts": now_stamp(), "script": "alert-task", "why": why[:300], "key": key}
    with open(paths.failures, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


# ── команды ────────────────────────────────────────────────────────────────

def queue_intent(paths: Paths, intent: dict, why: str) -> bool:
    """Намерение — в очередь; False — замок очереди завис. Намерение тогда не ждёт его,
    а уходит событием «замок-очереди-занят», и зов отвечает NOT_QUEUED: беду, которой нет ни
    в карте, ни в очереди, звонящий должен нести сам."""
    try:
        enqueue(paths, intent)
        return True
    except QueueBusy as busy:
        log_event(paths, "замок-очереди-занят", intent["key"], why=f"{why}; {busy}",
                  watcher=intent["watcher"])
        print(f"не легло {intent['key']}: {busy}")
        return False


def command_raise(paths: Paths, args) -> int:
    key = args.key
    if called_from_session(paths):
        return refuse_session(paths, key, args.watcher)
    intent = {"ts": now_stamp(), "key": key, "title": args.title,
              "text": args.text if args.text is not None else args.title,
              "line": args.line or "harness", "watcher": watcher_of(key, args.watcher)}
    try:
        compact_journal(paths)
        drain(paths)
    except (yaml.YAMLError, OSError, cards.MapRefused, QueueBusy):
        pass          # причину назовёт сам зов ниже, тем же отказом
    try:
        outcome = process(paths, intent, float(setting("ALERT_LOCK_WAIT_SEC", "5")), "заведена")
    except cards.LockBusy:
        if not queue_intent(paths, intent, "лок карты занят"):
            return NOT_QUEUED
        log_event(paths, "отложено", key, why="лок карты занят", watcher=intent["watcher"])
        print(f"отложено {key}")
        return DEFERRED
    except (yaml.YAMLError, OSError, cards.MapRefused) as error:
        why = f"карта не принимает: {error}"
        if not queue_intent(paths, intent, why):
            return NOT_QUEUED
        log_event(paths, "отказ", key, why=why, watcher=intent["watcher"])
        note_failure(paths, key, why)
        board_say("тревога-не-заведена", f"{key}: {why}"[:200], 180)
        print(f"alert-task: {why}", file=sys.stderr)
        return REFUSED
    if outcome.kind == "потолок":
        say_ceiling(outcome)
        print(f"потолок {outcome.watcher}: открыто {outcome.open_count}")
        return CEILING
    print(f"{outcome.kind} {outcome.card_id}")
    if outcome.notice:
        print(outcome.notice)
    return 0


def command_resolve(paths: Paths, key: str) -> int:
    if called_from_session(paths):
        return refuse_session(paths, key, None)
    queued = any(r.get("key") == key for r in queue_rows(paths))
    if alert_state(journal_lines(paths), key) == "открыта" or queued:
        # Отложенное намерение тоже закрывается: иначе донос родил бы карточку
        # на беду, которой уже нет (Р-23).
        log_event(paths, cards.GREEN_EVENT, key)
    return 0


def command_settle(paths: Paths, prefix: str, red: list) -> int:
    """Сторож назвал красное сейчас — прочие его открытые ключи под приставкой зеленеют.
    Суд по состоянию, а не по переходу: гашение, пришедшее раньше запоздалого зова,
    повторит следующий прогон сторожа."""
    if called_from_session(paths):
        return refuse_session(paths, prefix, None)
    gone = {key: who for key, who in open_alert_watchers(paths).items()
            if key.startswith(prefix) and key not in red}
    for key, who in gone.items():
        log_event(paths, cards.GREEN_EVENT, key, why="сторож не назвал красным", watcher=who)
    print(f"погашено {len(gone)}")
    return 0


def command_is_green(paths: Paths, key: str) -> int:
    lines = journal_lines(paths)
    state = alert_state(lines, key)
    if state == "зелёное":
        print(f"ЗЕЛЁНОЕ {key}")
        return 0
    if state == "нет":
        print(f"НЕТ {key}")
        return 1
    last = [r for r in cards.parse_journal(lines) if r.get("ключ") == key][-1]
    print(f"КРАСНОЕ {key}: {last.get('событие')}, {last.get('ts')}")
    return 1


def command_open(paths: Paths) -> int:
    for key, item in sorted(alert_states(cards.parse_journal(journal_lines(paths))).items()):
        if item["state"] == "открыта":
            print(f"{key}\t{item['id']}\tповторов {item['repeats']}\tс {item['since']}")
    return 0


def retired_watchers(paths: Paths) -> set:
    """Имена из `снятые_сторожа` system-jobs.yaml, у которых нет ни демона, ни скрипта.
    Кривой или нечитаемый файл даёт пустое множество: донос должен идти дальше."""
    try:
        data = yaml.safe_load((paths.project / "harness" / "config" / "system-jobs.yaml")
                              .read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError):
        return set()
    listed = data.get("снятые_сторожа") if isinstance(data, dict) else None
    if not isinstance(listed, list):
        return set()
    # Тревогу живого сторожа список не снимает: иначе правка одной строки
    # заменила бы починку.
    return {name for name in listed if isinstance(name, str)
            and not (paths.project / "harness" / "demons" / f"{name}.sh").exists()
            and not (paths.project / "scripts" / f"{name}.py").exists()}


def open_alert_watchers(paths: Paths) -> dict:
    """{ключ: сторож} открытых тревог и отложенных намерений."""
    lines = journal_lines(paths)
    found = {key: item["watcher"] for key, item in alert_states(cards.parse_journal(lines)).items()
             if item["state"] == "открыта"}
    for row in queue_rows(paths):
        # Строка очереди, по которой уже есть «зелёное» позже, второго не рождает.
        if not green_after(lines, row["key"], str(row.get("ts"))):
            found.setdefault(row["key"], watcher_of(row["key"], row.get("watcher")))
    return found


def green_watchers(paths: Paths, gone_watchers, why: str) -> int:
    """Пишет «зелёное» открытым тревогам сторожей из `gone_watchers`: снять тревогу
    может только сторож, а его уже нет. История ключа не стирается — гашение
    дописывается строкой. Возвращает число погашенных ключей."""
    gone = {key: who for key, who in open_alert_watchers(paths).items() if who in gone_watchers}
    for key, who in gone.items():
        log_event(paths, cards.GREEN_EVENT, key, why=why, watcher=who)
    return len(gone)


def retire_alerts(paths: Paths) -> int:
    return green_watchers(paths, retired_watchers(paths), "сторож снят")


class LayoutText:
    """Текст файлов описи раскладки (.layout-manifest): `<sha>\\t<род>\\t<путь>`."""

    def __init__(self, paths: Paths) -> None:
        manifest = paths.project / ".layout-manifest"
        rows = manifest.read_text(encoding="utf-8").splitlines()   # нет описи — OSError звонящему
        self.files = [row.split("\t")[2] for row in rows
                      if not row.startswith("#") and row.count("\t") >= 2]
        self.stems = {Path(rel).stem for rel in self.files}
        self.paths = paths
        self.blob = b""

    def names(self, watcher: str) -> bool:
        """Сторож в описи: файл его имени или его имя в тексте разложенного файла.
        Имя сторожа часто не имя файла (merge-queue-duty зовёт merge-queue.py), а
        ложное снятие живой тревоги хуже лишней красной — поэтому и текст."""
        if watcher in self.stems:
            return True
        if not self.blob:
            self.blob = b"\0".join(self.read(rel) for rel in self.files)
        return watcher.encode("utf-8") in self.blob

    def read(self, rel: str) -> bytes:
        try:
            return (self.paths.project / rel).read_bytes()
        except OSError:
            return b""


def command_sweep_orphans(paths: Paths) -> int:
    """После отката обновления: тревоги сторожей, которых нет в разложенной описи,
    гасить больше некому — без снятия они красные навсегда (находка sample-35)."""
    try:
        layout = LayoutText(paths)
    except OSError as error:
        print(f"сироты: опись раскладки не прочитана ({error.strerror}) — ничего не снято",
              file=sys.stderr)
        return REFUSED
    watchers = set(open_alert_watchers(paths).values())
    orphans = {who for who in watchers if not layout.names(who)}
    count = green_watchers(paths, orphans, "снято: сирота после отката")
    print(f"сирот снято {count}" + (f": {', '.join(sorted(orphans))}" if orphans else ""))
    return 0


def restore_births(paths: Paths) -> int:
    """Открытая карточка тревоги, о которой журнал молчит, — свидетель её рождения: писателя сняли
    между записью карты и журналом. Без строки тревогу не видит --open и не гасит никто (находка sample-35).
    «Повтор» с id читается рождением (cards.fold_journal). Возвращает число восстановленных."""
    cards_open = {}
    for card_id, body, _, _ in cards.блоки(paths.map.read_text(encoding="utf-8")):
        source = cards.поле(body, "источник") or ""
        if source.startswith(cards.ALERT_SOURCE_PREFIX) and cards.поле(body, "status") not in cards.CLOSED_STATUSES:
            cards_open[source.removeprefix(cards.ALERT_SOURCE_PREFIX)] = card_id
    states = alert_states(cards.parse_journal(journal_lines(paths)))
    lost = {key: card_id for key, card_id in cards_open.items()
            if valid_key(key) and (key not in states or states[key]["state"] == "нет")}
    for key, card_id in lost.items():
        log_event(paths, "повтор", key, card_id, why="строки рождения нет, карточка открыта")
    return len(lost)


def accept_card(text: str, card_id: str) -> str:
    """Текст карты с карточкой в «принято» — как пишет acceptance.py; карточки нет — текст прежний."""
    found = cards.блок(text, card_id)
    if not found:
        return text
    body, start, end = found
    # Второе принято_когда YAML взял бы молча: прежняя дата снимается.
    body = re.sub(r"(?m)^\s+принято_когда:.*\n", "", body)
    accepted = rf'\g<1>\g<2>принято\g<1>принято_когда: "{datetime.date.today().isoformat()}"'
    return text[:start] + re.sub(r"(\n\s+)(status: )plan", accepted, body, count=1) + text[end:]


def green_plan_cards(paths: Paths, text: str) -> list:
    """id карточек в plan, чья тревога зелёная, а проверка — та самая --is-green. Взятая в работу,
    беклог и чужая проверка — не наши: их ведёт исполнитель, отложил владелец, судит приёмка.
    Отложенное намерение новее зелёного — беда вернулась, а журнал о ней ещё не знает."""
    lines = journal_lines(paths)
    returned = {row["key"] for row in queue_rows(paths)
                if not green_after(lines, row["key"], str(row.get("ts")))}
    green = {item["id"]: cards.ALERT_SOURCE_PREFIX + key
             for key, item in alert_states(cards.parse_journal(lines)).items()
             if item["state"] == "зелёное" and key not in returned}
    return [card_id for card_id, body, _, _ in cards.блоки(text)
            if card_id in green and cards.поле(body, "status") == "plan"
            and cards.поле(body, "источник") == green[card_id]
            and f"--is-green {green[card_id].removeprefix(cards.ALERT_SOURCE_PREFIX)}\"" in body]


def accept_green_cards(paths: Paths) -> int:
    """Карточки погашенных тревог — из plan в «принято»: их проверка (--is-green) уже зелёная, а
    приёмка судит только test, куда карточку без работы никто не переводит. 22.12 таких висела 21.
    Не в test: коммит с plan → test гейт пайплайна не пускает без глубины, подписанной сменой.
    Тревога покраснеет снова — писатель заведёт новую карточку. Занятый лок — до следующего доноса."""
    if not green_plan_cards(paths, paths.map.read_text(encoding="utf-8")):
        return 0

    def closed(text: str, ids: list) -> str:
        new_text = functools.reduce(accept_card, ids, text)
        if cards.task_ids(cards.parse_map(new_text)) != cards.task_ids(cards.parse_map(text)):
            raise cards.MapRefused("ОТКАЗ: правка статуса изменила список задач")
        return new_text

    with cards.map_lock(cards.lock_path(), float(setting("ALERT_LOCK_WAIT_SEC", "5"))):
        text = paths.map.read_text(encoding="utf-8")
        ids = green_plan_cards(paths, text)
        if not ids:
            return 0
        cards.write_map(paths.map, closed(text, ids))
        cards.commit_from_head(paths.map, lambda head, name: {name: closed(head(name), ids)}, ids,
                               "тревога погашена,")
    return len(ids)


def command_drain(paths: Paths) -> int:
    compact_journal(paths)
    retired_count = retire_alerts(paths)
    try:
        stats = drain(paths)
    except QueueBusy as busy:
        log_event(paths, "замок-очереди-занят", "alert-task:drain", why=str(busy))
        print(f"донос: {busy}")
        return DEFERRED
    ceiling = f", потолок {stats['ceiling']}" if stats["ceiling"] else ""
    retired_tail = f", сторож снят {retired_count}" if retired_count else ""
    print(f"донос: донесено {stats['added']}, повторов {stats['repeats']}, "
          f"снято {stats['dropped']}, осталось {stats['left']}{ceiling}{retired_tail}")
    if stats["left"]:
        print(f"в очереди {stats['left']}: {stats['reason']}")
    try:
        restored = restore_births(paths)
        if restored:
            print(f"тревог восстановлено по карточкам: {restored}")
        accepted = accept_green_cards(paths)
    except (cards.LockBusy, yaml.YAMLError, OSError, cards.MapRefused) as error:
        print(f"карточки погашенных тревог ждут следующего доноса: {error}", file=sys.stderr)
        return 0
    if accepted:
        print(f"карточек погашенных тревог принято: {accepted}")
    return 0


def run_selftest() -> int:
    probe = HERE / "test_alert_task.py"
    return subprocess.run([sys.executable, str(probe)]).returncode


def parse_args(argv: list) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--key")
    parser.add_argument("--title")
    parser.add_argument("--text")
    parser.add_argument("--watcher")
    parser.add_argument("--line")
    parser.add_argument("--resolve")
    parser.add_argument("--settle", metavar="ПРИСТАВКА")
    parser.add_argument("--red", nargs="*", default=[], metavar="КЛЮЧ")
    parser.add_argument("--is-green", dest="is_green")
    parser.add_argument("--drain", action="store_true")
    parser.add_argument("--open", action="store_true")
    parser.add_argument("--sweep-orphans", dest="sweep_orphans", action="store_true")
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args(argv)
    named = [v for v in (args.key, args.resolve, args.is_green) if v is not None]
    flags = (args.drain, args.open, args.sweep_orphans, args.selftest)
    modes = len(named) + sum(1 for f in flags if f) + (args.settle is not None)
    if modes != 1:
        parser.error("нужен ровно один режим: "
                     "--key/--resolve/--settle/--is-green/--drain/--open/--sweep-orphans/--selftest")
    for value in named:
        if not valid_key(value):
            parser.error(f"ключ «{value[:30]}» не по форме <сторож>:<род беды> (≤{KEY_MAX} знаков)")
    if args.settle is not None and not valid_key(args.settle):
        parser.error(f"приставка «{args.settle[:30]}» не начинается со «<сторож>:»")
    if args.key is not None and not args.title:
        parser.error("--key требует --title")
    return args


def main(argv: list) -> int:
    args = parse_args(argv)
    if args.selftest:
        return run_selftest()
    paths = Paths()
    if args.key is not None:
        return command_raise(paths, args)
    if args.resolve is not None:
        return command_resolve(paths, args.resolve)
    if args.settle is not None:
        return command_settle(paths, args.settle, args.red)
    if args.is_green is not None:
        return command_is_green(paths, args.is_green)
    if args.open:
        return command_open(paths)
    if args.sweep_orphans:
        return command_sweep_orphans(paths)
    return command_drain(paths)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
