"""История нагрузки машины для диспетчера задач панели: кольцо постоянного размера.

Пишет живая карта — она и так работает круглые сутки, своей службы у истории нет. Читает панель. Один файл держит три
кольца разной подробности (LEVELS); каждый замер ложится во все три средним по времени, поэтому сворачивать потом нечего,
и файл не растёт. Второму серверу достаточно своего файла: Ring не знает, чью машину пишет.

Файл: шапка HEAD_BYTES (JSON: версия, строение, число ядер, последний замер счётчиков), за ней записи колец подряд. Запись — начало
её отрезка (по нему видно, что место занято прошлым кругом), вес в секундах и числа FIELDS, затем ядра; NaN — не измерено.
"""
import json
import math
import os
import re
import stat
import struct
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import process_load  # noqa: E402

FILE, SECOND_FILE = "load-history.bin", "load-history-second.bin"
MAX_CORES = 400             # больше — файл перерос бы 5 МБ; число ядер второго сервера — чужие данные
VERSION = 1
LEVELS = {"hour": (10, 360), "day": (60, 1440), "week": (600, 1008)}      # отрезок: шаг в секундах, мест
EVERY_S = 10
GAP_S = 90                  # дольше без замера — машина или карта стояла: точки нет. Карта перезапускается каждую минуту, это не разрыв
FIELDS = ("процессор", "память", "чтение", "запись", "диск_занят", "приём", "отдача")
SHARES = ("процессор", "память", "диск_занят")      # проценты — с десятыми, остальное — байты в секунду
HEAD_BYTES = 65536
LAYOUT = json.dumps([LEVELS, FIELDS], ensure_ascii=False)      # лежит в шапке: кольцо другого строения узнаётся, даже если номер версии забыли сменить
MODE = 0o640                # как у live-map.json: читает группа панели
SECTOR = 512
UNKNOWN = math.nan
PAST_ROW = re.compile(r'"ts": "([^"]+)".*?"event": "process\.sample".*?"окно_с": ([\d.]+), "ядер": (\d+)')
PAST_SPENT = re.compile(r'"cpu_с": ([\d.]+)')


# ── замер ────────────────────────────────────────────────────────────────────

def _text(name: str) -> str:
    with open(f"/proc/{name}", "rb", buffering=0) as handle:
        return handle.read().decode("utf-8", "replace")


def _physical(folder: str, virtual: tuple) -> set:
    """Настоящие диски и сети: у них есть устройство. В контейнере его нет ни у кого — тогда все, кроме виртуальных."""
    names = os.listdir(f"/sys/{folder}")
    return {name for name in names if os.path.exists(f"/sys/{folder}/{name}/device")} or {name for name in names if not name.startswith(virtual)}


def take() -> dict:
    """Счётчики этой машины сейчас."""
    disks, nets = _physical("block", ("loop", "ram", "dm-", "zram")), _physical("class/net", ("lo",))
    return sample(_text, disks, nets, time.time(), _text("sys/kernel/random/boot_id").strip())


def sample(text, disks, nets, moment: float, boot: str = "") -> dict:
    """Счётчики одного замера; text(имя) — файл /proc, здешний или привезённый: ядра — [занято, всего] тиков, первым — итог;
    диск — секторы и мс; сеть — байты."""
    ticks = [[int(field) for field in line.split()[1:9]] for line in text("stat").splitlines() if line.startswith("cpu")]
    memory = dict(re.findall(r"^(MemTotal|MemAvailable):\s+(\d+)", text("meminfo"), re.M))
    disk = [[int(row[i]) for i in (5, 9, 12)] for row in map(str.split, text("diskstats").splitlines()) if row[2] in disks]
    net = [line.partition(":")[2].split() for line in text("net/dev").splitlines() if line.partition(":")[0].strip() in nets]
    return {"в": moment, "загрузка": boot, "ядра": [[sum(core) - core[3] - core[4], sum(core)] for core in ticks],
            "память": _share(1 - int(memory["MemAvailable"]) / int(memory["MemTotal"])),
            "диск": [sum(column) for column in zip(*disk)] or [0, 0, 0], "сеть": [sum(int(row[i]) for row in net) for i in (0, 8)]}


