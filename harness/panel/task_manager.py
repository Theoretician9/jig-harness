"""Диспетчер задач нового вида: нагрузка сервера и его процессы, только просмотр.

Своей службы нет: замер делает запрос открытого экрана, не чаще раза в свой период и один на всех смотрящих. Экран
закрыли — запросов нет, и замера нет.

Окружение процессов не открывается никогда. Командная строка читается, чтобы понять, чей это процесс, и наружу не
идёт: в доводах бывают ключи. На экран едут имя программы, имя файла кода и слова реестра механизмов.

Второй сервер: панель туда не ходит. Она отмечает, что на экран смотрят, и читает файл, который пишет сторона агента
(scripts/lib/second_server_load.py).
"""
import collections
import datetime
import json
import os
import re
import shutil
import statistics
import threading
import time
from pathlib import Path

import settings  # первым: ставит путь к scripts/lib
import load_view
import overview
import state

PROC, SYS = "/proc", Path("/sys")
LOAD_EVERY_S, PROCESSES_EVERY_S = 2, 4      # проход по процессам дороже: реже, чтобы уложиться в 2 % ядра и на занятой машине
EARLY_S = 0.2               # запросы экрана приходят неровно: чуть раньше срока — уже новый замер, а не повтор
POINTS = 30                 # минута
GAP_S = 10                  # дольше без запросов — экран закрывали, и прошлый замер разницы не даёт
KERNEL_S = 10               # потоков ядра почти половина /proc, а строка у них одна: читаются реже остальных
YOUNG_S = 5                 # моложе этого процесс ещё меняет программу (fork, затем exec): описание читается заново
TICK, PAGE = os.sysconf("SC_CLK_TCK"), os.sysconf("SC_PAGE_SIZE")
SECTOR = 512
MODEL_LIMIT = 80
MB_FIELDS = re.compile(r"^(\w+):\s+(\d+)", re.M)

GROUPS = [("helpers", "Помощники"), ("checks", "Проверки"), ("panel", "Служба панели"), ("databases", "Базы"), ("other", "Прочее")]
DATABASES = {"postgres": "База данных Postgres", "mysqld": "База данных MySQL", "mariadbd": "База данных MariaDB", "redis-server": "База данных Redis",
             "mongod": "База данных MongoDB", "clickhouse-serv": "База данных ClickHouse", "memcached": "Кеш Memcached"}
PROGRAMS = {"claude": "Сессия агента", "systemd": "Управление службами", "systemd-journal": "Системный журнал", "sshd": "Вход по SSH", "ssh": "Связь по SSH",
            "cron": "Расписание", "CRON": "Задание по расписанию", "dockerd": "Docker", "containerd": "Контейнеры", "containerd-shim": "Контейнер", "nginx": "Веб-сервер",
            "fail2ban-server": "Защита от подбора паролей", "tmux: server": "Окно агента", "git": "Git", "curl": "Запрос по сети"}
HELPER = re.compile(r"/worktrees/agent-([0-9a-f]{8,})")
CODE_FILE = re.compile(r"(?:^|/)([\w.-]+\.(?:py|sh|mjs|js|ts))$")
CHECK_FILE = re.compile(r"(?:test_.+|check-.+|.+-probe|gates|gates_cache|acceptance|heavy-slot|remote-run|remote_probe)\.\w+")
PANEL_FILE = "harness/panel/server.py"
CHECKS_SLICE, PANEL_UNIT = "/harness-checks.slice", "/harness-panel.service"
SHELL_OF_AGENT = "shell-snapshots"        # так Claude Code запускает каждую команду помощника и смены
UNNAMED_WORK = "Работа не названа"
NOT_LIVING = "Осталось от закончивших помощников"
SECOND_FILE, SECOND_VIEWER = "second-server-load.json", "second-server-load.viewer"      # имена — в second_server_load.py
SECOND_EVERY_S, SECOND_STALE_S = 5, 15
SECOND_MINUTE_S = 180       # без зрителя замер приходит раз в минуту: открытый экран начинает с последнего такого


