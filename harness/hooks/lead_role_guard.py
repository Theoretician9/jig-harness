#!/usr/bin/env python3
"""PreToolUse: роли помощников держит код, а не текст агента.

Два вида запуска (владелец 29.10.2026): исполнитель (harness-worker) делает одну
задачу сам и никого не запускает; управляющий (harness-lead) ведёт задачу по
трубе, запускает исполнителей и сам ничего не пишет — как основная смена.
Таблица ролей — данные: harness/config/helper-roles.yaml.

Роль берётся из `agent_type` во входе хука (так её пишет и file_claim_guard.py);
смена и чужие типы — без agent_type или вне таблицы — не трогаются и следа не
оставляют. Каждое решение по роли из таблицы — строка $LOG_DIR/роли-помощников.jsonl
{роль, инструмент, решение, причина}: сторож, чьих отказов не видно, не отладить.

Отказ — код 2 и причина в stderr с подсказкой законного хода. Сбой самого хука
(битый вход, нет таблицы) работу не роняет: код 0 и строка skipped.

Bash управляющего судится по тексту команды консервативно: любое непонятное —
отказ, потому что законный ход всегда есть — отдать запись исполнителю.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sys
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))
from roots import project_root  # noqa: E402

ROOT = project_root(Path(__file__).resolve().parent.parent.parent)
import config                                            # noqa: E402
import events                                            # noqa: E402
import yaml_fast                                         # noqa: E402

SRC = "scripts/hooks/lead_role_guard.py"
EVENT = "role.decision"
FILE_TOOLS = ("Edit", "Write", "NotebookEdit")
AGENT_TOOLS = ("Agent", "Task")
HINT = "Запиши это через исполнителя: Agent с subagent_type harness-worker и явной model."
# Обёртки и ключевые слова циклов: сами ничего не пишут, судится команда после них.
# Значение — сколько слов-доводов обёртка берёт после своих флагов (timeout: предел времени).
PREFIXES = {"setsid": 0, "nohup": 0, "timeout": 1, "until": 0, "while": 0, "do": 0, "done": 0,
            "if": 0, "then": 0, "else": 0, "elif": 0, "fi": 0, "!": 0, "{": 0, "}": 0}
# Флаги обёртки со своим доводом: «-s KILL» — довод, а не предел времени.
FLAGS_WITH_ARG = {"timeout": ("-s", "--signal", "-k", "--kill-after")}
NULL_SINKS = ("/dev/null", "&1", "&2")
LOG_DIR_PREFIX = config.log_dir().rstrip("/") + "/"
# Знаки операторов оболочки; shlex режет по ним слова, поэтому «;» и «|» в кавычках остаются данными.
OPERATOR_CHARS = "();<>|&\n"
OPERATOR_PIECES = re.compile(r"&&|\|\||;;|<<<|<<-?|>>|>&|&>|>\||[();<>|&\n]")
SHELL_C_FLAGS = re.compile(r"^-[eluvx]*c[eluvx]*$")
SUBSTITUTION = ("`", "$(")
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# Команды из списка чтения, которые пишут или запускают чужое своим доводом: довод под шаблон — отказ.
# У git branch пишет и голое имя: оно создаёт ветку.
WRITING_ARGS = {"find": r"^-(exec|ok|delete|fprint|fls)", "sort": r"^(-[^-]*o|--output)", "rg": r"^--pre",
                "git": r"^--output", "git branch": r"^[^-]|^-[a-zA-Z]*[dDmMcCfu]|^--(delete|move|copy|force|"
                                                   r"set-upstream|unset-upstream|edit-description|track|create-reflog)"}
# Маркер heredoc в кавычках или с «\» — тело без подстановок; сами кавычки в маркер не входят.
UNQUOTE = str.maketrans("", "", "\\'\"")


def roles_path() -> Path:
    return Path(os.environ.get("HARNESS_HELPER_ROLES") or ROOT / "harness" / "config" / "helper-roles.yaml")


def record(outcome: str, session: str, data: dict) -> None:
    events.emit(SRC, EVENT, outcome, journal="роли-помощников", session=session or None, data=data)


def scan_text(command: str) -> tuple:
    """(текст без тел heredoc, причина отказа или пусто).

    Подстановка команд ищется вне одинарных кавычек (`<(` и `>(` — вне любых); тело heredoc
    с маркером без кавычек тоже подставляет, с кавычками — текст, и из команды выкидывается.
    Кавычки считаются по строкам, но тело heredoc их не продолжает: апостроф в тексте решения
    не должен открывать кавычку.
    """
    out, pending, state = [], [], None
    for line in command.split("\n"):
        if pending:
            marker, quoted = pending[0]
            if line.strip() == marker:
                pending.pop(0)
            elif not quoted and any(mark in line for mark in SUBSTITUTION):
                return "", "подстановка команд скрывает запись"
            continue
        out.append(line)
        state, reason, found = scan_line(line, state)
        if reason:
            return "", reason
        pending.extend(found)
    return "\n".join(out), ""


def scan_line(line: str, state) -> tuple:
    """(кавычка на конце строки, причина отказа, [(маркер heredoc, в кавычках)])."""
    found, i = [], 0
    while i < len(line):
        c = line[i]
        if c == "\\" and state != "'":
            i += 2
            continue
        if state is None and c in "'\"":
            state = c
        elif c == state:
            state = None
        elif state != "'" and any(line.startswith(mark, i) for mark in SUBSTITUTION):
            return state, "подстановка команд скрывает запись", found
        elif state is None and line[i:i + 2] in ("<(", ">("):
            return state, "подстановка процесса скрывает запись", found
        elif state is None and c == "#" and line[i - 1:i] in ("", " ", "\t", ";", "|", "&", "(", ")"):
            break
        elif state is None and line.startswith("<<", i) and line[i + 2:i + 3] != "<" and line[i - 1:i] != "<":
            m = re.match(r"<<-?\s*([^\s<>;|&()]+)", line[i:])
            if m:
                marker = m.group(1).translate(UNQUOTE)
                found.append((marker, marker != m.group(1)))
            i += 1
        i += 1
    return state, "", found


def tokenize(text: str) -> list:
    """Слова и операторы оболочки: слово из знаков оператора режет команды, остальное — слова."""
    lex = shlex.shlex(text, posix=True, punctuation_chars=OPERATOR_CHARS)
    lex.whitespace, lex.whitespace_split, lex.commenters = " \t\r", True, ""
    return list(lex)


def split_commands(text: str, role: dict) -> list:
    """Простые команды (списки слов); перенаправления проверены по цели и из команд убраны.

    Raises ValueError: не разбирается, или цель перенаправления — не слово.
    Raises PermissionError: перенаправление пишет вне журнала решений.
    """
    commands, words, tokens = [], [], tokenize(text)
    i = 0
    while i < len(tokens):
        tok, i = tokens[i], i + 1
        if not tok or not set(tok) <= set(OPERATOR_CHARS):
            words.append(tok)
            continue
        for piece in OPERATOR_PIECES.findall(tok):
            if ">" in piece:
                target = tokens[i] if i < len(tokens) else ""
                if not target:
                    raise ValueError("цель перенаправления")
                i += 1
                if not target_ok(("&" if piece.endswith("&") else "") + target, role):
                    raise PermissionError(f"перенаправление в {target} — запись вне журнала решений")
            elif "<" in piece:
                if i < len(tokens) and not set(tokens[i]) <= set(OPERATOR_CHARS):
                    i += 1
            else:
                commands.append(words)
                words = []
    return commands + [words]


def target_ok(target: str, role: dict) -> bool:
    """Сток, каталог журналов или журнал решений задачи .tasks/<id>/<имя>; «..» уводит из них."""
    if ".." in target.split("/"):
        return False
    if target in NULL_SINKS or target.startswith(LOG_DIR_PREFIX):
        return True
    return any(PurePosixPath(target).match(f".tasks/*/{name}") for name in role.get("пишет_только", []))


def writing_arg(words: list) -> str:
    """Довод, которым команда из списка чтения пишет сама, или пусто."""
    name, args = os.path.basename(words[0]), words[1:]
    keys = [name]
    if name == "git":
        sub = git_subcommand(args)
        keys, args = ["git", f"git {sub}"], args[args.index(sub) + 1:] if sub else []
    return next((w for k in keys if k in WRITING_ARGS for w in args if re.match(WRITING_ARGS[k], w)), "")


def git_subcommand(args: list) -> str:
    """Подкоманда git после глобальных флагов; флаг, выполняющий чужой код, возвращается как есть.

    `-c diff.external=…` и `--config-env`, `--exec-path` превращают чтение в запуск произвольной
    команды, поэтому подкомандой они не станут и не попадут в список разрешённых. У `-C <путь>`
    аргумент — отдельное слово.
    """
    it = iter(args)
    for word in it:
        if word == "-C":
            next(it, None)
        elif word.startswith(("-c", "--config-env", "--exec-path")):
            return word
        elif not word.startswith("-"):
            return word
    return ""


def project_relative(path: str) -> str:
    """Абсолютный путь внутри проекта — относительным, как его пишет список «скрипты».

    Управляющий зовёт предписанные скрипты и полным путём; без этого отказ ловил
    who-writes.py, model-for.sh и launch-plan.py (находка копии сети 11.11). Путь
    сначала нормализуется: «корень/../x» внутрь проекта не попадает.
    """
    if not path.startswith("/"):
        return path
    clean = os.path.normpath(path)
    return clean[len(str(ROOT)) + 1:] if clean.startswith(str(ROOT) + "/") else path


def script_allowed(call: list, role: dict) -> bool:
    """Запись списка «скрипты» — путь (любые флаги) или «путь --флаг …»: у второго вида звать
    можно только с перечисленными флагами, любой другой флаг в argv — отказ.

    Нужен там, где у скрипта есть и чтение, и запись (spec_approval.py: --состояние читает,
    --отправить пишет владельцу; launch-plan.py: --прижить и --закрепить пишут в карту).
    Проверяются ВСЕ слова argv: скрипт ищет свой режим в любом месте строки.
    """
    flags = {w for w in call[1:] if w.startswith("-")}
    for entry in role.get("скрипты", []):
        path, *allowed = entry.split()
        if call[:1] == [path] and (not allowed or flags <= set(allowed)):
            return True
    return False


def strip_prefixes(words: list) -> list:
    """Команда без обёрток: «timeout -s KILL 5 tail …» → «tail …», «do sleep 1» → «sleep 1»."""
    while words and words[0] in PREFIXES:
        name, rest = words[0], words[1:]
        while rest and rest[0].startswith("-"):
            rest = rest[2:] if rest[0] in FLAGS_WITH_ARG.get(name, ()) else rest[1:]
        words = rest[PREFIXES[name]:]
    return words


def script_call(words: list) -> list:
    """argv интерпретатора с первого слова-не-флага, путь скрипта — относительно проекта."""
    script_at = next((i for i, w in enumerate(words) if i and not w.startswith("-")), 0)
    call = words[script_at:]
    return [project_relative(call[0])] + call[1:] if call else []


def strip_assignments(words: list, role: dict) -> tuple:
    """(команда без «env» и ведущих ИМЯ=…, причина отказа или пусто).

    Присвоение меняет поведение скрипта (PYTHONPATH подменяет модули), поэтому пускается
    только имя из «присвоения» и только перед скриптом из его списка.
    """
    rest = words[1:] if words[:1] == ["env"] else words
    names = []
    while rest and ASSIGNMENT.match(rest[0]):
        names.append(rest[0].split("=", 1)[0])
        rest = rest[1:]
    if not names:
        return words, ""
    script = script_call(rest)[:1]
    allowed = role.get("присвоения") or {}
    bad = next((n for n in names if not script or script[0] not in allowed.get(n, [])), "")
    return rest, f"присвоение {bad} перед {' '.join(rest[:2])[:40] or 'ничем'}: вне списка" if bad else ""


def segment_verdict(words: list, role: dict) -> str:
    """Причина отказа для одной простой команды или пусто."""
    words, reason = strip_assignments(strip_prefixes(words), role)
    if reason or not words:
        return reason
    name = os.path.basename(words[0])
    bad = writing_arg(words)
    if bad:
        return f"{name} {bad[:40]}: довод пишет"
    if name == "git":
        sub = git_subcommand(words[1:])
        return "" if sub in role.get("git", []) else f"git {sub or '?'} пишет в дерево"
    if name in ("bash", "sh") and len(words) > 1 and SHELL_C_FLAGS.match(words[1]):
        return bash_verdict(words[2], role) if len(words) > 2 else f"{name} -c без команды"
    if name in ("python3", "bash", "sh"):
        call = script_call(words)
        script = call[0] if call else ""
        return "" if script_allowed(call, role) else f"{name} {script[:40]}: скрипт вне списка"
    return "" if name in role.get("команды", []) else f"{name}: команда вне списка чтения"


def bash_verdict(command: str, role: dict) -> str:
    text, reason = scan_text(command)
    if reason:
        return reason
    try:
        commands = split_commands(text, role)
    except PermissionError as exc:
        return str(exc)
    except ValueError:
        return "команда не разбирается"
    for words in commands:
        reason = segment_verdict(words, role)
        if reason:
            return reason
    return ""


def agent_verdict(inp: dict, role: dict) -> str:
    kind = str(inp.get("subagent_type") or "")
    if kind not in role.get("запускает", []):
        allowed = ", ".join(role.get("запускает", [])) or "никого"
        return f"запуск типа «{kind or 'без типа'}» не разрешён роли (можно: {allowed})"
    if role.get("требует_модель") and not inp.get("model"):
        return "запуск без явной модели: умолчание наследует самую дорогую"
    return ""


def verdict(tool: str, inp: dict, role: dict) -> str:
    """Причина отказа или пусто."""
    if tool in AGENT_TOOLS:
        return agent_verdict(inp, role)
    if "пишет_только" not in role:
        return ""
    if tool in FILE_TOOLS:
        path = str(inp.get("file_path") or inp.get("notebook_path") or "")
        return "" if target_ok(path, role) else f"{tool} {path}: управляющий файлы не пишет"
    if tool == "Bash":
        return bash_verdict(str(inp.get("command") or ""), role)
    return ""


def decide(payload: dict) -> tuple:
    """(код выхода, текст отказа)."""
    kind = str(payload.get("agent_type") or "")
    tool = str(payload.get("tool_name") or "")
    table = yaml_fast.load(roles_path().read_text(encoding="utf-8")) or {}
    role = (table.get("роли") or {}).get(kind)
    if role is None:
        return 0, ""
    inp = payload.get("tool_input") or {}
    reason = verdict(tool, inp, role)
    record("ok", str(payload.get("session_id") or ""),
           {"роль": kind, "инструмент": tool, "решение": "отказ" if reason else "пропуск",
            "причина": reason or "-", "агент": str(payload.get("agent_id") or "-")})
    if not reason:
        return 0, ""
    return 2, f"Роль {kind}: {reason}. {HINT}"


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        code, text = decide(payload) if isinstance(payload, dict) else (0, "")
    except Exception as exc:  # noqa: BLE001 — своя ошибка хука не роняет работу
        record("skipped", "", {"почему": f"{type(exc).__name__}: {exc}"[:300]})
        return 0
    if text:
        print(text, file=sys.stderr)
    return code


if __name__ == "__main__":
    if sys.argv[1:2] == ["--help"]:
        print(__doc__)
        sys.exit(0)
    sys.exit(main())