def _share(part: float) -> float:
    """Проценты от 0 до 100: счётчики второго сервера — чужие числа, и доля из них бывает любой."""
    return min(100.0, max(0.0, part * 100))


def _values(before: dict, after: dict) -> list:
    """Числа FIELDS и ядер между двумя замерами."""
    seconds = after["в"] - before["в"]
    whole, *cores = [_share((new[0] - old[0]) / (new[1] - old[1])) if new[1] > old[1] else UNKNOWN for old, new in zip(before["ядра"], after["ядра"])]
    read, written, busy = [max(0, new - old) / seconds for old, new in zip(before["диск"], after["диск"])]
    received, sent = [max(0, new - old) / seconds for old, new in zip(before["сеть"], after["сеть"])]
    return [whole, after["память"], read * SECTOR, written * SECTOR, min(100, busy / 10), received, sent, *cores]


# ── файл ─────────────────────────────────────────────────────────────────────

def _record(cores: int) -> struct.Struct:
    return struct.Struct(f"<df{len(FIELDS) + cores}f")


def _offsets(size: int) -> dict:
    """{отрезок: с какого байта его кольцо}."""
    found, at = {}, HEAD_BYTES
    for name, (_, places) in LEVELS.items():
        found[name] = at
        at += places * size
    return found


def file_size(cores: int) -> int:
    return HEAD_BYTES + _record(cores).size * sum(places for _, places in LEVELS.values())


def _head(raw: bytes) -> dict | None:
    """Шапка или None — файл не наш, битый или прежней версии."""
    try:
        head = json.loads(raw[:HEAD_BYTES].partition(b"\n")[0])
        return head if head["v"] == VERSION and head["строение"] == LAYOUT and isinstance(head["ядер"], int) and isinstance(head["последний"], dict) else None
    except (ValueError, KeyError, TypeError):
        return None


