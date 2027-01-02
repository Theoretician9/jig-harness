#!/usr/bin/env python3
"""live-map.py — сборщик снимка живой карты процесса работы.

Зачем. Владелец видит в браузере, где в системе идут события, как ходят
данные между частями, где нагрузка и кто сейчас работает. Сборщик раз в
минуту (демон под кроном) пишет `$PANEL_STATE_DIR/live-map.json`; панель его
только отдаёт. Образец формата — scripts/fixtures/live-map/snapshot-v1.json.

Откуда что берётся (своих журналов событий и замеров сборщик не заводит; журнал
запусков live-map пишет events.run, и в ленту событий он не идёт):
- события — журналы из journals.yaml через events.iter_journal_events;
- объект и связь события — таблица harness/config/live-map.yaml;
- исполнители — общий судья живых living_helpers.py, название задачи — из dev-map.yaml.

Режимы: без доводов — демон; `--один-снимок [--отчёт]` — один снимок и выход;
`--selftest` — сверка таблицы объектов и связей с journals.yaml.
"""
import ast
import datetime as dt
import fcntl
import functools
import json
import math
import os
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Настоящий модуль architecture лежит в scripts/lib; пробе он подменяется дверью
# HARNESS_ARCHITECTURE, а не другим модулем.
sys.path.insert(0, str(HERE / "lib"))
import yaml  # noqa: E402
import config  # noqa: E402
import events  # noqa: E402
import owner_word  # noqa: E402
import accounts  # noqa: E402
import agent_processes  # noqa: E402
import launch_plan_lib  # noqa: E402
import agents_index  # noqa: E402
import living_helpers  # noqa: E402
from branch_flow_tab import FlowTab, write_atomic  # noqa: E402
import account_status  # noqa: E402
import account_usage  # noqa: E402
import load_history  # noqa: E402
import second_server_load  # noqa: E402

# Через CSafeLoader: mechanisms.yaml около 900 КБ, чистый Python разбирает его
# секундами, а старт обязан уложиться в три.
LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
CONF = HERE.parent / "harness" / "config"
MAX_AGENT_LINES = 3
NO_TASK = ("", "-")               # запуск без карточки: в журнале пусто или «-»
MAX_TITLE = 34                   # название задачи в сводке исполнителей
FIRST_READ_TAIL = 256 * 1024     # первый запуск читает только хвост журнала
DAY_BACK_BYTES = 4 * 1024 * 1024  # хвост журнала, из которого берутся сутки при старте
MAX_SNAPSHOT_BYTES = 65536
MAX_EVENTS = 200
MAX_SHIFT_STARTS = 20            # сессий с хранимым началом: старые вытесняются
MAX_SHIFT_ROWS = 300             # строк rotation в состоянии: сессия держится сутки
TOKEN_JOURNAL = re.compile(r"tokens-\d{4}-\d{2}")
OWN_JOURNAL = "live-map"
STATE_NAME = "live-map-state"
HOUR = dt.timedelta(minutes=60)
MINUTE = "%Y-%m-%dT%H:%M"      # ключ минутной корзины счётчиков за час
EVOLUTION_NET_FILE = "evolution-net.json"
# Тот же множитель, что DEFAULT_MULT в harness/demons/heartbeat-watch.sh: сторож молчит, когда метка старше двух периодов.
HEARTBEAT_MULT = 2
# Машина жёлтая выше этой доли ядер; Топливо — с этой доли лимита подписки (в процентах).
MACHINE_BUSY = 0.7
FUEL_WARN = 80
LIMIT_WINDOWS = {"five_hour": "5 ч", "seven_day": "7 дн"}
FINDING_PATH = re.compile(r"находки/(?P<copy>[^/]+)/(?P<date>\d{4}-\d{2}-\d{2})-")


