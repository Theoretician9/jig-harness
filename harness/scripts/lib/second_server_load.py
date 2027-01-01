#!/usr/bin/env python3
"""Замер второго сервера для диспетчера задач панели: файл, который панель только читает.

Панель на второй сервер не ходит и права такого не имеет. Замер — команда «нагрузка» входа второго сервера, той же дверью и
тем же ключом, что прогоны (scripts/remote-run.py). Запускает сборщик живая карта, постоянной службы нет:
- экран открыт (панель обновляет отметку VIEWER) — раз в PERIOD_S по держимому соединению прогонов, пока отметка не старше VIEWER_S;
- экран закрыт — один вопрос в MINUTE_S своим коротким соединением, чтобы история копилась. Нет ответа — пауза PAUSE_S.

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
import events  # noqa: E402
import load_history  # noqa: E402
from branch_flow_tab import write_atomic  # noqa: E402

FILE, VIEWER, LOCK = "second-server-load.json", "second-server-load.viewer", "second-server-load.lock"
STATE = "second-server-load.state.json"      # в каталоге состояния живой карты: панель туда не пишет
SRC = "scripts/lib/second_server_load.py"
PERIOD_S = 5
VIEWER_S = 15
MINUTE_S = 60
PAUSE_S = 300               # второй сервер молчит: очередь попыток мешала бы прогонам и ему самому
GAP_S = 180                 # минутный замер опаздывает на перезапуск карты; дольше — разрыв
HEAVY = 10
TICK = 100                  # тиков в секунде у Linux на всех наших машинах
LOOK_S = 5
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

_next_start = _next_look = 0.0
now, pause = time.time, time.sleep


def panel_dir() -> Path:
    return Path(config.конфиг()["PANEL_STATE_DIR"])


def state_dir() -> Path:
    return Path(os.environ.get("LIVE_MAP_STATE_DIR") or Path(events.log_dir()) / "live-map-state")


def load_state() -> dict:
    """{"далее": когда спрашивать без зрителя, "опора": процессы, от которых считается строка журнала}."""
    try:
        state = json.loads((state_dir() / STATE).read_text(encoding="utf-8"))
        return state if isinstance(state, dict) and isinstance(state.get("далее", 0), (int, float)) else {}
    except (OSError, ValueError):
        return {}


def has_second() -> bool:
    return bool(config.из_файла(config.путь_harness_conf()).get("REMOTE_RUNNER"))


def due() -> bool:
    wait = load_state().get("далее", 0) - now()
    return not 0 < wait <= PAUSE_S and has_second()      # срок дальше самой долгой паузы — часы перевели назад


def remote():
    """Клиент второго сервера: одна дверь на машину, своей здесь не заводим."""
    spec = importlib.util.spec_from_file_location("remote_run", LIB.parent / "remote-run.py")
    module = sys.modules[spec.name] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def watched() -> bool:
    try:
        return abs(now() - (panel_dir() / VIEWER).stat().st_mtime) <= VIEWER_S      # и отметка из будущего — не зритель
    except OSError:
        return False


def start() -> None:
    subprocess.Popen([sys.executable, str(LIB / "second_server_load.py")], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def start_if_due() -> None:
    """Из оборота живой карты: замер ждёт сеть, карта его не ждёт. Зритель виден сразу, минутный срок сверяется реже."""
    global _next_start, _next_look
    tick = time.monotonic()
    if tick < _next_start:
        return
    if not watched():
        if tick < _next_look:
            return
        _next_look = tick + LOOK_S
        if not due():
            return
    _next_start = tick + RESTART_S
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


def own_connection(argv: list) -> list:
    """Короткое соединение только на этот вопрос: держимое — прогонов, и вопрос раз в минуту не дал бы ему закрыться никогда.
    ssh берёт первое значение каждого ключа, поэтому свои стоят раньше."""
    return [argv[0], "-o", "ControlPath=none", "-o", "ControlMaster=no", *argv[1:]]


def measure(client, door, viewed: bool) -> tuple:
    """(замер, беда): ровно одно из двух."""
    argv = client.ssh_argv(door, "нагрузка")
    code, data = answer(argv if viewed else own_connection(argv))
    if len(data) > ANSWER_BYTES:
        return None, ODD_ANSWER
    if code == 2:
        return None, OLD_ENTRY
    if code:
        return None, NO_LINK
    shot = trusted(data)
    return ({**shot, "в": now()}, None) if shot else (None, ODD_ANSWER)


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
    """Тот же замер — в кольцо истории второго сервера. Связи не было — там разрыв. Сбой истории экран не гасит."""
    try:
        sample = load_history.sample(shot["файлы"].__getitem__, set(shot["диски"]), set(shot["сети"]), shot["в"])
        load_history.Ring(panel_dir() / load_history.SECOND_FILE, gap=GAP_S).add(sample)
    except (OSError, ValueError, LookupError, ArithmeticError) as error:
        print(f"история второго сервера не записана: {type(error).__name__}", file=sys.stderr)


def keep_heavy(shot: dict, base: dict | None) -> dict:
    """Самые тяжёлые процессы за минуту — в журнал того же вида, что process-load.jsonl; ответ — опора следующей строки."""
    rows = [row for row in shot["процессы"] if 2 not in row[:2]]      # потоки ядра
    fresh = {"в": shot["в"], "процессы": {str(pid): [start, ticks] for pid, _, start, _, ticks, _ in rows}}
    try:
        seconds, known = shot["в"] - base["в"], base["процессы"]
        if 0 < seconds < MINUTE_S * 0.9:
            return base
        if not 0 < seconds <= GAP_S:
            return fresh
        cores, groups = shot["файлы"]["stat"].count("\ncpu"), {}
        for pid, _, start, name, ticks, memory in rows:
            old = known.get(str(pid), [None, 0])
            group = groups.setdefault(name or "без имени", [0.0, 0, 0])
            group[0] += max(0, ticks - (old[1] if old[0] == start else 0)) / TICK
            group[1] += memory
            group[2] += 1
    except (LookupError, TypeError, ValueError):
        return fresh                                # первой опоры нет или она битая
    top = sorted(groups.items(), key=lambda item: (-item[1][0], -item[1][1]))[:HEAVY]
    events.emit(SRC, "process.sample", "ok", journal="second-load", task="-", data={
        "окно_с": round(seconds, 1), "ядер": cores, "остаток": {},
        "группы": [{"id": name, "cpu_с": round(min(spent, seconds * cores), 3), "rss_мб": round(memory / 2**20, 1), "процессов": count}
                   for name, (spent, memory, count) in top]})
    return fresh


def collect(client, door) -> None:
    """Один замер, а пока смотрят — и дальше раз в PERIOD_S."""
    path, state = panel_dir() / FILE, load_state()
    shots = collections.deque(earlier(path), maxlen=KEEP)
    while True:
        begun, viewed = time.monotonic(), watched()
        shot, trouble = measure(client, door, viewed)
        state["далее"] = now() + (MINUTE_S if shot else PAUSE_S)
        if shot:
            shots.append(shot)
            keep_history(shot)
            state["опора"] = keep_heavy(shot, state.get("опора"))
            for old in list(shots)[:-2]:
                old.pop("процессы", None)          # списку процессов нужны два замера, остальные — графикам
        write_atomic(path, json.dumps({"v": 1, "беда": trouble, "замеры": list(shots)}, ensure_ascii=False), 0o640)
        write_atomic(state_dir() / STATE, json.dumps(state, ensure_ascii=False), 0o600)
        if not viewed:
            return
        pause(max(0, PERIOD_S - (time.monotonic() - begun)))
        if not watched():
            return


def main() -> int:
    if not watched() and not due():
        return 0
    lock = os.open(panel_dir() / LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Срок — до вопроса: закрытая дверь и сбой записи иначе повторялись бы каждые RESTART_S.
        write_atomic(state_dir() / STATE, json.dumps({**load_state(), "далее": now() + PAUSE_S}, ensure_ascii=False), 0o600)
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