class NoSecond(Exception):
    """Свежего замера второго сервера нет; текст — владельцу."""


def _read(name: str) -> str:
    """Файл /proc целиком. Без обёрток open и Path: чтений сотни за проход, и обёртки стоят дороже самого чтения."""
    handle = os.open(f"{PROC}/{name}", os.O_RDONLY)
    try:
        parts = []
        while part := os.read(handle, 65536):
            parts.append(part)
        return b"".join(parts).decode("utf-8", "replace")
    finally:
        os.close(handle)


class Shared:
    """Замер по запросу: первый спросивший меряет, остальные получают готовое."""

    def __init__(self, take, keep: int, period: float):
        self.period = period
        self.take, self.lock, self.shots, self.spent = take, threading.Lock(), collections.deque(maxlen=keep), collections.deque(maxlen=15)

    def get(self) -> list:
        with self.lock:
            now = time.monotonic()
            if self.shots and now - self.shots[-1]["at"] > GAP_S:
                self.shots.clear()
            if not self.shots or now - self.shots[-1]["at"] >= self.period - EARLY_S:
                spent = time.thread_time()
                shot = self.take()
                self.shots.append({**shot, "at": now})
                self.spent.append(time.thread_time() - spent)
            return list(self.shots)

    def price(self) -> float:
        """Сколько процентов одного ядра стоит замер. Медиана: отнятое соседями по железу время попадает в счёт кусками по
        70 мс, и один проход из пяти выглядел бы впятеро дороже себя."""
        return round(statistics.median(self.spent) / self.period * 100, 2)


# ── машина ───────────────────────────────────────────────────────────────────

def _physical(folder: str, virtual: tuple) -> set:
    """Настоящие диски и сети: у них есть устройство. Внутри контейнера его нет ни у кого — там годятся все, кроме названных."""
    names = os.listdir(SYS / folder)
    return {name for name in names if (SYS / folder / name / "device").exists()} or {name for name in names if not name.startswith(virtual)}


def _core(fields: list) -> tuple:
    """(занято, всего) тиков. Ожидание диска — простой; отнятое соседями по железу — занято, как в прежнем диспетчере."""
    numbers = [int(field) for field in fields[:8]]
    return sum(numbers) - numbers[3] - numbers[4], sum(numbers)


def _take_machine() -> dict:
    count = sum(name.isdigit() for name in os.listdir(PROC))
    return _counters(_read, _physical("block", ("loop", "ram", "dm-", "zram")), _physical("class/net", ("lo",)), shutil.disk_usage("/")[:2], count, time.time())


def _counters(read, disks: set, nets: set, space: tuple, count: int, moment: float) -> dict:
    """Счётчики одного замера. read(имя) — текст файла /proc: здешнего или привезённого."""
    cores = [_core(line.split()[1:]) for line in read("stat").splitlines() if line.startswith("cpu")]
    memory = {name: int(kb) * 1024 for name, kb in MB_FIELDS.findall(read("meminfo"))}
    disk = [[int(row[i]) for i in (5, 9, 12)] for row in map(str.split, read("diskstats").splitlines()) if row[2] in disks]
    net = [line.partition(":")[2].split() for line in read("net/dev").splitlines() if line.partition(":")[0].strip() in nets]
    return {"moment": moment, "about": read("cpuinfo"), "loadavg": read("loadavg"), "uptime": read("uptime"), "space": space, "count": count, "cores": cores, "memory": memory, "disk": [sum(column) for column in zip(*disk)] or [0, 0, 0],
            "net": [sum(int(row[i]) for row in net) for i in (0, 8)]}


def _share(before: tuple, after: tuple) -> float:
    total = after[1] - before[1]
    return round(min(100, max(0, after[0] - before[0]) / total * 100), 1) if total > 0 else 0.0


