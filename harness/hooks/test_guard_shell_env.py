#!/usr/bin/env python3
"""Проба сторожа команд: печать своего окружения, сигнал агенту, тяжёлые команды копии.

Стенд и вызов судьи — из test_guard_bash.py.

    python3 scripts/hooks/test_guard_shell_env.py [--случай окружение|сигнал|тяжёлое]
Код возврата: 0 — зелёная, 1 — красная.
"""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_guard_bash as base  # noqa: E402


def check_own_environment() -> tuple[int, int]:
    """Окружение самой оболочки: в нём токены сессии. Печать целиком — отказ, запуск команды с переменной — нет."""
    refused = [
        "env", "printenv", "export -p", "export", "set", "declare -p", "env | sort", "env -0", "env -u HOME", "/usr/bin/env",
        "sudo env", "A=1 env", "nohup env", "nice -n 10 env", "setsid env", "stdbuf -oL env", "ionice -c 3 env", "\\env", "cd /tmp && env", "if true; then env; fi", "{ env; }", "(env)", "env 2>/dev/null",
        "env > /tmp/snimok.txt", "X=$(env)", "echo `env`", 'echo "$(env)"', "bash -c 'env'", "bash -c 'set'", "ssh srv env",
        "printenv CLAUDE_CODE_MESSAGING_TOKEN", "env | grep -i token", "env | grep HARNESS", "set | head -50", "export -p | tee /tmp/x",
        "ps eww", "ps eww -p 1", "ps auxe", "ps e -ef", "ps auxeww | grep claude", "ps -p 1 e", "ps -o pid,args -p 1 eww", "sudo ps eww",
        "tac /proc/1/environ", "rev /proc/self/environ", "nl /proc/7/environ", "docker exec app tac /proc/1/environ",
    ]
    allowed = [
        "env A=1 python3 x.py", "nice -n 19 env A=1 ls", "setsid nohup env A=1 ls", "env -i PATH=/bin ls", "env -i bash x.sh", "env -i bash -c 'set -e; ls'", "env -u HOME ls", "sudo env A=1 ls", "printenv PATH", "printenv HOME LANG",
        "env | cut -d= -f1", "env | cut -d= -f1 | sort", "env | wc -l", "env | grep -c TOKEN", "env | grep '^PATH='", "env >/dev/null",
        "set -euo pipefail", "set +x", "set -o pipefail", "export X=1 && ls", "set -a; . ./x.conf; set +a", "set -- a b", "export A=1", "export PATH", "declare -A m", "declare -f",
        "ps", "ps aux", "ps -ef", "ps -eo pid,args", "ps axo pid,etime", "ps axo etime", "ps -eww", "ps -C env", "ps aux --sort etime", "ps -p 1 -o etime",
        "ps auxe | wc -l", "case $x in env) ls;; set) pwd;; esac", "echo env", "echo 'a; env'", "grep -rn env scripts", "ls env",
        "git commit -m 'текст\nenv\nps eww'", "cat > /tmp/z.md <<'E'\nenv\nps eww\nE", "which env", "python3 -m venv env",
        "docker compose --env-file .env up -d api",
    ]
    with tempfile.TemporaryDirectory(prefix="проба-окружения-") as yard:
        env = base._стенд_правил(yard)
        bad, paths = base._judge_cases([(2, c, c) for c in refused] + [(0, c, c) for c in allowed], env, "своё окружение")
    for want, cmd in ((True, "env"), (True, "cd /tmp && env | sort"), (True, "printenv"), (True, "export -p"), (True, "ps eww -p 1"),
                      (True, "ps auxe"), (False, "env A=1 ls"), (False, "ps aux"), (False, "ps -ef"), (False, "set -e"),
                      (False, "env -i bash x.sh"), (False, "set +x"), (False, "export X=1"), (False, "set -euo pipefail")):
        got = base.ГВАРД._окружение_на_вид(cmd)
        bad += got != want
        paths += 1
        print(f"  {'ок ' if got == want else 'ПЛОХО'} ждали={want} получили={got}  своё окружение, срок: {cmd}")
    # Повтор ключей не разгоняет разбор степенью: без срока сторож молчал бы, а с ним — отказывал.
    for text in ("env " + "-u A=1 " * 400 + "ls", "env " + "--chdir " * 400 + "/ ls", "sudo " + "-n sudo " * 400 + "ls",
                 "env " + "-uA " * 400 + "ls", "ps " + "ax " * 400, "nice " + "-n 1 nice " * 400 + "ls"):
        began = time.monotonic()
        base.ГВАРД._own_environment(text)
        base.ГВАРД._окружение_на_вид(text)
        spent = time.monotonic() - began
        bad += spent > 2
        paths += 1
        print(f"  {'ок ' if spent <= 2 else 'ПЛОХО'} своё окружение, скорость: {text[:24]}… за {spent:.2f} с")
    return bad, paths


