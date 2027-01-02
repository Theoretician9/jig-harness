#!/usr/bin/env python3
"""Судья режима скорости: сколько задач карты вести одновременно (hr.speed-modes, Ч2).

Режим харнеса (HARNESS_MODE) задаёт ступень-потолок (потолок_по_режиму), судья каждые
2 минуты считает ЭФФЕКТИВНЫЙ: эту ступень, опущенную действующими блокерами (пауза, лимит, выкат,
ротация, мощность, авария, диск, мало задач, файлы). Блокер с «действует: нет» в данных
считается и пишется («не_действуют»), но потолок не режет.
Сторож и launch-plan читают итог, а не пересчитывают: судья один.

    speed_mode.py --замер                       один проход: замер, решение, запись состояния
    speed_mode.py --показать [--коротко]        печать из состояния, без пересчёта
    speed_mode.py --журнал [--за Nч]            лента событий (только чтение, состояние не нужно)
    speed_mode.py --сторожу --последний-пинок N [--предложено "id …"] [--последнее-лишнее M]
                                                одна строка для сторожа (только чтение)
    speed_mode.py --заблокированы "id …"        какие из названных карточек ждут (blocked), через пробел
    speed_mode.py --не-беру "причина" --до <ЧЧ:ММ | ISO 8601>
                                                ответ смены: до срока (не дольше суток, подряд — вместе) сторож новых не просит
    speed_mode.py --выбран <панель|бот|чат|руки> mode.selected (смена режима харнеса), выбор_ts, полный проход
    общий флаг   --на <ISO 8601 с поясом>       подменные часы (пробы)

Коды: 0 — готово; 1 — ошибка данных или аргументов; 2 — замер упал, либо состояния
нет / оно битое / старше 10 минут («судья скорости не отвечает»).
Публичные функции для импорта: in_work, ceiling_alive, effective.

Двери стенда: SPEED_MODE_DATA, SPEED_WORK_PLAN (work-plan.yaml с план_работ), SPEED_PROC_DIR, SPEED_AFFINITY (число доступных ядер), SPEED_DISK_PCT (занято диска, %), WORK_QUEUE_BIN,
HARNESS_PANEL_STATE, HARNESS_DEVMAP, HARNESS_LOG_DIR, CLAUDE_PROJECTS_DIR, SPEED_TG_SEND
(скрипт отправки владельцу; стенд без него не шлёт), SPEED_MSG_WINDOW_MIN (окно сообщений).
"""
from __future__ import annotations

import datetime as dt
import fcntl
import functools
import hashlib
import importlib.util
import json
import math
import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import yaml


def _find_root() -> Path:
    # Верно в обеих раскладках (проект и пакет) и для копии судьи под мутацией в дереве-копии.
    for folder in Path(__file__).resolve().parents:
        if (folder / "scripts" / "lib" / "config.py").is_file():
            return folder
    raise RuntimeError("не найден scripts/lib/config.py — корень установки неизвестен")


ROOT = _find_root()
sys.path.insert(0, str(ROOT / "scripts" / "lib"))
import config  # noqa: E402
import events  # noqa: E402
import launch_plan_lib  # noqa: E402
import living_helpers  # noqa: E402
import parallel_tasks  # noqa: E402
import process_load  # noqa: E402
import rotation_flag  # noqa: E402
import yaml_fast  # noqa: E402
from cards import dev_map_ids  # noqa: E402
from living_helpers import read_tail_rows  # noqa: E402

SRC = "harness/demons/speed_mode.py"
JOURNAL = "режим-скорости"
STALE_S = 600
FUTURE_SLACK_S = 5      # допуск часов между писателем состояния и читателем
PULSE_S = 600
SELECTORS = ("панель", "бот", "чат", "руки")
OPEN_STATUSES_OFF = ("test", "done", "принято")
NOT_ANSWERING = "судья скорости не отвечает"


class DataError(Exception):
    """Данные судьи отсутствуют или негодны — код 1."""


class MeasureError(Exception):
    """Замер или источник счёта не прочитан — код 2, состояние не переписывается."""


