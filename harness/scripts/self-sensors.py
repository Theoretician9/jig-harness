#!/usr/bin/env python3
"""Датчики ядра (core.json) меряет КОД: раз в сутки, за два соседних окна.

Раньше четыре датчика и правило «рост одного за счёт других» жили текстом, и
07.11 доля напоминаний выросла с 0.35 до 0.54 так, что никто не заметил.
Спека: .tasks/hr.self-configuration-environment/spec.md (ред. 2).

    self-sensors.py --show [--at EPOCH]   итог одним JSON, без записи
    self-sensors.py --record              раз в сутки строка sensors.daily + карточки
    self-sensors.py --selftest            проба scripts/test_self_sensors.py

Данные (окна, отставание окон, маркеры, порог, статусы «закрыта») — harness/config/self-sensors.yaml,
путь можно подменить HARNESS_SELF_SENSORS_CONFIG.
Код возврата --record: 0 — записано, уже есть или alert-task отказал (код 6 из
сессии, 4/5 отложено/потолок, таймаут): тогда строки дня нет и крон повторит через час.
"""
from __future__ import annotations

import argparse
import datetime
import functools
import json
import os
import re
import subprocess
import sys
import time
import zoneinfo
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import channel_queue  # noqa: E402
import events  # noqa: E402
import process_load  # noqa: E402
import release_draft  # noqa: E402
from config import конфиг  # noqa: E402
from neighbor import модуль  # noqa: E402
from roots import project_root  # noqa: E402

DAY = 86400
JOURNAL = "self-sensors"
WATCHER = "self-sensors"   # сторож в журнале тревог: свою карточку в «сломано» не считаем
ALERT_JOURNAL = "тревоги-сторожей.jsonl"
MECHANISMS = "harness/config/mechanisms.yaml"
CHANNEL = модуль("tasks-from-channel")
FROM_MESSAGE = модуль("map-from-message")

# Датчик → (поля числителя, поля знаменателя, делитель). Из одной таблицы берутся и
# доля, и показываемые счёты. Знаменатель судит минимум выборки — других правил про ноль нет.
RATIOS = {
    "attention": (("напоминания",), ("напоминания", "идеи"), 1),
    "autonomy": (("сообщения",), ("закрыто",), 1),
    "efficiency": (("токены",), ("закрыто",), 1e6),
    "creation": (("создано",), ("создано", "сломано"), 1),
}


def ratio(key: str, window: dict) -> tuple[float, float]:
    """Счёт None (базы нет) даёт знаменатель 0: значение null по правилу минимума выборки."""
    top, bottom, scale = RATIOS[key]
    if any(window[f] is None for f in (*top, *bottom)):
        return 0, 0
    return sum(window[f] for f in top) / scale, sum(window[f] for f in bottom)


def shown_fields(key: str) -> list[str]:
    top, bottom, _ = RATIOS[key]
    return list(dict.fromkeys((*top, *bottom)))


def config_path() -> Path:
    given = os.environ.get("HARNESS_SELF_SENSORS_CONFIG")
    root = HERE.parent
    candidates = [Path(given)] if given else [root / "harness" / "config" / "self-sensors.yaml",
                                              root / "config" / "self-sensors.yaml"]
    return next((p for p in candidates if p.is_file()), candidates[0])


class World:
    """Всё, что код читает снаружи: настройки, пояс владельца, пути."""

    def __init__(self, at: float) -> None:
        passport = конфиг()
        self.settings = yaml.safe_load(config_path().read_text(encoding="utf-8"))
        self.at = at
        self.log = Path(passport["LOG_DIR"])
        self.project = Path(passport.get("PROJECT_DIR") or project_root(HERE.parent))
        self.maps = [Path(os.environ.get("HARNESS_DEVMAP") or self.project / "dev-map.yaml"),
                     Path(os.environ.get("DEVMAP_ARCHIVE")
                          or self.project / "docs" / "dev-map-archive.yaml")]
        name = str(passport.get("OWNER_TZ") or "").strip()
        # Пустой пояс владельца — пояс машины: aware-время с tzinfo=None остаётся наивным.
        self.tz = zoneinfo.ZoneInfo(name) if name else None
        # Окна кончаются не в «сейчас», а на отставание раньше: закрытия задач
        # доезжают задним числом, а токены пишутся сразу, и недописанный край
        # окна давал ложное «хуже» (13.11: в 00:05 закрыто 49, к 13:11 по тому
        # же окну — 58).
        # Край окна — полночь владельца: дата карты без времени — полночь, и при
        # крае в 00:05 закрытия первого дня текущего окна уходили в прошлое
        # (15.11: 17 задач от 07.11).
        self.span = self.settings["окно_суток"] * DAY
        edge = datetime.datetime.fromtimestamp(at - self.settings["отставание_суток"] * DAY, self.tz)
        self.end = edge.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        self.windows = {"сейчас": (self.end - self.span, self.end),
                        "прошлое": (self.end - 2 * self.span, self.end - self.span)}

    def day(self) -> str:
        return datetime.datetime.fromtimestamp(self.at, self.tz).date().isoformat()

    def moment(self, value) -> float | None:
        """Секунда из поля карты или журнала; дата без времени — начало суток владельца."""
        try:
            parsed = datetime.datetime.fromisoformat(str(value).strip())
        except ValueError:
            return None
        return (parsed if parsed.tzinfo else parsed.replace(tzinfo=self.tz)).timestamp()

    def window_of(self, moment: float | None) -> str | None:
        return next((name for name, (lo, hi) in self.windows.items()
                     if moment is not None and lo <= moment < hi), None)