def check_agent_kill() -> tuple[int, int]:
    """Сигнал агенту — уход без смены; свой процесс из рабочего каталога помощника агентом не считается."""
    work = "/tmp/claude-1004/-var-www-p/aa-bb/scratchpad"
    cases = [(2, c, c) for c in (
        "pkill -f claude", "pkill claude", "killall claude", "pkill -9 -f 'claude --resume'", "pkill -f /home/user/.local/bin/claude",
        "pkill -f /opt/claude/cli.js", "pkill -f /home/user/.claude/local/cli.js", f"pkill -f {work}/[m]1.txt claude",
        "pkill -f /tmp/claude-1004", "pkill -f '/tmp/claude-1004/.*'", "pkill -f '/tmp/claude-1004/.[a]'")]
    cases += [(0, c, c) for c in (f"pkill -f {work}/[m]1.txt", f"pkill -TERM -f '{work}/[s]erver.py --port 1'",
                                  "pkill -f /var/www/p/.claude/worktrees/agent-a1/scripts/[s]rv.py")]
    with tempfile.TemporaryDirectory(prefix="проба-сигнала-") as yard:
        return base._judge_cases(cases, base._стенд_правил(yard), "сигнал агенту")


def check_heavy_commands() -> tuple[int, int]:
    """HEAVY_COMMANDS: команда из списка копии идёт только через общий пул; пустой ключ правило выключает."""
    listed = 'HEAVY_COMMANDS="scripts/train.py; npm run build; docker compose build; pytest"\n'
    refused = ["python3 scripts/train.py --epochs 3", "python3 -u /var/www/p/scripts/train.py", "./scripts/train.py", "npm run build",
               "cd web && npm run build", "timeout 900 npm run build", "bash -c 'npm run build'", "docker compose -f a.yml build api",
               "nice -n 10 python3 scripts/train.py", "bash scripts/heavy-slot.sh -- true; npm run build"]
    allowed = ["bash scripts/heavy-slot.sh -- python3 scripts/train.py", "bash scripts/heavy-slot.sh -- npm run build",
               "bash scripts/heavy-slot.sh -- bash -c 'npm run build'", "setsid nohup bash scripts/heavy-slot.sh -- npm run build > /tmp/o.log 2>&1 < /dev/null &",
               "npm run lint", "npm run", "cat scripts/train.py", "grep -n x scripts/train.py", "python3 scripts/retrain.py", "echo 'npm run build'",
               "docker compose logs build"]
    bad = paths = 0
    for keys, cases in ((listed, [(2, c, c) for c in refused] + [(0, c, c) for c in allowed]),
                        ('HEAVY_COMMANDS=""\n', [(0, "ключ пуст: " + c, c) for c in refused]),
                        ("", [(0, "ключа нет: npm run build", "npm run build")])):
        with tempfile.TemporaryDirectory(prefix="проба-тяжёлого-") as yard:
            b, n = base._judge_cases(cases, base._стенд_правил(yard, keys), "тяжёлая команда")
        bad, paths = bad + b, paths + n
    with tempfile.TemporaryDirectory(prefix="проба-тяжёлого-") as yard:
        _, text = base._зов_хука("Bash", {"command": "cd web && npm run build --prod"}, base._стенд_правил(yard, listed), "")
    named = "bash scripts/heavy-slot.sh -- npm run build --prod" in text
    print(f"  {'ок ' if named else 'ПЛОХО'} тяжёлая команда: отказ называет готовую строку вызова")
    return bad + (not named), paths + 1


GROUPS = {"окружение": check_own_environment, "сигнал": check_agent_kill, "тяжёлое": check_heavy_commands}


def main(argv: list[str]) -> int:
    chosen = [argv[1]] if argv[:1] == ["--случай"] else list(GROUPS)
    bad, paths = map(sum, zip(*(GROUPS[name]() for name in chosen)))
    print(f"падений {bad} из {paths} путей")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
