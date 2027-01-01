#!/usr/bin/env python3
"""Диспетчер задач нового вида: нагрузка сервера и список процессов по запросу вошедшего.

  вход     — без входа, с поддельным входом и по пропуску зрителя ни числа, ни имени процесса;
  машина   — проценты ядер, память, диск и сеть — из разницы двух снимков, виртуальные диски и сети не в счёте;
  процессы — группы, работа помощника, потоки ядра одной строкой, чего службе не видно;
  секреты  — environ не открывается, командная строка, ключи, пути и адреса наружу не идут;
  замер    — один на всех смотрящих, без смотрящих его нет;
  частота  — открытый экран не выедает общий предел запросов панели;
  сервер   — второй сервер: нет его — не назван; есть — цифры из привезённого файла, старые за свежие не выданы;
  история  — экран закрыт, а история есть; уход с вкладки и перезапуск службы её не обнуляют; разрыв виден;
  тяжёлые  — самые тяжёлые процессы за отрезок и график каждого — из журнала замеров;
  цена     — настоящий /proc этой машины: меньше двух процентов одного ядра;
  поля     — каждое поле, которое читает вид (harness/config/panel-task-manager-fields.txt), в ответах есть.

Прогон:
    python3 harness/panel/test_task_manager.py [--случай <имя>]
VIEW_DATA_SHOTS=<каталог> — сложить туда ответы случая «поля»: по ним проверяет себя сам вид.
"""
import json
import os
import shutil
import statistics
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

import test_view_data as base
from test_view_data import JSON, SECRET, Stand, field_paths, judge, moment, write

import task_manager

FIELDS = base.CONFIG / "panel-task-manager-fields.txt"
MACHINE, PROCESSES = "/task-manager", "/task-manager?part=processes"
HELPER = "a1b2c3d4e5f60718"
TREE = f"/var/www/proba/.claude/worktrees/agent-{HELPER}"
ADDRESS = "203.0.113.77"
SAID = ("ядра", "процессор", "строки", "postgres", "Postgres")
CASES = {}


def case(name: str):
    def keep(function):
        CASES[name] = function
        return function
    return keep


class Machine:
    """Поддельные /proc и /sys: числа известны заранее."""

    def __init__(self, root: Path):
        self.proc, self.sys = root / "proc", root / "sys"
        for name in ("block/sda/device", "block/loop0", "block/dm-0", "class/net/eth0/device", "class/net/lo", "class/net/docker0"):
            (self.sys / name).mkdir(parents=True)
        write(self.proc / "cpuinfo", "model name\t: Проба CPU\ncpu MHz\t\t: 2400.0\nmodel name\t: Проба CPU\ncpu MHz\t\t: 2600.0\n")
        write(self.proc / "loadavg", "3.50 2.25 1.00 2/900 77\n")
        self.tick(0)
        self.process(1, 0, "systemd", ["/sbin/init"], "/init.scope", 10)
        self.process(2, 0, "kthreadd", [], "/", 0)
        self.process(20, 2, "kworker/0:1", [], "/", 100)
        self.process(21, 2, "kworker/1:1", [], "/", 100)
        self.process(100, 1, "claude", ["claude", "--append-system-prompt-file", "/var/log/harness/self-prompt/x.md"], "/system.slice/harness-agent.service", 100)
        self.process(101, 100, "bash", ["/bin/bash", "-c", f"source /home/user/.claude/shell-snapshots/s.sh && eval 'cd {TREE} && curl -H \"Authorization: Bearer {SECRET}\" http://{ADDRESS}/'"],
                     "/system.slice/harness-agent.service", 0)
        self.process(102, 101, "node", ["node", "build", f"--token={SECRET}"], "/system.slice/harness-agent.service", 0)
        self.process(103, 101, "python3", ["python3", f"{TREE}/scripts/test_proba.py", "--key", SECRET], "/system.slice/harness-agent.service", 0)
        self.process(104, 100, "git", ["git", "status"], "/system.slice/harness-agent.service", 0)
        self.process(200, 1, "python3", ["/usr/bin/python3", "/srv/x/harness/panel/server.py", "--порт", "1"], "/system.slice/harness-panel.service", 0)
        self.process(300, 1, "postgres", [f"postgres: owner base {ADDRESS}(5432) idle"], "/system.slice/docker-1.scope", 0)
        self.process(301, 1, "x-daemon", [f"/etc/harness/secrets/{SECRET}.key", SECRET], "/system.slice/x.service", 0)
        self.process(400, 1, "python3", ["python3", "scripts/acceptance.py"], "/harness.slice/harness-checks.slice/a.service", 0)

    def tick(self, step: int) -> None:
        """Шаг 1: ядро 0 занято на 75 %, ядро 1 — на 25 %, всего 50 %."""
        cores = [(75 * step, 25 * step), (25 * step, 75 * step)]
        lines = [f"cpu{i} {100 + busy} 0 0 {500 + idle} 0 0 0 0 0 0" for i, (busy, idle) in enumerate(cores)]
        write(self.proc / "stat", f"cpu {200 + 100 * step} 0 0 {1000 + 100 * step} 0 0 0 0 0 0\n" + "\n".join(lines) + "\nintr 1\n")
        write(self.proc / "uptime", f"{1000 + step}.00 1.0\n")
        write(self.proc / "meminfo", "MemTotal: 1000 kB\nMemFree: 100 kB\nMemAvailable: 400 kB\nBuffers: 50 kB\nCached: 200 kB\nSReclaimable: 50 kB\nSwapTotal: 100 kB\nSwapFree: 75 kB\n")
        disk = lambda n: f"0 0 {n} 0 {step * 2048} 0 0 0 {step * 4096} 0 0 {step * 500} 0"  # noqa: E731
        write(self.proc / "diskstats", "\n".join(f"8 0 {name} " + disk(0).split(" ", 2)[2] for name in ("sda", "sda1", "loop0", "dm-0")) + "\n")
        net = f"{step * 1000} 0 0 0 0 0 0 0 {step * 500} 0 0 0 0 0 0 0"
        write(self.proc / "net/dev", "Inter-| Receive\n face |bytes\n" + "".join(f"  {name}: {net}\n" for name in ("eth0", "lo", "docker0")))

    def process(self, pid: int, parent: int, name: str, argv: list, group: str, ticks: int, start: int = 50000) -> None:
        folder = self.proc / str(pid)
        fields = ["S", str(parent), "1", "1", "0", "-1", "0", "0", "0", "0", "0", str(ticks), "0", "0", "0", "20", "0", "1", "0", str(start), "9999", "256"]
        write(folder / "stat", f"{pid} ({name}) " + " ".join(fields + ["0"] * 28))
        write(folder / "cmdline", "\0".join(argv) + ("\0" if argv else ""))
        write(folder / "cgroup", f"0::{group}\n")
        write(folder / "environ", f"KEY={SECRET}\0")
        write(folder / "io", f"rchar: 5\nread_bytes: {ticks * 4096}\nwrite_bytes: 0\n")


