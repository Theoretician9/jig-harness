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

Bash судится разбором с учётом кавычек: запись (вывод в файл, heredoc без файлов,
sed -i) и слова внутри доводов чтением не считаются.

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
SHELLS = ("bash", "sh", "dash", "zsh")
SHELL_C_FLAG = re.compile(r"-[a-z]*c[a-z]*$")
SED_IN_PLACE = re.compile(r"-[nErsuz]*i|--in-place")
OUTPUT_SIGNS = (">", ">>", ">|", "&>", "&>>")
WRAPPERS = ("setsid", "nohup", "timeout", "sudo", "env")
COMMAND_SPLIT = re.compile(r"&&|\|\||[;|&\n()]")
# Маркер heredoc без кавычек: оболочка исполняет подстановки его тела.
BARE_HEREDOC = re.compile(r"(?<!<)<<-?\s*[^\W\d]")
SUBSTITUTION = re.compile(r"(?<!\\)(?:\$\(|`)")
STDERR_LIKE = tuple("23456789")    # номер потока перед «>», кроме стандартного вывода


def conf() -> dict:
    path = os.environ.get("HARNESS_SEARCH_GUARD_CONF") or ROOT / "harness" / "config" / "search-guard.yaml"
    return yaml_fast.load(Path(path).read_text(encoding="utf-8")) or {}


def state_dir() -> Path:
    return Path(events.log_dir()) / "search-guard"


def door_path() -> Path:
    return Path(events.log_dir()) / "search-guard.door"


def counter_path(session: str) -> Path:
    return state_dir() / (re.sub(r"[^\w.-]", "_", session or "-") + ".count")


def crude_commands(command: str) -> list:
    """Те же простые команды без учёта кавычек — когда точный разбор не удался."""
    out = []
    for piece in COMMAND_SPLIT.split(command):
        words = [w for w in piece.split() if "=" not in w or w.startswith(("-", "/"))]
        while words and (words[0] in WRAPPERS or words[0].startswith("-") or words[0].isdigit()):
            words = words[1:]
        if words:
            out.append((words, False, False))
    return out


def body_substitutions(body: str) -> list:
    """Команды из $(…) и `…` в теле heredoc: кавычки там — простые знаки."""
    out, found = [], SUBSTITUTION.search(body)
    while found:
        start = end = found.end()
        depth = 1
        while end < len(body) and depth:
            char = body[end]
            depth += -(char == "`") if found.group() == "`" else (char == "(") - (char == ")")
            end += 1
        out.append(body[start:end if depth else end - 1])
        found = SUBSTITUTION.search(body, end)
    return out


def simple_commands(command: str) -> list:
    """[(argv без обёрток, есть ли ввод «<» из файла, пишет ли вывод в файл)] — с учётом кавычек.

    Разбор оболочки — у guard_syntax и secret_read; подстановки, тела heredoc для оболочки и
    довод «bash -c» — тоже команды. Не разобрали — грубый разбор: оболочка такую команду
    может и выполнить, а у ложного отказа есть дверь.
    """
    import guard_syntax  # здесь: грузится, только когда в команде названа читающая
    import secret_read
    bare, bodies = guard_syntax._heredoc_разобран(command)
    text, inner = secret_read.split_substitutions(guard_syntax._без_комментариев(bare))
    inner += guard_syntax.тела_для_оболочки(command)
    inner += [found for opening, body in bodies if BARE_HEREDOC.search(opening)
              for found in body_substitutions(body)]
    words = secret_read.to_words(guard_syntax._без_переводов_строк(text))
    if words is None:
        return crude_commands(bare) + [found for body in inner for found in simple_commands(body)]
    chunks = [[]]
    for word in (piece for w in words for piece in guard_syntax._знаки_раздельно(w)):
        if word in secret_read.SEPARATORS:
            chunks.append([])
        else:
            chunks[-1].append(word)
    out = []
    for chunk in chunks:
        argv, reads_from = secret_read.split_links(chunk)[0]
        if not argv:
            continue
        out.append((argv, bool(reads_from), writes_file(chunk)))
        if os.path.basename(argv[0]) in SHELLS:
            inner += [arg for flag, arg in zip(argv[1:], argv[2:]) if SHELL_C_FLAG.match(flag)]
    return out + [found for body in inner for found in simple_commands(body)]


def writes_file(chunk: list) -> bool:
    """Стандартный вывод уходит в файл; /dev/… и поток ошибок («2>») — не запись."""
    return any(sign in OUTPUT_SIGNS and not target.startswith("/dev/") and before not in STDERR_LIKE
               for before, sign, target in zip([""] + chunk, chunk, chunk[1:]))


def reads(argv: list, from_file: bool, to_file: bool, reading: set) -> bool:
    """Простая команда читает данные в контекст смены."""
    name = os.path.basename(argv[0])
    if name not in reading or to_file:
        return False
    if name == "sed" and any(SED_IN_PLACE.match(arg) for arg in argv[1:]):
        return False
    # cat без файлов отдаёт свой heredoc или трубу — читать ему нечего.
    return name != "cat" or from_file or any(not a.startswith("-") and not a.isdigit() for a in argv[1:])


def door_in(argv: list) -> bool:
    """Команда открывает дверь этого сторожа: [python3] …/search_guard.py --door 'причина'."""
    call = argv[1:] if os.path.basename(argv[0]).startswith("python") else argv
    return (os.path.basename(call[0] if call else "") == Path(SRC).name and call[1:2] == ["--door"]
            and len("".join(call[2:3]).strip()) >= DOOR_REASON_MIN)


def log_failure(exc: BaseException) -> None:
    """След сбоя разбора в guard_exceptions.log: число таких сбоев называет утренняя сводка."""
    try:
        with open(Path(events.log_dir()) / "guard_exceptions.log", "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": time.time(), "reason": "сторож чтения: разбор команд не работает",
                                 "detail": f"{type(exc).__name__}: {exc}"[:300]}, ensure_ascii=False) + "\n")
    except OSError:
        pass


def bash_reads(command: str, reading: set) -> bool:
    """Команда читает данные раньше, чем открывает дверь: чтение за дверью уже законно."""
    if not any(name in command for name in reading):
        return False
    try:
        commands = simple_commands(command)
    except Exception as exc:  # noqa: BLE001 — битая часть разбора не отменяет счёт чтений
        log_failure(exc)
        commands = crude_commands(command)
    for argv, from_file, to_file in commands:
        if door_in(argv):
            return False
        if reads(argv, from_file, to_file, reading):
            return True
    return False


def is_reading(tool: str, inp: dict, data: dict) -> bool:
    text = json.dumps(inp, ensure_ascii=False)
    if any(mark in text for mark in data.get("служебное") or []):
        return False
    if tool == "Bash":
        return bash_reads(str(inp.get("command") or ""), set(data.get("читающие_команды") or []))
    if tool == "Read" and str(inp.get("file_path") or "").lower().endswith(tuple(data.get("картинки") or [])):
        return False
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
               "запуск обнулит счёт. Законная дверь, если читать надо самой, — на 15 минут с причиной,\n"
               "своей командой или первой в склейке, до чтения:\n"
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
    if sys.argv[1:2] == ["--help"]:
        print(__doc__)
        sys.exit(0)
    sys.exit(main())
