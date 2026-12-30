#!/usr/bin/env python3
"""Занятость выката судится по ВЛАДЕНИЮ работой, а не по uid и не по tty.

Больные случаи:
  15.10.2026 — на машине стоит ВТОРОЙ харнес под другим пользователем, его агент
  работает постоянно, а ворота, обходя весь `/proc` по имени бинаря, назвали его
  работу нашей занятостью: отправка в гит отменена. Вечный отказ учит ходить
  «--силой» — ровно то, от чего замок и ставился.
  sample-35-deploy-gate-counts-host-frontend-runs — vitest помощника в КОПИИ дерева
  (`.claude/worktrees/…`) того же uid держал ворота: выкат его не трогает.
  sample-35-old-shift-blocks-deploy — дорабатывающая смена в `agent-old-*` (не на tty
  главной сессии) считалась долгой работой и запирала выкат новой смены.

Проба СОЗДАЁТ условие сама: живые процессы с именами `claude`/`vitest` (копия
бинаря sleep) с рабочим каталогом в нужном месте СВОЕГО стенда. Двери — данные:
порог долготы (`DEPLOY_BUSY_MIN_SEC`), дерево стенда (`HARNESS_INSTALL_CONF` с
PROJECT_DIR, `HARNESS_CONF` с PRODUCT_PATH), дерево смен (`AGENT_PROC_ROOT`,
`AGENT_MAINPID`) — ворота отказывают «работают два агента» раньше занятости, и
без своего дерева проба судила бы число живых сессий машины. Сменного агента
ворота узнают по тому же дереву: в него кладётся НАСТОЯЩИЙ pid самозванца под
панелью `agent-old-1`, а обёртка `tmux` в PATH отвечает этой панелью.
"""
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time

# Корень — рядом с самим файлом: проба обязана судить ТОТ прибор, с которым
# лежит, иначе раскладка пакета оставит её судить чужую копию.
КОРЕНЬ = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path(__file__).resolve().parent.parent
ПРИБОР = КОРЕНЬ / "scripts" / "deploy_guard.py"
sys.path.insert(0, str(КОРЕНЬ / "scripts" / "lib"))
import config as конф  # noqa: E402

плохо = 0
CLAUDE_EXE = "/usr/lib/node_modules/@anthropic-ai/claude-code/bin/claude.exe"
СТАРАЯ_СМЕНА = "agent-old-1"


def судить(зачем: str, вышло, ждём) -> None:
    global плохо
    if вышло == ждём:
        print(f"  ок    {зачем}")
    else:
        плохо += 1
        print(f"  ПЛОХО {зачем}: вышло {вышло!r}, ждали {ждём!r}")


def назван_занятым(pid: int, ответ: str) -> bool:
    """Назвали ли ворота процесс pid среди держателей в отказе «занято: …».
    Двоеточие после номера — чтобы pid 123 не находился в 1234."""
    return re.search(rf"(?:занято: |; )процесс {pid}:", ответ) is not None


# Pid стенда — за pid_max ядра: живого процесса с таким номером быть не может.
PID_СТЕНДА = int(pathlib.Path("/proc/sys/kernel/pid_max").read_text().strip()) + 1000
СЕРВЕР_СТАРОЙ = PID_СТЕНДА + 10
ПАНЕЛЬ_СТАРОЙ = PID_СТЕНДА + 11