def fresh(proc=None, sys_folder=None) -> None:
    """Служба без прошлых замеров на названном /proc."""
    task_manager.PROC, task_manager.SYS = str(proc or "/proc"), Path(sys_folder or "/sys")
    task_manager.reset()


def ask(stand: Stand, path: str) -> dict:
    code, body = stand.data(path)
    judge(code == 200, f"{path}: {code} {body.get('нет данных', '')}")
    return body


def later(shared, seconds: float) -> None:
    """Прошлый замер состарен: ждать настоящие секунды пробе незачем."""
    for shot in shared.shots:
        shot["at"] -= seconds


def passed(shared) -> float:
    """Секунд между последними замерами: на занятой машине к подставным добавляются настоящие."""
    return shared.shots[-1]["at"] - shared.shots[-2]["at"]


def live_card(stand: Stand) -> None:
    write(stand.panel / "live-map.json", {"v": 1, "снято": moment(), "период_с": 5, "объекты": [], "исполнители": [
        {"вызов": "toolu_1", "агент": HELPER, "описание": "экран «Переписка»", "название": "Новый вид", "с": moment(minutes=3)},
        {"вызов": "toolu_2", "агент": None, "описание": "ревью без процессов", "название": "Новый вид", "с": moment(minutes=1)}]})


@case("вход")
def entry(stand: Stand) -> None:
    import new_view
    fresh()
    viewer = {"Cookie": f"{new_view.PASS_COOKIE}={new_view.issue_pass()}"}
    for path in (MACHINE, PROCESSES):
        for name, headers in (("без входа", {}), ("с поддельным входом", {"Cookie": "panel=x.y"}), ("по пропуску зрителя", viewer)):
            code, _, body = stand.ask(path, {**JSON, **headers})
            judge(code == 401 and not [word for word in SAID if word in body], f"{path} {name}: {code}")
        code, headers, body = stand.ask(path, {**JSON, **stand.owner})
        parsed = json.loads(body)
        judge(code == 200 and (parsed.get("v"), parsed.get("копия")) == (1, "proba-kopiya"), f"{path} со входом: {code}, версия и имя копии")
        judge(headers.get("cache-control") == "no-store", f"{path}: не кешируется")
    judge(not (task_manager.MACHINE.shots and task_manager.PROCESSES.shots) or len(task_manager.MACHINE.shots) == 1, "отказы замера не вызвали")
    code, body = stand.send(MACHINE, csrf=stand.mark(), pid="1")
    judge(code == 404, f"записи у диспетчера нет: {code}")