class Ring:
    """Писатель. past(сейчас) — [(время, процессор %, секунд)] прошлого: зовётся один раз, когда файла ещё не было."""

    def __init__(self, path, past=None, gap: float = GAP_S):
        self.path, self.past, self.gap = Path(path), past, gap
        self.handle, self.last, self.cores = self._open()

    def _open(self) -> tuple:
        """Каталог пишет и панель: ссылка или второе имя на месте файла увели бы запись в чужой файл, поэтому такой — заново."""
        try:
            handle = os.open(self.path, os.O_RDWR | os.O_NOFOLLOW)
        except OSError:
            return None, None, 0
        info = os.fstat(handle)
        own = stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.geteuid()
        head = _head(os.pread(handle, HEAD_BYTES, 0)) if own else None      # из трубы по месту не прочесть
        if head and info.st_size == file_size(head["ядер"]):
            return handle, head["последний"], head["ядер"]
        os.close(handle)
        return None, None, 0

    def _create(self, cores: int) -> int:
        handle, name = tempfile.mkstemp(prefix=f".{self.path.name}.", suffix=".tmp", dir=self.path.parent)
        os.fchmod(handle, MODE)
        os.truncate(handle, file_size(cores))
        os.replace(name, self.path)
        return handle

    def add(self, sample: dict) -> None:
        cores = len(sample["ядра"]) - 1
        if not 1 <= cores <= MAX_CORES:
            raise ValueError(f"ядер {cores}: столько кольцо не держит")
        if self.last is None or cores != self.cores:
            if self.handle is not None:
                os.close(self.handle)
            fresh = self.handle is None
            self.handle, self.cores, self.last = self._create(cores), cores, None
            for moment, busy, seconds in self.past(sample["в"]) if fresh and self.past else ():
                self._put(moment, sample["в"], seconds, [busy, *[UNKNOWN] * (len(FIELDS) - 1 + cores)])
        before, self.last = self.last, sample
        # У второго сервера номера загрузки в замере нет: перезагрузку выдают счётчики, пошедшие с начала.
        same = before and before["загрузка"] == sample["загрузка"] and before["ядра"][0][1] <= sample["ядра"][0][1]
        if same and 0 < sample["в"] - before["в"] <= self.gap:
            self._put(sample["в"], sample["в"], sample["в"] - before["в"], _values(before, sample))
        head = json.dumps({"v": VERSION, "строение": LAYOUT, "ядер": cores, "последний": sample}, ensure_ascii=False).encode() + b"\n"
        os.pwrite(self.handle, head, 0)

    def _put(self, moment: float, now: float, seconds: float, values: list) -> None:
        """Числа за seconds до moment — средним в свой отрезок каждого кольца, которое так далеко помнит."""
        record = _record(self.cores)
        for name, at in _offsets(record.size).items():
            step, places = LEVELS[name]
            if now - moment >= step * places:
                continue
            start = moment // step * step
            place = at + int(start // step) % places * record.size
            old_start, weight, *old = record.unpack(os.pread(self.handle, record.size, place))
            if old_start > start:
                continue                            # часы перевели назад: более новое не затирается старым
            if old_start != start:
                weight, old = 0.0, values
            mean = [new if math.isnan(was) else was if math.isnan(new) else (was * weight + new * seconds) / (weight + seconds) for was, new in zip(old, values)]
            os.pwrite(self.handle, record.pack(start, weight + seconds, *mean), place)


def past_cpu(logs, now: float) -> list:
    """Прошлое из журнала процессов: раз в минуту он пишет, сколько ядер занял каждый. Остального в нём нет.
    Берётся сумма по процессам, а не «машина_cpu_с» той же строки: она из тиков /proc/stat, а у виртуалки под нагрузкой тики
    теряются — журнал показывал 35 % при занятых на 97 % ядрах. Доля занятых тиков, которой меряет кольцо, от этого не страдает.
    Последнему часу строка закрывает все его короткие отрезки, старшим хватает одной записи."""
    found, hour = [], now - 3600
    for line in process_load.read_lines(logs):
        if row := PAST_ROW.search(line[:600]):
            moment, seconds, cores, busy = process_load.parse_ts(row[1]), float(row[2]), int(row[3]), sum(map(float, PAST_SPENT.findall(line)))
            if moment and 0 < seconds <= GAP_S * 2 and busy <= seconds * cores * process_load.CAPACITY_SLACK:
                share = min(100.0, busy / (seconds * cores) * 100)
                found += [(moment - back, share, EVERY_S) for back in range(int(seconds) // EVERY_S * EVERY_S, -1, -EVERY_S)] if moment > hour else [(moment, share, seconds)]
    return found


# ── чтение ───────────────────────────────────────────────────────────────────

def read(path, level: str, now: float) -> list:
    """Точки отрезка по времени; файла нет или он битый — пусто."""
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return []
    head = _head(raw)
    if head is None or len(raw) != file_size(head["ядер"]):
        return []
    record, (step, places) = _record(head["ядер"]), LEVELS[level]
    at = _offsets(record.size)[level]
    rows = sorted(row for row in record.iter_unpack(raw[at:at + places * record.size]) if now - step * places < row[0] <= now)
    return [_point(row) for row in rows]


def _point(row: tuple) -> dict:
    start, _, *values = row
    named = {key: None if math.isnan(value) else round(value, 1) if key in SHARES else round(value) for key, value in zip(FIELDS, values)}
    return {"в": round(start), **named, "ядра": [None if math.isnan(value) else round(value, 1) for value in values[len(FIELDS):]]}