def jsonl_rows(path: Path) -> list[dict]:
    return list(process_load.jsonl_rows(process_load.read_text(str(path)).splitlines()))


# ── сообщения владельца ────────────────────────────────────────────────────

def marker_regex(words) -> re.Pattern:
    """Целое слово или фраза: «где» не срабатывает на «везде»."""
    body = "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))
    return re.compile(rf"(?<!\w)(?:{body})(?!\w)", re.I)


def owner_words(raw: str, ours: set) -> str:
    """Слова владельца без цитат. Совпавшую с нашей длинную строку снимаем и
    поодиночке: судье карточек нужно ≥2 строк цитаты, а для счёта потеря одной
    строки владельца безвредна."""
    text = CHANNEL.слова_владельца(raw, ours)
    kept = [line for line in text.splitlines()
            if not (CHANNEL.ровно(line) in ours and len(CHANNEL.ровно(line)) >= CHANNEL.МИН_ДЛИНА_ЦИТАТЫ)]
    return "\n".join(kept).strip()


def received_at(file: Path) -> float | None:
    """Время приёма из имени `date +%s.%N` — так называет файлы приёмник владельца.
    Другое имя (`vlad-728.txt`) кладёт чужой приёмник пересылок: это не слова владельца."""
    try:
        return float(file.name.split(".")[0])
    except ValueError:
        return None


def message_counts(world: World) -> dict:
    """Идея побеждает напоминание, если слово идеи стоит вне фразы напоминания: «почему бы
    не так, надо переделать» — постановка работы, а «не работает» входит в оба списка."""
    marks = world.settings["маркеры"]
    reminder = marker_regex(marks["напоминание"])
    idea = marker_regex(list(CHANNEL.МАРКЕРЫ) + marks["идея"])
    ours = FROM_MESSAGE.наши_строки(world.log / "tg_out.jsonl", world.at, CHANNEL)
    counts = {w: {"напоминания": 0, "идеи": 0, "сообщения": 0} for w in world.windows}
    for file in sorted((world.log / "inbox" / "обработано").glob("*.txt")):
        window = world.window_of(received_at(file))
        raw = CHANNEL.текст_сообщения(file)
        if window is None or not raw or channel_queue.письмо_сети(raw):
            continue
        words = owner_words(raw, ours)
        is_idea = bool(idea.search(reminder.sub(" ", words)))
        counts[window]["сообщения"] += 1
        counts[window]["идеи"] += is_idea
        counts[window]["напоминания"] += bool(not is_idea and reminder.search(words))
    return counts


# ── закрытые задачи, токены, созидательность ───────────────────────────────

def field_at(task: dict, path: str):
    for part in path.split("."):
        task = task.get(part) if isinstance(task, dict) else None
    return task


ALERT_CARD = re.compile(r"\.alert-")   # id карточки, заведённой alert-task
TASK_ID = re.compile(r"^\s*- id:\s*['\"]?([^'\"\s]+)")
TASK_STATUS = re.compile(r"^\s*status:\s*['\"]?([^'\"\s#]+)")


def map_statuses(text: str) -> dict:
    """id → статус по строкам карты. Не yaml: окна видят ~170 версий карты по
    600 КБ, разбор yaml занял бы минуты; первый status: после «- id:» — статус
    задачи, это совпадает с yaml на живой карте (333 из 333)."""
    statuses, task = {}, None
    for line in text.splitlines():
        if found := TASK_ID.match(line):
            task = found.group(1)
        elif (found := TASK_STATUS.match(line)) and task and task not in statuses:
            statuses[task] = found.group(1)
    return statuses