@case("машина")
def machine(stand: Stand) -> None:
    fake = Machine(stand.root / "машина")
    fresh(fake.proc, fake.sys)
    body = ask(stand, MACHINE)
    judge(body["точки"] == [] and body["процессор"]["занято"] is None, "по одному снимку скорость неизвестна: пусто, а не ноль")
    later(task_manager.MACHINE, 2)
    fake.tick(1)
    body = ask(stand, MACHINE)
    point, seconds = body["точки"][-1], passed(task_manager.MACHINE)
    judge((point["процессор"], point["ядра"]) == (50.0, [75.0, 25.0]), f"процент общий и по каждому ядру: {point['процессор']} {point['ядра']}")
    cpu = body["процессор"]
    judge((cpu["ядер"], cpu["частота_мгц"], cpu["нагрузка"], cpu["работает_с"], cpu["потоков"]) == (2, 2500, [3.5, 2.25, 1.0], 1001, 900), f"процессор: {cpu}")
    judge(cpu["процессов"] == 13, f"процессов: {cpu['процессов']}")
    kb = 1024
    judge(body["память"] == {"всего": 1000 * kb, "занято": 600 * kb, "кеш": 300 * kb, "доступно": 400 * kb, "подкачка_всего": 100 * kb, "подкачка_занято": 25 * kb}, f"память: {body['память']}")
    near = lambda value, wanted: abs(value - wanted) <= wanted * 0.05  # noqa: E731
    judge(near(point["чтение"], 2048 * 512 / seconds) and near(point["запись"], 4096 * 512 / seconds), f"диск — только сам sda, без раздела и виртуальных: {point['чтение']:.0f} {point['запись']:.0f}")
    judge(near(point["диск_занят"], 50 / seconds), f"диск занят: {point['диск_занят']}")
    judge(near(point["приём"], 1000 / seconds) and near(point["отдача"], 500 / seconds), f"сеть — без lo и docker0: {point['приём']} {point['отдача']}")
    judge(point["память"] == 60.0 and body["диск"]["всего"] > body["диск"]["занято"] > 0, "память в процентах, место на диске")
    later(task_manager.MACHINE, 60)
    judge(ask(stand, MACHINE)["точки"] == [], "экран закрывали: старый замер не выдан за последнюю минуту")
    write(fake.proc / "stat", "мусор")
    later(task_manager.MACHINE, 2)
    code, body = stand.data(MACHINE)
    judge(code == 503 and bool(body.get("нет данных")), f"замер не удался: {code}, причина словами")