# ───────────────────────── мелочи ─────────────────────────

def to_iso(moment: float) -> str:
    return dt.datetime.fromtimestamp(moment).astimezone().isoformat(timespec="seconds")


def parse_ts(text) -> float | None:
    try:
        return dt.datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return None


def num(value: float, digits: int = 2) -> str:
    text = f"{round(value, digits):.{digits}f}"
    # Нули режем только в дробной части: у круглых «60» хвост — значащий.
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text.replace(".", ",")


def fixed(value: float) -> str:
    return f"{value:.1f}".replace(".", ",")


def plural(count: int, one: str, few: str, many: str) -> str:
    if count % 10 == 1 and count % 100 != 11:
        return one
    if 2 <= count % 10 <= 4 and not 12 <= count % 100 <= 14:
        return few
    return many


def tasks_word(count: int) -> str:
    return f"{count} {plural(count, 'задача', 'задачи', 'задач')}"


# Порогов за проход спрашивается больше десятка, а разбор harness.conf дороже его чтения.
parsed_conf = functools.lru_cache(maxsize=1)(config.из_текста)


def conf_value(key: str, default: str = "") -> str:
    path = Path(config.путь_harness_conf())
    text = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
    return os.environ.get(key) or parsed_conf(text).get(key) or default


def conf_float(key: str, default: float) -> float:
    try:
        return float(conf_value(key, str(default)))
    except ValueError:
        return default


def panel_dir() -> Path:
    return Path(os.environ.get("HARNESS_PANEL_STATE") or config.panel_state_dir())