def closing_moments(world: World, closing: set) -> tuple[dict, set]:
    """(моменты, прополотые). Моменты: id → секунда первого коммита живой карты в окнах, где статус задачи стал
    закрытым. Задачи уходят в test пачкой карты без when.tested (14.11: 39
    закрытых по датам против 93 по истории) — без этого их не видит ни одно окно.
    Архив не смотрим: переезд принятой задачи туда — не закрытие. Нет git — пусто.
    Прополотые — закрытые одним коммитом карты пачкой (weeded_by_mass)."""
    path = world.maps[0]
    git = ["git", "-C", str(path.parent)]
    since = datetime.datetime.fromtimestamp(world.windows["прошлое"][0], datetime.timezone.utc)
    log = subprocess.run([*git, "log", "--first-parent", "--format=%H %ct", f"--since={since.isoformat()}",
                          "-G", rf"status:\s*['\"]?({'|'.join(map(re.escape, closing))})", "--", path.name],
                         capture_output=True, text=True).stdout.split()
    moments, weeded = {}, set()
    for commit, stamp in zip(log[::2], log[1::2]):
        before, after = (map_statuses(subprocess.run([*git, "show", f"{rev}:./{path.name}"],
                                                     capture_output=True, text=True).stdout)
                         for rev in (f"{commit}^", commit))
        newly = {task for task, status in after.items()
                 if status in closing and before.get(task) not in closing}
        for task in newly:
            moments[task] = min(int(stamp), moments.get(task, int(stamp)))
        if len(newly) >= world.settings["закрыта"]["прополка_от"]:
            weeded |= weeded_by_mass(world, newly)
    return moments, weeded


@functools.cache
def coded(project: Path) -> set:
    return release_draft.coded_cards(project, "HEAD")


def weeded_by_mass(world: World, newly: set) -> set:
    """Прополка без поля-причины: один коммит карты закрыл пачку карточек, у которых нет своего
    коммита с кодом (26.12: 35 и 239 писем копий). Погасшие тревоги сторож гасит пачкой по
    живой проверке — это не прополка."""
    bare = {task for task in newly - coded(world.maps[0].parent) if not ALERT_CARD.search(task)}
    return bare if len(bare) >= world.settings["закрыта"]["прополка_от"] else set()


def closed_counts(world: World) -> tuple[dict, dict, int]:
    """(закрыто, из них карточек продукта, без даты). Закрыта = агент закончил (статус
    из конфига); дата — первое непустое поле, без него — коммит карты, где статус стал
    закрытым. Дата агента первой: приёмка владельцем не двигает задачу между окнами."""
    rule = world.settings["закрыта"]
    tasks, line_of, layers = {}, {}, {}
    for path in world.maps:
        if not path.is_file():
            continue
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for line in data.get("lines") or []:
            # В архиве у линии слоя может не быть: его знает та же линия живой карты.
            layers.setdefault(line.get("id"), line.get("layer"))
            for task in line.get("tasks") or []:
                if tasks.setdefault(task.get("id"), task) is task:
                    line_of[task.get("id")] = line.get("id")
    closed = [t for t in tasks.values() if t.get("status") in rule["статусы"]
              and not any(t.get(field) for field in rule["не_работа"])]
    history, weeded = closing_moments(world, set(rule["статусы"]))
    closed = [t for t in closed if t.get("id") not in weeded]
    counts, product = ({w: 0 for w in world.windows} for _ in range(2))
    undated = 0
    for task in closed:
        value = next((v for v in (field_at(task, p) for p in rule["дата_из"]) if v), None)
        moment = world.moment(value) if value is not None else history.get(task.get("id"))
        window = world.window_of(moment)
        counts[window] = counts.get(window, 0) + 1
        product[window] = product.get(window, 0) + (layers[line_of[task.get("id")]] == "product")
        undated += moment is None
    return {w: counts[w] for w in world.windows}, {w: product[w] for w in world.windows}, undated


def token_counts(world: World) -> dict:
    lo = world.windows["прошлое"][0]
    found = process_load.token_events(str(world.log), lo, world.at)
    counts = {w: 0 for w in world.windows}
    for event in found:
        window = world.window_of(event["_t"])
        # Верхнюю границу окна token_events не ставит: её ставит window_of.
        counts[window] = counts.get(window, 0) + sum(process_load.event_tokens(event))
    return {w: counts[w] for w in world.windows}