@case("процессы")
def processes(stand: Stand) -> None:
    fake = Machine(stand.root / "процессы")
    live_card(stand)
    fresh(fake.proc, fake.sys)
    first = ask(stand, PROCESSES)
    judge(all(row["процессор"] is None and row["диск"] is None for row in first["строки"]), "по одному снимку процентов нет: пусто, а не ноль")
    later(task_manager.PROCESSES, 4)
    fake.tick(1)
    fake.process(102, 101, "node", ["node", "build", f"--token={SECRET}"], "/system.slice/harness-agent.service", 100)
    fake.process(20, 2, "kworker/0:1", [], "/", 150)
    body = ask(stand, PROCESSES)
    rows, seconds = {row["pid"]: row for row in body["строки"]}, passed(task_manager.PROCESSES)
    near = lambda value, wanted: abs(value - wanted) <= wanted * 0.05  # noqa: E731
    judge(near(rows[102]["процессор"], 50 / seconds), f"секунда ядра за четыре секунды на двух ядрах — 12,5 % сервера: {rows[102]['процессор']}")
    judge(near(rows[102]["диск"], 100 * 4096 / seconds) and rows[102]["память"] == 256 * os.sysconf("SC_PAGE_SIZE"), "диск в секунду и память процесса")
    judge(rows[102]["идёт_с"] == 1001 - 50000 // os.sysconf("SC_CLK_TCK"), f"сколько идёт: {rows[102]['идёт_с']}")
    groups = {pid: row["группа"] for pid, row in rows.items()}
    wanted = {100: "helpers", 101: "helpers", 102: "helpers", 103: "checks", 104: "helpers", 200: "panel", 300: "databases", 301: "other", 400: "checks", 1: "other"}
    judge({pid: groups.get(pid) for pid in wanted} == wanted, f"группы: {groups}")
    judge([g["id"] for g in body["группы"]] == ["helpers", "checks", "panel", "databases", "other"] and all(g["имя"] for g in body["группы"]), "группы названы, порядок задан")
    judge({rows[pid]["работа"] for pid in (101, 102, 103)} == {"Экран «Переписка»"}, f"работа помощника названа и у его потомков: {rows[102]['работа']}")
    judge(body["помощники"] == [{"номер": 1, "работа": "Экран «Переписка»"}, {"номер": 2, "работа": "Ревью без процессов"}], f"живые — все строки карты, и те, у кого процессов нет: {body['помощники']}")
    judge(len(body["помощники"]) == len(task_manager.overview.collect()["помощники"]), "на обзоре помощников столько же")
    judge({rows[pid]["помощник"] for pid in (101, 102, 103)} == {1} and rows[300]["помощник"] is None, "процесс привязан к своему помощнику")
    judge(rows[100]["работа"] is None and rows[104]["работа"] is None, "чья команда — неизвестно: работа не выдумана")
    kernel = [row for row in body["строки"] if row["pid"] is None]
    # Подставное время шагнуло на секунду: полсекунды ядра за секунду на двух ядрах — 25 %.
    judge(len(kernel) == 1 and near(kernel[0]["процессор"], 25.0) and not {2, 20, 21} & set(rows), "потоки ядра — одной строкой с общей суммой")
    judge(body["не_видно"] == {"диск": False, "процессы": False}, f"видно всё — ничего не скрыто: {body['не_видно']}")
    judge(body["период_с"] == 4 and ask(stand, MACHINE)["период_с"] == 2, "процессы — раз в четыре секунды, нагрузка — раз в две")
    read, asked = task_manager._read, []

    def foreign(name):
        """Чужой процесс не показывает службе чтение и запись диска."""
        if name.endswith("/io"):
            asked.append(name)
            if name == "301/io":
                raise PermissionError(name)
        return read(name)
    task_manager._read = foreign
    for _ in range(2):
        asked.clear()
        later(task_manager.PROCESSES, 4)
        body = ask(stand, PROCESSES)
    task_manager._read = read
    judge(body["не_видно"]["диск"] is True and {row["диск"] for row in body["строки"]} == {None}, "чужой диск закрыт — столбца нет ни у кого, половина строк не выдана за целое")
    judge(not asked, f"закрытый диск второй раз не спрашивают: {asked[:3]}")
    write(stand.panel / "live-map.json", {"v": 1, "снято": moment(), "период_с": 5, "объекты": [], "исполнители": []})
    later(task_manager.PROCESSES, 4)
    body = ask(stand, PROCESSES)
    rows = {row["pid"]: row for row in body["строки"]}
    judge(body["помощники"] == [] and (rows[102]["помощник"], rows[102]["работа"]) == (None, "Осталось от закончивших помощников"), "помощник закончил, процесс остался — в живые он не засчитан")
    write(stand.panel / "live-map.json", {"v": 1})
    later(task_manager.PROCESSES, 4)
    body = ask(stand, PROCESSES)
    judge(len(body["строки"]) == len(rows) and body["помощники"] is None, "карта битая — список процессов на месте, помощников не ноль, а неизвестно")
    judge({row["работа"] for row in body["строки"] if row["pid"] == 102} == {"Работа не названа"}, "карта битая — работа не названа")
    shutil.rmtree(fake.proc / "1")
    later(task_manager.PROCESSES, 4)
    body = ask(stand, PROCESSES)
    judge(body["не_видно"]["процессы"] is True, "hidepid: чужие процессы скрыты — сказано, а не «их нет»")
    shutil.rmtree(fake.proc / "102")
    later(task_manager.PROCESSES, 4)
    judge(102 not in {row["pid"] for row in ask(stand, PROCESSES)["строки"]}, "ушедший процесс с экрана пропал")


opened: list = []
sys.addaudithook(lambda event, args: opened.append(str(args[0])) if event == "open" else None)


@case("секреты")
def secrets(stand: Stand) -> None:
    fake = Machine(stand.root / "секреты-машина")
    live_card(stand)
    fresh(fake.proc, fake.sys)
    opened.clear()
    text = json.dumps([ask(stand, PROCESSES), ask(stand, MACHINE)], ensure_ascii=False)
    judge(any(name.endswith("/102/cmdline") for name in opened) and not [name for name in opened if name.endswith("environ")], "окружение процессов не открывается ни разу")
    judge(SECRET not in text and "x-daemon" in text, "ключа из доводов процесса в ответе нет, а имя программы есть")
    leaked = [word for word in (ADDRESS, "/etc/", "/var/", "/home/", "secrets", "Bearer", HELPER, "--token", "owner base", "s.sh") if word in text]
    judge(not leaked, f"ни адреса, ни путей, ни командной строки: {leaked}")
    fresh()
    opened.clear()
    ask(stand, PROCESSES)
    judge(any(name.endswith("/cmdline") for name in opened) and not [name for name in opened if name.endswith("environ")], f"и на настоящем /proc: открыто файлов {len(opened)}, environ — ни одного")


@case("замер")
def one_measure(stand: Stand) -> None:
    fake = Machine(stand.root / "замер")
    fresh(fake.proc, fake.sys)
    judge(not task_manager.MACHINE.shots, "никто не смотрит — замера нет")
    for path, shared in ((MACHINE, task_manager.MACHINE), (PROCESSES, task_manager.PROCESSES)):
        crowd = [threading.Thread(target=stand.data, args=(path,)) for _ in range(12)]
        for one in crowd:
            one.start()
        for one in crowd:
            one.join()
        judge(len(shared.shots) == 1, f"{path}: двенадцать смотрящих — один замер: {len(shared.shots)}")
    later(task_manager.MACHINE, 2)
    ask(stand, MACHINE)
    judge(len(task_manager.MACHINE.shots) == 2, "прошло две секунды — следующий замер")
    for _ in range(40):
        later(task_manager.MACHINE, 2)
        task_manager.MACHINE.get()
    judge(len(ask(stand, MACHINE)["точки"]) == 30, "хранится минута, не больше")
    names = [thread.name for thread in threading.enumerate() if "task" in thread.name.lower()]
    judge(not names, f"своего потока у замера нет: {names}")


@case("частота")
def rate(stand: Stand) -> None:
    fake = Machine(stand.root / "частота")
    fresh(fake.proc, fake.sys)
    server = stand.server
    server.ЧАСТОТА_ЧТЕНИЯ.следы.clear()
    import http.client
    def codes(path, times):
        got = []
        for _ in range(times):
            conn = http.client.HTTPConnection("127.0.0.1", stand.port, timeout=30)
            conn.request("GET", path, headers={**stand.owner, **JSON})
            answer = conn.getresponse()
            answer.read()
            got.append(answer.status)
            conn.close()
        return got
    judge(set(codes(MACHINE, 70)) == {200}, "два экрана с одного адреса за минуту: отказов нет")
    judge(set(codes("/pamyat", 40)) == {200}, "остальная панель при открытом диспетчере отвечает")
    judge(codes(MACHINE, 80)[-1] == 429, "свой предел у диспетчера есть")


def second_raw(fake: Machine, moment_s: float, listed: bool = True) -> dict:
    """Замер, каким его привозит сборщик: тексты /proc и процессы без доводов."""
    names = ("stat", "meminfo", "diskstats", "net/dev", "loadavg", "uptime", "cpuinfo")
    rows = [[1, 0, 100, "systemd", 50, 4096], [2, 0, 0, "kthreadd", 0, 0], [20, 2, 0, "kworker/0:1", round(100 + moment_s % 10 * 100), 0],
            [30, 1, 50000, "postgres", round(moment_s % 10 * 100), 8192], [31, 1, 50000, "python3", 0, 8192]]
    return {"файлы": {name: (fake.proc / name).read_text(encoding="utf-8") for name in names}, "диски": ["sda"], "сети": ["eth0"], "место": [1000, 400],
            "в": moment_s, **({"процессы": rows} if listed else {})}


@case("сервер")
def second_server(stand: Stand) -> None:
    fake = Machine(stand.root / "сервер")
    fresh(fake.proc, fake.sys)
    viewer, file = stand.panel / task_manager.SECOND_VIEWER, stand.panel / task_manager.SECOND_FILE
    load, listed = f"{MACHINE}?server=second", f"{MACHINE}?server=second&part=processes"
    judge(ask(stand, MACHINE)["второй"] is False, "второго сервера у копии нет — переключателя нет")
    code, body = stand.data(load)
    judge(code == 404 and bool(body.get("нет данных")) and not viewer.exists(), f"и замера никто не просит: {code}")
    write(stand.root / "harness.conf", stand.conf() + f'REMOTE_RUNNER="runner@{ADDRESS}"\n')
    body = ask(stand, MACHINE)
    judge(body["второй"] is True and ADDRESS not in str(body) and not viewer.exists(), "сервер есть; экран этого сервера замера второго не просит")
    code, headers, text = stand.ask(load, JSON)
    judge(code == 401 and not viewer.exists(), f"без входа — отказ, и замер не заказан: {code}")
    code, body = stand.data(load)
    judge(code == 503 and "ещё не измерен" in body["нет данных"] and viewer.exists(), f"вошедший открыл экран — отметка стоит, а данных пока нет: {body}")
    # Последняя цифра секунд — ноль: от неё считаются тики подставных процессов.
    now = int(time.time()) // 10 * 10
    fake.tick(0)
    old, before = second_raw(fake, now - 300, False), second_raw(fake, now, True)
    fake.tick(1)
    after = second_raw(fake, now + 5, True)
    write(file, {"v": 1, "беда": None, "замеры": [old, before, after]})
    body = ask(stand, load)
    point = body["точки"][-1]
    judge(len(body["точки"]) == 1 and (point["процессор"], point["ядра"]) == (50.0, [75.0, 25.0]), f"проценты второго сервера; через разрыв график не тянется: {body['точки']}")
    judge(body["диск"] == {"всего": 1000, "занято": 400} and body["процессор"]["процессов"] == 5 and body["период_с"] == 5, "место, число процессов, период")
    body = ask(stand, listed)
    rows = {row["pid"]: row for row in body["строки"]}
    judge(rows[30]["процессор"] == 50.0 and rows[30]["группа"] == "databases" and rows[31]["имя"] == "python3", f"процессы: процент, группа и имя программы: {rows[30]}")
    judge(rows[None]["процессор"] == 50.0 and body["не_видно"] == {"диск": True, "процессы": False}, "потоки ядра одной строкой, диска в замере нет")
    write(file, {"v": 1, "беда": "Связи со вторым сервером нет", "замеры": [{**before, "в": now - 40}, {**after, "в": now - 35}]})
    for path in (load, listed):
        code, body = stand.data(path)
        judge(code == 503 and body["нет данных"].startswith("Связи со вторым сервером нет. Последний замер — ") and f"{datetime.fromtimestamp(now - 35):%H:%M:%S}" in body["нет данных"],
              f"связи нет дольше 15 секунд — данных нет и время последнего: {body}")
    write(file, {"v": 1, "беда": None, "замеры": [{**before, "в": now - 110}, {**after, "в": now - 50}]})
    judge(len(ask(stand, load)["точки"]) == 1 and len(ask(stand, listed)["строки"]) > 2, "зрителя не было, замер минутный — экран открывается с него, а не с «данных нет»")
    write(file, {"v": 1, "беда": None, "замеры": [{**before, "в": now - 400}, {**after, "в": now - 300}]})
    judge(stand.data(load)[0] == 503, "и минутный замер вечно свежим не считается")
    write(file, {"v": 1, "беда": None, "замеры": [before, {**after, "в": now + 5000}]})
    judge(stand.data(load)[0] == 503, "замер из будущего вечно свежим не стал")
    empty = {**after, "файлы": {**after["файлы"], "meminfo": after["файлы"]["meminfo"].replace("MemTotal:", "MemTotal: 0\nWas:")}}
    write(file, {"v": 1, "беда": None, "замеры": [before, empty]})
    judge(stand.data(load)[0] == 503, "памяти ноль — отказ, а не падение")
    boast = {**after, "файлы": {**after["файлы"], "cpuinfo": "model name : " + "м" * 5000}, "процессы": [[30, 1, 50000, "postgres", 2 ** 63, 8192]]}
    write(file, {"v": 1, "беда": None, "замеры": [before, boast]})
    judge(len(ask(stand, load)["процессор"]["модель"]) == 80, "модель процессора — не длиннее строки")
    judge({row["pid"]: row for row in ask(stand, listed)["строки"]}[30]["процессор"] == 100, "процесс не занимает больше всего сервера")
    for broken in ("{обрыв", "[1]", '{"замеры": [{"в": 99999999999}], "беда": null}'):
        write(file, broken)
        judge(stand.data(load)[0] == 503, f"битый файл {broken!r} панель не роняет")
    stand.configure()


def ring(stand: Stand, moments: list, name: str = "load-history.bin") -> None:
    """Кольцо, каким его пишет живая карта: ядра заняты на 40 %, память — 60 %."""
    import load_history
    path = stand.panel / name
    path.unlink(missing_ok=True)
    kept = load_history.Ring(path)
    for moment_s in moments:
        ticks = moment_s % 1e6
        kept.add({"в": moment_s, "загрузка": "a", "ядра": [[ticks * 40, ticks * 100]] * 3, "память": 60.0, "диск": [0, 0, 0], "сеть": [0, 0]})


@case("история")
def history(stand: Stand) -> None:
    import load_view
    fake = Machine(stand.root / "история")
    fresh(fake.proc, fake.sys)
    now = time.time()
    path = "/task-manager?part=history&period="
    for name, headers in (("без входа", {}), ("с поддельным входом", {"Cookie": "panel=x.y"})):
        code, _, body = stand.ask(path + "hour", {**JSON, **headers})
        judge(code == 401 and "точки" not in body, f"история {name}: {code}")
    judge(ask(stand, path + "hour")["точки"] == [], "история ещё не копилась — пусто, а не беда")
    ring(stand, [now - ago for ago in range(3500, -1, -10)])
    judge(not task_manager.MACHINE.shots, "экран закрыт: служба не меряет")
    body = ask(stand, path + "minute")
    judge(6 <= len(body["точки"]) <= 17 and body["точки"][-1]["процессор"] == 40.0, f"открыли — минута уже заполнена: точек {len(body['точки'])}")
    before = len(ask(stand, path + "hour")["точки"])
    judge(before >= 345, f"и час заполнен: {before}")
    ask(stand, MACHINE)
    later(task_manager.MACHINE, 60)                 # ушли на другую вкладку: свои точки службы забыты
    judge(ask(stand, MACHINE)["точки"] == [] and len(ask(stand, path + "hour")["точки"]) >= before - 1, "переключили и вернулись — история не с нуля")
    fresh(fake.proc, fake.sys)
    load_view.reset()
    judge(len(ask(stand, path + "hour")["точки"]) >= before - 1, "служба перезапущена — история на месте")
    ring(stand, [*(now - ago for ago in range(3000, 2000, -10)), *(now - ago for ago in range(1000, -1, -10))])
    body = ask(stand, path + "hour")
    steps = [b["в"] - a["в"] for a, b in zip(body["точки"], body["точки"][1:])]
    judge(max(steps) > body["разрыв_с"] > sorted(steps)[-2] and all(p["процессор"] for p in body["точки"]), f"машина стояла: разрыв {max(steps)} с, нулей нет")
    for period in ("day", "week"):
        body = ask(stand, path + period)
        judge(len(body["точки"]) > 1 and body["длина_с"] == {"day": 86400, "week": 604800}[period], f"{period}: точек {len(body['точки'])}")
    for period in ("", "year", "../../etc"):
        code, body = stand.data(path + period)
        judge(code == 404 and bool(body.get("нет данных")), f"отрезок {period!r}: {code}")
    code, _ = stand.data("/task-manager?server=second&part=history&period=hour")
    judge(code == 404, f"второго сервера нет — нет и его истории: {code}")
    write(stand.root / "harness.conf", stand.conf() + 'REMOTE_RUNNER="runner"\n')
    judge(ask(stand, "/task-manager?server=second&part=history&period=hour")["точки"] == [], "история второго сервера своя: чужие точки за неё не выданы")
    ring(stand, [now - ago for ago in range(300, -1, -5)], "load-history-second.bin")
    judge(len(ask(stand, "/task-manager?server=second&part=history&period=hour")["точки"]) >= 30, "второй сервер — то же кольцо, свой файл")
    stand.configure()
    (stand.panel / "load-history.bin").write_bytes(b"x" * 50)
    judge(ask(stand, path + "hour")["точки"] == [], "битый файл экран не роняет")


@case("тяжёлые")
def heavy(stand: Stand) -> None:
    import load_view
    load_view.reset()
    now = time.time()

    def line(ago: int, groups: list) -> str:
        stamp = datetime.fromtimestamp(now - ago).astimezone().isoformat(timespec="seconds")
        return json.dumps({"ts": stamp, "event": "process.sample", "data": {"окно_с": 60.0, "ядер": 2, "машина_cpu_с": 60.0, "остаток": {}, "группы": groups}}, ensure_ascii=False) + "\n"
    group = lambda ident, cpu, mb=100, **kw: {"id": ident, "cpu_с": cpu, "rss_мб": mb, "процессов": 1, **kw}  # noqa: E731
    journal = write(stand.logs / "process-load.jsonl", "".join(
        line(ago, [group("backup", 6), group("helpers", 12, агент="a"), group("helpers", 12, агент="b"), group(f"крон:{ADDRESS}", 1)] if ago > 600 else [group("backup", 60)])
        for ago in range(3000, 60, -60) if not 1500 < ago < 2100))
    path = "/task-manager?part=heavy&period="
    code, _, text = stand.ask(path + "hour", JSON)
    judge(code == 401 and "строки" not in text, f"без входа: {code}")
    body = ask(stand, path + "hour")
    first, second = body["строки"][:2]
    judge(first["процессор"] > second["процессор"] > body["строки"][2]["процессор"] and len(body["строки"]) == 3, f"самый тяжёлый сверху: {[(r['имя'], r['процессор']) for r in body['строки']]}")
    helpers = next(row for row in body["строки"] if row["память"] == 200 * 2**20)
    line_values = [p["процессор"] for p in helpers["точки"]]
    judge(max(line_values) == 20.0 and line_values[-1] == 0, f"помощники одной строкой; ушёл процесс — ноль: {line_values[:2]} … {line_values[-2:]}")
    steps = [b["в"] - a["в"] for a, b in zip(first["точки"], first["точки"][1:])]
    judge(max(steps) > body["разрыв_с"] > 60, f"журнал стоял — разрыв, а не ноль: {max(steps)} с")
    judge(ADDRESS not in str(body) and first["имя"] != "backup", f"имена словами и без адресов: {[r['имя'] for r in body['строки']]}")
    with open(journal, "a", encoding="utf-8") as handle:
        handle.write(line(1, [group("sentinel", 110)]) + '{"обрыв')
    load_view._journals["hour", False].asked = 0
    again = ask(stand, path + "hour")
    judge(len(again["строки"]) == 4 and again["строки"][1]["точки"][0] == body["строки"][1]["точки"][0], "дочитано новое, старое посчитано один раз")
    judge(stand.data("/task-manager?server=second&part=heavy&period=hour")[0] == 404, "второго сервера у копии нет — нет и его процессов")
    write(stand.root / "harness.conf", stand.conf() + 'REMOTE_RUNNER="runner"\n')
    other = "/task-manager?server=second&part=heavy&period="
    (stand.logs / "second-load.jsonl").unlink(missing_ok=True)
    judge(ask(stand, other + "hour")["строки"] == [], "процессы второго сервера — свои: здешние за них не выданы")
    write(stand.logs / "second-load.jsonl", line(120, [group("python3", 30), group(f"x {ADDRESS}", 3)]) + line(60, [group("python3", 30)]))
    load_view.reset()
    rows = ask(stand, other + "day")["строки"]
    judge([(row["имя"], row["процессор"]) for row in rows] == [("python3", 25.0), ("x (адрес)", 1.2)], f"тяжёлые второго сервера, адрес закрыт: {rows}")
    stand.configure()
    judge(len(ask(stand, path + "week")["строки"]) == 4 and stand.data(path + "minute")[0] == 404, "неделя есть, минуты у журнала нет")
    with open(journal, "a", encoding="utf-8") as handle:
        handle.write("\n" + line(0, [{"id": "sentinel", "cpu_с": 1}]))
    load_view._journals["hour", False].asked = 0
    code, body = stand.data(path + "hour")
    judge(code == 503 and bool(body.get("нет данных")), f"строка журнала другой формы — причина словами, служба цела: {code}")


@case("цена")
def cost(stand: Stand) -> None:
    fresh()
    for path in (PROCESSES, MACHINE):
        ask(stand, path)                          # первый раз читаются реестры имён: это не цена замера
    for shared in (task_manager.PROCESSES, task_manager.MACHINE):
        later(shared, 6)                          # процессы старше пяти секунд описаны окончательно
    count = sum(name.isdigit() for name in os.listdir("/proc"))
    for path, shared in ((PROCESSES, task_manager.PROCESSES), (MACHINE, task_manager.MACHINE)):
        turns, said = [], []
        for _ in range(15):
            later(shared, shared.period)
            started = time.process_time()
            said.append(stand.data(path)[1]["цена"])
            turns.append((time.process_time() - started) / shared.period * 100)
        # Судит лучший из проходов: на перегруженной машине тот же код набирает вдвое больше процессорного времени.
        judge(min(turns) < 2, f"{path} с запросом и ответом, % одного ядра: лучший {min(turns):.2f}, средний {statistics.median(turns):.2f}, худший {max(turns):.2f}; процессов {count}")
        judge(0 < said[-1] <= max(turns), f"цена замера названа на экране: {said[-1]} %")


@case("поля")
def fields_read(stand: Stand) -> None:
    fake = Machine(stand.root / "поля")
    live_card(stand)
    fresh(fake.proc, fake.sys)
    write(stand.root / "harness.conf", stand.conf() + 'REMOTE_RUNNER="runner"\n')
    seen = {}
    for name, path, shared in (("machine", MACHINE, task_manager.MACHINE), ("processes", PROCESSES, task_manager.PROCESSES)):
        ask(stand, path)
        later(shared, shared.period)
        fake.tick(1)
        body = ask(stand, path)
        seen[name] = field_paths(body)
        if os.environ.get("VIEW_DATA_SHOTS"):
            write(Path(os.environ["VIEW_DATA_SHOTS"]) / f"{name}.json", body)
        fake.tick(0)
    stand.configure()
    ring(stand, [time.time() - ago for ago in range(300, -1, -10)])
    seen["history"] = field_paths(history_body := ask(stand, "/task-manager?part=history&period=hour"))
    heavy(stand)
    seen["heavy"] = field_paths(heavy_body := ask(stand, "/task-manager?part=heavy&period=hour"))
    if os.environ.get("VIEW_DATA_SHOTS"):
        write(Path(os.environ["VIEW_DATA_SHOTS"]) / "history.json", history_body)
        write(Path(os.environ["VIEW_DATA_SHOTS"]) / "heavy.json", heavy_body)
    wanted = [line.split(maxsplit=1) for line in FIELDS.read_text(encoding="utf-8").splitlines() if line and not line.startswith("#")]
    judge({name for name, _ in wanted} == set(seen), f"вид читает поля обоих ответов: {len(wanted)}")
    lost = [f"{name} {path}" for name, path in wanted if path not in seen.get(name, ())]
    judge(not lost, f"каждое поле, которое читает вид, служба отдаёт: {lost[:12]}")


def main() -> int:
    chosen = [sys.argv[sys.argv.index("--случай") + 1]] if "--случай" in sys.argv else list(CASES)
    if set(chosen) - set(CASES):
        print(f"нет случая {chosen}; есть: {', '.join(CASES)}")
        return 2
    with tempfile.TemporaryDirectory() as tmp:
        stand = Stand(Path(tmp))
        stand.serve()
        for name in chosen:
            try:
                CASES[name](stand)
            except Exception as error:          # noqa: BLE001 — сбой случая виден строкой и остальных не роняет
                judge(False, f"случай «{name}» оборвался: {type(error).__name__}: {error}")
    print(f"ДИСПЕТЧЕР ЗАДАЧ: путей {base.total}, неудач {base.failures}")
    return 1 if base.failures else 0


if __name__ == "__main__":
    sys.exit(main())
