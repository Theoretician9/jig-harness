#!/usr/bin/env python3
"""Дверь ssh: новое соединение с машиной, названной в настройках, судится в одном месте.

ssh зовёт дверь сам — строкой ProxyCommand из ~/.ssh/harness-door.conf — и ровно тогда, когда открывает новое
соединение. Дверь судит, соединяется и отдаёт ssh готовый сокет (ProxyUseFdpass), посредником не остаётся.

    ssh-door.py --поставить | --снять | --проверить   [--корень <каталог>] [--каталог-ssh <каталог>]
                                                      [--ждать <с>] [--окно <с>]
    ssh-door.py --жива                                условие exec в блоке: ответ «alive» — дверь исполнима
    ssh-door.py --машина <имя> <адрес> <порт>         зов из ssh

Что судится. Машина из SSH_VIA_API_HOSTS: команда агента (метка CLAUDECODE) без причины в SSH_DIRECT_WHY — отказ до
выхода в сеть. Любая названная машина: сверх SSH_PER_HOST_PER_MIN соединений за окно агент ждёт место, потом отказ.
Человек, служба и cron только считаются: иначе в шквал помощников владелец не вошёл бы именно в аварию.

Дверь — порядок, а не защита, и сломанной вход не запирает: беда суда, сбой счёта и зависание кончаются соединением, а
неисполнимую дверь ssh обходит по условию exec. Отказов два: нет причины и нет места.

Настройки читаются из корня машины, а не из окружения: сеанс со стендовыми HARNESS_* не должен ни снять живую дверь,
ни поднять себе предел.
Код: 0 — сделано или соединено; 1 — поставлено не всё, проверка нашла беду; 2 — отказ, живое не тронуто; 255 — вход
отказан или машина не отвечает.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import select
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import config  # noqa: E402
import events  # noqa: E402
import ssh_door_setup  # noqa: E402

AGENT_MARK = "CLAUDECODE"
WHY_KEY = "SSH_DIRECT_WHY"
WHY = re.compile(r"(авария|выкат|установка):\s*(\S.{6,}\S)", re.DOTALL)
URGENT_WORD = "авария"
URGENT_PER_WINDOW = 5
PER_MINUTE = 30
WAIT_S, WINDOW_S = 60.0, 60.0
LOCK_WAIT_S = 2.0
# Срок одного шага суда; ожидание места его продлевает. Дольше — дверь зависла, и ssh соединяется без суда.
JUDGE_S = 5.0
JOURNAL_S = 3.0
CONNECT_S = 10.0
# Места харнеса, которые окружение вправе подменить читателям конфига, а двери — нет.
FOREIGN_ENV = ("HARNESS_INSTALL_CONF", "HARNESS_CONF", "HARNESS_LOG_DIR", "HARNESS_EVENTS_STATE",
               "LOG_DIR", "STATE_DIR", "PANEL_STATE_DIR", "PROJECT_DIR", "EVENTS_GROUP")


class Refused(Exception):
    """Отказ двери: текст — для зовущего."""


class Gone(Exception):
    """ssh, который звал дверь, уже завершился."""


class CountBroken(Exception):
    """Счёт соединений не ведётся: пропускаем и пишем в журнал."""


class Hung(BaseException):
    """Срок вышел. Не Exception: чужой `except Exception` внутри писателя журнала не вправе его проглотить."""


def rearm(seconds: float) -> None:
    signal.setitimer(signal.ITIMER_REAL, seconds)


@contextlib.contextmanager
def deadline(seconds: float):
    def expired(*_):
        raise Hung("срок вышел")
    signal.signal(signal.SIGALRM, expired)
    rearm(seconds)
    try:
        yield
    finally:
        rearm(0)


def warn(text: str) -> None:
    """Прямо в fd 2: stdout двери — сокет ssh, а закрытый stderr не повод отказать во входе."""
    with contextlib.suppress(OSError):
        os.write(2, f"ssh-дверь: {text}\n".encode("utf-8", "replace"))


def use_root(root: Path) -> None:
    for name in FOREIGN_ENV:
        os.environ.pop(name, None)
    os.environ["HARNESS_HOME"] = str(root)


def write_notes(machine: str, notes: list) -> None:
    """Журнал пишется после суда: его беда не меняет приговора."""
    for event, outcome, why in notes:
        try:
            with deadline(JOURNAL_S):
                # Задача — только названная зовущим: поиск её по карте читает карту целиком, а ssh ждёт.
                events.emit("scripts/ssh-door.py", event, outcome, journal="ssh-direct",
                            task=os.environ.get("HARNESS_TASK") or "-",
                            data={"машина": machine, "причина": why})
        except (Exception, Hung) as trouble:  # noqa: BLE001
            warn(f"журнал ssh-direct не записан: {trouble}")


# ───────────────────────── счёт ─────────────────────────

def state_folder() -> Path:
    folder = Path(config.agent_state_path("ssh-door"))
    if folder.parent == Path(config.agent_state_dir()):
        config.make_agent_state_dir()
    folder.mkdir(mode=0o700, exist_ok=True)
    return folder


@contextlib.contextmanager
def locked(path: Path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    with open(fd, "r+", encoding="utf-8") as opened:
        until = time.monotonic() + LOCK_WAIT_S
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > until:
                    raise CountBroken(f"замок {path.name} занят дольше {LOCK_WAIT_S:g} с") from None
                time.sleep(0.05)
        yield opened


def read_slots(opened, window: float) -> list:
    """[[время, авария], …] за окно. Отметка из будущего — часы перевели — места не держит."""
    now = time.time()
    try:
        return [[float(at), int(urgent)] for at, urgent in json.loads(opened.read() or "[]")
                if now - window < float(at) <= now]
    except (ValueError, TypeError) as trouble:
        raise CountBroken(f"файл счёта битый: {trouble}") from trouble


def write_slots(opened, slots: list) -> None:
    opened.seek(0)
    opened.truncate()
    opened.write(json.dumps(slots))


def take_slot(path: Path, limit: int, window: float, *, free: bool, urgent: bool) -> float:
    """Занять место → 0; мест нет → через сколько секунд освободится ближайшее. free — ждать не обязан."""
    with locked(path) as opened:
        now = time.time()
        try:
            slots = read_slots(opened, window)
        except CountBroken:
            write_slots(opened, [[now, int(urgent)]])   # иначе битый файл отключил бы предел навсегда
            raise
        free = free or (urgent and sum(mark for _, mark in slots) < URGENT_PER_WINDOW)
        if not free and len(slots) >= limit:
            return max(slots[-limit][0] + window - now, 0.05)
        if caller_gone(0):
            raise Gone
        write_slots(opened, [*slots, [now, int(urgent)]])
        return 0.0


def caller_gone(seconds: float) -> bool:
    """Ждать до seconds; True — ssh закрыл свой конец сокета, то есть завершился."""
    poller = select.poll()
    poller.register(1, 0)   # POLLHUP и POLLERR приходят и без запроса
    return any(happened & (select.POLLHUP | select.POLLERR) for _, happened in poller.poll(int(seconds * 1000)))


def wait_for_slot(machine: str, limit: int, args, *, free: bool, urgent: bool) -> None:
    path = state_folder() / f"{machine}.json"
    until, told = time.monotonic() + args.wait, False
    while pause := take_slot(path, limit, args.window, free=free, urgent=urgent):
        left = until - time.monotonic()
        if left <= 0:
            raise Refused(f"{machine}: места не нашлось за {args.wait:g} с, предел — {limit} соединений за "
                          f"{args.window:g} с. Собери шаги в одну команду: ssh {machine} 'шаг1 && шаг2'")
        if not told:
            warn(f"{machine}: уже {limit} соединений за {args.window:g} с, это предел; жду место до {args.wait:g} с")
            told = True
        if caller_gone(min(pause, left, 1.0)):
            raise Gone
        rearm(JUDGE_S)


# ───────────────────────── суд и соединение ─────────────────────────

def refusal_text(machine: str, hint: str) -> str:
    way = f"зови его: {hint}" if hint else "как его звать — в правилах проекта"
    return (f"{machine}: у машины есть служебный API, прямой ssh из команды агента закрыт; {way}. Нужен именно ssh — "
            f"назови причину: {WHY_KEY}='авария|выкат|установка: <не короче 8 знаков>' ssh {machine} …")


def judge(machine: str, args, notes: list) -> None:
    """Вернулась — вход открыт, Refused — отказ. Строки журнала — в notes: (событие, исход, причина)."""
    values = config.из_файла(config.путь_harness_conf())
    agent = AGENT_MARK in os.environ
    given = WHY.fullmatch(os.environb.get(WHY_KEY.encode(), b"").decode("utf-8", "replace").strip())
    if agent and not given and machine in values.get("SSH_VIA_API_HOSTS", "").lower().split():
        notes.append(("ssh.api", "refused", ""))
        raise Refused(refusal_text(machine, values.get("SSH_VIA_API_HINT", "")))
    asked = values.get("SSH_PER_HOST_PER_MIN", "")
    limit = int(asked) if asked.isdecimal() and int(asked) > 0 else PER_MINUTE
    try:
        wait_for_slot(machine, limit, args, free=not agent, urgent=bool(agent and given and given[1] == URGENT_WORD))
    except Refused:
        notes.append(("ssh.limit", "refused", given[0] if given else ""))
        raise
    except (CountBroken, OSError) as trouble:
        notes.append(("ssh.count", "error", str(trouble)))
    if agent and given:
        notes.append(("ssh.direct", "ok", given[0]))


def connect(address: str, port: str) -> socket.socket:
    """Адреса по очереди: молчащий первый оставляет срок остальным."""
    found = socket.getaddrinfo(address, port, type=socket.SOCK_STREAM)
    until = time.monotonic() + CONNECT_S - 1
    trouble = OSError("адресов нет")
    for index, (family, kind, proto, _, target) in enumerate(found):
        opened = socket.socket(family, kind, proto)
        opened.settimeout(max((until - time.monotonic()) / (len(found) - index), 0.1))
        try:
            opened.connect(target)
        except OSError as failure:
            opened.close()
            trouble = failure
            continue
        opened.settimeout(None)
        opened.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        return opened
    raise trouble


def pass_through(machine: str, address: str, port: str, args) -> int:
    notes: list = []
    refusal = ""
    try:
        with deadline(JUDGE_S):
            judge(machine, args, notes)
    except Refused as refused:
        refusal = str(refused)
    except (Gone, KeyboardInterrupt):
        return 255
    except BaseException as trouble:  # noqa: BLE001 — главное свойство двери: её беда вход не запирает
        warn(f"суд не состоялся ({type(trouble).__name__}: {trouble}), соединяю без него")
        notes.append(("ssh.door", "error", f"{type(trouble).__name__}: {trouble}"))
    if refusal:
        warn(refusal)
    write_notes(machine, notes)
    if refusal or caller_gone(0):
        return 255
    try:
        with deadline(CONNECT_S), connect(address, port) as opened, socket.socket(fileno=os.dup(1)) as caller:
            socket.send_fds(caller, [b"\0"], [opened.fileno()])
    except (OSError, Hung) as trouble:
        warn(f"{machine} ({address}:{port}) не отвечает: {trouble}")
        return 255
    return 0


def set_up(args) -> int:
    folder = args.folder or ssh_door_setup.live_folder()
    if args.action != "проверить" and ssh_door_setup.nothing_to_do(folder):
        return 0
    try:
        with locked(state_folder() / "setup.lock"):
            return ssh_door_setup.run(args, Path(__file__).resolve(), folder)
    except (ssh_door_setup.Refusal, CountBroken, OSError, subprocess.SubprocessError) as trouble:
        print(f"ssh-дверь: отказ, настройки ssh не тронуты: {trouble}", file=sys.stderr)
        return 2


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="дверь ssh")
    what = parser.add_mutually_exclusive_group(required=True)
    for action in ("поставить", "снять", "проверить", "жива"):
        what.add_argument(f"--{action}", dest="action", action="store_const", const=action)
    what.add_argument("--машина", dest="machine")
    parser.add_argument("target", nargs="*")
    parser.add_argument("--корень", dest="root", type=Path)
    parser.add_argument("--каталог-ssh", dest="folder", type=Path)
    parser.add_argument("--ждать", dest="wait", type=float, default=WAIT_S)
    parser.add_argument("--окно", dest="window", type=float, default=WINDOW_S)
    args = parser.parse_args(argv)
    if args.action == "жива":
        print(ssh_door_setup.ALIVE)
        return 0
    use_root(args.root or Path(config.корень_машины()))
    if args.machine:
        return pass_through(args.machine, *args.target, args)
    args.pace = [f"{key} {value:g}" for key, value, usual in
                 (("--ждать", args.wait, WAIT_S), ("--окно", args.window, WINDOW_S)) if value != usual]
    return set_up(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