def mechanisms_at(world: World, moment: float) -> int | None:
    """Записей реестра механизмов в последнем коммите до момента. Коммита до момента нет
    (реестр родился позже, нет git) — None: 0 сделал бы «созданным» весь реестр."""
    git = ["git", "-C", str(world.project)]
    rev = subprocess.run([*git, "rev-list", "-1", f"--before=@{int(moment)}", "HEAD", "--", MECHANISMS],
                         capture_output=True, text=True).stdout.strip()
    if not rev:
        return None
    text = subprocess.run([*git, "show", f"{rev}:{MECHANISMS}"], capture_output=True, text=True).stdout
    return len(re.findall(r"^\s*- файл:", text, re.M))


def broken_counts(world: World) -> dict:
    counts = {w: 0 for w in world.windows}
    for row in jsonl_rows(world.log / ALERT_JOURNAL):
        if row.get("событие") == "заведена" and row.get("сторож") != WATCHER:
            window = world.window_of(world.moment(row.get("ts")))
            counts[window] = counts.get(window, 0) + 1
    for row in jsonl_rows(world.log / "пропуски.jsonl"):
        window = world.window_of(world.moment(row.get("дата")))
        counts[window] = counts.get(window, 0) + 1
    return {w: counts[w] for w in world.windows}


def created_counts(world: World, product: dict) -> dict:
    """Прирост реестра механизмов и закрытые карточки продукта: копия, неделю делавшая
    продукт, созидала (05.12: 0 против 205 и ложная тревога). Мера продукта — карточка,
    а не коммит: дробление коммитов числа не растит, закрытие судят гейты карты."""
    edges = [mechanisms_at(world, world.end - k * world.span) for k in (0, 1, 2)]

    # Зажим max(0, …): убыль реестра — не «создано минус N», а «создано 0».
    def grown(new, old):
        return None if new is None or old is None else max(0, new - old)
    grew = {"сейчас": grown(edges[0], edges[1]), "прошлое": grown(edges[1], edges[2])}
    return {w: None if n is None else n + product[w] for w, n in grew.items()}


# ── итог ───────────────────────────────────────────────────────────────────

def verdict(good_down: bool, now, past, threshold: float):
    """Хуже/лучше в СВОЁМ направлении больше порога от прошлого. Прошлое 0 —
    базы нет: доля от нуля не меряется, и любой рост от пустого окна (журнала
    ещё не было) стал бы «хуже»."""
    if now is None or not past:
        return None
    moved = (now - past) * (1 if good_down else -1)
    return "хуже" if moved > threshold * past else "лучше" if moved < -threshold * past else "в пороге"


def judged(rule: dict, raw: dict, values: dict, threshold: float) -> str | None:
    """Вердикт датчика. При «хуже_при_росте_счёта» доля, выросшая от одного знаменателя, — не хуже:
    напоминаний стало меньше, а идей ещё меньше — это тихая неделя владельца."""
    word = verdict(rule["хорошо"] == "вниз", values["сейчас"], values["прошлое"], threshold)
    if word == "хуже" and rule.get("хуже_при_росте_счёта"):
        now, past = (ratio(rule["ключ"], raw[w])[0] for w in ("сейчас", "прошлое"))
        return word if now > past else "в пороге"
    return word


def map_started(world: World) -> float | None:
    """Момент первого коммита живой карты; нет git или коммита — None."""
    live_map = world.maps[0]
    stamps = subprocess.run(["git", "-C", str(live_map.parent), "log", "--first-parent", "--format=%ct",
                             "--", live_map.name],
                            capture_output=True, text=True).stdout.split()
    return float(stamps[-1]) if stamps else None


def messages_started(world: World) -> float | None:
    moments = map(received_at, (world.log / "inbox" / "обработано").glob("*.txt"))
    return min((m for m in moments if m is not None), default=None)


# Источник → (когда начался, какие счёты даёт). «создано» судит mechanisms_at, а «сломано» —
# журнал событий беды: его первая запись говорит о первой беде, а не о начале учёта.
SOURCES = (
    (messages_started, ("напоминания", "идеи", "сообщения")),
    (lambda world: process_load.tokens_started(str(world.log)), ("токены",)),
    (map_started, ("закрыто",)),
)


def drop_partial_base(world: World, past: dict) -> None:
    """Источник начался позже левого края прошлого окна — окно неполное, базы нет: счёт None.
    Начало — первая уцелевшая запись: после чистки прошлое окно неполно так же, как у новой
    копии, и база возвращается сама, когда край окна её минует. Пустой источник не судится."""
    for started, fields in SOURCES:
        start = started(world)
        if start is not None and start > world.windows["прошлое"][0]:
            past.update(dict.fromkeys(fields))


