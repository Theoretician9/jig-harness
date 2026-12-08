#!/usr/bin/env python3
"""Проба сторожа ролей помощников (scripts/hooks/lead_role_guard.py).

Случай 29.10.2026: помощник, запускающий помощников, правил файлы сам и звал
тяжёлый тип — правило «управляющий не пишет руками» держалось текстом агента.
Владелец: это должен держать код.

Что судит, на стенде (свой LOG_DIR, живая таблица ролей из harness/config):
  * harness-lead: Edit/Write/NotebookEdit — отказ, кроме журнал.md; Bash — только
    чтение, git-чтение, разрешённые скрипты, запись только в журнал.md и в логи;
    Agent — только harness-worker и только с явной моделью;
  * harness-worker: Agent — отказ, остальное свободно;
  * смена (нет agent_type) и чужой тип — не трогаются, следа нет;
  * каждое решение по двум ролям — строка журнала {роль, инструмент, решение, причина};
  * битый вход и отсутствующая таблица — код 0 и строка skipped.

Механизм — рядом либо HARNESS_LEAD_ROLE_GUARD (дверь для мутаций).
Прогон: python3 scripts/hooks/test_lead_role_guard.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
GUARD = Path(os.environ.get("HARNESS_LEAD_ROLE_GUARD") or HERE / "lead_role_guard.py")
ROLES = HERE.parent.parent / "harness" / "config" / "helper-roles.yaml"
# Корень проекта сторожа: абсолютный путь скрипта судится против него.
ROOT = GUARD.resolve().parent.parent.parent
JOURNAL = "роли-помощников.jsonl"
# Каталог журналов установки — у общего загрузчика, как у сторожа: зашитый
# /var/log/harness краснил пробу на копии с другим LOG_DIR (стенд 14.11.2026).
sys.path.insert(0, str(HERE.parent / "lib"))
import config  # noqa: E402
LOGS = config.log_dir().rstrip("/")

checked = failed = 0


def check(name, expected, actual) -> None:
    global checked, failed
    checked += 1
    if expected == actual:
        print(f"  ок    {name}")
    else:
        failed += 1
        print(f"  ПЛОХО {name}: ждали «{expected}», вышло «{actual}»")


def run(logs: Path, payload, roles: Path = ROLES, raw: str | None = None):
    env = {**os.environ, "HARNESS_LOG_DIR": str(logs), "HARNESS_HELPER_ROLES": str(roles),
           "HARNESS_TASK": "hr.stand", "PYTHONDONTWRITEBYTECODE": "1"}
    p = subprocess.run([sys.executable, str(GUARD)], env=env, capture_output=True, text=True,
                       input=raw if raw is not None else json.dumps(payload, ensure_ascii=False))
    return p.returncode, p.stderr


def rows(logs: Path) -> list:
    f = logs / JOURNAL
    return [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []


def call(role, tool, **inp):
    return {"agent_id": "a1", "agent_type": role, "tool_name": tool, "tool_input": inp,
            "session_id": "s"}


def bash(role, cmd):
    return call(role, "Bash", command=cmd)


LEAD, WORK = "harness-lead", "harness-worker"
J = "/var/www/project/.tasks/hr.x/журнал.md"

with tempfile.TemporaryDirectory() as tmp:
    logs = Path(tmp) / "logs"
    logs.mkdir()

    def code(payload):
        return run(logs, payload)[0]

    print("управляющий: файлы")
    check("Edit кода — отказ", 2, code(call(LEAD, "Edit", file_path="/var/www/project/a.py")))
    check("Write кода — отказ", 2, code(call(LEAD, "Write", file_path="/var/www/project/a.py")))
    check("NotebookEdit — отказ", 2, code(call(LEAD, "NotebookEdit", notebook_path="/x/a.ipynb")))
    check("Write журнала решений — можно", 0, code(call(LEAD, "Write", file_path=J)))
    check("Write журнал.md.bak — отказ", 2, code(call(LEAD, "Write", file_path=J + ".bak")))
    rc, err = run(logs, call(LEAD, "Edit", file_path="/a.py"))
    check("отказ называет harness-worker", True, "harness-worker" in err)

    print("управляющий: Bash")
    for cmd in ["ls -la /var/www", "git status --short", "git log --oneline | head -5",
                "grep -rn foo scripts | wc -l", "python3 scripts/who-writes.py",
                "bash scripts/gates-snapshot.sh",
                "python3 scripts/launch-plan.py hr.x", "python3 scripts/launch-plan.py hr.x --json",
                "python3 scripts/launch-plan.py --нужен-план hr.x", "python3 scripts/launch-plan.py --метрики",
                "python3 scripts/spec_approval.py --состояние hr.x",
                "git -C /var/www/project log --oneline -3", "git -C /tmp/x status --short",
                "git -C /tmp/x show HEAD",
                f"echo решение >> {J}",
                f"cat >> {J} <<'EOF'\nrm -rf x; touch y && git push\nEOF",
                f"setsid nohup bash scripts/gates-snapshot.sh > {LOGS}/g.log 2>&1 < /dev/null &",
                f"tail -3 {LOGS}/g.log; date"]:
        check(f"можно: {cmd.splitlines()[0][:50]}", 0, code(bash(LEAD, cmd)))
    for cmd in ["git commit -m x", "git push origin master", "rm -rf /tmp/x", "ls; rm x",
                "echo hi > file.txt", f"echo hi > {J}.bak", "sed -i s/a/b/ f", "python3 -c 'print(1)'",
                "ls | xargs rm", "cat x | tee y", "ls $(rm x)", "ls `rm x`", "ls && touch z",
                "bash scripts/deploy.sh", "git checkout -- a.py",
                "python3 scripts/spec_approval.py --отправить hr.x", "python3 scripts/spec_approval.py --состояние --отправить hr.x",
                "python3 scripts/spec_approval.py --отправить hr.x --состояние", "python3 scripts/spec_approval.py --selftest",
                "python3 scripts/launch-plan.py --прижить hr.x план/глава", "python3 scripts/launch-plan.py --закрепить hr.x",
                "python3 scripts/launch-plan.py --отметить id хорошо", "python3 scripts/launch-plan.py hr.x --json --прижить a b",
                "git -c diff.external=/tmp/evil.sh diff", "git -c core.fsmonitor=/tmp/e status",
                "git --config-env=core.pager=X log", "git --exec-path=/tmp/e status", "git -C /tmp/x -c core.pager=x log",
                "git -C /tmp/x commit -m x", "git -C /tmp/x push", "git -c core.x=y reset --hard"]:
        check(f"отказ: {cmd[:50]}", 2, code(bash(LEAD, cmd)))

    # Находка копии сети 11.11: управляющий не доходил до
    # скриптов, которые роль ему предписывает, — абсолютный путь, «cd корень &&», «2>&1;»
    # и дверь launch_plan_guard вне списка. Журнал ролей сервера: 202 таких отказа.
    # Поломка, что оставила бы зелёной: пускать любой абсолютный путь — ловят отказы ниже.
    print("управляющий: предписанные скрипты")
    for cmd in [f"python3 {ROOT}/scripts/who-writes.py", f"bash {ROOT}/scripts/model-for.sh код",
                f"python3 {ROOT}/scripts/launch-plan.py hr.x --json",
                f"cd {ROOT} && python3 scripts/who-writes.py",
                "python3 scripts/who-writes.py 2>&1; date", "ls /tmp > /dev/null; date",
                "python3 scripts/hooks/launch_plan_guard.py --door 'план устарел, режу сам'",
                f"python3 {ROOT}/scripts/hooks/launch_plan_guard.py --door 'план устарел'",
                "python3 scripts/hooks/agent_budget_guard.py --door 'исполнители уже кончились'"]:
        check(f"можно: {cmd[:60]}", 0, code(bash(LEAD, cmd)))
    for cmd in ["python3 /tmp/evil/scripts/who-writes.py", f"python3 {ROOT}/../scripts/who-writes.py",
                f"python3 {ROOT}/scripts/launch-plan.py --прижить hr.x a/b",
                "python3 scripts/hooks/launch_plan_guard.py --door x --selftest",
                "cd /tmp && rm -rf x", "python3 scripts/who-writes.py 2>&1; rm x"]:
        check(f"отказ: {cmd[:60]}", 2, code(bash(LEAD, cmd)))

    # Находки копий 23–24.11 (sample-34) и живые отказы управляющего 30.11: ожидание с пределом,
    # цепочка чистых чтений с «;» и «|» в кавычках, обратные кавычки в теле heredoc с
    # кавычечным маркером. Судится исполняемая часть команды, а не текст в кавычках.
    # Поломка, что оставила бы зелёной: пускать всё внутри bash -c или всё после timeout —
    # ловят отказы ниже (запись внутри bash -c, rm после timeout, тело heredoc без кавычек).
    print("управляющий: ожидание с пределом и данные в кавычках")
    for cmd in ["timeout 590 bash -c 'until grep -lq X /tmp/a /tmp/b; do sleep 20; done; echo found'",
                "timeout 5 bash -c 'until test -e /tmp/x; do sleep 1; done'",
                "timeout -s KILL 5 tail -n 0 -F /tmp/x",
                "git log --format='%h; %s|%an' -3 master; ls /var/log/harness/merge-queue/заявки; "
                "ls заявка; git log -1 --format='%H %s'",
                f"cat >> {J} <<'EOF'\nрешение: `git log` и $(date) — текст, не команда\nEOF",
                f"cat >> {J} <<\"EOF\"\nстрока с `обратными` кавычками\nEOF",
                f"echo \"a | b\" >> {J}", f"echo 'a; b && c' >> {J}",
                "cmp /tmp/a /tmp/b", "git cat-file -t HEAD", "ls 2>/dev/null"]:
        check(f"можно: {cmd.splitlines()[0][:60]}", 0, code(bash(LEAD, cmd)))
    for cmd in ["cat > f", "timeout 5 bash -c 'echo x > f'", "timeout 5 rm x",
                "timeout 5 bash -c 'until test -e /tmp/x; do rm y; done'",
                "timeout 5 sh -c 'git push'", "bash -c 'ls $(rm x)'", "bash -c \"ls $(rm x)\"",
                f"echo \"$(rm x)\" >> {J}", f"cat >> {J} <<EOF\n$(rm x)\nEOF",
                f"cat >> {J} <<EOF\n`rm x`\nEOF",
                "echo '<<EOF'\nrm x\nEOF", "echo '<' ; rm x", "echo x > ';'", "ls <(rm x)",
                "git log --format='%h'; rm x", "bash --rcfile /tmp/e -c ls"]:
        check(f"отказ: {cmd.splitlines()[0][:60]}", 2, code(bash(LEAD, cmd)))

    # Ревью П2 (30.11): команда из списка чтения пишет своим флагом, журнал решений — только
    # .tasks/<id>/журнал.md, маркер heredoc «\E» тоже в кавычках, «#» открывает комментарий.
    # «ls <(rm ls)» без проверки «<(» прошёл бы: слово после «<» съедается как имя файла.
    print("управляющий: запись флагом, путь журнала, комментарий")
    for cmd in ["find . -name '*.md' -newer /tmp/a", "git branch --show-current", "git branch -a -v",
                "sort -u /tmp/a", "git log --oneline -5 --grep=\"(П\"", "ls  # заметка", "ls # <<E",
                f"cat >> {J} <<\\E\nстрока $(date)\nE","echo x >> .tasks/hr.x/журнал.md"]:
        check(f"можно: {cmd.splitlines()[0][:60]}", 0, code(bash(LEAD, cmd)))
    for cmd in ["find . -exec rm {} \\;", "find . -execdir rm {} +", "find . -delete", "find . -fprint /tmp/f",
                "sort -o f x", "sort -uo f x", "rg --pre /tmp/e x", "git log --output=f", "git diff --output f",
                "git branch -D x", "git branch newb", "git branch -f master HEAD~1",
                "echo x >> /etc/журнал.md", "echo x >> ../журнал.md", "echo x >> .tasks/../журнал.md",
                f"echo x > {LOGS}/../../../var/www/project/a.py",
                "cat <<\\E\nx\nE\nrm y", "ls # <<E\nrm y", "ls <(rm ls)", f"echo >({LOGS}/e.sh)"]:
        check(f"отказ: {cmd.splitlines()[0][:60]}", 2, code(bash(LEAD, cmd)))

    # Живой дефект 08.12: дверь бюджета помощников, которую карточка велит открывать перед
    # запуском, идёт с присвоением HARNESS_TASK= — сторож судил «HARNESS_TASK=x» как команду
    # вне списка, и законной двери не было. Поломка, что оставила бы зелёной: пускать любое
    # присвоение или любое после HARNESS_TASK= — ловят отказы ниже.
    print("управляющий: присвоение для двери бюджета")
    for cmd in ["HARNESS_TASK=hr.x python3 scripts/hooks/agent_budget_guard.py --door 'кончились'",
                f"HARNESS_TASK='hr.x' python3 {ROOT}/scripts/hooks/agent_budget_guard.py --door 'x'",
                "env HARNESS_TASK=hr.x python3 scripts/hooks/agent_budget_guard.py --door 'x'"]:
        check(f"можно: {cmd[:60]}", 0, code(bash(LEAD, cmd)))
    for cmd in ["HARNESS_TASK=x python3 -c 'open(\"f\", \"w\")'", "FOO=1 bash -c 'echo > f'",
                "FOO=1 python3 scripts/hooks/agent_budget_guard.py --door x",
                "PYTHONPATH=/tmp/e HARNESS_TASK=x python3 scripts/hooks/agent_budget_guard.py --door x",
                "HARNESS_TASK=x python3 scripts/who-writes.py",
                "HARNESS_TASK=x python3 scripts/hooks/agent_budget_guard.py --door x --selftest",
                "HARNESS_TASK=x rm f", "HARNESS_TASK=x", "env -i HARNESS_TASK=x rm f",
                "env HARNESS_TASK=x bash -c 'echo > f'"]:
        check(f"отказ: {cmd[:60]}", 2, code(bash(LEAD, cmd)))

    print("управляющий: Agent")
    check("harness-worker с моделью — можно", 0,
          code(call(LEAD, "Agent", subagent_type=WORK, model="sonnet", prompt="p")))
    check("harness-worker без модели — отказ", 2,
          code(call(LEAD, "Agent", subagent_type=WORK, prompt="p")))
    check("general-purpose — отказ", 2,
          code(call(LEAD, "Agent", subagent_type="general-purpose", model="sonnet", prompt="p")))
    check("без типа — отказ", 2, code(call(LEAD, "Agent", model="sonnet", prompt="p")))

    # Т6 (спека §3, Р-3): очередь слияния и счётчик трения
    # управляющему разрешены ДАННЫМИ helper-roles.yaml → скрипты; ручной merge — нет.
    # Поломка, что оставила бы зелёной: разрешить git merge/rebase целиком — ловят отказы ниже.
    print("управляющий: очередь слияния")
    for cmd in ["python3 scripts/merge-queue.py worktree-agent-x",
                "python3 scripts/merge-queue.py worktree-agent-x --json",
                "python3 scripts/merge-queue.py --убрать",
                "python3 scripts/commit-friction.py --дней 3 --json"]:
        check(f"можно: {cmd}", 0, code(bash(LEAD, cmd)))
    for cmd in ["git merge worktree-agent-x", "git merge --ff-only worktree-agent-x",
                "git rebase master", "git -C /var/www/project merge worktree-agent-x"]:
        check(f"отказ: {cmd}", 2, code(bash(LEAD, cmd)))

    print("исполнитель")
    check("Agent — отказ", 2, code(call(WORK, "Agent", subagent_type=WORK, model="sonnet")))
    check("Task — отказ", 2, code(call(WORK, "Task", subagent_type="Explore")))
    check("Edit — можно", 0, code(call(WORK, "Edit", file_path="/a.py")))
    check("Bash rm — можно", 0, code(bash(WORK, "rm /tmp/x")))

    print("прочие")
    n0 = len(rows(logs))
    check("смена (нет agent_type) — Edit", 0, code({"tool_name": "Edit", "tool_input": {"file_path": "/a"}}))
    check("смена — Agent general-purpose", 0,
          code({"tool_name": "Agent", "tool_input": {"subagent_type": "general-purpose"}}))
    check("чужой тип — Edit", 0, code(call("Explore", "Edit", file_path="/a")))
    check("прочие следа не оставляют", n0, len(rows(logs)))

    print("журнал")
    allr = rows(logs)
    check("журнал не пуст", True, len(allr) > 20)
    d = [r["data"] for r in allr if r.get("event") == "role.decision"]
    check("все строки — role.decision", len(allr), len(d))
    check("в строке роль, инструмент, решение, причина", True,
          bool(d) and all({"роль", "инструмент", "решение", "причина"} <= set(x) for x in d))
    check("есть и отказы, и пропуски", {"отказ", "пропуск"}, {x["решение"] for x in d})
    check("у отказа причина не пуста", True, all(x["причина"] for x in d if x["решение"] == "отказ"))

    print("сбои")
    logs2 = Path(tmp) / "l2"
    logs2.mkdir()
    check("битый вход — код 0", 0, run(logs2, None, raw="{не json")[0])
    check("нет таблицы — код 0", 0,
          run(logs2, call(LEAD, "Edit", file_path="/a"), roles=Path(tmp) / "net.yaml")[0])
    check("оба сбоя — строки skipped", ["skipped", "skipped"], [r["outcome"] for r in rows(logs2)])

print(f"\nПроверок: {checked}, упало: {failed}")
sys.exit(1 if failed else 0)
