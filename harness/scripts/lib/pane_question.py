#!/usr/bin/env python3
"""Вопрос Claude Code на экране смены: узнать его в окне доживающей и в окне работающей.

Прежняя смена после ротации доводит помощников в окне «<имя>-old-<epoch>». Вопрос в нём («Do you
want to proceed?») не видит никто: владелец терминала не видит, новая смена ждёт её работу.
Признак вопроса — место, а не слова: Claude Code рисует его ВМЕСТО строки ввода, под последней
линейкой экрана; цитата вопроса всегда выше неё. Стоит ли вопрос, решает дверь окна
(pane_screen_asks из соседней pane.sh): закрытый ею ввод всегда виден и здесь.
Модуль ничего не нажимает и владельцу не пишет.

    pane_question.py finishing <сессия смены>   строки «окно<TAB>отпечаток<TAB>весть новой смене»
    pane_question.py own <окно>                 строка «отказ|руками|лимит<TAB>отпечаток<TAB>о чём вопрос»; пусто — вопроса нет
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

TMUX_TIMEOUT_SEC = 10
DOOR = Path(__file__).resolve().parent / "pane.sh"
DOOR_TIMEOUT_SEC = 30

# Линейка диалога идёт от края на всю ширину окна; строки самого диалога CLI пишет с отступом,
# поэтому линейка из текста команды ею не бывает — она лишь признак, что текст ряженый.
RULE = re.compile(r"[─▔]{20,}")
CUT_ABOVE = re.compile(r"^\s*↑ \d+ more lines?\s*$")
INNER_RULE = re.compile(r"^\s*╌{5,}\s*$")
NUMBERED = re.compile(r"^\s*(?P<mark>[❯>▶])?\s*(?P<number>\d+)\.\s+(?P<label>\S.*)$")
MARKED = re.compile(r"^\s*[❯>▶]\s+(?:✔\s+)?(?P<label>\S.*)$")
# Меняется, пока вопрос стоит: отсчёт самоотказа CLI и место в очереди вопросов помощников.
# Отсчёт ищется в тексте без пробелов: в узком окне строка с ним перенесена в любом месте.
COUNTDOWN = re.compile(r"automaticallyblockthisrequestin[\d:hms]+", re.I)
QUEUE_PLACE = re.compile(r"\s+\d+ of \d+\s*$")
FRAME = re.compile(r"^\s*│|│\s*$")
CHECKBOX = re.compile(r"\[.\]")
HELPER = re.compile(r"· from the (.+?) agent\b")

STOP_TASKS = "Exit and stop tasks"
# Меню лимита подписки. Сама строка «You've hit your … limit» стоит выше линейки, в переписке, поэтому
# судят пункт меню: слова о лимите рядом с настоящим вопросом его не прячут.
LIMIT_OPTION = "Stop and wait for limit to reset"
KIND_WORDS = {"разрешение": "запросе разрешения", "выход": "вопросе о фоновых задачах", "вопрос": "вопросе",
              "лимит": "меню лимита подписки"}


@dataclass(frozen=True)
class Question:
    kind: str                # разрешение | выход | лимит | вопрос
    title: str
    helper: str              # помощник, который спрашивает; пусто — сама смена
    options: tuple[str, ...]
    whole: bool              # верх на экране и линеек внутри нет: показано всё, что спрашивают
    untouched: bool          # выбран первый пункт, последний — чистое «No»: человек ничего не выбирал и не набрал
    fingerprint: str


def _numbered_rows(block: list[str], at: int) -> list[int]:
    """Строки пунктов 1…N вокруг выбранного: нумерация внутри текста вопроса в счёт не идёт."""
    number = int(NUMBERED.match(block[at])["number"])
    rows = [at]
    for step, stop in ((-1, -1), (1, len(block))):
        want = number + step
        for i in range(at + step, stop, step):
            found = NUMBERED.match(block[i])
            if found and int(found["number"]) == want:
                rows.append(i)
                want += step
            if want == 0:
                break
    return sorted(rows)


def _plain_rows(block: list[str], at: int) -> list[int]:
    """Пункты без номеров: подряд идущие строки с тем же отступом подписи."""
    column = MARKED.match(block[at]).start("label")
    rows = [at]
    for step, stop in ((-1, -1), (1, len(block))):
        for i in range(at + step, stop, step):
            if not block[i].strip():
                break
            if len(block[i]) - len(block[i].lstrip()) == column:
                rows.append(i)
    return sorted(rows)


def _label(line: str) -> str:
    found = NUMBERED.match(line) or MARKED.match(line)
    label = re.split(r"\s{2,}", found["label"] if found else line.strip())[0].strip()
    return label.removesuffix("✔").strip()  # отметка текущего пункта, а не часть подписи


def _fingerprint(block: list[str], rows: list[int]) -> str:
    """От текста без пробелов, переносов и рамок: ширина окна его не меняет, срезанный верх — меняет."""
    end = rows[-1] + 1
    while end < len(block) and block[end].strip() and not CUT_ABOVE.match(block[end]):
        end += 1  # перенесённый хвост последнего пункта
    text = []
    for i, line in enumerate(block[:end]):
        if INNER_RULE.match(line) or RULE.search(line):
            continue
        if i in rows:
            line = CHECKBOX.sub("[]", re.sub(r"^\s*[❯>▶]", "", line).replace("✔", ""), count=1)
        text.append("".join(FRAME.sub("", QUEUE_PLACE.sub("", line)).split()))
    return hashlib.sha256(COUNTDOWN.sub("", "".join(text)).encode()).hexdigest()[:16]


def asks(screen: str) -> bool:
    done = subprocess.run(["bash", "-c", 'source "$1" || exit 3; pane_screen_asks', "_", str(DOOR)], input=screen,
                          capture_output=True, text=True, timeout=DOOR_TIMEOUT_SEC)
    if done.returncode not in (0, 1):
        raise RuntimeError(f"дверь окна не ответила: код {done.returncode} {done.stderr.strip()}")
    return done.returncode == 0


# Пунктов нет — в тексте бывают ссылка и код входа, а набранное меняет экран: ни слов, ни отпечатка с него.
NO_OPTIONS = Question("вопрос", "", "", (), False, False, "no-options")


def recognize(screen: str) -> Question | None:
    if not asks(screen):
        return None
    return _with_options(screen) or NO_OPTIONS


def _with_options(screen: str) -> Question | None:
    lines = [line.rstrip() for line in screen.splitlines()]
    while lines and not lines[-1]:
        lines.pop()
    width = max(map(len, lines), default=0)
    rules = [i for i, line in enumerate(lines) if len(line) == width and RULE.fullmatch(line)]
    block = lines[rules[-1] + 1:] if rules else lines
    whole = bool(rules) and not any(RULE.search(line) or CUT_ABOVE.match(line) for line in block)
    marked = [i for i, line in enumerate(block) if MARKED.match(line)]
    if not marked:
        return None
    at = marked[-1]
    numbered = bool(NUMBERED.match(block[at]))
    rows = _numbered_rows(block, at) if numbered else _plain_rows(block, at)
    if len(rows) < 2:
        return None
    title = next((QUEUE_PLACE.sub("", line).strip() for line in block[:rows[0]]
                  if line.strip() and not INNER_RULE.match(line)), "")
    options = tuple(_label(block[i]) for i in rows)
    if STOP_TASKS in options:
        kind = "выход"
    elif LIMIT_OPTION in options:
        kind = "лимит"
    elif numbered and options[0] == "Yes":
        kind = "разрешение"
    else:
        kind = "вопрос"
    helper = HELPER.search(title)
    untouched = at == rows[0] and options[-1] == "No"
    return Question(kind, title, helper[1] if helper else "", options, whole, untouched,
                    _fingerprint(block, rows))


def tmux(*args: str) -> str:
    done = subprocess.run(["tmux", *args], capture_output=True, text=True, timeout=TMUX_TIMEOUT_SEC,
                          stdin=subprocess.DEVNULL)
    return done.stdout if done.returncode == 0 else ""


def on_screen(window: str) -> Question | None:
    """Вопрос в живом окне: у вышедшего Claude на экране остаётся застывший хвост."""
    if not window:  # цель «=:» tmux понимает как любую живую сессию; причину сторож пишет в свой журнал
        raise SystemExit("сессия не названа: экран был бы чужим")
    state = tmux("display-message", "-p", "-t", f"={window}:", "#{pane_dead} #{pane_current_command}").split()
    if state not in (["0", "claude"], ["0", "node"]):
        return None
    return recognize(tmux("capture-pane", "-p", "-t", f"={window}:"))


def idle_minutes(window: str) -> int:
    at = tmux("display-message", "-p", "-t", f"={window}:", "#{window_activity}").strip()
    return max(0, int(time.time()) - int(at)) // 60 if at.isdigit() else 0


def visible_title(question: Question) -> str:
    """Верх срезан — первая видная строка случайна и может быть куском команды."""
    return f": {' '.join(question.title.split())}" if question.whole and question.title else ""


def news(window: str, question: Question) -> str:
    """Весть новой смене. Текста команды в ней нет: он бывает с секретом, а весть идёт в журнал."""
    who = f"спрашивает помощник {question.helper}" if question.helper else "спрашивает она сама"
    title = visible_title(question)
    return (f"Прежняя смена «{window}» стоит на {KIND_WORDS[question.kind]} в своём окне ({who}, окно не менялось "
            f"{idle_minutes(window)} мин){title}. За неё не отвечай и клавиш в её окно не шли; "
            "её незаконченную работу считай стоящей.")


def standing(windows: list[str]) -> dict[str, Question]:
    """Окна, где вопрос стоит и через паузу всё тот же."""
    seen = {window: question for window in windows if (question := on_screen(window))}
    if seen:
        # Вопрос, на который уже отвечают за клавиатурой, вестью не становится.
        time.sleep(float(os.environ.get("PANE_QUESTION_SETTLE_SEC", "3")))
    return {window: question for window, question in seen.items()
            if (again := on_screen(window)) and again.fingerprint == question.fingerprint}


def finishing(main: str) -> list[str]:
    """Меню лимита вестью не становится: прежнюю смену уже сменяет переход на другой аккаунт."""
    windows = [name for name in tmux("list-sessions", "-F", "#{session_name}").split("\n")
               if re.fullmatch(re.escape(main) + r"-old-\d+", name)]
    return [f"{window}\t{question.fingerprint}\t{news(window, question)}"
            for window, question in standing(windows).items() if question.kind != "лимит"]


def way(question: Question) -> str:
    """«отказ» — запрос разрешения, которого не касался человек: его можно закрыть Escape. «лимит» — меню
    лимита: его ведут автопереход и лимитная ветка сторожа. Прочее — «руками»."""
    if question.kind == "лимит":
        return "лимит"
    return "отказ" if question.kind == "разрешение" and question.untouched else "руками"


def own(window: str) -> list[str]:
    return [f"{way(question)}\t{question.fingerprint}\t{KIND_WORDS[question.kind]}{visible_title(question)}"
            for question in standing([window]).values()]


MODES = {"finishing": finishing, "own": own}


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[1] not in MODES:
        asked = argv[1:] in (["-h"], ["--help"])
        print(__doc__, file=sys.stdout if asked else sys.stderr)
        return 0 if asked else 2
    for row in MODES[argv[1]](argv[2]):
        print(row)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
