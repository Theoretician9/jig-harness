#!/usr/bin/env python3
"""Замер второго сервера для диспетчера задач панели: файл, который панель только читает.

Панель на второй сервер не ходит и права такого не имеет. Открытый экран обновляет отметку VIEWER в каталоге панели;
живая карта видит её и запускает этот сборщик, а он раз в PERIOD_S спрашивает вход второго сервера командой «нагрузка» —
той же дверью, тем же ключом и по тому же держимому соединению, что прогоны (scripts/remote-run.py). Отметка старше
VIEWER_S — сборщик выходит: постоянной службы нет.

Ответ второго сервера — чужие данные: читается не дальше ANSWER_BYTES, дальше едут только известные поля, числа не длиннее
счётчика ядра и печатные знаки (trusted). Каталог панели пишет и её служба: свой прошлый файл сборщик читает, лишь если он свой.
"""
import collections
import fcntl
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

LIB = Path(__file__).resolve().parent
sys.path.insert(0, str(LIB))
import config  # noqa: E402
import load_history  # noqa: E402
from branch_flow_tab import write_atomic  # noqa: E402

FILE, VIEWER, LOCK = "second-server-load.json", "second-server-load.viewer", "second-server-load.lock"
PERIOD_S = 5
VIEWER_S = 15
KEEP = 13                   # минута
ANSWER_S = 10
ANSWER_BYTES = 512 * 1024   # столько же разрешает себе вход второго сервера
FORMS = {"stat": r"cpu .*", "meminfo": r".*", "diskstats": r".*", "net/dev": r".*", "loadavg": r"[\d./ ]+\n?", "uptime": r"[\d. ]+\n?", "cpuinfo": r".*"}
LONG_NUMBER = re.compile(r"\d{21}")          # счётчик ядра — 64 бита, это не больше двадцати цифр
MAX_CORES = 1024
NAME_LIMIT = 64
RESTART_S = 10              # сборщик ещё не взял замок, а карта уже оборачивается: пять раз в секунду его не запускать
NO_LINK = "Связи со вторым сервером нет"
OLD_ENTRY = "Вход второго сервера ещё не обновлён: нужна кнопка «обновление-runner»"
ODD_ANSWER = "Ответ второго сервера непонятен"

_next_start = 0.0


def panel_dir() -> Path:
    return Path(config.конфиг()["PANEL_STATE_DIR"])


def remote():
    """Клиент второго сервера: одна дверь на машину, своей здесь не заводим."""
    spec = importlib.util.spec_from_file_location("remote_run", LIB.parent / "remote-run.py")
    module = sys.modules[spec.name] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def watched() -> bool:
    try:
        return abs(time.time() - (panel_dir() / VIEWER).stat().st_mtime) <= VIEWER_S      # и отметка из будущего — не зритель
    except OSError:
        return False


def start() -> None:
    subprocess.Popen([sys.executable, str(LIB / "second_server_load.py")], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def start_if_watched() -> None:
    """Из оборота живой карты: замер ждёт сеть, карта его не ждёт."""
    global _next_start
    if time.monotonic() >= _next_start and watched():
        _next_start = time.monotonic() + RESTART_S
        start()


def answer(argv: list) -> tuple:
    """(код, байты) — не дольше ANSWER_S и не больше потолка с одним байтом сверху: по нему виден перебор."""
    process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    watchdog = threading.Timer(ANSWER_S, process.kill)
    watchdog.start()
    try:
        data = process.stdout.read(ANSWER_BYTES + 1)
        if len(data) > ANSWER_BYTES:
            process.kill()
        return process.wait(), data
    finally:
        watchdog.cancel()
        process.stdout.close()


def tidy(text: str, limit: int = ANSWER_BYTES) -> str:
    return "".join(sign if sign.isprintable() or sign in "\n\t" else "?" for sign in text[:limit])


def counter(value) -> int:
    if type(value) is not int or not 0 <= value < 2 ** 64:
        raise ValueError("не счётчик")
    return value


def trusted(data: bytes) -> dict | None:
    """Замер из известных полей или None. Второй сервер могли взломать: его ответ не должен стать на экране ничем, кроме цифр."""
    try:
        raw = json.loads(data)
        files = {name: tidy(raw["файлы"][name]) for name in FORMS}
        if not all(re.fullmatch(form, files[name], re.S) for name, form in FORMS.items()) or any(map(LONG_NUMBER.search, files.values())):
            return None
        if not 1 <= files["stat"].count("\ncpu") <= MAX_CORES:
            return None
        total, used = map(counter, raw["место"])
        rows = [[*map(counter, (pid, parent, start)), tidy(name, NAME_LIMIT), counter(ticks), counter(memory)]
                for pid, parent, start, name, ticks, memory in raw["процессы"]]
        return {"файлы": files, "диски": [tidy(name, NAME_LIMIT) for name in raw["диски"]],
                "сети": [tidy(name, NAME_LIMIT) for name in raw["сети"]], "место": [total, used], "процессы": rows}
    except (ValueError, LookupError, TypeError, AttributeError, RecursionError):
        return None


def measure(client, door) -> tuple:
    """(замер, беда): ровно одно из двух."""
    code, data = answer(client.ssh_argv(door, "нагрузка"))
    if len(data) > ANSWER_BYTES:
        return None, ODD_ANSWER
    if code == 2:
        return None, OLD_ENTRY
    if code:
        return None, NO_LINK
    shot = trusted(data)
    return ({**shot, "в": time.time()}, None) if shot else (None, ODD_ANSWER)


def earlier(path: Path) -> list:
    """Замеры прошлого захода: по ним экран назовёт время последнего."""
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return []
    with os.fdopen(handle, "rb") as file:
        info = os.fstat(handle)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            return []                               # ссылку, трубу или свой файл могла положить служба панели
        try:
            return json.loads(file.read())["замеры"]
        except (ValueError, KeyError, TypeError):
            return []


def keep_history(shot: dict) -> None:
    """Тот же замер — в кольцо истории второго сервера. Зрителя не было — там разрыв. Сбой истории экран не гасит."""
    try:
        sample = load_history.sample(shot["файлы"].__getitem__, set(shot["диски"]), set(shot["сети"]), shot["в"])
        load_history.Ring(panel_dir() / load_history.SECOND_FILE).add(sample)
    except (OSError, ValueError, LookupError, ArithmeticError) as error:
        print(f"история второго сервера не записана: {type(error).__name__}", file=sys.stderr)


def collect(client, door) -> None:
    path = panel_dir() / FILE
    shots = collections.deque(earlier(path), maxlen=KEEP)
    while watched():
        begun = time.monotonic()
        shot, trouble = measure(client, door)
        if shot:
            shots.append(shot)
            keep_history(shot)
            for old in list(shots)[:-2]:
                old.pop("процессы", None)          # списку процессов нужны два замера, остальные — графикам
        write_atomic(path, json.dumps({"v": 1, "беда": trouble, "замеры": list(shots)}, ensure_ascii=False), 0o640)
        time.sleep(max(0, PERIOD_S - (time.monotonic() - begun)))


def main() -> int:
    if not watched():
        return 0
    lock = os.open(panel_dir() / LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        client = remote()
        if door := client.door():
            collect(client, door)
    except BlockingIOError:
        pass                                        # живой сборщик уже есть
    finally:
        os.close(lock)
    return 0


if __name__ == "__main__":
    sys.exit(main())
