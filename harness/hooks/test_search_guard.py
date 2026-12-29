#!/usr/bin/env python3
"""Проба сторожа поиска смены (scripts/hooks/search_guard.py).

Владелец 04.12.2026 04:52: «Тебе код должен был запретить делать это самому,
верно же?» — смена прочла ~200 строк кода сама, чтобы составить приказ, вместо
помощника harness-explorer.

Контракт сторожа, который судит проба (стенд: свой HARNESS_LOG_DIR, своя копия
данных через HARNESS_SEARCH_GUARD_CONF):
  * главная сессия — вход без agent_id; читающий шаг — инструмент из
    «читающие_инструменты» или Bash, где первое слово простой команды из
    «читающие_команды»; шаг со служебной подстрокой («служебное») не считается;
  * порог — ключ «порог» (нет ключа — 4): N шагов подряд пускаются, N+1-й — код 2,
    в stderr «harness-explorer» и дверь «--door»;
  * Agent/Task обнуляет счёт; сессия помощника (agent_id) не считается; счёт —
    на session_id;
  * дверь `search_guard.py --door 'причина'` (причина не короче 10 знаков) —
    пропуск; короткая причина — дверь не открыта, код не 0;
  * запись (вывод в файл, heredoc без файлов, sed -i) и текст в кавычках — не чтение;
    дверь первой в команде пропускает чтение за ней;
  * битый вход — код 0.

Механизм — рядом либо HARNESS_SEARCH_GUARD (дверь для мутаций копии).
Прогон: python3 scripts/hooks/test_search_guard.py
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
GUARD = Path(os.environ.get("HARNESS_SEARCH_GUARD") or HERE / "search_guard.py")
CONF = HERE.parent.parent / "harness" / "config" / "search-guard.yaml"
# Случаи написаны под порог 4; число живых данных судит отдельный случай.
CONF_TEXT = re.sub(r"(?m)^порог: \d+$", "порог: 4", CONF.read_text(encoding="utf-8"))
CODE = "/var/www/project/scripts/account-switch.py"
NO_GUARD = -1

checked = failed = 0


def check(name, expected, actual) -> None:
    global checked, failed
    checked += 1
    if expected == actual:
        print(f"  ок    {name}")
    else:
        failed += 1
        print(f"  ПЛОХО {name}: ждали «{expected}», вышло «{actual}»")


class Stand:
    """Свой каталог журналов и своя копия данных: счёт и дверь одного случая не видны другому."""

    def __init__(self, root: Path, name: str, conf_text: str | None = None):
        self.logs = root / name / "logs"
        self.logs.mkdir(parents=True)
        self.conf = root / name / "search-guard.yaml"
        self.conf.write_text(conf_text if conf_text is not None else CONF_TEXT,
                             encoding="utf-8")

    def env(self) -> dict:
        return {**os.environ, "HARNESS_LOG_DIR": str(self.logs), "LOG_DIR": str(self.logs),
                "HARNESS_SEARCH_GUARD_CONF": str(self.conf), "PYTHONDONTWRITEBYTECODE": "1"}

    def run(self, payload=None, raw: str | None = None, guard: Path = GUARD) -> tuple:
        # Без сторожа python3 вернул бы 2 — и больные случаи позеленели бы от его отсутствия.
        if not GUARD.is_file():
            return NO_GUARD, ""
        p = subprocess.run([sys.executable, str(guard)], env=self.env(), capture_output=True, text=True,
                           input=raw if raw is not None else json.dumps(payload, ensure_ascii=False))
        return p.returncode, p.stderr

    def code(self, payload) -> int:
        return self.run(payload)[0]

    def codes(self, payloads) -> list:
        return [self.code(p) for p in payloads]

    def door(self, reason: str) -> int:
        if not GUARD.is_file():
            return NO_GUARD
        return subprocess.run([sys.executable, str(GUARD), "--door", reason], env=self.env(),
                              capture_output=True, text=True).returncode


def step(tool, session="main", agent=None, **inp) -> dict:
    payload = {"session_id": session, "tool_name": tool, "tool_input": inp,
               "hook_event_name": "PreToolUse"}
    if agent:
        payload.update(agent_id=agent, agent_type="harness-explorer")
    return payload


def read(path=CODE, **kw):
    return step("Read", file_path=path, **kw)


def bash(cmd, **kw):
    return step("Bash", command=cmd, **kw)


AGENT = step("Agent", subagent_type="harness-explorer", model="haiku", prompt="найди", description="поиск")
CODE_READS = [read(), step("Grep", pattern="def main", path="/var/www/project/scripts"),
              bash(f"sed -n 1,200p {CODE}"), step("Glob", pattern="scripts/**/*.py"),
              bash(f"grep -n account {CODE} | head -40")]

# Каждая команда — шаг сразу после порога: 0 — не посчитана чтением, 2 — посчитана.
NOT_READING = {
    "cat с heredoc в журнал": "cat >> .tasks/x/журнал.md <<'EOF'\nне читаю; grep (и cat) — слова\ncat тоже\nEOF",
    "cat с heredoc, конвейер": "cat <<'EOF' | python3 -\nprint(1)\nEOF",
    "сообщение коммита из heredoc": "git commit -m \"$(cat <<'EOF'\nтема\nEOF\n)\"",
    "вывод в файл": f"sed -n 1,9p {CODE} > /tmp/часть.txt",
    "sed -i": f"sed -i 's/a/b/' {CODE}",
    "скобки и ; в кавычках": "python3 x.py --door 'причина (cat внутри; grep тоже)'",
    "перевод строки в кавычках": "python3 x.py 'первая\ncat вторая'",
    "комментарий": "python3 x.py # потом; cat файл",
    "подстановка в heredoc с маркером в кавычках": f"cat <<'E'\n$(cat {CODE})\nE",
    "экранированная подстановка в heredoc": f"cat <<E\n\\$(cat {CODE})\nE",
}
READING = {
    "вывод в /dev/null": f"cat {CODE} > /dev/null",
    "tee после cat": f"cat {CODE} | tee /tmp/b",
    "ошибки в файл": f"grep -n x {CODE} 2> /tmp/ошибки",
    "ввод из файла": f"cat < {CODE}",
    "вторая строка": f"cd /tmp\ncat {CODE}",
    "после комментария с апострофом": f"# don't\ncat {CODE}",
    "подстановка в кавычках": f'echo "$(cat {CODE})"',
    "подоболочка": f"(cd /tmp; cat {CODE}); echo конец",
    "bash -c": f"bash -c 'cd /tmp; cat {CODE}'",
    "тело heredoc для оболочки": f"bash <<'EOF'\ncat {CODE}\nEOF",
    "скобка в кавычках внутри подстановки": f"X=$(grep -c ')' {CODE}); echo $X",
    "кавычка внутри $'…'": f"echo $'it\\'s'; cat {CODE}",
    "подстановка в heredoc": f"cat <<E\n$(cat {CODE})\nE",
    "подстановка в heredoc после апострофа": f"cat <<E\nit's $(cat {CODE})\nE",
    "обратные кавычки в heredoc": f"cat <<E\nit's `cat {CODE}`\nE",
    "heredoc с подстановкой внутри $(…)": f'echo "$(cat <<E\n$(cat {CODE})\nE\n)"',
    "после записи": f"cat > /tmp/a <<'EOF'\nx\nEOF\ncat {CODE}",
}

check("сторож есть", True, GUARD.is_file())

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)

    print("больной: N+1 читающих шагов подряд (порог 4)")
    s = Stand(root, "sick")
    out = s.codes(CODE_READS[:4])
    check("четыре чтения кода пропущены", [0, 0, 0, 0], out)
    rc, err = s.run(CODE_READS[4])
    check("пятое — отказ", 2, rc)
    check("отказ называет harness-explorer", True, "harness-explorer" in err)
    check("отказ называет дверь --door", True, "--door" in err)
    check("отказ говорит, что дверь после чтения в той же команде не действует", True, "до чтения" in err)
    check("после отказа шестое — тоже отказ", 2, s.code(read()))

    print("больной: Bash cat кода считается")
    s = Stand(root, "sick-cat")
    check("пять cat кода — пятый отказ", [0, 0, 0, 0, 2], s.codes([bash(f"cat {CODE}")] * 5))

    print("здоровый: просмотр картинки — не поиск кода")
    s = Stand(root, "frames")
    check("шесть кадров подряд пропущены", [0] * 6, s.codes([read(f"/srv/кадры/{i}.PNG") for i in range(6)]))
    check("кадры не двигают счёт: ещё 4 чтения кода пропущены", [0] * 4, s.codes([read()] * 4))

    print("больной: порог из данных")
    s = Stand(root, "sick-two", CONF_TEXT.replace("порог: 4", "порог: 2"))
    check("порог 2 — третье чтение отказ", [0, 0, 2], s.codes([read()] * 3))
    no_key = "\n".join(x for x in CONF_TEXT.splitlines() if not x.startswith("порог:"))
    s = Stand(root, "sick-default", no_key + "\n")
    check("без ключа порог 4", [0, 0, 0, 0, 2], s.codes([read()] * 5))

    print("живые данные: порог 12")
    s = Stand(root, "live", CONF.read_text(encoding="utf-8"))
    check("двенадцать чтений пропущены, тринадцатое — отказ", [0] * 12 + [2], s.codes([read()] * 13))

    print("здоровый: N чтений")
    s = Stand(root, "four")
    check("четыре чтения — все пропущены", [0, 0, 0, 0], s.codes(CODE_READS[:4]))

    print("здоровый: Agent обнуляет счёт")
    s = Stand(root, "agent")
    check("4 чтения, Agent, 4 чтения — все пропущены", [0] * 9, s.codes([read()] * 4 + [AGENT] + [read()] * 4))
    s = Stand(root, "agent-after-refusal")
    s.codes([read()] * 5)
    check("после отказа Agent пропущен", 0, s.code(AGENT))
    check("после Agent чтение пропущено", 0, s.code(read()))
    s = Stand(root, "task")
    check("Task тоже обнуляет", [0] * 9,
          s.codes([read()] * 4 + [step("Task", subagent_type="harness-explorer")] + [read()] * 4))

    print("здоровый: сессия помощника не считается")
    s = Stand(root, "helper")
    check("десять чтений помощника — пропуск", [0] * 10,
          s.codes([read(agent="a1"), bash(f"cat {CODE}", agent="a1")] * 5))
    check("чтения помощника не съели счёт смены", [0] * 4, s.codes([read()] * 4))

    print("здоровый: счёт на сессию")
    s = Stand(root, "sessions")
    s.codes([read(session="A")] * 4)
    check("другая сессия — свой счёт", 0, s.code(read(session="B")))

    print("здоровый: служебное чтение не считается")
    s = Stand(root, "service")
    service = [read("/var/log/harness/inbox/1796338210.861700713.json"), read("/var/www/project/STATE.md"),
               read("/var/www/project/docs/handover/SESSION-HANDOFF-2026-12-04.md"),
               read("/var/www/project/память/ORDERS.md"),
               bash("tail -5 /var/log/harness/gates.log"), bash("ls /var/log/harness/inbox/"),
               bash("git status --short"), bash("git log --oneline -5"),
               bash("bash scripts/tg_send.sh 'итог'"), step("Grep", pattern="x", path="/var/log/harness/")]
    check("десять служебных шагов — пропуск", [0] * 10, s.codes(service))
    own = [read("/tmp/claude-1004/-srv-shop/5f0c/tasks/b12.output"),
           bash("tail -40 /tmp/claude-1004/-srv-shop/5f0c/tasks/b12.output"),
           read("/srv/shop/.tasks/shop.cart/журнал.md"), bash("cat .tasks/shop.cart/журнал.md")] * 2
    check("вывод своих фоновых задач и журналы .tasks — служебное", [0] * 8, s.codes(own))
    check("служебное не двигает счёт: ещё 4 чтения кода пропущены", [0] * 4, s.codes([read()] * 4))
    check("а пятое чтение кода — отказ", 2, s.code(read()))

    print("здоровый: нечитающие шаги не отказываются")
    s = Stand(root, "other")
    s.codes([read()] * 4)
    check("python3 скрипта после 4 чтений — пропуск", 0, s.code(bash("python3 scripts/who-writes.py")))
    check("Edit после 4 чтений — пропуск", 0,
          s.code(step("Edit", file_path="/var/www/project/STATE.md", old_string="a", new_string="b")))

    print("здоровый: дверь")
    s = Stand(root, "door")
    s.codes([read()] * 4)
    check("короткая причина — дверь не открыта", True, s.door("надо") != 0)
    check("с закрытой дверью пятое — отказ", 2, s.code(read()))
    check("дверь с причиной открыта", 0, s.door("чиню сам сторож поиска, читаю его код"))
    check("с открытой дверью — пропуск", [0, 0], s.codes([read()] * 2))

    print("больной: запись и текст в кавычках — не чтение")
    for number, (name, command) in enumerate(NOT_READING.items()):
        s = Stand(root, f"not-reading-{number}")
        s.codes([read()] * 4)
        check(f"не чтение: {name}", 0, s.code(bash(command)))

    print("здоровый: настоящее чтение считается")
    for number, (name, command) in enumerate(READING.items()):
        s = Stand(root, f"reading-{number}")
        s.codes([read()] * 4)
        check(f"чтение: {name}", 2, s.code(bash(command)))

    print("дверь и чтение одной командой")
    s = Stand(root, "door-inline")
    s.codes([read()] * 4)
    door = f"python3 scripts/hooks/search_guard.py --door '{{}}'; cat {CODE}"
    check("дверь первой в команде — чтение за ней пропущено", 0, s.code(bash(door.format("чиню сторож (его код)"))))
    check("короткая причина в команде двери не открывает", 2, s.code(bash(door.format("надо"))))
    check("чтение раньше двери — отказ", 2,
          s.code(bash(f"cat {CODE}; python3 scripts/hooks/search_guard.py --door 'чиню сам сторож'")))
    check("дверь в тексте echo — не дверь", 2,
          s.code(bash(f"echo search_guard.py --door 'чиню сам сторож'; cat {CODE}")))

    print("разбор команд не импортируется")
    # Битый сосед разбора: счёт обязан идти грубым разбором и оставить след.
    broken = root / "broken-import"
    shutil.copytree(HERE.parent / "lib", broken / "scripts" / "lib", ignore=shutil.ignore_patterns("__pycache__"))
    (broken / "scripts" / "hooks").mkdir()
    shutil.copy(GUARD, broken / "scripts" / "hooks" / "search_guard.py")
    (broken / "scripts" / "lib" / "secret_read.py").write_text("raise ImportError('порча пробы')\n", encoding="utf-8")
    s = Stand(root, "import")
    s.codes([read()] * 4)
    check("битый импорт: чтение всё равно считается", 2,
          s.run(bash(f"cat {CODE}"), guard=broken / "scripts" / "hooks" / "search_guard.py")[0])
    trace = s.logs / "guard_exceptions.log"
    check("битый импорт: след в guard_exceptions.log", True,
          trace.is_file() and "порча пробы" in trace.read_text(encoding="utf-8"))

    print("битый вход")
    s = Stand(root, "broken")
    check("не JSON — код 0", 0, s.run(raw="{не json")[0])
    check("не словарь — код 0", 0, s.run(raw="[1, 2]")[0])

print(f"проверок {checked}, провалов {failed}")
sys.exit(1 if failed else 0)
