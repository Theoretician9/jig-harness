#!/usr/bin/env python3
"""PreToolUse: смена ищет данные не сама, а помощником harness-explorer.

Владелец 04.12.2026 04:52: «Тебе код должен был запретить делать это самому,
верно же?». Главная сессия держит дорогой контекст: каждое её чтение кода
стоит всего накопленного, а приказ помощнику составляет и без этого.

Считаются читающие шаги главной сессии подряд (вход без agent_id — так же
узнаёт смену model_guard.py); Agent/Task обнуляет счёт. Что считать читающим
и что служебным (inbox, STATE.md, журналы — работа оркестратора), и порог —
данные harness/config/search-guard.yaml. Счёт — файл на session_id в
$LOG_DIR/search-guard/.

Сверх порога — отказ (код 2) с законной дверью:
    python3 scripts/hooks/search_guard.py --door 'почему'
Дверь — файл со сроком 15 минут: окружение команды агента до хука не доходит.
Своя ошибка хука (битый вход, нет данных) работу не роняет — код 0.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "lib"))
import events                                            # noqa: E402
import yaml_fast                                         # noqa: E402

SRC = "scripts/hooks/search_guard.py"
AGENT_TOOLS = ("Agent", "Task")
DEFAULT_LIMIT = 4
DOOR_TTL_S = 15 * 60
DOOR_REASON_MIN = 10
WRAPPERS = ("setsid", "nohup", "timeout", "sudo", "env")
COMMAND_SPLIT = re.compile(r"&&|\|\||[;|&\n()]")


def conf() -> dict:
    path = os.environ.get("HARNESS_SEARCH_GUARD_CONF") or ROOT / "harness" / "config" / "search-guard.yaml"
    return yaml_fast.load(Path(path).read_text(encoding="utf-8")) or {}


def state_dir() -> Path:
    return Path(events.log_dir()) / "search-guard"


def door_path() -> Path:
    return Path(events.log_dir()) / "search-guard.door"


def counter_path(session: str) -> Path:
    return state_dir() / (re.sub(r"[^\w.-]", "_", session or "-") + ".count")


def first_words(command: str) -> list:
    """Первое слово каждой простой команды без обёрток: «timeout 5 cat x | head» → [cat, head]."""
    out = []
    for piece in COMMAND_SPLIT.split(command):
        words = [w for w in piece.split() if "=" not in w or w.startswith(("-", "/"))]
        while words and (words[0] in WRAPPERS or words[0].startswith("-") or words[0].isdigit()):
            words = words[1:]
        if words:
            out.append(os.path.basename(words[0]))
    return out


def is_reading(tool: str, inp: dict, data: dict) -> bool:
    text = json.dumps(inp, ensure_ascii=False)
    if any(mark in text for mark in data.get("служебное") or []):
        return False
    if tool == "Bash":
        reading = set(data.get("читающие_команды") or [])
        return any(word in reading for word in first_words(str(inp.get("command") or "")))
    return tool in (data.get("читающие_инструменты") or [])


def door_reason() -> str:
    try:
        door = json.loads(door_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return str(door.get("почему") or "").strip() if int(door.get("до") or 0) >= time.time() else ""


def decide(payload: dict) -> tuple:
    """(код выхода, текст отказа)."""
    if payload.get("agent_id"):
        return 0, ""
    tool, session = str(payload.get("tool_name") or ""), str(payload.get("session_id") or "")
    counter = counter_path(session)
    if tool in AGENT_TOOLS:
        counter.unlink(missing_ok=True)
        return 0, ""
    data = conf()
    if not is_reading(tool, payload.get("tool_input") or {}, data):
        return 0, ""
    count = int(counter.read_text() or 0) + 1 if counter.exists() else 1
    state_dir().mkdir(parents=True, exist_ok=True)
    counter.write_text(str(count))
    limit = int(data.get("порог", DEFAULT_LIMIT))
    if count <= limit:
        return 0, ""
    why = door_reason()
    events.emit(SRC, "search.step", "ok" if why else "refused", journal="поиск-смены",
                session=session or None, data={"инструмент": tool, "подряд": count, "дверь": why or "-"})
    if why:
        return 0, ""
    return 2, (f"Смена читает сама {count}-й шаг подряд (порог {limit}): поиск данных — работа помощника.\n"
               "Отдай поиск помощнику harness-explorer: Agent с subagent_type harness-explorer и явной model;\n"
               "запуск обнулит счёт. Законная дверь, если читать надо самой, — на 15 минут с причиной:\n"
               "  python3 scripts/hooks/search_guard.py --door 'почему читаю сама'")


def open_door(reason: str) -> int:
    reason = reason.strip()
    if len(reason) < DOOR_REASON_MIN:
        print(f"дверь не открыта: причина короче {DOOR_REASON_MIN} знаков", file=sys.stderr)
        return 1
    door_path().parent.mkdir(parents=True, exist_ok=True)
    door_path().write_text(json.dumps({"почему": reason, "до": int(time.time()) + DOOR_TTL_S},
                                      ensure_ascii=False), encoding="utf-8")
    print(f"дверь открыта на {DOOR_TTL_S // 60} минут: {reason}")
    return 0


def main() -> int:
    if "--door" in sys.argv:
        position = sys.argv.index("--door") + 1
        return open_door(sys.argv[position] if position < len(sys.argv) else "")
    try:
        payload = json.load(sys.stdin)
        code, text = decide(payload) if isinstance(payload, dict) else (0, "")
    except Exception as exc:  # noqa: BLE001 — своя ошибка хука не роняет работу
        events.emit(SRC, "search.step", "skipped", journal="поиск-смены",
                    data={"почему": f"{type(exc).__name__}: {exc}"[:300]})
        return 0
    if text:
        print(text, file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