def window_counts(world: World) -> tuple[dict, int]:
    """Сырые счёты обоих окон по всем источникам; вторым — задач закрыто без даты."""
    closed, product, undated = closed_counts(world)
    parts = {"закрыто": closed, "токены": token_counts(world),
             "создано": created_counts(world, product), "сломано": broken_counts(world)}
    messages = message_counts(world)
    counts = {w: {**messages[w], **{name: part[w] for name, part in parts.items()}} for w in world.windows}
    drop_partial_base(world, counts["прошлое"])
    return counts, undated


def measure(world: World) -> dict:
    raw, undated = window_counts(world)
    minimum = world.settings["минимум_выборки"]
    sensors = {}
    for name, rule in world.settings["датчики"].items():
        values = {}
        for w in world.windows:
            top, bottom = ratio(rule["ключ"], raw[w])
            values[w] = round(top / bottom, 3) if bottom >= minimum else None
        sensors[rule["ключ"]] = {
            "имя": name, "сейчас": values["сейчас"], "прошлое": values["прошлое"],
            "вердикт": judged(rule, raw, values, world.settings["порог_ухудшения"]),
            "счёты": {w: {f: raw[w][f] for f in shown_fields(rule["ключ"])} for w in world.windows}}
    return {"дата": world.day(),
            "окно": {w: [lo, hi] for w, (lo, hi) in world.windows.items()},
            "без_даты": undated, "датчики": sensors}


# ── запись и карточки ──────────────────────────────────────────────────────

def alert(*args: str) -> int:
    """Код alert-task; не ответил за срок — тоже отказ (-1), а не трасса."""
    try:
        return subprocess.run([sys.executable, str(HERE / "alert-task.py"), *args],
                              capture_output=True, text=True, timeout=120).returncode
    except subprocess.TimeoutExpired:
        return -1


def counts_text(window: dict) -> str:
    return ", ".join(f"{name} {value}" for name, value in window.items())


def card_text(key: str, result: dict) -> str:
    sensor = result["датчики"][key]
    better = [s["имя"] for k, s in result["датчики"].items() if s["вердикт"] == "лучше"]
    return (f"Против прошлого окна: "
            f"сейчас: {counts_text(sensor['счёты']['сейчас'])}; "
            f"прошлое: {counts_text(sensor['счёты']['прошлое'])}. "
            f"Рост за счёт: {', '.join(better) or 'других датчиков нет'}. Пересмотреть настройку "
            f"(маркеры в harness/config/self-sensors.yaml, механизм, ядро) по данным: "
            f"python3 scripts/self-sensors.py --show.")


def raise_or_resolve(result: dict) -> bool:
    """Ушёл не туда → карточка (повтор alert-task не плодит); вернулся → --resolve.
    Истина — alert-task ответил 0 на всё: иначе карточки нет, и строку дня писать нельзя."""
    for key, sensor in result["датчики"].items():
        source = f"{WATCHER}:{key}"
        if sensor["вердикт"] == "хуже":
            title = f"Датчик {sensor['имя']} ушёл не туда: {sensor['прошлое']} → {sensor['сейчас']}"
            sensor["тревога"] = alert("--key", source, "--title", title, "--text", card_text(key, result))
        elif sensor["вердикт"] is not None:
            sensor["тревога"] = alert("--resolve", source)
    return all(s.get("тревога", 0) == 0 for s in result["датчики"].values())


def recorded_today(world: World) -> bool:
    return any(r.get("event") == "sensors.daily" and (r.get("data") or {}).get("дата") == world.day()
               for r in jsonl_rows(world.log / f"{JOURNAL}.jsonl"))


def record(world: World) -> int:
    if recorded_today(world):
        print(f"self-sensors: уже есть за {world.day()}")
        return 0
    result = measure(world)
    if not raise_or_resolve(result):
        print(f"self-sensors: alert-task отказал, строка за {world.day()} не пишется, повтор в следующий час")
        return 0
    written = events.emit("scripts/self-sensors.py", "sensors.daily", "ok", journal="self-sensors", data=result)
    print(f"self-sensors: записано за {world.day()}" if written else "self-sensors: журнал не записан")
    return 0 if written else 1


def main(argv: list) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--show", action="store_true")
    mode.add_argument("--record", action="store_true")
    mode.add_argument("--selftest", action="store_true")
    parser.add_argument("--at", type=float, default=None)
    args = parser.parse_args(argv)
    if args.selftest:
        return subprocess.run([sys.executable, str(HERE / "test_self_sensors.py")]).returncode
    world = World(args.at or time.time())
    if args.record:
        return record(world)
    print(json.dumps(measure(world), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