def _used(memory: dict) -> int:
    return memory["MemTotal"] - memory["MemAvailable"]


def _point(before: dict, after: dict) -> dict:
    seconds = after["at"] - before["at"]
    whole, *cores = [_share(*pair) for pair in zip(before["cores"], after["cores"])]
    read, written, busy = [max(0, new - old) / seconds for old, new in zip(before["disk"], after["disk"])]
    received, sent = [max(0, new - old) / seconds for old, new in zip(before["net"], after["net"])]
    return {"в": round(after["moment"]), "процессор": whole, "ядра": cores, "память": round(_used(after["memory"]) / after["memory"]["MemTotal"] * 100, 1),
            "чтение": round(read * SECTOR), "запись": round(written * SECTOR), "диск_занят": round(min(100, busy / 10), 1),
            "приём": round(received), "отдача": round(sent)}


def _has_second() -> bool:
    return bool(settings.значение("REMOTE_RUNNER")[0])


def _machine() -> dict:
    return {**_load_view(MACHINE.get()), "период_с": LOAD_EVERY_S, "цена": MACHINE.price(), "второй": _has_second()}


def _load_view(shots: list) -> dict:
    points = [_point(*pair) for pair in zip(shots, shots[1:])]
    last = shots[-1]
    memory, about = last["memory"], last["about"]
    speeds = [float(value) for value in re.findall(r"^cpu MHz\s*:\s*([\d.]+)", about, re.M)]
    model = re.search(r"^model name\s*:\s*(.+)", about, re.M)
    *load, tasks, _ = last["loadavg"].split()
    total, used = last["space"]
    return {"точки": points,
            "процессор": {"модель": model[1][:MODEL_LIMIT] if model else None, "ядер": len(last["cores"]) - 1, "частота_мгц": round(sum(speeds) / len(speeds)) if speeds else None,
                          "занято": points[-1]["процессор"] if points else None, "нагрузка": [float(value) for value in load],
                          "процессов": last["count"], "потоков": int(tasks.partition("/")[2]),
                          "работает_с": int(float(last["uptime"].split()[0]))},
            "память": {"всего": memory["MemTotal"], "занято": _used(memory), "кеш": sum(memory.get(name, 0) for name in ("Buffers", "Cached", "SReclaimable")),
                       "доступно": memory["MemAvailable"], "подкачка_всего": memory["SwapTotal"], "подкачка_занято": memory["SwapTotal"] - memory["SwapFree"]},
            "диск": {"всего": total, "занято": used}}


# ── процессы ─────────────────────────────────────────────────────────────────

_titles: tuple = (None, {})


def _file_titles() -> dict:
    """{имя файла кода: имя механизма словами}. Реестр не читается — процессы останутся под именами программ."""
    global _titles
    try:
        records = state._mechanism_records()
    except Exception:                                # noqa: BLE001 — без реестра экран беднее, но работает
        return {}
    if _titles[0] is not records:
        _titles = (records, {os.path.basename(row["файл"]): row["имя"] for row in records if row.get("файл") and row.get("имя")})
    return _titles[1]


def _words(argv: list) -> list:
    """Слова команды; строка `sh -c '…'` разбирается, но не команда агента: в ней чужой текст любой длины."""
    if len(argv) > 2 and argv[1] == "-c":
        return [] if SHELL_OF_AGENT in argv[2] else argv[2].split()[:4]
    return argv[:6]


def _describe(name: str, argv: list, unit: str, parent: dict, scrub) -> dict:
    """Чей процесс и как его назвать. Своего признака нет — группа и помощник от родителя."""
    line, words = " ".join(argv), _words(argv)
    code = next((found[1] for word in words if (found := CODE_FILE.search(word))), None)
    helper = HELPER.search(line)
    own = None
    if PANEL_UNIT in unit or any(word.endswith(PANEL_FILE) for word in words):
        own = "panel"
    elif name in DATABASES:
        own = "databases"
    elif CHECKS_SLICE in unit or (code and CHECK_FILE.fullmatch(code)):
        own = "checks"
    elif name == "claude" or helper:
        own = "helpers"
    if SHELL_OF_AGENT in line and name != "claude":
        title = "Команда помощника или смены"
    else:
        title = (code and _file_titles().get(code)) or DATABASES.get(name) or PROGRAMS.get(name) or scrub(code or name)
    return {"группа": own or parent.get("группа", "other"), "агент": helper[1] if helper else parent.get("агент"),
            "имя": title, "что": scrub(code or name)}


