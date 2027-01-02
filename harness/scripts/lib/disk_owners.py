#!/usr/bin/env python3
"""Чьё место на диске: хозяин пути, готовая опись и прогноз заполнения. Ничего не меряет и не удаляет.

Опись снимает scripts/disk-owners.py; читают весть (disk-report.py) и дверь удаления (protected-delete.py):
путь вне корней защиты дверь берёт, только если его назвала опись. Файлы — в каталоге журналов:
  disk-owners.json   {"walk": недоснятый обход, "report": готовая опись}
  disk-history.json  [[время, занято КБ], …] — замеры df для прогноза
  disk-offers.json   советы, показанные владельцу в последней вести: на них просят кнопки
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402
import copy_layer  # noqa: E402
import docker_road  # noqa: E402

STATE = "disk-owners.json"
HISTORY = "disk-history.json"
OFFERS = "disk-offers.json"
SECTION = "хозяева_диска"
COPIES = "копии"
PRODUCT = "продукт"
PRODUCT_COPIES = "копии продукта"
SESSIONS = "сессии"
CACHES = "кэши"
DRAFTS = "черновики помощников"
# Ключи, которыми копия называет своё. Они лишь подписывают место: удалять по ним ничего нельзя.
NAMED_BY_COPY = {CACHES: "DISK_CACHE_DIRS", DRAFTS: "HELPER_DRAFTS_DIR"}
UNKNOWN = "не знаю"
# Чьё опись вправе предложить удалить кнопкой вне каталога копий.
OFFERED = (UNKNOWN, SESSIONS, DRAFTS)
HOUR = 3600
DAY = 24 * HOUR
HISTORY_KEEP = 8 * DAY
HISTORY_STEP = HOUR / 2
# (окно, наименьший размах замеров в нём), ч: короткое ловит всплеск, сутки и неделя — ровный рост.
WINDOWS = ((6, 3), (24, 20), (168, 20))
QUERY_LIMIT_S = 60
DOCKER_HOME = "/var/lib/docker/"
CONTAINERD_HOME = "/var/lib/containerd"
# Приставка не даёт словам копии совпасть с хозяином, чьё место опись вправе предложить удалить.
PROJECT_OWNER = "проект: "
# Сколько копий каждого рода держит уборка: её число — в настройках, опись лишь не берёт меньше своего запаса.
COPY_KEYS = {"ночные": "BACKUP_KEEP_DAYS", "перед выкатом": "BACKUP_PRE_DEPLOY_KEEP", "перед обновлением": "BACKUP_UPDATE_KEEP"}
# Без ключа уборка держит своё умолчание (backup.sh, шаг 8в disk-cleanup.sh); ночные без ключа она не убирает.
CLEANER_DEFAULT = {"перед выкатом": 2, "перед обновлением": 2}


class Unproven(Exception):
    """Проверить, занято ли место, не удалось; текст — что именно."""


class Forecast(NamedTuple):
    """per_day — рост, КБ в сутки; None — замеров мало. days — на сколько хватит; None — не растёт или неизвестно."""
    per_day: float | None
    days: float | None


def read_json(path: Path, empty):
    """Нечитаемое состояние равно пустому: опись и история производные, их снимут заново."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty
    return data if isinstance(data, type(empty)) else empty