# Тело сборщика — части lib/live_map_<имя>.py. Они исполняются здесь, в пространстве имён этого модуля:
# подмена функции сборщика в пробе видна каждой части.
PARTS = ("table", "journals", "words", "objects", "work", "day", "collector")
PART_FILES = tuple(Path(__file__).resolve().parent / "lib" / f"live_map_{part}.py" for part in PARTS)
for _part in PART_FILES:
    try:
        _text = _part.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ImportError(f"live-map.py: нет части {_part}: раскладка не закончена, повтори позже") from None
    exec(compile(_text, str(_part), "exec"), globals())
del _part, _text


# --- демон --------------------------------------------------------------------

def viewer_mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return 0


def life_end(start):
    """Демон живёт до 58-й секунды минуты: крон запустит следующего."""
    limit = os.environ.get("LIVE_MAP_DEADLINE_S")
    return start + int(limit) if limit else start - (start % 60) + 58


def publish_accounts():
    """Сводка аккаунтов для коннектора виджета (harness/panel/mcp_connector.py) — раз в жизнь
    демона, то есть раз в минуту: панель каталог аккаунтов не читает, пишет агент."""
    try:
        path = account_status.publish()
        account_usage.start_if_due(json.loads(Path(path).read_text(encoding="utf-8")))
    except Exception as err:  # noqa: BLE001 — сводка аккаунтов не роняет живую карту
        events.emit("scripts/live-map.py", "account-status.publish", "error", journal=OWN_JOURNAL,
                    data={"ошибка": f"{type(err).__name__}: {err}"[:300]})


def panel_dir():
    return Path(config.конфиг()["PANEL_STATE_DIR"])


class History:
    """История нагрузки для диспетчера задач: идёт всегда, смотрят на карту или нет."""

    def __init__(self):
        self.ring, self.due = None, 0.0

    def turn(self):
        """Из оборота карты. Сбой записи карту не роняет: следующая попытка — в свой срок."""
        if time.monotonic() < self.due:
            return
        self.due = time.monotonic() + load_history.EVERY_S
        try:
            self.ring = self.ring or load_history.Ring(panel_dir() / load_history.FILE, past=lambda now: load_history.past_cpu(events.log_dir(), now))
            self.ring.add(load_history.take())
        except Exception as err:  # noqa: BLE001 — история не роняет живую карту
            self.ring = None
            events.emit("scripts/live-map.py", "live-map.history", "error", journal=OWN_JOURNAL,
                        data={"ошибка": f"{type(err).__name__}: {err}"[:300]})


def daemon():
    lock = open(own_state_dir() / "live-map.lock", "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return 0       # живой сборщик уже есть
    publish_accounts()
    end = life_end(time.time())
    collector = Collector()
    viewer = panel_dir() / "live-map.viewer"
    idle, fast, hold = setting("LIVE_MAP_IDLE_S", 60), setting("LIVE_MAP_PERIOD_S", 5), setting("LIVE_MAP_VIEWER_S", 120)
    mode, last, history = idle, 0, History()
    while time.time() < end:
        history.turn()
        watching = time.time() - viewer_mtime(viewer) <= hold
        due = time.time() - last >= mode
        # Будильник: зритель пришёл при медленном режиме — снимок сразу, не через минуту.
        alarm = watching and mode == idle and viewer_mtime(viewer) > last
        if due or alarm:
            mode = fast if watching else idle
            collector.snap(mode)
            last = time.time()
        second_server_load.start_if_due()
        agents_index.turn(collector.launches, mode)
        time.sleep(0.2)
    if collector.flow:
        collector.flow.start_writer()
    return 0


def selftest():
    doc = load_table(edges_path())
    claims = object_claims(doc, events.load_registry().get("journals") or {})
    for claim in claims:
        print("претензия:", claim)
    print(f"объектов {len(doc.get('объекты') or [])}, связей {len(doc.get('связи') or [])}")
    return 1 if claims else 0


def main(argv):
    if "--selftest" in argv:
        return selftest()
    if "--один-снимок" in argv:
        Collector().snap(setting("LIVE_MAP_IDLE_S", 60), "--отчёт" in argv)
        return 0
    return events.run("scripts/live-map.py", daemon, journal="live-map", name="live-map", heartbeat="live-map")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