class Processes:
    """Проход по /proc: одно чтение на процесс, описание — один раз на его жизнь."""

    def __init__(self):
        self.known: dict = {}
        self.disk_open = True       # закрыт хоть один чужой — столбец неполон, и остальных не спрашиваем: чтений вдвое меньше
        self.kernel: dict = {"в": None, "тики": {}, "тиков_в_секунду": None}

    def __call__(self) -> dict:
        uptime = float(_read("uptime").split()[0])
        found, kernel = {}, {}
        due = self.kernel["тиков_в_секунду"] is None or uptime - self.kernel["в"] >= KERNEL_S
        for pid in (int(name) for name in os.listdir(PROC) if name.isdigit()):
            if pid in self.kernel["тики"] and not due:
                continue
            try:
                row = self._stat(pid, uptime)
            except (OSError, ValueError, IndexError):
                continue                            # процесс ушёл между списком и чтением
            if 2 in (pid, row["родитель"]):
                kernel[pid] = row["тики"]
            else:
                found[pid] = row
        self._note_kernel(kernel, uptime, due)
        self.known = {pid: about for pid, about in self.known.items() if pid in found and about["ключ"] == found[pid]["ключ"]}
        scrub, fresh = overview._scrubber(), {}
        for pid in found:
            self._about(pid, found, fresh, scrub)
        for pid, row in found.items():
            row["диск"] = self._disk(pid)
        return {"rows": found, "about": dict(self.known), "disk_open": self.disk_open, "uptime": uptime, "kernel": (len(self.kernel["тики"]), self.kernel["тиков_в_секунду"])}

    def _note_kernel(self, ticks: dict, uptime: float, due: bool) -> None:
        """Потоки ядра: нагрузка — средняя между двумя полными проходами."""
        known = self.kernel
        if not due:
            known["тики"].update(ticks)
            return
        passed = uptime - known["в"] if known["в"] is not None else 0
        spent = sum(max(0, now - known["тики"].get(pid, now)) for pid, now in ticks.items())
        self.kernel = {"в": uptime, "тики": ticks, "тиков_в_секунду": spent / passed if passed else None}

    @staticmethod
    def _stat(pid: int, uptime: float) -> dict:
        text = _read(f"{pid}/stat")
        name, tail = text[text.index("(") + 1:text.rindex(")")], text[text.rindex(")") + 2:].split()
        parent, start = int(tail[1]), int(tail[19])
        return {"родитель": parent, "имя": name, "ключ": (start, name), "тики": int(tail[11]) + int(tail[12]), "память": int(tail[21]) * PAGE,
                "идёт_с": max(0, int(uptime - start / TICK))}

    def _about(self, pid: int, found: dict, fresh: dict, scrub) -> dict:
        """Описание процесса, сперва — родителя. Молодой описывается заново: он мог сменить программу под тем же именем."""
        row = found.get(pid)
        if row is None:
            return {}
        if pid in fresh or (pid in self.known and row["идёт_с"] >= YOUNG_S and self.known[pid]["готов"]):
            return self.known[pid]
        parent = self._about(row["родитель"], found, fresh, scrub)
        try:
            argv, unit = [word for word in _read(f"{pid}/cmdline").split("\0") if word], _read(f"{pid}/cgroup").strip()
        except OSError:
            argv, unit = [], ""
        self.known[pid] = fresh[pid] = {**_describe(row["имя"], argv, unit, parent, scrub), "ключ": row["ключ"], "готов": row["идёт_с"] >= YOUNG_S}
        return fresh[pid]

    def _disk(self, pid: int) -> int | None:
        """Прочитано и записано на диск."""
        if not self.disk_open:
            return None
        try:
            fields = dict(line.split(": ") for line in _read(f"{pid}/io").splitlines())
        except PermissionError:
            self.disk_open = False
            return None
        except OSError:
            return None                             # процесс ушёл
        return int(fields["read_bytes"]) + int(fields["write_bytes"])