def write_json(path: Path, data) -> None:
    draft = path.with_name(f"{path.name}.{os.getpid()}.part")
    try:
        draft.write_text(json.dumps(data, ensure_ascii=True), encoding="utf-8")
        draft.replace(path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            draft.unlink()


def report_of(log: Path) -> dict | None:
    return read_json(log / STATE, {}).get("report")


def load_rules() -> dict:
    data = copy_layer.load_registry("tmp-sweep")
    return {**data[SECTION], "свои_места": own_places(data)}


def own_places(data: dict) -> dict:
    """{путь: хозяин} каталогов, которые копия назвала своими в слое."""
    return {os.path.normpath(row["путь"]): f"{PROJECT_OWNER}{row['чьё']}" for row in data.get("свои_места") or []
            if str(row.get("путь", "")).startswith("/") and row.get("чьё")}


def copies_kept(rules: dict, settings: dict) -> tuple[dict, dict]:
    """({род: сколько новейших не трогает кнопка}, {род: сколько останется после уборки}) — обещать можно только второе."""
    cleaned = {}
    for kind, key in COPY_KEYS.items():
        said = settings.get(key) or ""
        cleaned[kind] = int(said) if said.isdecimal() and int(said) else CLEANER_DEFAULT.get(kind, rules["копий_оставить"][kind])
    return {kind: max(number, rules["копий_оставить"][kind]) for kind, number in cleaned.items()}, cleaned


def inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def substitute(pattern: str, settings: dict) -> str | None:
    """Ключи `$КЛЮЧ` из настроек; пустой или относительный путь — None: такого места на машине нет."""
    filled = re.sub(r"\$([A-Z_]+)", lambda m: settings.get(m[1]) or "$", pattern)
    return filled.rstrip("/") or "/" if filled.startswith("/") and "$" not in filled else None


def words(text: str | None) -> list[str]:
    return [word for word in re.split(r"[\s,]+", text or "") if word]


class Owners:
    """Хозяин пути по данным tmp-sweep.yaml и настройкам машины; первый подошедший в порядке данных."""

    def __init__(self, rules: dict, settings: dict, root: str = "") -> None:
        # Внешние копии названы ключом надзора за их возрастом: каталог либо файл-метка в нём.
        self.product_copies = [place if os.path.isdir(root + place) else os.path.dirname(place)
                               for place in words(settings.get("BACKUP_AGE_PATHS"))
                               if os.path.isdir(root + place) or "backup" in os.path.dirname(place)]
        self.names = [*words(settings.get("PRODUCT_DIR")), *words(settings.get("PROTECTED_PROJECTS"))]
        self.copies = [self._pattern(place) for place in self.product_copies if place.startswith("/")]
        self.rules = [(PRODUCT, self._pattern(place)) for place in words(settings.get("PROTECTED_PATHS"))
                      if place.startswith("/")]
        for owner, places in rules["хозяева"].items():
            self.rules += [(owner, self._pattern(place)) for raw in places if (place := substitute(raw, settings))]
        # Последними: названное копией кэшем не перекрывает ни базу, ни продукт, ни копии.
        for owner, key in NAMED_BY_COPY.items():
            self.rules += [(owner, self._pattern(place)) for place in words(settings.get(key)) if place.startswith("/")]
        self.rules += [(owner, self._pattern(place)) for place, owner in rules["свои_места"].items()]

    @staticmethod
    def _pattern(place: str) -> re.Pattern:
        return re.compile("[^/]*".join(map(re.escape, place.rstrip("/").split("*"))) + r"(?:/.*)?", re.S)

    def is_product_name(self, name: str) -> bool:
        return any(name == own or name.startswith((f"{own}-", f"{own}_")) for own in self.names)

    def of(self, path: str) -> str:
        if any(pattern.fullmatch(path) for pattern in self.copies):
            return PRODUCT_COPIES
        if any(map(self.is_product_name, path.split("/"))):
            return PRODUCT
        return next((owner for owner, pattern in self.rules if pattern.fullmatch(path)), UNKNOWN)


def docker_lines(*args: str) -> list[str]:
    try:
        done = docker_road.run(args, QUERY_LIMIT_S)
    except (OSError, subprocess.TimeoutExpired):
        raise Unproven("docker не ответил") from None
    if done.returncode:
        raise Unproven("docker не ответил")
    return done.stdout.splitlines()


def containerd_root() -> str:
    for prefix in dict.fromkeys(((), _root_prefix())):
        _code, text = _output(prefix, ("containerd", "config", "dump"), QUERY_LIMIT_S)
        found = re.search(rb"""^root\s*=\s*['"](/[^'"]+)['"]""", text, re.M)
        if found:
            return os.fsdecode(found[1])
    raise Unproven("containerd не назвал свой каталог")


def docker_stores() -> list[str]:
    """Каталоги, где docker держит образы, слои и тома, — с его слов; при хранилище containerd образы лежат у того."""
    row = next(iter(docker_lines("info", "--format", "{{.DockerRootDir}}\t{{json .DriverStatus}}")), "")
    root, _, status = row.partition("\t")
    if not root.startswith("/"):
        raise Unproven("docker не назвал свой каталог")
    return [root, containerd_root()] if "io.containerd.snapshotter" in status else [root]


def docker_places() -> dict:
    """Настройки `$DOCKER_ROOT` и `$CONTAINERD_ROOT` для подписей описи. Docker молчит — обычные места: подпись
    ничего не открывает, а без неё десятки гигабайт ушли бы в «не знаю»."""
    try:
        stores = docker_stores()
    except Unproven:
        stores = [DOCKER_HOME.rstrip("/"), CONTAINERD_HOME]
    return dict(zip(("DOCKER_ROOT", "CONTAINERD_ROOT"), stores))


def container_mounts() -> set[str]:
    """Каталоги машины, подключённые к контейнерам, и к остановленным тоже, и хранилища самого docker."""
    if not shutil.which("docker"):
        if os.path.exists(DOCKER_HOME):
            raise Unproven("docker есть, а команды docker не найти")
        return set()
    ids = docker_lines("ps", "-aq")
    rows = docker_lines("inspect", "--format", "{{range .Mounts}}{{println .Source}}{{end}}", *ids) if ids else []
    places = {row.strip() for row in rows} - {"", "/"} | set(docker_stores())
    # Место занимает то, на что ведёт ссылка: советуется всегда настоящий путь.
    return places | {os.path.realpath(place) for place in places}


def _output(prefix: tuple, argv: tuple, limit: float) -> tuple[int, bytes]:
    """(код, вывод) команды; не запустилась или не успела — код 1 и пусто."""
    try:
        done = subprocess.run([*prefix, *argv], capture_output=True, timeout=limit, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return 1, b""
    return done.returncode, done.stdout


def _root_prefix() -> tuple:
    return () if os.geteuid() == 0 else ("sudo", "-n")


def process_places() -> set[str]:
    """Рабочие каталоги, программы, открытые файлы и загруженные библиотеки всех процессов.

    Только под root: чужой процесс без него не виден, и «никто не держит» было бы неправдой.
    """
    look = ("find", "/proc", "-ignore_readdir_race", "-maxdepth", "3", "(", "-name", "cwd", "-o", "-name", "exe", "-o", "-name",
            "root", "-o", "-path", "/proc/[0-9]*/fd/*", "-o", "-path", "/proc/[0-9]*/map_files/*", ")", "-printf", "%l\\0")
    # Код не судится: процессы гаснут посреди обхода, и find отвечает отказом при годном списке.
    _code, found = _output(_root_prefix(), look, QUERY_LIMIT_S)
    if not found:
        raise Unproven("чужие процессы без root не видны")
    return {os.fsdecode(place) for place in found.split(b"\0") if place.startswith(b"/")} - {"/"}


def changed_since(places: list[str], since: float, limit: float = QUERY_LIMIT_S) -> bool:
    """Менялось ли что-то в местах с момента since: по ctime, его ставит ядро, а дату правки вернёт любой."""
    look = ("find", *places, "-newerct", f"@{since:.3f}", "-print", "-quit")
    for prefix in dict.fromkeys(((), _root_prefix())):
        code, found = _output(prefix, look, limit)
        if found or not code:
            return bool(found)
    raise Unproven("содержимое не прочитано")


def user_of(path: str, mounts: set[str], places: set[str]) -> str:
    """Кто держит место; пусто — никто из тех, кого видно."""
    if any(inside(mount, path) or inside(path, mount) for mount in mounts):
        return "берёт контейнер"
    return "открыто программой" if any(inside(place, path) for place in places) else ""


def was_shown(log: Path, path: str) -> bool:
    """Предлагала ли этот путь последняя весть: «Да» на него пришло от описи, а новая опись могла его уже снять."""
    return any(row.get("subject") == path for row in read_json(log / OFFERS, {}).get("rows", []))


def offered(log: Path, path: str, settings: dict) -> bool:
    """Назвала ли готовая опись этот путь лишним.

    Хозяин судится заново: файл описи пишет та же учётка, что просит удалить.
    """
    report = report_of(log) or {}
    return (any(offer.get("subject") == path for offer in report.get("offers", []))
            and Owners(load_rules(), settings).of(path) in OFFERED)


def add_sample(log: Path, now: float, used_kb: int) -> None:
    rows = [row for row in read_json(log / HISTORY, []) if now - HISTORY_KEEP <= row[0] <= now]
    if not rows or now - rows[-1][0] >= HISTORY_STEP:
        write_json(log / HISTORY, [*rows, [int(now), used_kb]])


def forecast(rows: list, now: float, used_kb: int, free_kb: int | None) -> Forecast:
    """Самый быстрый рост по окнам: предупредить раньше дешевле, чем опоздать."""
    rates = []
    for window, least in WINDOWS:
        base = next((row for row in rows if now - window * HOUR <= row[0] <= now - least * HOUR), None)
        if base:
            rates.append((used_kb - base[1]) / ((now - base[0]) / DAY))
    if not rates:
        return Forecast(None, None)
    fastest = max(rates)
    return Forecast(fastest, free_kb / fastest if fastest > 0 and free_kb is not None else None)