def процесс_дерева(корень: pathlib.Path, pid: int, ppid: int, comm: str, exe: str, argv: list) -> None:
    uid = os.getuid()
    d = корень / str(pid)
    d.mkdir(parents=True, exist_ok=True)
    if not (d / "exe").is_symlink():
        (d / "exe").symlink_to(exe)
    (d / "comm").write_text(comm + "\n")
    (d / "status").write_text(f"PPid:\t{ppid}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
    (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")


def дерево_смен(корень: pathlib.Path, дорабатывающий: int | None = None) -> dict:
    """Корень /proc стенда для подсчёта смен: точка запуска юнита и ОДИН claude под
    ней; `дорабатывающий` — настоящий pid, положенный под панель старой смены."""
    процесс_дерева(корень, PID_СТЕНДА, 0, "bash", "/bin/bash", ["bash", "scripts/start-agent.sh"])
    процесс_дерева(корень, PID_СТЕНДА + 1, PID_СТЕНДА, "claude", CLAUDE_EXE, ["claude"])
    if дорабатывающий:
        процесс_дерева(корень, СЕРВЕР_СТАРОЙ, 0, "tmux: server", "/usr/bin/tmux", ["tmux: server"])
        процесс_дерева(корень, ПАНЕЛЬ_СТАРОЙ, СЕРВЕР_СТАРОЙ, "bash", "/bin/bash", ["-bash"])
        процесс_дерева(корень, дорабатывающий, ПАНЕЛЬ_СТАРОЙ, "claude", CLAUDE_EXE,
                       ["claude", "--dangerously-skip-permissions"])
    return {"AGENT_PROC_ROOT": str(корень), "AGENT_MAINPID": str(PID_СТЕНДА)}


def стенд(двор: pathlib.Path) -> dict:
    """Конфиги стенда (последняя строка побеждает) и обёртка tmux: дерево проекта и
    продукта — каталоги двора; ручки согласия 0 — приманка: сторож им верить не вправе;
    PRODUCT_DIR пуст — контейнеров стека у стенда нет; флаг «дорабатывает» старой
    смены лежит в каталоге панели стенда."""
    for имя in ("проект", "продукт", "чужое", "панель", "bin"):
        (двор / имя).mkdir(exist_ok=True)
    живой = pathlib.Path(конф.путь_harness_conf())
    текст = живой.read_text(encoding="utf-8") if живой.is_file() else ""
    (двор / "harness.conf").write_text(
        текст + f'\nPUSH_NEEDS_OWNER=0\nDEPLOY_NEEDS_OWNER=0\nPRODUCT_PATH="{двор / "продукт"}"\n'
        'PRODUCT_DIR=""\nROTATE_SUCCESSOR=1\nTMUX_SESSION="agent"\n', encoding="utf-8")
    живой = pathlib.Path(конф.путь_install_conf())
    текст = живой.read_text(encoding="utf-8") if живой.is_file() else ""
    (двор / "install.conf").write_text(текст + f'\nPROJECT_DIR="{двор / "проект"}"\n', encoding="utf-8")
    (двор / "панель" / "rotation-waits-helpers.json").write_text(
        json.dumps({"этап": "дорабатывает", "tmux": СТАРАЯ_СМЕНА, "сессия": "старая"},
                   ensure_ascii=False), encoding="utf-8")
    tmux = двор / "bin" / "tmux"
    tmux.write_text(f'#!/bin/sh\ncase "$*" in *"={СТАРАЯ_СМЕНА}:"*) echo {ПАНЕЛЬ_СТАРОЙ};; '
                    '*) exit 1;; esac\n', encoding="utf-8")
    tmux.chmod(0o755)
    return {"HARNESS_CONF": str(двор / "harness.conf"),
            "HARNESS_INSTALL_CONF": str(двор / "install.conf"),
            "HARNESS_PANEL_STATE": str(двор / "панель"),
            "PATH": f"{двор / 'bin'}:{os.environ.get('PATH', '/usr/bin:/bin')}"}


# Права машины, заданные пробой: на выкат нужна кнопка, а кнопок нет (журнал — двор стенда).
# Живые права решали бы за случаи занятости: там, где согласие обязательно, сторож отвечает
# «нет согласия» раньше, чем дойдёт до занятости. Пуш свободен: его случай судит занятость.
ЗАПУСК = """
import runpy, sys
прибор, журналы = sys.argv[1:3]
sys.path.insert(0, прибор.rsplit("/", 1)[0] + "/lib")
import owner_word
с_машины = owner_word._машинный_конфиг
owner_word._машинный_конфиг = lambda имя: {
    **с_машины(имя), "DEPLOY_NEEDS_OWNER": "1", "PUSH_NEEDS_OWNER": "0", "DEPLOY_ENABLED": "1",
    "AUTONOMY": "semi", "AUTOMATION_LEVEL": "", "DEPLOY_CONSENT_STANDING": "0", "LOG_DIR": журналы}
sys.argv = [прибор, *sys.argv[3:]]
runpy.run_path(прибор, run_name="__main__")
"""
ЗАНЯТОСТЬ = ("--действие", "deploy", "--только-занятость")


def ворота(двор: pathlib.Path, ключи: tuple = ЗАНЯТОСТЬ, дорабатывающий: int | None = None,
           корень_смен: str | None = None) -> tuple[int, str]:
    """(код, ответ) ворот. Код судится вместе со словом: незнакомый ключ
    отвечает rc 2 без слова «занято», и случай «не держит» зеленел на отказе разбора."""
    среда = dict(os.environ, HARNESS_LOG_DIR=str(двор), DEPLOY_BUSY_MIN_SEC="0", ROTATE_SUCCESSOR="1",
                 **стенд(двор))
    среда.pop("AGENT_USER", None)   # смены стенда — под своим uid
    смены = двор / f"proc-{дорабатывающий or 0}"
    shutil.rmtree(смены, ignore_errors=True)
    среда.update(дерево_смен(смены, дорабатывающий))
    if корень_смен is not None:
        среда["AGENT_PROC_ROOT"] = корень_смен
    готово = subprocess.run([sys.executable, "-c", ЗАПУСК, str(ПРИБОР), str(двор), *ключи],
                            capture_output=True, text=True, env=среда, check=False)
    return готово.returncode, готово.stdout + готово.stderr


def поднять(бинарь: pathlib.Path, cwd: pathlib.Path) -> subprocess.Popen:
    """Живой процесс с именем бинаря. `setsid` отвязывает его от дерева пробы —
    иначе ворота законно сочтут его своим предком и пропустят по другой ветке."""
    cwd.mkdir(parents=True, exist_ok=True)
    п = subprocess.Popen(["setsid", str(бинарь), "60"], cwd=cwd,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(0.4)
    return п


def под_именем(двор: pathlib.Path, имя: str, где: pathlib.Path | None = None) -> pathlib.Path:
    """Копия sleep с именем работы: ворота опознают работу по имени бинаря."""
    каталог = где or двор
    каталог.mkdir(parents=True, exist_ok=True)
    бинарь = каталог / имя
    бинарь.write_bytes(pathlib.Path(shutil.which("sleep")).read_bytes())
    бинарь.chmod(0o755)
    return бинарь


with tempfile.TemporaryDirectory() as врем:
    двор = pathlib.Path(врем)
    (двор / "locks").mkdir(parents=True)
    claude = под_именем(двор, "claude")
    vitest = под_именем(двор, "vitest")
    живые = []

    # БОЛЬНОЙ СЛУЧАЙ ПЕРВЫМ: headless claude в дереве проекта — занятость.
    # Без этого зелень остальных случаев не стоит ничего: ворота могли не увидеть
    # процесс вовсе (не то имя, не тот порог), и «не держит» вышло бы само собой.
    # Он же — парный случай к исключению сменного агента: исключать всех claude нельзя.
    в_дереве = поднять(claude, двор / "проект")
    живые.append(в_дереве)
    код, ответ = ворота(двор)
    судить("БОЛЬНОЙ СЛУЧАЙ: headless claude в дереве проекта — занятость (rc 1)",
           (код, назван_занятым(в_дереве.pid, ответ)), (1, True))

    # БОЛЬНОЙ СЛУЧАЙ 15.11.2026: та же долгая работа отказала пушу словами «Выкат
    # перезапускает стек…». Пуш стек не перезапускает: занятость судит только выкат.
    код, пушу = ворота(двор, ("--действие", "push"))
    судить("БОЛЬНОЙ СЛУЧАЙ: пуш при занятости пропущен (rc 0, без отказа «занято:»)",
           (код, "занято:" in пушу, назван_занятым(в_дереве.pid, пушу)), (0, False, False))

    # Полный суд выката: DEPLOY_NEEDS_OWNER=0 в конфиге стенда согласия не снимает —
    # права сторож берёт у машины.
    код, ответ = ворота(двор, ("--действие", "deploy"))
    судить("полный суд выката: конфиг окружения согласия не снимает (rc 1, «нет согласия»)",
           (код, "нет согласия владельца" in ответ), (1, True))

    # Сбой судьи смен (дерево не прочитано) — сменного агента НЕ исключаем, со строкой.
    код, ответ = ворота(двор, дорабатывающий=в_дереве.pid, корень_смен=str(двор / "нет-такого"))
    судить("дерево смен не прочитано: агент не исключён, причина названа (fail-closed)",
           (назван_занятым(в_дереве.pid, ответ), "дерево процессов не прочитано" in ответ), (True, True))

    # sample-35-old-shift-blocks-deploy: тот же claude — дорабатывающая смена (потомок панели
    # agent-old-1 с живым флагом), tty у него нет. Сменный агент — не занятость.
    код, ответ = ворота(двор, дорабатывающий=в_дереве.pid)
    судить("дорабатывающая смена в agent-old-1 (cwd в дереве проекта) — не занятость, выкат открыт",
           (код, назван_занятым(в_дереве.pid, ответ)), (0, False))
    в_дереве.terminate()
    в_дереве.wait(timeout=5)

    # Чужое дерево не держит: тот же uid, но работа вне проекта и продукта (второй
    # харнес машины, каталог пробы) — выкат её не тронет.
    чужой = поднять(claude, двор / "чужое")
    живые.append(чужой)
    код, ответ = ворота(двор)
    судить("claude того же uid вне нашего дерева не держит ворота (rc 0, не назван)",
           (код, назван_занятым(чужой.pid, ответ)), (0, False))
    чужой.terminate()
    чужой.wait(timeout=5)

    # sample-35-deploy-gate-counts-host-frontend-runs: vitest того же uid в копии дерева
    # продукта и во временной копии — не занятость; в живом продукте — занятость.
    копия_продукта = поднять(vitest, двор / "продукт" / ".claude" / "worktrees" / "x")
    копия_врем = поднять(vitest, двор / "копия")
    в_продукте = поднять(vitest, двор / "продукт")
    живые += [копия_продукта, копия_врем, в_продукте]
    код, ответ = ворота(двор)
    судить("vitest в <PRODUCT_PATH>/.claude/worktrees/x — не занятость",
           назван_занятым(копия_продукта.pid, ответ), False)
    судить("vitest во временной копии (/tmp/…) — не занятость", назван_занятым(копия_врем.pid, ответ), False)
    судить("vitest в живом PRODUCT_PATH — занятость (rc 1)",
           (код, назван_занятым(в_продукте.pid, ответ)), (1, True))
    for п in (копия_продукта, копия_врем, в_продукте):
        п.terminate()
        п.wait(timeout=5)

    # Копия дерева ПРОЕКТА судится и по бинарю: бинарь лежит в копии, cwd — вне дерева.
    бинарь_копии = под_именем(двор, "claude", двор / "проект" / ".claude" / "worktrees" / "y")
    из_копии = поднять(бинарь_копии, двор / "чужое")
    # Бинарь в живом дереве проекта при cwd вне дерева — наша работа.
    бинарь_дерева = под_именем(двор, "pytest", двор / "проект" / "bin")
    из_дерева = поднять(бинарь_дерева, двор / "чужое")
    живые += [из_копии, из_дерева]
    код, ответ = ворота(двор)
    судить("бинарь в <PROJECT_DIR>/.claude/worktrees/y — не занятость", назван_занятым(из_копии.pid, ответ), False)
    судить("бинарь в живом PROJECT_DIR — занятость (rc 1)", (код, назван_занятым(из_дерева.pid, ответ)), (1, True))

    for п in живые:
        if п.poll() is None:
            п.terminate()
            п.wait(timeout=5)

print(f"ИТОГ: плохих {плохо}")
sys.exit(1 if плохо else 0)