def _helpers() -> list | None:
    """Живые помощники строками живой карты: счёт у обзора, карты и диспетчера один. Карта не читается — None."""
    try:
        rows, scrub = state.live_map().get("исполнители"), overview._scrubber()
        return None if rows is None else [{"агент": row.get("агент"), "номер": number, "работа": scrub(overview._work(row))} for number, row in enumerate(overview._list(rows), 1)]
    except (LookupError, TypeError, ValueError, AttributeError):
        return None


def _rate(new, old, seconds: float):
    return None if new is None else max(0, new - (old or 0)) / seconds


def _rows(before: dict | None, after: dict, helpers: list | None, cores: int) -> list:
    """Строки экрана. Процесс моложе прошлого замера считается с нуля: всё своё он потратил после него."""
    known = {one["агент"]: one for one in helpers or () if one["агент"]}
    seconds = after["at"] - before["at"] if before else None
    rows = []
    for pid, row in after["rows"].items():
        old = before["rows"].get(pid) if before else None
        old = old if old and old["ключ"][0] == row["ключ"][0] else {}
        busy = min(100, _rate(row["тики"], old.get("тики"), seconds) / TICK / cores * 100) if before else None
        about = after["about"][pid]
        helper = known.get(about["агент"], {"номер": None, "работа": UNNAMED_WORK if helpers is None else NOT_LIVING}) if about["агент"] else {}
        disk = _rate(row["диск"], old.get("диск"), seconds) if before and after["disk_open"] else None
        rows.append({"pid": pid, "имя": about["имя"], "что": about["что"], "группа": about["группа"],
                     "помощник": helper.get("номер"), "работа": helper.get("работа"),
                     "процессор": busy if busy is None else round(busy, 1), "память": row["память"], "диск": disk if disk is None else round(disk), "идёт_с": row["идёт_с"]})
    count, ticks = after["kernel"]
    if count:
        rows.append({"pid": None, "имя": "Ядро системы", "что": f"потоков: {count}", "группа": "other", "помощник": None, "работа": None,
                     "процессор": None if ticks is None else round(min(100, ticks / TICK / cores * 100), 1), "память": 0, "диск": None, "идёт_с": int(after["uptime"])})
    return rows


def _processes() -> dict:
    cores = os.cpu_count() if PROC == "/proc" else _read("stat").count("\ncpu")
    return {**_list_view(PROCESSES.get(), _helpers(), cores), "период_с": PROCESSES_EVERY_S, "цена": PROCESSES.price()}


def _list_view(shots: list, helpers: list | None, cores: int) -> dict:
    *earlier, last = shots
    before = earlier[-1] if earlier else None
    return {"группы": [{"id": ident, "имя": name} for ident, name in GROUPS],
            "помощники": helpers and [{"номер": one["номер"], "работа": one["работа"]} for one in helpers],
            "строки": _rows(before, last, helpers, cores), "не_видно": {"диск": not last["disk_open"], "процессы": 1 not in last["rows"]}}


# ── второй сервер ────────────────────────────────────────────────────────────

