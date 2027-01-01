"""История диспетчера задач: нагрузка машины из кольца живой карты и самые тяжёлые процессы из журнала их замеров.

Только чтение. Кольцо пишет scripts/live-map.py (scripts/lib/load_history.py), журнал — scripts/process-dispatcher.py; оба
идут круглые сутки, поэтому история есть и за время, когда экран закрыт.
"""
import threading
import time

import settings  # первым: ставит путь к scripts/lib
import load_history
import overview
import process_load
import state
import vid

# отрезок экрана: (сколько секунд, кольцо, дольше этого между точками — разрыв)
PERIODS = {"minute": (60, "hour", load_history.GAP_S + 10), "hour": (3600, "hour", load_history.GAP_S + 10), "day": (86400, "day", 200), "week": (7 * 86400, "week", 1500)}
STEPS = {"hour": 60, "day": 600, "week": 3600}      # шаг графика процесса: журнал пишет раз в минуту, и трёх сотен точек экрану хватает
HEAVY = 15
REREAD_S = 30
SECOND_GAP_S = 200           # второй сервер без зрителя меряют раз в минуту
JOURNALS = {False: "process-load", True: "second-load"}      # второй сервер — тот же вид, но в минуте только десять самых тяжёлых
UNKNOWN = "Такого отрезка нет"


def load(period: str, second: bool) -> dict:
    """Точки нагрузки за отрезок. Первая — чуть раньше его начала: линия входит в график с края, а не с середины."""
    seconds, level, gap = PERIODS[period]
    gap = max(gap, SECOND_GAP_S) if second else gap
    now = time.time()
    points = load_history.read(settings.состояние_дир() / (load_history.SECOND_FILE if second else load_history.FILE), level, now)
    return {"длина_с": seconds, "разрыв_с": gap, "точки": [point for point in points if point["в"] >= now - seconds - gap]}


class Journal:
    """Журнал процессов, сложенный в отрезки шага. Сутки — это мегабайты, поэтому читается только новое, а старое помнится."""

    def __init__(self, name: str, seconds: int, step: int):
        self.name = name
        self.seconds, self.step, self.lock = seconds, step, threading.Lock()
        self.slots, self.seen, self.asked = {}, 0.0, 0.0

    def get(self, now: float) -> dict:
        with self.lock:
            if now - self.asked >= REREAD_S:
                since = max(self.seen, now - self.seconds)
                lines = process_load.read_since(settings.журнал_дир(), self.name, since)
                for moment, data in process_load.raw_samples(lines, now, (now - since) / 3600):
                    if moment > self.seen and not process_load.breaks_capacity(data):
                        self._add(moment, data)
                self.asked = now
                self.slots = {at: slot for at, slot in self.slots.items() if at > now - self.seconds - self.step}
            return dict(self.slots)

    def _add(self, moment: float, data: dict) -> None:
        self.seen = moment
        slot = self.slots.setdefault(int(moment // self.step * self.step), {"ёмкость": 0.0, "процессы": {}})
        slot["ёмкость"] += data["окно_с"] * data["ядер"]
        memory = {}
        for group in data["группы"]:
            spent = slot["процессы"].setdefault(group["id"], [0.0, 0.0])
            spent[0] += group["cpu_с"]
            memory[group["id"]] = memory.get(group["id"], 0) + group["rss_мб"]      # помощники и прогоны одного процесса — вместе
        for ident, megabytes in memory.items():
            slot["процессы"][ident][1] = max(slot["процессы"][ident][1], megabytes)


_journals: dict = {}


def reset() -> None:
    _journals.update({(period, second): Journal(name, PERIODS[period][0], step) for period, step in STEPS.items() for second, name in JOURNALS.items()})


reset()


def _names() -> dict:
    try:
        return {record["id"]: record["название"] for record in state._process_library_module().registry()["процессы"]}
    except (OSError, ValueError, LookupError, TypeError):
        return {}


def heavy(period: str, second: bool) -> dict:
    """Процессы, занявшие за отрезок больше всего ядер, каждый со своим графиком."""
    slots = sorted(_journals[period, second].get(time.time()).items())
    capacity = sum(slot["ёмкость"] for _, slot in slots)
    spent: dict = {}
    for _, slot in slots:
        for ident, (seconds, _) in slot["процессы"].items():
            spent[ident] = spent.get(ident, 0) + seconds
    names, scrub = {} if second else _names(), overview._scrubber()
    rows = []
    for number, ident in enumerate(sorted(spent, key=lambda ident: -spent[ident])[:HEAVY], 1):
        line = [slot["процессы"].get(ident, (0.0, 0.0)) for _, slot in slots]      # журнал шёл, а процесса нет — честный ноль
        rows.append({"номер": number, "имя": scrub(ident if second else vid._p_name(ident, names)), "процессор": round(spent[ident] / capacity * 100, 1), "память": round(max(memory for _, memory in line) * 2**20),
                     "точки": [{"в": at, "процессор": round(seconds / slot["ёмкость"] * 100, 2), "память": round(memory * 2**20)} for (at, slot), (seconds, memory) in zip(slots, line)]})
    return {"длина_с": PERIODS[period][0], "разрыв_с": max(200, STEPS[period] * 2 + 60), "строки": rows}


def answer(part: str, period: str, second: bool) -> dict | None:
    """None — такого отрезка нет."""
    if part == "history":
        return load(period, second) if period in PERIODS else None
    return heavy(period, second) if period in STEPS else None