def load_script(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ───────────────────────── данные ─────────────────────────

def data_path() -> Path:
    return Path(os.environ.get("SPEED_MODE_DATA")
                or Path(__file__).resolve().parent.parent / "config" / "speed-modes.yaml")


def load_data() -> dict:
    path = data_path()
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise DataError(f"данные {path} не читаются: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("блокеры"), dict):
        raise DataError(f"в данных {path} нет раздела блокеры")
    silent = sorted(name for name, body in data["блокеры"].items()
                    if not isinstance(body, dict) or "говорить" not in body)
    if silent:
        raise DataError(f"у блокера нет поля «говорить»: {', '.join(silent)}")
    return data


DEFAULT_HARNESS_MODE = "обычный"


def harness_mode(data: dict) -> tuple[str, bool]:
    """(режим харнеса, знаком ли он данным). Нет ключа — обычный без ошибки; незнакомое — обычный с ошибкой."""
    raw = conf_value("HARNESS_MODE").strip()
    if not raw:
        return DEFAULT_HARNESS_MODE, True
    if raw in data["потолок_по_режиму"]:
        return raw, True
    return DEFAULT_HARNESS_MODE, False


def resolve_mode(data: dict) -> tuple[str, bool]:
    """(ступень-потолок режима харнеса, знакомо ли значение HARNESS_MODE). Скорость выбирает режим, не ручка."""
    name, known = harness_mode(data)
    return data["потолок_по_режиму"][name], known


def step_below(steps: list, value: int) -> int:
    return max([s for s in steps if s < value], default=1)


def step_above(steps: list, value: int):
    return min([s for s in steps if s > value], default=None)


# Тело судьи — части scripts/lib/speed_mode_<имя>.py. Они исполняются здесь, в пространстве имён этого модуля:
# подмена функции судьи в пробе видна каждой части.
PARTS = ("cards", "machine", "decision", "message", "pass", "reading")
PART_FILES = tuple(ROOT / "scripts" / "lib" / f"speed_mode_{part}.py" for part in PARTS)
for _part in PART_FILES:
    try:
        _text = _part.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ImportError(f"speed_mode.py: нет части {_part}: раскладка не закончена, повтори позже") from None
    exec(compile(_text, str(_part), "exec"), globals())
del _part, _text


def deliver(text: str) -> tuple[str, bool]:
    """(исход для журнала, доставлено ли). Стенд без своей двери владельцу не пишет."""
    door = os.environ.get("SPEED_TG_SEND")
    if not door and os.environ.get("HARNESS_PANEL_STATE"):
        return "skipped", True
    command = ["bash", door or str(ROOT / "scripts" / "tg_send.sh")]
    try:
        done = subprocess.run(command + [text, "--вид", "служебное"], capture_output=True, text=True, timeout=SEND_TIMEOUT_S,
                              env={**os.environ, "HARNESS_SENDER": "harness/demons/speed_mode.py"})
    except (OSError, subprocess.SubprocessError):
        return "error", False
    return ("ok", True) if done.returncode == 0 else ("error", False)


def tell_owner(prev: dict, now: float, data: dict, mode: str, verdict: dict):
    """Решает и шлёт сообщение о смене эффективного; возвращает (запись «сказано», метка)."""
    window_s = conf_float("SPEED_MSG_WINDOW_MIN", data["сообщения"]["не_чаще_мин"]) * 60
    told, announce, said = plan_message(prev, now, data, mode, verdict, window_s)
    if announce is None:
        return told, said
    old_blocker = told["блокер"]
    text = message_text(told["смен"], old_blocker, verdict["eff"], mode, data, verdict, now)
    outcome, delivered = deliver(text)
    record("owner.told", outcome, {"текст": text}, now)
    # Недоставленное остаётся несказанным: следующий проход попробует снова.
    return (announce, said) if delivered else (told, "ошибка отправки")


# ───────────────────────── проход ─────────────────────────

def record(event: str, outcome: str, body: dict, now: float) -> None:
    events.emit(SRC, event, outcome, journal="режим-скорости", data=body, at=to_iso(now))


# ───────────────────────── вход ─────────────────────────

def pop_value(args: list, flag: str):
    if flag not in args:
        return None
    index = args.index(flag)
    value = args[index + 1] if index + 1 < len(args) else ""
    del args[index:index + 2]
    return value


def main(argv: list) -> int:
    args = list(argv)
    clock = pop_value(args, "--на")
    now = time.time() if clock is None else parse_ts(clock)
    if now is None:
        print(f"--на: не время ISO 8601: {clock}", file=sys.stderr)
        return 1
    try:
        if "--журнал" in args:
            args.remove("--журнал")
            return run_journal(args, now)
        if "--не-беру" in args:
            return decline(pop_value(args, "--не-беру"), pop_value(args, "--до") or "", now)
        if "--замер" in args:
            return run_pass(now)
        if "--выбран" in args:
            who = pop_value(args, "--выбран")
            if who not in SELECTORS:
                print(f"--выбран: кто — одно из {', '.join(SELECTORS)}", file=sys.stderr)
                return 1
            return run_pass(now, who)
        if "--показать" in args or "--сторожу" in args or "--заблокированы" in args:
            data = load_data()
            st = fresh_state(now)
            if st is None:
                print(NOT_ANSWERING)
                return 2
            if "--показать" in args:
                print("\n".join(show(st, data, "--коротко" in args)))
            elif "--заблокированы" in args:
                asked = (pop_value(args, "--заблокированы") or "").split()
                print(" ".join(i for i in asked if i in (st.get("заблокированы") or [])))
            else:
                kick = pop_value(args, "--последний-пинок") or "0"
                try:
                    last_kick = float(kick)
                except ValueError:
                    last_kick = 0.0
                over = pop_value(args, "--последнее-лишнее") or "0"
                try:
                    last_over = float(over)
                except ValueError:
                    last_over = 0.0
                offered = frozenset((pop_value(args, "--предложено") or "").split())
                print(warden_line(st, last_kick if math.isfinite(last_kick) else 0.0, now, data,
                                  last_over if math.isfinite(last_over) else 0.0, offered))
            return 0
    except DataError as exc:
        print(f"ошибка данных: {exc}", file=sys.stderr)
        return 1
    print(__doc__, file=sys.stderr)
    return 1


if __name__ == "__main__":
    if "--замер" in sys.argv[1:]:
        sys.exit(events.run(SRC, lambda: main(sys.argv[1:]), journal=JOURNAL, name="speed-mode",
                            heartbeat="speed_mode"))
    sys.exit(main(sys.argv[1:]))