def _second_shots() -> list:
    """Привезённые замеры без разрывов; свежего нет — NoSecond с причиной и временем последнего."""
    folder = settings.состояние_дир()
    state.mark(folder / SECOND_VIEWER)
    try:
        data = json.loads((folder / SECOND_FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise NoSecond("Второй сервер ещё не измерен: первый замер приходит за минуту") from None
    shots = data["замеры"]
    if not shots or abs(time.time() - shots[-1]["в"]) > (SECOND_STALE_S if data["беда"] else SECOND_MINUTE_S):
        when = f". Последний замер — {datetime.datetime.fromtimestamp(shots[-1]['в']):%d.%m в %H:%M:%S}" if shots else ""
        raise NoSecond((data["беда"] or "Свежего замера второго сервера нет") + when)
    start = max((i for i in range(1, len(shots)) if shots[i]["в"] - shots[i - 1]["в"] > SECOND_MINUTE_S), default=0)
    return shots[start:]


def _second_machine() -> dict:
    shots = [{**_counters(raw["файлы"].__getitem__, set(raw["диски"]), set(raw["сети"]), raw["место"], len(raw.get("процессы", [])), raw["в"]), "at": raw["в"]}
             for raw in _second_shots()]
    return {**_load_view(shots), "период_с": SECOND_EVERY_S, "цена": None, "второй": True}


def _second_list(raw: dict, scrub) -> dict:
    """Процессы второго сервера в том же виде, что здешние. Доводов в замере нет, поэтому группа — по имени программы."""
    uptime, rows, kernel = float(raw["файлы"]["uptime"].split()[0]), {}, {}
    for pid, parent, start, name, ticks, memory in raw["процессы"]:
        if 2 in (pid, parent):
            kernel[pid] = ticks
        else:
            rows[pid] = {"ключ": (start, name), "тики": ticks, "память": memory, "идёт_с": max(0, int(uptime - start / TICK)), "диск": None}
    about = {pid: _describe(row["ключ"][1], [], "", {}, scrub) for pid, row in rows.items()}
    return {"rows": rows, "about": about, "disk_open": False, "uptime": uptime, "kernel": kernel, "at": raw["в"]}


def _second_processes() -> dict:
    raws, scrub = _second_shots()[-2:], overview._scrubber()
    shots = [_second_list(raw, scrub) for raw in raws]
    kernels = [shot["kernel"] for shot in shots]
    spent = sum(max(0, ticks - kernels[0].get(pid, ticks)) for pid, ticks in kernels[-1].items())
    rate = spent / (shots[1]["at"] - shots[0]["at"]) if len(shots) == 2 else None
    shots[-1]["kernel"] = (len(kernels[-1]), rate)
    return {**_list_view(shots, [], raws[-1]["файлы"]["stat"].count("\ncpu")), "период_с": SECOND_EVERY_S, "цена": None}


# ── вход модуля ──────────────────────────────────────────────────────────────

def reset() -> None:
    global MACHINE, PROCESSES
    MACHINE, PROCESSES = Shared(_take_machine, POINTS + 1, LOAD_EVERY_S), Shared(Processes(), 2, PROCESSES_EVERY_S)


reset()


def _history(part: str, period: str, second: bool) -> tuple:
    found = load_view.answer(part, period, second)
    return (404, {"нет данных": load_view.UNKNOWN}) if found is None else (200, {"снято": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **found})


def answer(rest: list, params: dict) -> tuple:
    """/task-manager — нагрузка, ?part=processes — список процессов, ?server=second — то же о втором сервере,
    ?part=history и ?part=heavy с &period= — история."""
    second, listed = params.get("server") == "second", params.get("part") == "processes"
    if second and not _has_second():
        return 404, {"нет данных": "Второго сервера у этой копии нет"}
    build = {(False, False): _machine, (False, True): _processes, (True, False): _second_machine, (True, True): _second_processes}[second, listed]
    try:
        if params.get("part") in ("history", "heavy"):
            return _history(params["part"], params.get("period", ""), second)
        return 200, {"снято": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **build()}
    except NoSecond as reason:
        return 503, {"нет данных": str(reason)}
    except (OSError, ValueError, LookupError, TypeError, ArithmeticError) as error:
        return 503, {"нет данных": f"Замер не удался: {type(error).__name__}"}
