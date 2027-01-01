#!/usr/bin/env python3
"""Пробы очереди слияния scripts/merge-queue.py — до кода (Т1).

Спека задачи §4 (контракт, шаги 1–7, коды 0–9), §7 Т1 а…о.
Что проба ждёт от кода (сверх спеки):
  * корни: проект — PROJECT_DIR из install.conf (HARNESS_INSTALL_CONF), пакет —
    config.katalog_paketa() (HARNESS_STARTER); cwd пробы — не проект;
  * ключи MERGE_QUEUE_RETRIES, MERGE_QUEUE_WAIT_MIN — из HARNESS_CONF;
  * замок, журнал и запомненные пути — под LOG_DIR / HARNESS_LOG_DIR;
  * `--json` — ровно один объект на stdout {код, итог, ветка, sha_до, sha_после, файлов,
    пакет_файлов, ожидание_с, ворота_с, повторов, конфликт, оставлено};
  * без --json — строка `merge-queue: <итог> <ветка> <sha-до>..<sha-после>`, имена файлов
    конфликта — в stdout;
  * ворота — `bash scripts/pre-commit-gate.sh` во временном дереве `.claude/worktrees/mq-*`
    проекта, с окружением вызова (заглушка стенда читает LOG_DIR и MQ_STUB_*);
  * `--убрать`: `mq-*` старше часа — по mtime каталога дерева;
  * журнал merge-queue.jsonl: src scripts/merge-queue.py, event mq.<итог>, outcome ok при
    коде 0, иначе error; `mq.откат` — data называет путь.
Стенд на каждый случай: git-проект (master, .gitignore с .claude/worktrees/, .gitattributes с
union для журнала правок) и git-пакет; дерево помощника — `git worktree add -b
worktree-agent-<x> <проект>/.claude/worktrees/agent-<x>`. Заглушка ворот пишет, какое дерево
и какие файлы видела, краснеет по файлу GATE_RED в дереве, по MQ_STUB_SLEEP спит, по
MQ_STUB_MOVE делает пустой коммит в master основного (master ушёл).
Механизм — рядом или HARNESS_MERGE_QUEUE (дверь для мутаций копии). Копию класть в каталог,
где её соседи — символьные ссылки на scripts/* (`ln -s scripts/* <каталог>/`, кроме самого
merge-queue.py): механизм грузит их от своего HERE.

Ворота по изменённым файлам (спека поезда выпусков §7, фаза 4): после
pre-commit-gate.sh очередь берёт выбор `select-checks.py` (рядом с механизмом, как
compare-with-package.py; корень — временное дерево вершины) по файлам master..<вершина> и,
если выбор не пуст, гоняет в том же дереве `bash scripts/gates.sh --только "<имена через |>"`.
Стенд кладёт в проект заглушку gates.sh (объявления как у боевого — их разбирает настоящий
select-checks; исполняет только названные --только, пишет $LOG_DIR/stub-gates-sh.log, по
MQ_STUB_GATES_SLEEP спит), mechanisms.yaml и release-train.yaml (`выбор: {потолок_мин}`,
`всегда_всё`). Красный выбор — код 3; дольше потолка — код 3 с причиной «не дошли»; запись
merge-queue.jsonl и --json несут `выбор` (имена), `выбор_с`, `дерево` (дерево вершины).

Прогон: python3 scripts/test_merge_queue.py
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from stand import git_with, with_imports  # noqa: E402
# Дверь мутаций копии. Копии нужен каталог с соседями-ссылками: механизм берёт их от своего
# HERE — lib/ (LIB_DIR), select-checks.py (выбор ворот), compare-with-package.py (сверка с
# пакетом), install-new.py (перенос в пакет), git-commit-locked.sh (коммит карты). Голая копия
# вне scripts/ краснеет и без мутации (20 неудач из 29 на lq1), и мутант «убит» ложно.
QUEUE = Path(os.environ.get("HARNESS_MERGE_QUEUE") or HERE / "merge-queue.py")


def queue_files() -> list[Path]:
    """Точка входа и её части: текст очереди живёт в них вместе."""
    return [QUEUE, *sorted((QUEUE.parent / "lib").glob("merge_queue_*.py"))]


def queue_text() -> str:
    return "".join(path.read_text(encoding="utf-8") for path in queue_files())
HEAL_HOOK = HERE / "post-commit-heal-index.sh"
JOURNAL = "docs/ИЗМЕНЕНИЯ-ПАКЕТА.md"
RETRIES = 3
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
STUB_GATE = """#!/usr/bin/env bash
# Заглушка ворот стенда: что видела — в журнал; краснеет по GATE_RED.
# Сверка одной карты (--devmap-only) — не ворота: своя строка в stub-devmap.log.
if [ "${1:-}" = "--devmap-only" ]; then
  echo "$2" >> "$LOG_DIR/stub-devmap.log"
  [ -z "${MQ_STUB_DEVMAP_RED:-}" ] || { echo "[dev-map] ✗ стенд: карта красная"; exit 1; }
  exit 0
fi
# Гейты, которые runner не судит (--здесь), — тоже своя строка; краснеют по GATE_RED_HERE.
if [ "${1:-}" = "--здесь" ]; then
  echo "== $PWD" >> "$LOG_DIR/stub-here.log"
  if [ -n "${MQ_STUB_HERE_SLEEP:-}" ]; then sleep "$MQ_STUB_HERE_SLEEP"; fi
  if [ -f GATE_RED_HERE ]; then cat GATE_RED_HERE; exit 1; fi
  exit 0
fi
{
  echo "== $PWD"
  for f in a.txt b.txt; do [ -f "$f" ] && echo "$f: $(cat "$f")"; done
} >> "$LOG_DIR/stub-gate.log"
# Метка пачки, какой её видит прогон: по ней пробы судят «причина_раунда».
mark="$LOG_DIR/merge-queue/пачка-идёт.json"
if [ -f "$mark" ]; then { cat "$mark"; echo; } >> "$LOG_DIR/stub-marks.log"; fi
if [ -n "${MQ_STUB_SLEEP:-}" ]; then sleep "$MQ_STUB_SLEEP"; fi
if [ -n "${MQ_STUB_MOVE:-}" ]; then
  env -u GIT_DIR -u GIT_INDEX_FILE -u GIT_WORK_TREE \\
    git -C "$MQ_STUB_MOVE" commit -q --allow-empty -m "master ушёл"
fi
# MQ_STUB_MOVE_ONCE=<проект>:<путь>: один раз за стенд master получает коммит этого файла.
# MQ_STUB_MOVE_TEXT — что дописать (без ключа — «# сдвиг master»).
if [ -n "${MQ_STUB_MOVE_ONCE:-}" ] && [ ! -e "$LOG_DIR/stub-moved-once" ]; then
  : > "$LOG_DIR/stub-moved-once"
  proj="${MQ_STUB_MOVE_ONCE%%:*}"; rel="${MQ_STUB_MOVE_ONCE#*:}"
  echo "${MQ_STUB_MOVE_TEXT:-# сдвиг master}" >> "$proj/$rel"
  env -u GIT_DIR -u GIT_INDEX_FILE -u GIT_WORK_TREE \\
    git -C "$proj" commit -q -m "master сдвинут: $rel" -- "$rel"
fi
# MQ_STUB_MOVE_FILE: чужой коммит с файлом в master основного — один раз (метка в LOG_DIR),
# иначе повтор очереди сдвигал бы master снова.
if [ -n "${MQ_STUB_MOVE_FILE:-}" ] && [ ! -e "$LOG_DIR/stub-moved" ]; then
  : > "$LOG_DIR/stub-moved"
  echo "print('чужая')" > "$MQ_STUB_MOVE_ROOT/$MQ_STUB_MOVE_FILE"
  env -u GIT_DIR -u GIT_INDEX_FILE -u GIT_WORK_TREE \\
    git -C "$MQ_STUB_MOVE_ROOT" commit -q -m "чужой коммит" -- "$MQ_STUB_MOVE_FILE"
fi
# Текст GATE_RED — в вывод ворот: П2 кладёт туда строки «[pre-commit] GATE FAIL: <имя>».
# MQ_STUB_RED_LINES: красные строки в форме боевых ворот (lib/gates_check.sh, pre-commit-gate.sh).
if [ -n "${MQ_STUB_RED_LINES:-}" ]; then
  echo "  ПЛОХО · проба-первая (код 1)"
  echo "  ПЛОХО · проба-первая (код 1) — красная и соло"
  echo "[pre-commit] GATE FAIL: проба-вторая" >&2
  echo "=== ворота превысили общий предел 5400 с — пул погашен, итог красный ==="
  exit 1
fi
# MQ_STUB_RELEASE_PID=<pid>: после этого прогона ждёт выпуск — знак, как кладёт publish.sh.
if [ -n "${MQ_STUB_RELEASE_PID:-}" ]; then
  echo "$MQ_STUB_RELEASE_PID $(date +%s)" > "$LOG_DIR/merge-queue/выпуск-ждёт"
fi
if [ -f GATE_RED ]; then cat GATE_RED; echo "ворота: красный"; exit 1; fi
exit 0
"""

# Заглушка gates.sh: объявления в форме боевого (`проверка "имя" команда`) — их разбирает
# настоящий select-checks; исполняются только названные в --только.
STUB_GATES_SH = """#!/usr/bin/env bash
[ -n "${HEAVY_SLOT_HELD:-}" ] || exec bash "$(dirname "$0")/heavy-slot.sh" -- bash "$0" "$@"
only=""
[ "${1:-}" = "--только" ] && { only="${2:-}"; shift 2; }
echo "только=$only" >> "$LOG_DIR/stub-gates-sh.log"
# Ключи после выборки — отдельным журналом: stub-gates-sh.log сверяется построчно (В1).
echo "ключи=$*" >> "$LOG_DIR/stub-gates-args.log"
# Чьё дерево судят (первая строка node_lib.py) и каким красным соло не нужен (М4).
echo "без_соло=${HARNESS_GATES_NO_RECHECK:-}|узел=$(head -1 scripts/node_lib.py)" >> "$LOG_DIR/stub-no-recheck.log"
# Сон — под timeout, как проверка у боевого gates_check.sh: он уходит в свою группу. pid в журнал: В3 судит,
# что потолок снял и его, а не одну группу запуска.
if [ -n "${MQ_STUB_GATES_SLEEP:-}" ]; then
  timeout -k 5 "$MQ_STUB_GATES_SLEEP" sleep "$MQ_STUB_GATES_SLEEP" & echo $! > "$LOG_DIR/stub-gates-sleep.pid"; wait $!
fi
red=0
fresh=0
unrun=""
проверка() {
    local name="$1"; shift
    case "|$only|" in *"|$name|"*) ;; *) return 0 ;; esac
    echo "проверка=$name" >> "$LOG_DIR/stub-gates-sh.log"
    # Строка красной — как у боевого gates_check.sh (_gates_print_block): очередь берёт имена из неё.
    # MQ_STUB_SOLO=<имя>: красная печатается вариантом «красная и соло» (перепрогон один).
    # MQ_STUB_UNRUN=<имя>: выбрано, но не исполнено — строка и код, как у боевого gates_unrun_report.
    [ "$name" = "${MQ_STUB_UNRUN:-}" ] && { unrun="$name"; return 0; }
    # MQ_STUB_UNRUN_ON_MASTER=<имя>: то же, но только в узнавании на master (там имя ему незнакомо).
    [ -n "${HARNESS_GATES_NO_RECHECK:-}" ] && [ "$name" = "${MQ_STUB_UNRUN_ON_MASTER:-}" ] && { unrun="$name"; return 0; }
    local solo=""
    [ "$name" = "${MQ_STUB_SOLO:-}" ] && solo=" — красная и соло"
    # Строка красной — неизменна: test_merge_queue_runner.py вставляет журнал по ней как по якорю.
    rc=0
    "$@" || { rc=$?; printf '  ПЛОХО · %s (код %d)%s\\n' "$name" "$rc" "$solo"; red=1; }
    # QUARANTINE.txt дерева — карантин стенда (строка = имя): красная печатается, а код ворот
    # краснят только прочие — как у боевого gates.sh с судом gates-quarantine.py.
    if [ "$rc" != 0 ] && grep -qxF "$name" QUARANTINE.txt 2>/dev/null; then
        printf '  карантин · %s — красный, карточка стенд, до 2099-01-01\\n' "$name"
    elif [ "$rc" != 0 ]; then fresh=1; fi
    # MQ_STUB_FLAKE=<имя>: красная в общем прогоне, соло зелёная — строки «ок» у неё нет, код ворот 0.
    if [ "$name" = "${MQ_STUB_FLAKE:-}" ]; then printf '  флейк · %s — красная в общем прогоне (код 1), соло зелёная\\n' "$name"
    elif [ "$rc" = 0 ]; then printf '  ок · %s — стенд\\n' "$name"; fi
}
проверка "проба-узла" python3 scripts/probe_node.py
проверка "проба-вторая" python3 scripts/probe_other.py
# Раздел тяжёлых — как у боевого (`if` и `fi` в нулевой колонке): select-checks числит
# его проверки тяжёлыми, исполняются они только с --всё. Секунды раздела — строкой, как
# у боевого (решение Ф-1 фазы 0: стена раздела --всё), очередь берёт их в «тяжёлых_с».
if [ "${1:-}" = "--всё" ]; then
проверка "тяжёлая-проба" python3 scripts/probe_heavy.py
echo "  секунды тяжёлой части: 3"
fi
# MQ_STUB_QUAR_BAD: беда карантина — строка суда gates-quarantine.py и код 1 без красной проверки.
[ -z "${MQ_STUB_QUAR_BAD:-}" ] || { echo "  ПЛОХО · карантин: сроки присмотра — карточки нет в карте (карточка hr.x)"; exit 1; }
[ -z "$unrun" ] || { printf '  выбрано, не прогнано: 1 (%s)\\n' "$unrun"; red=1; }
[ -f QUARANTINE.txt ] && [ -z "$unrun" ] && red=$fresh
exit $red
"""
# Проба узла зовёт node_lib импортом: правка node_lib.py задевает её ТОЛЬКО графом «кто
# зовёт» (не файл проверки, не самотест, не входы механизма, не упоминание в команде).
# Заглушка пула мест (И-2 ревью фазы 4): по MQ_STUB_SLOT_WAIT «все места заняты» столько
# секунд, затем, как боевой heavy-slot.sh, метка места потомкам; HEAVY_SLOT_ACQUIRED_FILE (если
# задан) — отметка «место получено», от неё очередь считает потолок. Повторный вход места не ждёт.
STUB_HEAVY_SLOT = """#!/usr/bin/env bash
max=""
[ "${1:-}" = "--не-дольше" ] && { max="$2"; shift 2; }
# --место-очереди: своё место ворот очереди у боевого пула; заглушке оно — как любое.
[ "${1:-}" = "--место-очереди" ] && shift
[ "${1:-}" = "--" ] && shift
# MQ_STUB_SLOT_FOREVER: места нет никогда — как боевой пул, ждёт --не-дольше, без него «вечно».
if [ -z "${HEAVY_SLOT_HELD:-}" ] && [ -n "${MQ_STUB_SLOT_FOREVER:-}" ]; then
  echo "место: нет, жду ${max:-без предела}" >> "$LOG_DIR/stub-gates-sh.log"
  sleep "${max:-600}"
fi
if [ -z "${HEAVY_SLOT_HELD:-}" ] && [ -n "${MQ_STUB_SLOT_WAIT:-}" ]; then
  echo "heavy-slot: все 4 мест заняты — жду своей очереди" >&2
  echo "место: жду $MQ_STUB_SLOT_WAIT" >> "$LOG_DIR/stub-gates-sh.log"
  sleep "$MQ_STUB_SLOT_WAIT"
fi
[ -n "${HEAVY_SLOT_ACQUIRED_FILE:-}" ] && : > "$HEAVY_SLOT_ACQUIRED_FILE"
export HEAVY_SLOT_HELD=1
exec "$@"
"""
GRAPH_FILES = {
    "scripts/gates.sh": STUB_GATES_SH,
    "scripts/heavy-slot.sh": STUB_HEAVY_SLOT,
    # Проба узла зовёт и общий узел стенда (К-1): правка узла выбирает её графом, не «всё».
    "scripts/probe_node.py": ("import subprocess\nimport sys\nsys.path.insert(0, 'scripts')\n"
                              "import node_lib\n\n"
                              "subprocess.run([\"bash\", \"scripts/shared_node.sh\"], check=True)\n"
                              "sys.exit(node_lib.verdict())\n"),
    "scripts/node_lib.py": "def verdict():\n    return 0\n",
    "scripts/probe_other.py": "print('вторая')\n",
    "scripts/probe_heavy.py": "print('тяжёлая')\n",
    "scripts/shared_node.sh": "# общий узел стенда\n",
    "harness/config/mechanisms.yaml": "механизмы: []\n",
    "harness/config/release-train.yaml": ("выбор: { потолок_мин: 15 }\n"
                                          "всегда_всё:\n  - scripts/shared_node.sh\n"),
}

checked = failed = 0


def check(name: str, expected, actual) -> None:
    global checked, failed
    checked += 1
    if expected == actual:
        print(f"  ок    {name}")
    else:
        failed += 1
        print(f"  ПЛОХО {name}: ждали «{expected}», вышло «{actual}»")


git = git_with(env=GIT_ENV, strip=False)


STAND_MAP = ("version: 1\nlines:\n  - id: ln.mq-stand\n    tasks:\n"
             "      - id: hr.mq-stand-card\n        status: wip\n        title: карточка стенда\n")


class Stand:
    def __init__(self, base: Path):
        self.base = base
        self.proj, self.pkg, self.logs = base / "proj", base / "pkg", base / "logs"
        self.logs.mkdir(parents=True)
        files = {"scripts/pre-commit-gate.sh": STUB_GATE, "scripts/tool.py": "исходный\n",
                 "scripts/tool2.py": "второй\n", ".gitignore": ".claude/worktrees/\n__pycache__/\n",
                 ".gitattributes": f"{JOURNAL} merge=union\n", JOURNAL: "| дата | правка |\n"}
        for name in "abcefgho":
            files[f"{name}.txt"] = f"{name}0\n"
        files.update(GRAPH_FILES)
        # Карта проекта с одной карточкой: суд следов установки в очереди (карточки_проекта)
        # без карты отказывает, и это верно — стенду нужна своя карта, а не послабление.
        files["dev-map.yaml"] = STAND_MAP
        for rel, text in files.items():
            self.write(self.proj, rel, text)
        # Файлы стенда выбора тоже лежат в пакете: без них правка ветки читалась бы как
        # «пакет удалил строки master» — код 7 раньше, чем судит выбор.
        for rel in ("scripts/tool.py", "scripts/tool2.py",
                    *(r for r in GRAPH_FILES if r.startswith("scripts/"))):
            self.write(self.pkg, "harness/" + rel, files[rel])
        for root in (self.proj, self.pkg):
            git(root, "init", "-q", "-b", "master")
            git(root, "add", "-A")
            git(root, "commit", "-qm", "начальный")
        self.conf = base / "harness.conf"
        self.conf.write_text(f'HELPER_WORKTREE="1"\nMERGE_QUEUE_RETRIES="{RETRIES}"\n'
                             f'MERGE_QUEUE_WAIT_MIN="2"\nSTARTER_DIR="{self.pkg}"\n'
                             # Предпроверка подачи судится своей пробой (test_merge_queue_presubmit.py):
                             # здесь конфликт и красная карта должны дойти до шагов самой очереди.
                             'MERGE_QUEUE_PRESUBMIT="0"\n',
                             encoding="utf-8")
        self.install = base / "install.conf"
        self.install.write_text(f'PROJECT_DIR="{self.proj}"\nAGENT_USER="нет-такого"\n',
                                encoding="utf-8")

    @staticmethod
    def write(root: Path, rel: str, text: str) -> None:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")

    def read(self, rel: str, root: Path | None = None) -> str:
        return ((root or self.proj) / rel).read_text(encoding="utf-8")

    def env(self, **extra: str) -> dict:
        # Переменные ворот о ветке (merge-queue.gate_env) описывают ветку, которую судит внешняя
        # очередь, а не ветки стенда: унаследованная дверь Pipeline-Door открывала суд стенда.
        env = {k: v for k, v in os.environ.items()
               if k not in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE", "PROJECT_DIR",
                            "STARTER_DIR", "HARNESS_TASK", "SERVICE_LOCKS_SUBDIR",
                            "HEAVY_SLOT_HELD", "HARNESS_IN_CHECKS_SLICE", "HEAVY_SLOT_ACQUIRED_FILE",
                            "HARNESS_PIPELINE_FORCE", "HARNESS_PIPELINE_WHY",
                            "HARNESS_PIPELINE_DEV_MAP", "HARNESS_PIPELINE_DOOR_CARDS", "HARNESS_GATE_RANGE")}
        env.update(GIT_ENV, LOG_DIR=str(self.logs), HARNESS_LOG_DIR=str(self.logs),
                   HARNESS_CONF=str(self.conf), HARNESS_INSTALL_CONF=str(self.install),
                   HARNESS_STARTER=str(self.pkg), HARNESS_EVENTS_STATE=str(self.base / "state"),
                   PYTHONDONTWRITEBYTECODE="1", **extra)
        return env

    def tree(self, name: str) -> tuple[str, Path]:
        branch, where = f"worktree-agent-{name}", self.proj / ".claude/worktrees" / f"agent-{name}"
        git(self.proj, "worktree", "add", "-q", "-b", branch, str(where), "master")
        return branch, where

    def change(self, root: Path, rel: str, text: str, message: str = "правка") -> str:
        self.write(root, rel, text)
        git(root, "add", "--", rel)
        git(root, "commit", "-qm", message, "--", rel)
        return git(root, "rev-parse", "HEAD").strip()

    def sha(self, ref: str = "master", root: Path | None = None) -> str:
        return git(root or self.proj, "rev-parse", ref, check=False).strip()

    def argv(self, *args: str) -> list:
        return [sys.executable, str(QUEUE), *args]

    def queue(self, *args: str, **extra: str) -> tuple[int, dict, str]:
        """(код, объект --json или {}, весь вывод). cwd — не проект."""
        proc = subprocess.run(self.argv(*args), capture_output=True, text=True,
                              env=self.env(**extra), cwd=self.base, timeout=600)
        try:
            data = json.loads(proc.stdout) if "--json" in args else {}
        except ValueError:
            data = {}
        return proc.returncode, data, proc.stdout + proc.stderr

    def here_calls(self) -> int:
        """Сколько раз заглушка ворот звана за гейтами, которые runner не судит (--здесь)."""
        path = self.logs / "stub-here.log"
        return len(path.read_text(encoding="utf-8").splitlines()) if path.exists() else 0

    def gate_blocks(self) -> list:
        """Блоки заглушки ворот: [{дерево, a.txt, b.txt}]."""
        path = self.logs / "stub-gate.log"
        blocks: list = []
        for line in (path.read_text(encoding="utf-8").splitlines() if path.exists() else []):
            if line.startswith("== "):
                blocks.append({"дерево": line[3:]})
            elif blocks and ": " in line:
                key, value = line.split(": ", 1)
                blocks[-1][key] = value
        return blocks

    def gates_sh_log(self) -> list:
        """Строки заглушки gates.sh: «только=…» на вызов, «проверка=…» на исполненную."""
        path = self.logs / "stub-gates-sh.log"
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def last_data(self) -> dict:
        """data последней строки merge-queue.jsonl — то, что ушло в журнал (после маскировки)."""
        rows = self.rows()
        return (rows[-1].get("data") or {}) if rows else {}

    def rows(self) -> list:
        path = self.logs / "merge-queue.jsonl"
        if not path.exists():
            return []
        return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]

    def mq_trees(self) -> list:
        return [line for line in git(self.proj, "worktree", "list", "--porcelain").splitlines()
                if line.startswith("worktree ") and "/mq-" in line]

    def branch_exists(self, branch: str) -> bool:
        return bool(git(self.proj, "branch", "--list", branch).strip())


def case_a_fast_forward(tmp: Path) -> None:
    # Поломка: merge --no-ff / слияние коммитом — sha master ≠ вершины.
    print("а) ff без rebase")
    s = Stand(tmp / "а")
    branch, wt = s.tree("a")
    tip = s.change(wt, "a.txt", "a1\n")
    before = s.sha()
    code, data, out = s.queue(branch, "--json")
    check("а: код 0", 0, code)
    check("а: master == вершина ветки (ff, без слияния коммитом)", tip, s.sha())
    check("а: рабочий файл основного обновлён", "a1\n", s.read("a.txt"))
    check("а: --json код/ветка/sha_до/sha_после", (0, branch, before, tip),
          (data.get("код"), data.get("ветка"), data.get("sha_до"), data.get("sha_после")))
    check("а: в --json все поля контракта", True,
          {"код", "итог", "ветка", "sha_до", "sha_после", "файлов", "пакет_файлов",
           "ожидание_с", "ворота_с", "повторов", "конфликт", "оставлено"} <= set(data))
    blocks = s.gate_blocks()
    check("а: ворота шли во временном дереве .claude/worktrees/mq-*", True,
          bool(blocks) and "/.claude/worktrees/mq-" in blocks[-1]["дерево"])
    check("а: временное дерево снято", [], s.mq_trees())
    check("а: дерево помощника и ветка убраны (замка нет)", (False, False),
          (wt.exists(), s.branch_exists(branch)))
    rows = s.rows()
    check("а: строка журнала mq.* outcome ok от scripts/merge-queue.py", True,
          bool(rows) and rows[-1].get("src") == "scripts/merge-queue.py"
          and str(rows[-1].get("event", "")).startswith("mq.") and rows[-1].get("outcome") == "ok")
    b2, wt2 = s.tree("a2")
    s.change(wt2, "b.txt", "b1\n")
    code, _, out = s.queue(b2)
    check("а: без --json — строка «merge-queue: … <ветка> <sha>..<sha>»", (0, True),
          (code, any(l.startswith("merge-queue: ") and b2 in l and ".." in l
                     for l in out.splitlines())))


def case_b_master_moved(tmp: Path) -> None:
    # Поломка: ворота до rebase — заглушка увидела бы a.txt старым.
    print("б) master ушёл без конфликта")
    s = Stand(tmp / "б")
    branch, wt = s.tree("b")
    s.change(wt, "b.txt", "b1\n")
    moved = s.change(s.proj, "a.txt", "a1\n", "master ушёл")
    code, _, _ = s.queue(branch, "--json")
    check("б: код 0", 0, code)
    last = (s.gate_blocks() or [{}])[-1]
    check("б: ворота видели ОБЕ правки", ("a1", "b1"), (last.get("a.txt"), last.get("b.txt")))
    check("б: в master обе правки", ("a1\n", "b1\n"), (s.read("a.txt"), s.read("b.txt")))
    check("б: коммит master — предок нового master (ff после rebase)", 0,
          subprocess.run(["git", "-C", str(s.proj), "merge-base", "--is-ancestor", moved,
                          "master"]).returncode)


def case_c_conflict(tmp: Path) -> None:
    # Поломка: забытый rebase --abort — остаётся rebase-merge; ветка сдвинута.
    print("в) конфликт rebase")
    s = Stand(tmp / "в")
    branch, wt = s.tree("c")
    tip = s.change(wt, "c.txt", "помощник\n")
    s.change(s.proj, "c.txt", "master\n")
    master = s.sha()
    code, _, out = s.queue(branch)
    check("в: код 1", 1, code)
    check("в: имя файла конфликта в выводе", True, "c.txt" in out)
    check("в: master и ветка на прежних sha", (master, tip), (s.sha(), s.sha(branch)))
    rebase_dir = git(wt, "rev-parse", "--git-path", "rebase-merge").strip()
    check("в: rebase снят (нет rebase-merge)", False, (wt / rebase_dir).exists()
          or Path(rebase_dir).exists())
    check("в: дерево помощника на месте", True, wt.exists())


def case_d_red_gate(tmp: Path) -> None:
    # Поломка: дерево ворот не снимается при красном; слияние при красных воротах.
    print("г) красные ворота")
    s = Stand(tmp / "г")
    branch, wt = s.tree("d")
    s.change(wt, "GATE_RED", "1\n")
    master = s.sha()
    code, _, _ = s.queue(branch)
    check("г: код 3", 3, code)
    check("г: master на месте", master, s.sha())
    check("г: временного дерева mq-* нет", ([], []),
          (s.mq_trees(), sorted(p.name for p in (s.proj / ".claude/worktrees").glob("mq-*"))))
    # Поломка: сбой read-tree не замечен — ворота судили бы master, а не ветку.
    shim = s.base / "shim"
    shim.mkdir()
    real_git = shutil.which("git")
    (shim / "git").write_text(
        f'#!/bin/bash\ncase " $* " in *" read-tree "*) echo "read-tree сломан" >&2; exit 1 ;; esac\n'
        f'exec {real_git} "$@"\n', encoding="utf-8")
    (shim / "git").chmod(0o755)
    branch2, wt2 = s.tree("d2")
    s.change(wt2, "c.txt", "c-d2\n")
    code, _, out = s.queue(branch2, PATH=f"{shim}:{os.environ['PATH']}")
    check("г: сбой read-tree — код 3 с понятным текстом", (3, True),
          (code, "read-tree" in out and "ворота не запущены" in out))
    check("г: после сбоя read-tree временного дерева нет", [], s.mq_trees())


def case_e_dirty_helper(tmp: Path) -> None:
    # Поломка: слить закоммиченное, не глядя на незакоммиченное помощника.
    print("д) грязное дерево помощника")
    s = Stand(tmp / "д")
    branch, wt = s.tree("e")
    s.change(wt, "e.txt", "e1\n")
    s.write(wt, "новый-неотслеживаемый.txt", "x\n")
    master = s.sha()
    code, _, _ = s.queue(branch)
    check("д: код 5", 5, code)
    check("д: master на месте", master, s.sha())


def case_branch_without_tree(tmp: Path) -> None:
    """Ветка есть, дерево убрано (уборка или сам помощник) — подача по имени ветки принимается:
    коммиты в ветке, проверять в дереве нечего. Ветка после слияния стоит на влитой вершине."""
    # Поломка: код 2 «нет ветки или дерева» — работа лежит в ветке, а слить её некому без рук;
    # пустой путь дерева сходит за «.» — слиятель проверяет или двигает чужое дерево.
    print("бд) ветка без дерева — слита")
    s = Stand(tmp / "бд")
    branch, wt = s.tree("nt")
    s.change(wt, "nt.txt", "без дерева\n")
    git(s.proj, "worktree", "remove", "--force", str(wt))
    code, _, _ = s.queue(branch, "--json")
    check("бд: код 0, правка ветки в master, ветка на master", (0, "без дерева\n", s.sha()),
          (code, s.read("nt.txt") if (s.proj / "nt.txt").exists() else None, s.sha(branch)))


def case_f_dirty_main(tmp: Path) -> None:
    # Поломка: reset/checkout -f основного — чужие правки пропали бы.
    print("е) грязное основное дерево")
    s = Stand(tmp / "е")
    branch, wt = s.tree("f")
    s.change(wt, "e.txt", "e-помощник\n")
    s.write(s.proj, "e.txt", "e-чужая-правка\n")
    diff_before = git(s.proj, "diff")
    master = s.sha()
    code, _, _ = s.queue(branch)
    check("е: тот же путь грязен в основном — код 4", 4, code)
    check("е: байты и git diff основного до = после", ("e-чужая-правка\n", diff_before),
          (s.read("e.txt"), git(s.proj, "diff")))
    check("е: master на месте", master, s.sha())
    code, data, _ = s.queue(branch, "--json")
    check("е: мешающий файл назван в JSON", (4, ["e.txt"]), (code, data.get("мешают")))

    s = Stand(tmp / "е2")
    branch, wt = s.tree("f2")
    s.change(wt, "h.txt", "h1\n")
    s.write(s.proj, "f.txt", "f-чужая\n")
    s.write(s.proj, "g.txt", "g-чужая-staged\n")
    git(s.proj, "add", "g.txt")
    code, _, _ = s.queue(branch)
    check("е: другой путь грязен + чужой staged — код 0", 0, code)
    check("е: чужие правки целы", ("f-чужая\n", "g-чужая-staged\n", "h1\n"),
          (s.read("f.txt"), s.read("g.txt"), s.read("h.txt")))
    check("е: чужой staged остался staged", "g.txt",
          git(s.proj, "diff", "--cached", "--name-only").strip())


def case_g_locked(tmp: Path) -> None:
    # Поломка: worktree remove --force / branch -D — снял бы дерево Claude Code.
    print("ж) дерево под замком CC")
    s = Stand(tmp / "ж")
    branch, wt = s.tree("g")
    s.change(wt, "g.txt", "g1\n")
    git(s.proj, "worktree", "lock", "--reason", "claude code", str(wt))
    code, data, _ = s.queue(branch, "--json")
    check("ж: код 0", 0, code)
    check("ж: дерево и ветка на месте", (True, True), (wt.exists(), s.branch_exists(branch)))
    check("ж: --json оставлено называет дерево", True, str(wt.name) in json.dumps(
        data.get("оставлено"), ensure_ascii=False))


def case_h_package(tmp: Path) -> None:
    # Поломка: пакет не догнан / сверка после ff (7 пришло бы при сдвинутом master).
    print("з) пакет")
    s = Stand(tmp / "з")
    branch, wt = s.tree("h")
    s.change(wt, "scripts/tool.py", "новый\n")
    code, data, _ = s.queue(branch, "--json")
    check("з: код 0", 0, code)
    check("з: пакет обновлён", "новый\n", s.read("harness/scripts/tool.py", s.pkg))
    check("з: пакет закоммичен очередью", (True, ""),
          ("Очередь слияния" in git(s.pkg, "log", "-1", "--format=%B"),
           git(s.pkg, "status", "--porcelain").strip()))
    check("з: пакет_файлов 1", 1, data.get("пакет_файлов"))

    s = Stand(tmp / "з2")
    branch, wt = s.tree("h2")
    s.change(wt, "scripts/tool2.py", "вершина\n")
    s.write(s.pkg, "harness/scripts/tool2.py", "третье\n")
    master, pkg_head = s.sha(), s.sha("HEAD", s.pkg)
    code, _, out = s.queue(branch)
    check("з: пакет с третьим содержимым — код 7", 7, code)
    check("з: master, пакет и его HEAD не тронуты", (master, "третье\n", pkg_head),
          (s.sha(), s.read("harness/scripts/tool2.py", s.pkg), s.sha("HEAD", s.pkg)))
    check("з: отказ называет файл", True, "tool2.py" in out)

    # Поломка: в пакет пишется сырая вершина — числа замера сервера уезжают копиям.
    s = Stand(tmp / "з3")
    library = "harness/config/process-library.json"

    def library_text(measure) -> str:
        entries = [{"имя": "x", "доля_нагрузки": {"замер": measure, "приписка": "п"}}]
        return json.dumps({"процессы": entries}, indent=2, ensure_ascii=False) + "\n"

    s.change(s.proj, library, library_text(1))
    s.change(s.pkg, library, library_text("не измерено"))
    branch, wt = s.tree("h3")
    s.change(wt, library, library_text(7).replace('"п"', '"п2"'))
    code, _, _ = s.queue(branch)
    check("з: process-library.json в пакет — вычищенным (без чисел замера)",
          (0, library_text("не измерено").replace('"п"', '"п2"')),
          (code, s.read(library, s.pkg)))


def case_p_package_superset(tmp: Path) -> None:
    # Поломка: пакет = master + блоки помощников, вершина ⊇ пакета — отказ 7 вместо записи
    # вершины; или наоборот: лишнее пакета молча затёрто вершиной.
    print("п) вершина включает пакет")

    def stand(name: str, rel: str, master: str, package: str, tip: str) -> tuple:
        s = Stand(tmp / name)
        s.change(s.proj, rel, master)
        s.change(s.pkg, "harness/" + rel, master)
        s.write(s.pkg, "harness/" + rel, package)  # правка помощника в пакете, не закоммичена
        branch, wt = s.tree(name)
        s.change(wt, rel, tip)
        before = s.sha()
        code, _, out = s.queue(branch)
        return code, out, s.read("harness/" + rel, s.pkg), before, s.sha()

    text = "scripts/reg.sh"
    master = "один\nдва\nтри\n"
    tip = "один\nблок-A\nдва\nблок-B\nтри\n"
    code, _, pkg, _, _ = stand("п-а", text, master, "один\nблок-A\nдва\nтри\n", tip)
    check("п(а): пакет = master + A, вершина = master + A + B — код 0, в пакете вершина",
          (0, tip), (code, pkg))
    code, out, pkg, before, after = stand("п-б", text, master, "один\nблок-A\nдва\nблок-C\nтри\n", tip)
    check("п(б): пакет = master + A + C — код 7, пакет и master не тронуты",
          (7, "один\nблок-A\nдва\nблок-C\nтри\n", before), (code, pkg, after))
    check("п(б): отказ называет строку C, не только путь", (True, False),
          ("+ блок-C" in out, "+ блок-A" in out))
    code, out, _, _, _ = stand("п-б2", text, master, "один\nтри\n", "один\nдва\nблок-B\nтри\n")
    check("п(б): удалённое в пакете, но живое в вершине — код 7, строка названа",
          (7, True), (code, "- два" in out))

    reg = "scripts/reg.yaml"
    master = "# реестр\nпробы:\n  x:\n    м: 1\nмеханизмы:\n- файл: f0\n  имя: ноль\n"
    package = ("# реестр\nпробы:\n  b:\n    м: 'бэ'\n  a:\n    м: 'а'\n  x:\n    м: 1\n"
               "механизмы:\n- имя: ку\n  файл: q\n- файл: f0\n  имя: ноль\n")
    tip = ("# реестр\nпробы:\n  a:\n    м: а\n  b:\n    м: бэ\n  x:\n    м: 1\n  d:\n    м: дэ\n"
           "механизмы:\n- файл: f0\n  имя: ноль\n- файл: q\n  имя: ку\n- файл: r\n  имя: эр\n")
    code, _, pkg, _, _ = stand("п-в", reg, master, package, tip)
    check("п(в): yaml, другой порядок и оформление вставок — код 0, в пакете вершина",
          (0, tip), (code, pkg))
    code, out, pkg, _, _ = stand("п-в2", reg, master, package.replace("имя: ку", "имя: другое")
                                 .replace("  x:\n", "  c:\n    м: це\n  x:\n"), tip)
    check("п(в): yaml, лишняя запись и иной механизм — код 7, названы c и файл q",
          (7, True, True, False), (code, "пробы → c" in out, "механизмы → q" in out,
                                   "пробы → a" in out))
    code, out, _, _, _ = stand("п-в3", reg, master, package.replace("# реестр\n",
                               "# реестр\n# поправка пакета\n"), tip)
    check("п(в): yaml, комментарий только в пакете — код 7, строка названа",
          (7, True), (code, "+ # поправка пакета" in out))
    code, out, _, _, _ = stand("п-в4", reg, master, master.replace("  x:\n    м: 1\n", "  e: 0\n"),
                               master.replace("  x:\n", "  d:\n    м: дэ\n  x:\n"))
    check("п(в): yaml, запись удалена в пакете, жива в вершине — код 7, запись названа",
          (7, True), (code, "пробы → x (удалена в пакете)" in out))


def case_i_two_queues(tmp: Path) -> None:
    # Поломка: нет flock — вторая очередь мешает первой (код ≠ 0 или правка потеряна).
    print("и) две очереди разом")
    s = Stand(tmp / "и")
    b1, w1 = s.tree("i1")
    b2, w2 = s.tree("i2")
    s.change(w1, "a.txt", "a-i1\n")
    s.change(w2, "b.txt", "b-i2\n")
    env = s.env(MQ_STUB_SLEEP="3")
    # Вторая стартует, когда первая уже в воротах (первый блок заглушки): иначе при очереди
    # пачкой обе могли бы уехать одной пачкой без ожидания — проба мигала бы.
    procs = [subprocess.Popen(s.argv(b1, "--json"), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, env=env, cwd=s.base)]
    deadline = time.monotonic() + 60
    while not s.gate_blocks() and time.monotonic() < deadline and procs[0].poll() is None:
        time.sleep(0.1)
    procs.append(subprocess.Popen(s.argv(b2, "--json"), stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, env=env, cwd=s.base))
    results = []
    for proc in procs:
        out, _ = proc.communicate(timeout=600)
        try:
            results.append((proc.returncode, json.loads(out)))
        except ValueError:
            results.append((proc.returncode, {}))
    check("и: обе очереди — код 0", [0, 0], [r[0] for r in results])
    check("и: обе правки в master", ("a-i1\n", "b-i2\n"), (s.read("a.txt"), s.read("b.txt")))
    waits = [float(r[1].get("ожидание_с") or 0) for r in results]
    check("и: вторая (пришла во время ворот первой) ждала (> 0 с)", True, waits[1] > 0)


def case_j_union(tmp: Path) -> None:
    # Поломка: rebase без union — второй вызов дал бы 1.
    print("к) журнал правок пакета — union")
    s = Stand(tmp / "к")
    b1, w1 = s.tree("k1")
    b2, w2 = s.tree("k2")
    for wt, line in ((w1, "| 13.11 | первая |\n"), (w2, "| 13.11 | вторая |\n")):
        s.change(wt, JOURNAL, s.read(JOURNAL, wt) + line)
    codes = [s.queue(b)[0] for b in (b1, b2)]
    check("к: обе ветки — код 0", [0, 0], codes)
    text = s.read(JOURNAL)
    check("к: обе строки в журнале", (True, True), ("первая" in text, "вторая" in text))


def case_k_heal_hook(tmp: Path) -> None:
    # Поломка: post-commit в дереве помощника сбросил бы индекс ОСНОВНОГО.
    print("л) коммит `-- <пути>` в дереве под post-commit-heal-index.sh")
    s = Stand(tmp / "л")
    hook = s.proj / ".git/hooks/post-commit"
    shutil.copy(HEAL_HOOK, hook)
    hook.chmod(0o755)
    s.write(s.proj, "g.txt", "g-staged-основного\n")
    git(s.proj, "add", "g.txt")
    index_before = git(s.proj, "ls-files", "-s")
    staged_before = git(s.proj, "diff", "--cached")
    branch, wt = s.tree("l")
    s.write(wt, "o.txt", "o-помощник\n")
    git(wt, "add", "o.txt")
    git(wt, "commit", "-qm", "у себя", "--", "o.txt")
    check("л: индекс основного не тронут коммитом помощника", (index_before, staged_before),
          (git(s.proj, "ls-files", "-s"), git(s.proj, "diff", "--cached")))
    code, _, _ = s.queue(branch)
    check("л: очередь — код 0, staged основного цел", (0, "g.txt"),
          (code, git(s.proj, "diff", "--cached", "--name-only").strip()))


def case_l_retries(tmp: Path) -> None:
    # Поломка: бесконечный круг или нет повторов — код ≠ 6 / повторов ≠ RETRIES.
    print("м) master двигается каждый круг")
    s = Stand(tmp / "м")
    branch, wt = s.tree("m")
    s.change(wt, "a.txt", "a-m\n")
    code, data, _ = s.queue(branch, "--json", MQ_STUB_MOVE=str(s.proj))
    check("м: код 6", 6, code)
    check("м: повторов ровно MERGE_QUEUE_RETRIES", RETRIES, data.get("повторов"))
    check("м: прогонов ворот 1 + RETRIES", RETRIES + 1, len(s.gate_blocks()))
    check("м: правка помощника не в master", "a0\n", s.read("a.txt"))


def case_m_cleanup(tmp: Path) -> None:
    # Поломка: --убрать снимает неслитое; файл говорит push.
    print("н) --убрать")
    s = Stand(tmp / "н")
    b1, w1 = s.tree("n1")
    s.change(w1, "a.txt", "a-n1\n")
    git(s.proj, "merge", "-q", "--ff-only", b1)
    b2, w2 = s.tree("n2")
    s.change(w2, "b.txt", "b-n2\n")
    s.write(w2, "неотслеживаемый.txt", "данные\n")
    b3, w3 = s.tree("n3")  # только создано: «слито» лишь потому, что коммита ещё нет
    old = s.proj / ".claude/worktrees/mq-обрыв"
    git(s.proj, "worktree", "add", "-q", "--detach", str(old), "master")
    hour_ago = time.time() - 7200
    os.utime(old, (hour_ago, hour_ago))
    code, _, out = s.queue("--убрать")
    check("н: код 0", 0, code)
    check("н: слитое дерево и ветка сняты", (False, False), (w1.exists(), s.branch_exists(b1)))
    check("н: неслитое с неотслеживаемым оставлено", (True, True, "данные\n"),
          (w2.exists(), s.branch_exists(b2), s.read("неотслеживаемый.txt", w2)))
    check("н: оборванное mq-* старше часа снято", False, old.exists())
    # Поломка: stat() падает на каталоге, которого уже нет, — уборка обрывается.
    gone = s.proj / ".claude/worktrees/mq-исчез"
    git(s.proj, "worktree", "add", "-q", "--detach", str(gone), "master")
    shutil.rmtree(gone)
    code2, _, _ = s.queue("--убрать")
    check("н: исчезнувшее mq-* не валит уборку", 0, code2)
    check("н: свежее дерево без коммитов (помощник работает) оставлено", (True, True),
          (w3.exists(), s.branch_exists(b3)))
    check("н: печать «неслитых веток 1»", True, "неслитых веток 1" in out)
    # Поломка: уборка пишет mq.слито — commit-friction считал бы её слиянием.
    check("н: строка журнала уборки — mq.убрано", "mq.убрано",
          (s.rows() or [{}])[-1].get("event"))
    check("н: в очереди нет слова push", False,
          "push" in queue_text())


def case_n_rollback(tmp: Path) -> None:
    # Поломка: пути ветки не запоминаются / не сверяются — события нет.
    print("о) чужой коммит вернул влитой путь")
    s = Stand(tmp / "о")
    b1, w1 = s.tree("o1")
    s.change(w1, "o.txt", "o-влито\n")
    s.queue(b1)
    s.write(s.proj, "o.txt", "o0\n")
    git(s.proj, "commit", "-qm", "чужой коммит старым индексом", "--", "o.txt", check=False)
    b2, w2 = s.tree("o2")
    s.change(w2, "b.txt", "b-o2\n")
    s.queue(b2)
    back = [r for r in s.rows() if r.get("event") == "mq.откат"]
    check("о: событие mq.откат называет o.txt", True,
          bool(back) and "o.txt" in json.dumps(back[-1].get("data"), ensure_ascii=False))


def case_bad_call(tmp: Path) -> None:
    # Поломка: слить при HEAD основного не на master / при неизвестной ветке.
    print("неверный вызов")
    s = Stand(tmp / "вызов")
    check("нет такой ветки — код 2", 2, s.queue("worktree-agent-нет")[0])
    branch, wt = s.tree("x")
    s.change(wt, "a.txt", "a-x\n")
    git(s.proj, "checkout", "-q", "-b", "чужая")
    check("основное не на master — код 2", 2, s.queue(branch)[0])


def case_built_files_list(tmp: Path) -> None:
    # Поломка: `собирает:` списком (генератор нескольких документов) роняет слиятель TypeError
    # и вся пачка стоит «master-не-стоит».
    print("собирает: списком")
    import importlib.util
    spec = importlib.util.spec_from_file_location("merge_queue_probe", QUEUE)
    mq = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mq)
    s = Stand(tmp / "собирает-списком")
    s.change(s.proj, "harness/config/mechanisms.yaml",
             "механизмы:\n- файл: scripts/build-docs.py\n  собирает: [docs/А.md, docs/Б.md]\n"
             "- файл: scripts/build-one.py\n  собирает: docs/В.md\n- файл: scripts/plain.py\n")
    try:
        built = mq.built_files(s.proj, "master")
    except TypeError as err:
        built = f"TypeError: {err}"
    check("каждый документ — своему генератору", {"docs/А.md": "scripts/build-docs.py",
          "docs/Б.md": "scripts/build-docs.py", "docs/В.md": "scripts/build-one.py"}, built)


def case_first_request(tmp: Path) -> None:
    # Поломка: ускоритель самой очереди стоит в хвосте за десятками заявок (07.12: 57 заявок,
    # ~1 ветка/ч), либо едет с соседями и ждёт разбора их красных. Заявка «первой» берётся раньше старших и одна.
    print("первой: заявка с флагом идёт вперёд и одна")
    import importlib.util
    from types import SimpleNamespace
    spec = importlib.util.spec_from_file_location("merge_queue_first", QUEUE)
    mq = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mq)
    queue = tmp / "первой"
    # Не репа: файлов веток нет, отбор прежний. Предпроверку подачи судит своя проба
    # (test_merge_queue_presubmit.py) — здесь она без ветки упала бы на rev().
    ctx = SimpleNamespace(queue_dir=queue, project=tmp, presubmit=False, pack_registries=())
    saved_logs = os.environ.get("HARNESS_LOG_DIR")
    os.environ["HARNESS_LOG_DIR"] = str(tmp / "первой-журналы")  # события пробы — не в боевой журнал
    for name, first in (("1-1.json", False), ("2-1.json", False), ("3-1.json", True), ("4-1.json", True)):
        mq.write_json_atomic(queue / "заявки" / name, {"ветка": name, "дерево": str(tmp), "первой": first})
    mq.batch_size = lambda ctx: 3

    def claim(ctx, name, request):
        (queue / "заявки" / name).unlink()
        return SimpleNamespace(name=name)
    mq.claim = claim
    check("первой: каждая срочная — одна и раньше старших, соседи — следующей пачкой в прежнем порядке",
          [["3-1.json"], ["4-1.json"], ["1-1.json", "2-1.json"]],
          [[e.name for e in mq.claim_pack(ctx)] for _ in range(3)])
    try:
        flag = getattr(mq.parse(["b", "--первой"]), "first", None)
    except SystemExit:
        flag = "argparse: флага нет"
    check("первой: флаг подачи --первой", True, flag)
    mq.require_main_on_master = mq.require_clean = lambda *a: None
    mq.find_tree = lambda ctx, target: {"branch": "bx", "path": tmp}
    mq.find_request = lambda ctx, branch: None
    mq.await_result = lambda ctx, name, requested: json.loads(
        (queue / "заявки" / name).read_text(encoding="utf-8"))
    try:
        written = mq.submit(ctx, "bx", SimpleNamespace(fields={}), first=True).get("первой")
    except TypeError as err:
        written = f"TypeError: {err}"
    check("первой: подача пишет поле заявки", True, written)
    os.environ.pop("HARNESS_LOG_DIR") if saved_logs is None else os.environ.update(HARNESS_LOG_DIR=saved_logs)


def load_queue(alias: str):
    import importlib.util
    spec = importlib.util.spec_from_file_location(alias, QUEUE)
    mq = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mq)
    return mq


def disjoint_packs(tmp: Path, label: str, *changes: dict) -> tuple:
    """Заявки по порядку с правками changes ({путь: текст} на ветку) → (первая пачка, заявки/
    после неё, вторая пачка). Забор настоящим rename, ворота не зовутся."""
    from types import SimpleNamespace
    mq = load_queue(f"merge_queue_{label}")
    s = Stand(tmp / label)
    s.change(s.proj, "harness/config/mechanisms.yaml",
             "механизмы:\n- файл: scripts/build.py\n  собирает: docs/built.md\n")
    for i, files in enumerate(changes, 1):
        branch, where = s.tree(f"{label}{i}")
        for rel, text in files.items():
            s.change(where, rel, text)
        mq.write_json_atomic(s.base / "очередь" / "заявки" / f"{i}-1.json",
                             {"ветка": branch, "дерево": str(where)})
    ctx = SimpleNamespace(queue_dir=s.base / "очередь", project=s.proj, pack_registries=())
    (ctx.queue_dir / "взяты").mkdir(parents=True, exist_ok=True)
    mq.batch_size = lambda ctx: 3

    def claim(ctx, name, request):
        os.rename(ctx.queue_dir / "заявки" / name, ctx.queue_dir / "взяты" / name)
        return SimpleNamespace(name=name)
    mq.claim = claim
    saved_logs = os.environ.get("HARNESS_LOG_DIR")
    os.environ["HARNESS_LOG_DIR"] = str(s.logs)  # события пробы — не в боевой журнал
    try:
        pack = [e.name for e in mq.claim_pack(ctx)]
        left = sorted(p.name for p in (ctx.queue_dir / "заявки").iterdir())
        following = [e.name for e in mq.claim_pack(ctx)]
    finally:
        os.environ.pop("HARNESS_LOG_DIR") if saved_logs is None else os.environ.update(HARNESS_LOG_DIR=saved_logs)
    return pack, left, following


def case_pack_disjoint_files(tmp: Path) -> None:
    # Поломка: в пачку идут ветки с общим файлом — сосед rebase-ом конфликтует (код 1) или
    # краснеет на сверке/воротах (7/4): за 24 ч 29 из 48 отказов (60 %), горячий файл
    # harness/config/probe-mutations.yaml. Пересекающаяся заявка ждёт следующую пачку.
    print("П3: пачка — только ветки с непересекающимися файлами")
    check("П3а: общий файл — разные пачки: вторая ждёт в заявки/ и берётся следующей, третья "
          "без общего файла — в первую",
          (["1-1.json", "3-1.json"], ["2-1.json"], ["2-1.json"]),
          disjoint_packs(tmp, "p3a", {"a.txt": "первая\n"}, {"a.txt": "вторая\n", "b.txt": "б\n"},
                         {"c.txt": "третья\n"}))
    check("П3б: без общего файла — одна пачка",
          (["1-1.json", "2-1.json"], [], []),
          disjoint_packs(tmp, "p3b", {"a.txt": "первая\n"}, {"b.txt": "вторая\n"}))
    check("П3в: общий только dev-map.yaml и собранный документ — одна пачка",
          (["1-1.json", "2-1.json"], [], []),
          disjoint_packs(tmp, "p3c", {"dev-map.yaml": "a: 1\n", "docs/built.md": "1\n", "a.txt": "1\n"},
                         {"dev-map.yaml": "b: 2\n", "docs/built.md": "2\n", "b.txt": "2\n"}))
    # Файл с merge=union сливается без конфликта, а делил пачки: docs/ИЗМЕНЕНИЯ-ПАКЕТА.md правят
    # 55 из 458 коммитов master. Union задаёт .gitattributes стенда, не шаблон в коде.
    check("П3г: общий только файл с merge=union — одна пачка",
          (["1-1.json", "2-1.json"], [], []),
          disjoint_packs(tmp, "p3d", {JOURNAL: "| 1 | первая |\n", "a.txt": "1\n"},
                         {JOURNAL: "| 2 | вторая |\n", "b.txt": "2\n"}))


def case_merger_releases_on_new_code(tmp: Path) -> None:
    # Поломка: слиятель часами держит замок на коде, прочитанном при старте (10.12: флаг
    # --первой игнорировался, 52 заявки переподавали руками). Код на диске новее — после
    # пачки замок отпускается. Живой файл не трогаем: «новее» — сдвиг запомненного mtime.
    print("перезапуск: слиятель отпускает замок, когда код на диске новее")
    from types import SimpleNamespace
    mq = load_queue("merge_queue_reexec_serve")
    noop = lambda *a, **k: None  # noqa: E731
    for name in ("beat", "start_settling", "sweep_old_results", "resolve_orphans", "drop_expired",
                 "release_held", "prepare_pack", "pause", "commit_memory", "finish_settling"):
        setattr(mq, name, noop)
    packs = []
    mq.release_waits = lambda ctx: False
    mq.claim_pack = lambda ctx: ["пачка"] if len(packs) < 3 else []
    mq.run_pack_safely = lambda ctx, pack: packs.append(pack)
    mq.release_due = lambda ctx, own: False
    ctx = SimpleNamespace(queue_dir=tmp / "перезапуск-слиятель")
    mq.serve(ctx, "свой.json")
    check("перезапуск: код прежний — пачки до пустой очереди", 3, len(packs))
    packs.clear()
    mq.CODE_MTIME = 0.0
    mq.serve(ctx, "свой.json")
    check("перезапуск: код новее — одна пачка, замок отпущен", 1, len(packs))


def case_waiter_reexecs_on_new_code(tmp: Path) -> None:
    # Поломка: ждущий итог заявки живёт часами и, взяв свободный замок, сливает старым кодом.
    # Код новее — процесс перезапускается тем же argv; повторная подача находит свою заявку,
    # вторую не пишет, «первой» не теряет.
    print("перезапуск: ждущий перезапускается, заявка одна")
    from types import SimpleNamespace
    mq = load_queue("merge_queue_reexec_wait")
    queue = tmp / "перезапуск-ждущий"
    ctx = SimpleNamespace(queue_dir=queue)
    name = "1-1.json"
    mq.write_json_atomic(queue / "заявки" / name, {"ветка": "bx", "дерево": str(tmp), "pid": 1,
                         "подано": "2026-12-10T10:00:00+05:00", "первой": True})

    class Exec(Exception):
        pass

    class Waited(Exception):
        pass

    def fake_execv(path, args):
        raise Exec(args)

    def no_progress(ctx, requested):
        raise Waited()

    mq.release_waits = lambda ctx: False
    mq.try_lock = lambda ctx: None
    mq.stalled = no_progress
    saved_execv = os.execv
    os.execv = fake_execv
    try:
        mq.CODE_MTIME = 0.0
        try:
            mq.await_result(ctx, name, 0.0)
            seen = "вернулся без перезапуска"
        except Exec as call:
            seen = call.args[0]
        except Waited:
            seen = "ждал дальше старым кодом"
    finally:
        os.execv = saved_execv
    check("перезапуск: execv тем же интерпретатором и argv", [sys.executable, *sys.argv], seen)
    mq.require_main_on_master = mq.require_clean = lambda *a: None
    mq.find_tree = lambda ctx, target: {"branch": "bx", "path": tmp}
    mq.await_result = lambda ctx, found, requested: found
    again = mq.submit(ctx, "bx", SimpleNamespace(fields={}))
    waiting = sorted(p.name for p in (queue / "заявки").iterdir())
    check("перезапуск: подача заново ждёт ту же заявку", name, again)
    check("перезапуск: заявка одна", [name], waiting)
    check("перезапуск: «первой» сохранено", True,
          json.loads((queue / "заявки" / name).read_text(encoding="utf-8")).get("первой"))


SAMPLE = "/".join(("harness", "config", "harness.conf"))


def case_s_package_carried(tmp: Path) -> None:
    # Поломка: файл пакета, уже равный вершине (помощник положил его сам), не попадает в
    # коммит пакета — пакет копит незакоммиченное; коммитов пакета больше одного; в коммит
    # уезжает чужая правка пакета; сообщение — не ветки.
    print("s) пакет догоняется целиком одним коммитом с сообщением ветки")
    s = Stand(tmp / "s")
    branch, wt = s.tree("s")
    s.write(wt, "scripts/new.py", "новый файл\n")
    s.write(wt, "scripts/tool.py", "новый\n")
    git(wt, "add", "--", "scripts/new.py", "scripts/tool.py")
    git(wt, "commit", "-qm", "Первая правка: tool и new")
    s.change(wt, "scripts/tool2.py", "вершина\n", "Вершина ветки: tool2")
    s.write(s.pkg, "harness/scripts/tool.py", "новый\n")      # помощник положил сам
    s.write(s.pkg, "harness/scripts/new.py", "новый файл\n")  # и новый файл
    s.write(s.pkg, "harness/scripts/other.py", "чужое\n")     # чужая правка пакета
    head = s.sha("HEAD", s.pkg)
    code, data, _ = s.queue(branch, "--json")
    check("s: код 0", 0, code)
    check("s: в пакете ровно один новый коммит", "1",
          git(s.pkg, "rev-list", "--count", f"{head}..HEAD").strip())
    check("s: в коммит пакета ушли все три файла ветки",
          ["harness/scripts/new.py", "harness/scripts/tool.py", "harness/scripts/tool2.py"],
          sorted(git(s.pkg, "show", "--format=", "--name-only", "HEAD").split()))
    check("s: в пакете грязна только чужая правка", "?? harness/scripts/other.py",
          git(s.pkg, "status", "--porcelain").strip())
    check("s: заголовок коммита пакета — заголовок вершины ветки", "Вершина ветки: tool2",
          git(s.pkg, "log", "-1", "--format=%s").strip())
    body = git(s.pkg, "log", "-1", "--format=%b")
    check("s: тело называет коммиты ветки и очередь", (True, True),
          ("Первая правка: tool и new" in body, f"Очередь слияния: {branch}" in body))
    check("s: пакет_файлов 3", 3, data.get("пакет_файлов"))


def keys_stand(tmp: Path, name: str) -> tuple:
    """Стенд: образец в master и пакете; машинный конфиг знает OWNED со своим значением
    и не знает OLD (давний пропуск, не этого слияния); ветка вносит в образец NEW."""
    s = Stand(tmp / name)
    sample = '# старый ключ\nOLD="1"\nOWNED="пакет"\n'
    s.change(s.proj, SAMPLE, sample, "образец")
    s.change(s.pkg, SAMPLE, sample, "образец")   # в пакете образец лежит тем же путём
    machine = s.conf.read_text(encoding="utf-8") + '# слово владельца\nOWNED="владелец"\n'
    s.conf.write_text(machine, encoding="utf-8")
    branch, wt = s.tree(name)
    s.change(wt, SAMPLE, sample.replace('OWNED="пакет"', 'OWNED="новое"')
             + '# предел патча, байт\nNEW="5"\n')
    return s, branch, machine


def case_q_new_sample_key(tmp: Path) -> None:
    # Поломка: ключ, внесённый слиянием в образец, не доходит до машинного конфига
    # (инцидент 15.11: EVOLUTION_MAX_PATCH_BYTES) / дописано лишнее / переписано стоящее /
    # нет копии / повтор дописывает дубль.
    print("q) ключ, внесённый слиянием в образец, дописан в машинный конфиг")
    s, branch, machine = keys_stand(tmp, "q")
    code, data, _ = s.queue(branch, "--json")
    after = s.conf.read_text(encoding="utf-8")
    check("q: код 0", 0, code)
    check("q: прежний текст конфига цел — только дописано", True, after.startswith(machine))
    check("q: дописан ровно NEW с комментарием образца", '\n# предел патча, байт\nNEW="5"\n',
          after[len(machine.rstrip("\n")) + 1:])
    check("q: давний пропуск OLD не тронут", False, 'OLD=' in after)
    check("q: отчёт называет ключ", ["NEW"], data.get("ключи_машины"))
    copies = list((s.logs / "панель-копии").glob("harness.conf.*"))
    check("q: копия прежнего конфига снята", [machine],
          [c.read_text(encoding="utf-8") for c in copies])
    b2, w2 = s.tree("q2")
    s.change(w2, "a.txt", "a-q2\n")
    s.queue(b2, "--json")
    check("q: следующее слияние ничего не дописывает", after, s.conf.read_text(encoding="utf-8"))


def case_q3_sample_period_changed(tmp: Path) -> None:
    # Поломка: слияние сменило в образце срок метки (restore-probe 44640 → 10140), а машинный
    # конфиг остался при прежнем: дописываются лишь НОВЫЕ ключи / перетёрт срок владельца /
    # срок без нового ключа рядом не доезжает (ранний выход «ключей нет»).
    print("q3) срок метки, сменённый слиянием в образце, доезжает в машинный конфиг")
    s = Stand(tmp / "q3")
    sample = '# сроки меток\nHEARTBEAT_PERIODS="a:10 b:20 c:30"\n'
    s.change(s.proj, SAMPLE, sample, "образец")
    s.change(s.pkg, SAMPLE, sample, "образец")
    s.conf.write_text(s.conf.read_text(encoding="utf-8")
                      + '# сроки меток\nHEARTBEAT_PERIODS="a:10 b:99 c:30"\n', encoding="utf-8")
    branch, wt = s.tree("q3")
    merged = sample.replace("a:10 b:20", "a:15 b:25") + '# предел патча, байт\nNEW="5"\n'
    s.change(wt, SAMPLE, merged)
    code, _, _ = s.queue(branch, "--json")
    after = s.conf.read_text(encoding="utf-8")
    check("q3: код 0", 0, code)
    check("q3a: срок a (у машины прежний образца) — новый 15", True, 'HEARTBEAT_PERIODS="a:15 ' in after)
    # Строка сроков одна: дописанная вторая перетёрла бы срок владельца — оболочка берёт последнюю.
    check("q3b: срок b владельца (99) не тронут, строка сроков одна",
          ['HEARTBEAT_PERIODS="a:15 b:99 c:30"'],
          [line for line in after.splitlines() if line.startswith("HEARTBEAT_PERIODS=")])
    check("q3c: новый ключ NEW дописан", True, after.endswith('NEW="5"\n'))
    b2, w2 = s.tree("q3-2")
    # Дерево wt очередь после слияния убрала — образец второй ветки строится из текста.
    s.change(w2, SAMPLE, merged.replace("a:15", "a:16"))
    code, _, _ = s.queue(b2, "--json")
    check("q3d: срок без нового ключа рядом тоже доезжает (a:16)", (0, True),
          (code, 'HEARTBEAT_PERIODS="a:16 b:99 c:30"' in s.conf.read_text(encoding="utf-8")))


def case_q4_sample_value_changed(tmp: Path) -> None:
    # Поломка: слияние сменило в образце умолчание стоящего ключа (П6-8: CONFIRM_MAX_AGE_MIN
    # 60 → 1440), а машинный конфиг остался при прежнем — дописываются лишь НОВЫЕ ключи /
    # перетёрто значение владельца / строка ключа задвоена / без нового ключа рядом не доезжает.
    print("q4) умолчание стоящего ключа, сменённое слиянием в образце, доезжает в машинный конфиг")
    s = Stand(tmp / "q4")
    sample = '# срок согласия, мин\nTTL="60"\n# срок владельца, мин\nMINE="60"\n'
    s.change(s.proj, SAMPLE, sample, "образец")
    s.change(s.pkg, SAMPLE, sample, "образец")
    s.conf.write_text(s.conf.read_text(encoding="utf-8")
                      + '# срок согласия, мин\nTTL="60"\n# мой срок\nMINE="30"\n', encoding="utf-8")
    branch, wt = s.tree("q4")
    s.change(wt, SAMPLE, sample.replace('"60"', '"1440"'))
    code, data, _ = s.queue(branch, "--json")
    after = s.conf.read_text(encoding="utf-8")
    check("q4: код 0", 0, code)
    check("q4a: нетронутое умолчание TTL — новое 1440, строка одна", ['TTL="1440"'],
          [line for line in after.splitlines() if line.startswith("TTL=")])
    check("q4b: значение владельца MINE (30) цело", ['MINE="30"'],
          [line for line in after.splitlines() if line.startswith("MINE=")])
    check("q4c: комментарий владельца на месте", True, "# мой срок\nMINE=" in after)
    check("q4d: отчёт называет ключ", ["TTL"], data.get("ключи_машины"))


def case_q5_deliver_keys_once(tmp: Path) -> None:
    # Поломка: умолчание, сменённое уже влитым коммитом (П6-8 слит до носителя), нечем
    # донести — разовый проход --доставить-ключи не меняет значение / перетирает своё
    # владельца / трогает master / повтор задваивает строку.
    print("q5) --доставить-ключи: разовый проход умолчаний для уже влитого изменения")
    s = Stand(tmp / "q5")
    sample = '# срок согласия, мин\nTTL="60"\n# срок владельца, мин\nMINE="60"\n'
    before = s.change(s.proj, SAMPLE, sample, "образец")
    after = s.change(s.proj, SAMPLE, sample.replace('"60"', '"1440"'), "П6-8")
    s.conf.write_text(s.conf.read_text(encoding="utf-8")
                      + '# срок согласия, мин\nTTL="60"\n# мой срок\nMINE="30"\n', encoding="utf-8")
    code, _, out = s.queue("--доставить-ключи", before, after)
    text = s.conf.read_text(encoding="utf-8")
    check("q5: код 0", 0, code)
    check("q5a: TTL — новое 1440, строка одна", ['TTL="1440"'],
          [line for line in text.splitlines() if line.startswith("TTL=")])
    check("q5b: значение владельца MINE (30) цело", ['MINE="30"'],
          [line for line in text.splitlines() if line.startswith("MINE=")])
    check("q5c: вывод называет ключ", True, "TTL" in out)
    check("q5d: master не сдвинут", after, s.sha())
    code, _, _ = s.queue("--доставить-ключи", before, after)
    check("q5e: повтор ничего не меняет", (0, text), (code, s.conf.read_text(encoding="utf-8")))


def case_r_key_unwritable(tmp: Path) -> None:
    # Поломка: конфиг не записан, а очередь молчит «слито» — ключа на машине нет.
    print("r) машинный конфиг не пишется — отказ называет ключ")
    s, branch, machine = keys_stand(tmp, "r")
    s.conf.chmod(0o444)
    before = s.sha()
    code, data, out = s.queue(branch, "--json")
    check("r: код 10", 10, code)
    check("r: слито — master ушёл вперёд", True, s.sha() != before and s.sha() == data.get("sha_после"))
    check("r: отказ называет NEW и конфиг", True, "NEW" in out and str(s.conf) in out)
    check("r: конфиг не тронут", machine, s.conf.read_text(encoding="utf-8"))


def case_r2_key_root_dir(tmp: Path) -> None:
    # Поломка: каталог конфига чужой (root), файл свой — очередь судит каталог и
    # отдаёт код 10, хотя ключ дописать можно (23.11: 11 ключей не дошли до машины).
    print("r2) каталог конфига закрыт, файл свой — ключ дописан")
    s, branch, machine = keys_stand(tmp, "r2")
    closed = s.base / "etc-root"
    closed.mkdir()
    s.conf = s.conf.rename(closed / "harness.conf")
    closed.chmod(0o555)
    try:
        code, data, _ = s.queue(branch, "--json")
        after = s.conf.read_text(encoding="utf-8")
    finally:
        closed.chmod(0o755)
    check("r2: код 0", 0, code)
    check("r2: дописан NEW, прежнее цело", (True, True),
          (after.startswith(machine), after.endswith('# предел патча, байт\nNEW="5"\n')))
    check("r2: отчёт называет ключ", ["NEW"], data.get("ключи_машины"))
    check("r2: копия снята вне закрытого каталога", 1,
          len(list((s.logs / "панель-копии").glob("harness.conf.*"))))


MAP_TEXT = ("lines:\n- id: l1\n  tasks:\n  - id: t1\n    status: plan\n"
            "  - id: t2\n    status: plan\n  - id: t3\n    status: plan\n")


def map_stand(tmp: Path, name: str) -> tuple:
    """Карта в master, ветка помощника правит t1 — слияние трогает dev-map.yaml."""
    s = Stand(tmp / name)
    s.change(s.proj, "dev-map.yaml", MAP_TEXT, "карта")
    branch, wt = s.tree(name)
    s.change(wt, "dev-map.yaml", MAP_TEXT.replace("plan", "test", 1), "t1 в test")
    return s, branch


def hold_map_lock(s: Stand, seconds: float) -> subprocess.Popen:
    """Писатель карты держит ОБЩИЙ лок карты; возврат — когда лок взят."""
    lock = s.logs / "locks/services/dev-map.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    holder = subprocess.Popen([sys.executable, "-c",
                               "import fcntl,sys,time\n"
                               "h=open(sys.argv[1],'a'); fcntl.flock(h, fcntl.LOCK_EX)\n"
                               "print('взят', flush=True); time.sleep(float(sys.argv[2]))\n"
                               "print(time.time(), flush=True)",
                               str(lock), str(seconds)], stdout=subprocess.PIPE, text=True)
    holder.stdout.readline()
    return holder


def case_t_dirty_map(tmp: Path) -> None:
    # Поломка: очередь не коммитит карту писателей — код 4 «мешают-правки» (16.11 трижды);
    # коммит мимо общего лока карты — гонка с писателем.
    print("т) грязная карта основного — очередь коммитит её сама под локом карты")
    s, branch = map_stand(tmp, "t")
    s.write(s.proj, "dev-map.yaml", MAP_TEXT.replace("t3\n    status: plan", "t3\n    status: wip"))
    holder = hold_map_lock(s, 3)
    started = time.monotonic()
    code, _, _ = s.queue(branch, "--json")
    waited = time.monotonic() - started
    released = float(holder.stdout.readline())
    holder.wait()
    check("т: код 0", 0, code)
    subjects = git(s.proj, "log", "--format=%s", "master").splitlines()
    want = f"Карта: записи писателей карты — коммит очереди слияния перед {branch}"
    check("т: коммит карты в истории", True, want in subjects)
    text = s.read("dev-map.yaml")
    check("т: обе правки карты в master", (True, True),
          ("t1\n    status: test" in text, "t3\n    status: wip" in text))
    check("т: карта основного чиста", "", git(s.proj, "status", "--porcelain", "--", "dev-map.yaml"))
    check("т: коммит ждал лок писателя карты", True, waited >= 2.5)
    # Время всей подачи лок не судит: его ждут и другие шаги очереди. Коммит карты — не раньше,
    # чем писатель отпустил лок (%ct — целые секунды, отсюда int).
    stamps = dict(line.split(" ", 1)[::-1] for line in
                  git(s.proj, "log", "--format=%ct %s", "master").splitlines())
    check("т: коммит карты — после того, как писатель отпустил лок", True,
          int(stamps.get(want, 0)) >= int(released))
    check("т: карта закоммичена до ворот — ворота один раз", 1, len(s.gate_blocks()))


def case_t6_map_lock_busy_long(tmp: Path) -> None:
    # Поломка: лок карты занят дольше ожидания очереди — пачка отказана кодом 4 «мешают-правки»
    # (14.12 09:47, 4 ветки; ожидание было числом 60 в коде). Ожидание не из ключа
    # COMMIT_LOCK_WAIT_SEC — очередь ждёт свои 60 с и отказывает; занятый лок не возвращает
    # пачку в очередь — отказ.
    print("т6) лок карты занят 90 с чужим писателем — пачка не отказана, карта закоммичена после")
    s, branch = map_stand(tmp, "t6")
    set_conf(s, COMMIT_LOCK_WAIT_SEC="5")
    s.write(s.proj, "dev-map.yaml", MAP_TEXT.replace("t3\n    status: plan", "t3\n    status: wip"))
    holder = hold_map_lock(s, 90)
    started = time.monotonic()
    code, data, out = s.queue(branch, "--json")
    waited = time.monotonic() - started
    holder.wait()
    check("т6: код 0, а не 4 «мешают-правки»", (0, "слито"), (code, data.get("итог")))
    check("т6: слияние дождалось писателя карты", True, waited >= 85)
    # Коммит карты из ff называет вершину (sha), из начала круга — ветку: судим по началу темы.
    subjects = git(s.proj, "log", "--format=%s", "master").splitlines()
    want = "Карта: записи писателей карты — коммит очереди слияния перед "
    check("т6: коммит карты в истории", True, any(line.startswith(want) for line in subjects))
    text = s.read("dev-map.yaml")
    check("т6: обе правки карты в master", (True, True),
          ("t1\n    status: test" in text, "t3\n    status: wip" in text))
    check("т6: ожидание лока — из ключа (5 с), а не 60", True,
          "лок карты занят дольше 5 с" in out)
    reasons = [(r.get("data") or {}).get("причина_возврата") for r in rows_of(s, branch, "mq.возврат")]
    check("т6: исчерпав повторы, пачка вернулась в очередь (причина «лок-карты»)", True,
          "лок-карты" in reasons)


def case_t7_merge_waits_map_writer(tmp: Path) -> None:
    # Поломка: git merge основного дерева идёт мимо лока карты — писатель, прочитавший карту до
    # слияния, кладёт старый снимок после, карточка ветки исчезает с диска (22.12, 23:02).
    print("т7) слияние попало между чтением и записью писателя карты — целы обе карточки")
    mq = load_queue("merge_queue_map_race")
    repo, lock = tmp / "т7", tmp / "т7.lock"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "master")
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@t")
    board = repo / "dev-map.yaml"
    card = lambda i: [f"      - id: {i}\n", "        status: plan\n"]      # noqa: E731
    board.write_text("lines:\n  - id: harness\n    tasks:\n" + "".join(card("t.old")), encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "карта")
    git(repo, "checkout", "-qb", "br")
    board.write_text(mq.cards.insert_cards(board.read_text(encoding="utf-8"), "harness", [card("t.ветки")]),
                     encoding="utf-8")
    git(repo, "commit", "-qam", "ветка")
    git(repo, "checkout", "-q", "master")
    mq.cards.lock_path = lambda: lock
    mq.cards.commit_cards = lambda *a: None
    read, merged = threading.Event(), threading.Event()

    def slow_card(text: str) -> list:
        read.set()
        merged.wait(3)                      # писатель считает, слияние пробует пройти
        return [card("t.писателя")]

    writer = threading.Thread(target=mq.cards.write_cards_locked, args=(board, "harness", slow_card))
    writer.start()
    read.wait(20)
    ctx = types.SimpleNamespace(project=repo, map_lock_wait=20, own_commits=set(), unindexed=set())
    mq.commit_dirty_map = lambda *a: None   # запись писателя коммитит настоящая очередь — случай «т»
    first = mq.fast_forward(ctx, "br")
    merged.set()
    writer.join()
    on_disk = board.read_text(encoding="utf-8")
    in_head = git(repo, "show", "HEAD:dev-map.yaml")
    check("т7: карточка писателя на диске", True, "t.писателя" in on_disk)
    check("т7: карта грязна — слияния нет, новый круг", (False, False), (first, "t.ветки" in in_head))
    git(repo, "commit", "-qam", "запись писателя")
    git(repo, "checkout", "-q", "br")
    git(repo, "commit", "--allow-empty", "-qm", "лок свободен")
    git(repo, "checkout", "-q", "master")
    with mq.cards.map_lock(lock):
        ctx.map_lock_wait = 0.3
        try:
            mq.fast_forward(ctx, "br")
            busy = False
        except mq.cards.LockBusy:
            busy = True
    check("т7: лок занят дольше срока — LockBusy, а не слияние мимо", True, busy)


def case_t8_fast_lane_map_lock_busy(tmp: Path) -> None:
    # Поломка: LockBusy быстрой дорожки не ловится — слиятель падает кодом 6 «упал вне шагов».
    print("т8) быстрая дорожка: лок карты занят на всех повторах — заявка назад в очередь, rest идёт")
    mq = load_queue("merge_queue_fast_lock")
    sent, tries = [], []

    def busy(ctx, tip):
        tries.append(tip)
        raise mq.cards.LockBusy("стенд")

    mq.fast_forward = mq.commit_dirty_map = busy
    mq.rev = lambda *a: "base"
    mq.send_back = lambda ctx, entry, info, why: sent.append((entry.name, why))
    for name in ("mark_pack", "yield_to_release", "build_chain", "judge_direct", "pause",
                 "clear_dead_index_lock"):
        setattr(mq, name, lambda *a, **k: None)
    entry = types.SimpleNamespace(name="e", branch="b", before="base", tip="tip", fate="green", stop=None,
                                  done=False, report=types.SimpleNamespace(fields={}), begin_attempt=lambda base: None)
    ctx = types.SimpleNamespace(project=tmp, retries=1, queue_dir=tmp / "т8")
    ok = mq.fast_lane_safely(ctx, [entry], [])
    check("т8: заявка вернулась с причиной «лок-карты», остальным путь открыт", ([("e", "лок-карты")], True),
          (sent, ok))
    check("т8: слияние пробовали дважды (повтор 1)", 2, tries.count("tip"))


ARCHIVE = "docs/dev-map-archive.yaml"
ARCHIVE_TEXT = "lines:\n- id: l1\n  tasks:\n  - id: t0\n    status: done\n"
KEEPS_TASKS_HOOK = ("#!/usr/bin/env bash\n"
                    "git diff --cached --name-only | python3 scripts/check-map-keeps-tasks.py\n")


def map_ids(text: str) -> set:
    return set(re.findall(r"^\s+- id:\s*(\S+)\s*$", text, re.M))


def lay_keeps_tasks_gate(s) -> list:
    """Гейт пропажи задач — в проект стенда вместе с импортами; отдаёт положенные пути."""
    names = with_imports(HERE.parent, ["scripts/check-map-keeps-tasks.py"])
    for name in names:
        s.write(s.proj, name, (HERE.parent / name).read_text(encoding="utf-8"))
    return names


def case_t2_map_with_archive(tmp: Path) -> None:
    # Поломка: очередь коммитит карту без архива — гейт «карта_теряет_задачи» отвергает
    # коммит, карта и архив главного дерева грязные навсегда (28.11: 31 карточка ушла
    # в архив, в каждом журнале очереди «карта не закоммичена (обёртка, код 1)»).
    print("т2) приёмка перенесла карточку в архив — очередь коммитит карту вместе с архивом")
    s = Stand(tmp / "т2")
    gate = lay_keeps_tasks_gate(s)
    s.write(s.proj, ARCHIVE, ARCHIVE_TEXT)
    s.write(s.proj, "dev-map.yaml", MAP_TEXT)
    git(s.proj, "add", "--", *gate, ARCHIVE, "dev-map.yaml")
    git(s.proj, "commit", "-qm", "карта, архив, гейт пропажи задач")
    hook = s.proj / ".git/hooks/pre-commit"
    hook.write_text(KEEPS_TASKS_HOOK, encoding="utf-8")
    hook.chmod(0o755)
    branch, wt = s.tree("t2")
    s.change(wt, "a.txt", "a-t2\n")
    # Перенос приёмкой (archive-map.py --перенести): t3 ушла из карты в архив, без коммита.
    s.write(s.proj, "dev-map.yaml", MAP_TEXT.replace("  - id: t3\n    status: plan\n", ""))
    s.write(s.proj, ARCHIVE, ARCHIVE_TEXT + "  - id: t3\n    status: done\n")
    code, _, out = s.queue(branch, "--json")
    check("т2: код 0, правка ветки в master", (0, "a-t2\n"), (code, s.read("a.txt")))
    check("т2: отказа коммита карты нет", [],
          [line for line in out.splitlines() if "карта не закоммичена" in line])
    check("т2: карта и архив основного чисты", "",
          git(s.proj, "status", "--porcelain", "--", "dev-map.yaml", ARCHIVE))
    want = f"Карта: записи писателей карты — коммит очереди слияния перед {branch}"
    shas = git(s.proj, "log", "--format=%H", f"--grep=^{re.escape(want)}$", "master").split()
    files = git(s.proj, "show", "--format=", "--name-only", shas[0]).split() if shas else []
    check("т2: карта и архив одним коммитом", ["dev-map.yaml", ARCHIVE], sorted(files))
    kept = (map_ids(git(s.proj, "show", "master:dev-map.yaml"))
            | map_ids(git(s.proj, "show", f"master:{ARCHIVE}")))
    check("т2: ни одна карточка не потеряна", {"t0", "t1", "t2", "t3"}, kept)


DETAILS = "docs/dev-map-подробности.yaml"
WEED_HOOK = "#!/usr/bin/env bash\nexec python3 scripts/weed-the-map.py --проверить\n"
# 504 знака, предложениями: так summary карточки писателя превысил потолок 500 (01.12).
LONG_SUMMARY = ("Писатель карты завёл длинную находку. " * 14)[:504]


def case_t3_map_weeded(tmp: Path) -> None:
    # Поломка: очередь коммитит карту писателей как есть — гейт «прополка карты» отказывает
    # (summary 504 > 500), карта основного грязная, очередь стоит кодом 4 (01.12 ~6 ч).
    # Прополка не той копией (HERE, дерево помощника) — карта стенда не прополота.
    print("т3) summary карточки писателя длиннее потолка — очередь полет карту и коммитит")
    s = Stand(tmp / "т3")
    s.write(s.proj, "scripts/weed-the-map.py", (HERE / "weed-the-map.py").read_text(encoding="utf-8"))
    (s.proj / "scripts/lib").symlink_to(HERE / "lib")
    s.write(s.proj, "dev-map.yaml", MAP_TEXT)
    git(s.proj, "add", "--", "scripts/weed-the-map.py", "scripts/lib", "dev-map.yaml")
    git(s.proj, "commit", "-qm", "карта и прополка")
    set_conf(s, DEVMAP_SUMMARY_MAX="500")
    hook = s.proj / ".git/hooks/pre-commit"
    hook.write_text(WEED_HOOK, encoding="utf-8")
    hook.chmod(0o755)
    branch, wt = s.tree("t3")
    s.change(wt, "a.txt", "a-t3\n")
    # Писатель (evolution-net, ревизия) дописал summary сверх потолка и не закоммитил.
    s.write(s.proj, "dev-map.yaml", MAP_TEXT.replace(
        "t3\n    status: plan\n", f't3\n    status: plan\n    summary: "{LONG_SUMMARY}"\n'))
    code, _, out = s.queue(branch, "--json")
    check("т3: код 0, правка ветки в master", (0, "a-t3\n"), (code, s.read("a.txt")))
    check("т3: отказа коммита карты нет", [],
          [line for line in out.splitlines() if "карта не закоммичена" in line])
    check("т3: карта и подробности основного чисты", "",
          git(s.proj, "status", "--porcelain", "--", "dev-map.yaml", DETAILS))
    summary = re.search(r'^\s+summary: "(.*)"$', git(s.proj, "show", "master:dev-map.yaml"), re.M)
    check("т3: summary карточки в master не длиннее 500", True,
          bool(summary) and len(summary.group(1)) <= 500)
    check("т3: полный текст в подробностях master", True,
          LONG_SUMMARY in git(s.proj, "show", f"master:{DETAILS}", check=False))
    check("т3: ни одна карточка не потеряна", {"t1", "t2", "t3"},
          map_ids(git(s.proj, "show", "master:dev-map.yaml")))


def stale_map_stand(tmp: Path, name: str, writer_text: str) -> tuple:
    """Писатель прочёл карту, master получил коммит карты (t2 → test), писатель кладёт на диск
    СТАРЫЙ снимок со своей правкой. Ветка карты не трогает."""
    s = Stand(tmp / name)
    s.change(s.proj, "dev-map.yaml", MAP_TEXT, "карта")
    branch, wt = s.tree(name)
    s.change(wt, "a.txt", f"a-{name}\n")
    s.change(s.proj, "dev-map.yaml", MAP_TEXT.replace("t2\n    status: plan", "t2\n    status: test"),
             "t2 в test")
    s.write(s.proj, "dev-map.yaml", writer_text)
    return s, branch


def case_t4_stale_map_snapshot(tmp: Path) -> None:
    # Поломка: очередь коммитит рабочий файл карты целиком — старый снимок писателя откатывает
    # коммиты карты, легшие в master после его чтения (2e72b0bac 13.12 откатил c01add559).
    print("т4) карта писателя — старый снимок; master ушёл вперёд — обе правки целы")
    s, branch = stale_map_stand(tmp, "t4", MAP_TEXT.replace("t3\n    status: plan", "t3\n    status: wip"))
    code, _, out = s.queue(branch, "--json")
    text = git(s.proj, "show", "master:dev-map.yaml")
    check("т4: код 0, правка ветки в master", (0, "a-t4\n"), (code, s.read("a.txt")))
    check("т4: коммит master (t2 test) не откачен, правка писателя (t3 wip) легла", (True, True),
          ("t2\n    status: test" in text, "t3\n    status: wip" in text))
    check("т4: карта основного чиста", "", git(s.proj, "status", "--porcelain", "--", "dev-map.yaml"))


def case_t5_stale_map_conflict(tmp: Path) -> None:
    # Поломка: правка писателя на той же строке, что коммит master, молча побеждает его —
    # откат без следа. Ожидание: отказ коммита карты с именем карточки, карта master цела;
    # ветка, карты не трогающая, сливается (грязная карта ей не мешает).
    print("т5) правка писателя по старому снимку спорит с master — отказ с именем карточки")
    s, branch = stale_map_stand(tmp, "t5", MAP_TEXT.replace("t2\n    status: plan", "t2\n    status: wip"))
    code, _, out = s.queue(branch, "--json")
    check("т5: код 0, правка ветки в master", (0, "a-t5\n"), (code, s.read("a.txt")))
    check("т5: карта master не откачена (t2 test)", True,
          "t2\n    status: test" in git(s.proj, "show", "master:dev-map.yaml"))
    check("т5: отказ называет карточку t2", True,
          any("карта не закоммичена" in line and "t2" in line for line in out.splitlines()))
    check("т5: правка писателя осталась на диске", True, "t2\n    status: wip" in s.read("dev-map.yaml"))


def onto_head_under_editor(tmp: Path, name: str, times: int) -> tuple:
    """(отказ onto_head, правок редактора, карта на диске): редактор без лока дописывает карту сразу
    после того, как очередь слила её текст, но ещё не записала, — первые times раз."""
    s, _ = stale_map_stand(tmp, name, MAP_TEXT.replace("t3\n    status: plan", "t3\n    status: wip"))
    mq = load_queue(f"merge_queue_{name}")
    real, edits = mq.git, []

    def git_then_editor(where, *args, **kwargs):
        done = real(where, *args, **kwargs)
        if args[0] == "merge-file" and len(edits) < times:
            edits.append(f"# редактор {len(edits) + 1}\n")
            s.write(s.proj, "dev-map.yaml", s.read("dev-map.yaml") + edits[-1])
        return done

    mq.git = git_then_editor
    return mq.onto_head(s.proj, "dev-map.yaml"), edits, s.read("dev-map.yaml")


def case_t9_editor_between_read_and_write(tmp: Path) -> None:
    # Поломка: слитая карта ложится поверх правки, сделанной между чтением и заменой, — правка
    # редактора пропадает молча: лока он не берёт.
    print("т9) карту правят между чтением и записью очереди — правка цела")
    refusal, edits, text = onto_head_under_editor(tmp, "t9", 1)
    check("т9: правка редактора, писателя (t3 wip) и master (t2 test) целы", (None, 1, True, True, True),
          (refusal, len(edits), edits[0] in text, "t3\n    status: wip" in text, "t2\n    status: test" in text))
    refusal, edits, text = onto_head_under_editor(tmp, "t9b", 100)
    check("т9: правят на каждой попытке — попытки кончаются, отказ назван, правки целы", (True, True, True),
          (1 < len(edits) < 100, "карта не закоммичена" in (refusal or ""), all(e in text for e in edits)))


DONE_CARDS = "".join(f"  - id: d{n}\n    status: done\n" for n in range(12))


def map_after_archive_move(tmp: Path, name: str, old: str, head: str, written: str) -> tuple:
    """(отказ onto_head, карта на диске): в master карта old, затем head; писатель кладёт written,
    перенеся карточки DONE_CARDS в архив, и ничего не коммитит."""
    s = Stand(tmp / name)
    s.change(s.proj, ARCHIVE, ARCHIVE_TEXT, "архив")
    s.change(s.proj, "dev-map.yaml", old, "карта")
    s.change(s.proj, "dev-map.yaml", head, "карта ушла вперёд")
    s.write(s.proj, "dev-map.yaml", written.replace(DONE_CARDS, ""))
    s.write(s.proj, ARCHIVE, ARCHIVE_TEXT + DONE_CARDS)
    return load_queue(f"merge_queue_{name}").onto_head(s.proj, "dev-map.yaml"), s.read("dev-map.yaml")


def case_t10_archive_move_from_head(tmp: Path) -> None:
    # Поломка: перенесённые в архив карточки считаются отличием от HEAD, и базой писателя выходит
    # старая ревизия, где их ещё не было, — ложный спор держит очередь кодом 4.
    print("т10) писатель от HEAD перенёс много карточек в архив — записи ложатся без спора")
    with_newcomer = MAP_TEXT + "  - id: new\n    status: plan\n    title: новичок\n    summary: пришёл после\n"
    head = with_newcomer + DONE_CARDS
    by_writer = ("t3\n    status: plan", "t3\n    status: wip")
    refusal, text = map_after_archive_move(tmp, "t10", MAP_TEXT, head, head.replace(*by_writer))
    check("т10: отказа нет", None, refusal)
    check("т10: новичок и запись писателя на месте, перенесённые в карте не воскресли",
          with_newcomer.replace(*by_writer), text)
    # Последний коммит карты правил лишь карточку, которую затем перенесли: спорить не о чем.
    old = head.replace("d5\n    status: done\n", "d5\n    status: wip\n    note: x\n")
    refusal, text = map_after_archive_move(tmp, "t10b", old, head, head.replace(*by_writer))
    check("т10: ревизии разнятся только перенесённой карточкой — отказа нет, запись легла",
          (None, with_newcomer.replace(*by_writer)), (refusal, text))


def case_t11_stale_snapshot_with_archive_move(tmp: Path) -> None:
    # Поломка: перенос в архив объявляет писателя пишущим от HEAD — его старый снимок откатывает
    # коммит карты, легший в master после чтения.
    print("т11) старый снимок и перенос в архив — коммит master не откачен")
    old = MAP_TEXT + DONE_CARDS
    in_master = ("t2\n    status: plan", "t2\n    status: test")
    by_writer = ("t3\n    status: plan", "t3\n    status: wip")
    refusal, text = map_after_archive_move(tmp, "t11", old, old.replace(*in_master), old.replace(*by_writer))
    check("т11: t2 test (master) и t3 wip (писатель) целы, перенесённые ушли",
          (None, MAP_TEXT.replace(*in_master).replace(*by_writer)), (refusal, text))
    # Снимок старше самих перенесённых карточек: в архив их унёс другой писатель, прочитавший HEAD.
    refusal, text = map_after_archive_move(tmp, "t11b", MAP_TEXT, MAP_TEXT.replace(*in_master) + DONE_CARDS,
                                           MAP_TEXT.replace(*by_writer))
    check("т11: снимок без перенесённых карточек — t2 test цел, они в карте не воскресли",
          (None, MAP_TEXT.replace(*in_master).replace(*by_writer)), (refusal, text))


def case_t12_archive_move_keeps_head_edit(tmp: Path) -> None:
    # Поломка: HEAD и прочитанная ревизия разнятся только перенесённой карточкой, и её правка в master
    # молча уступает версии из архива; карточка, возвращённая из архива в карту, пропадает из обоих мест.
    print("т12) карточку правили или вернули в master, писатель по старому снимку держит её в архиве")
    in_master = ("d5\n    status: done\n", "d5\n    status: wip\n    note: вернули\n")
    old = MAP_TEXT + DONE_CARDS
    refusal, _ = map_after_archive_move(tmp, "t12", old, old.replace(*in_master), old)
    check("т12: правка d5 в master не уступает архиву молча — отказ", True, "карта не закоммичена" in (refusal or ""))
    # Снимок старше самой карточки: в архив её унёс другой писатель, а master правил после.
    s = Stand(tmp / "t12c")
    first = MAP_TEXT.replace("  - id: t1\n", "  - id: d5\n    status: done\n  - id: t1\n").replace(
        "t1\n    status: plan", "t1\n    status: test")
    for text in (MAP_TEXT, first, first.replace(*in_master)):
        s.change(s.proj, "dev-map.yaml", text, "карта")
    s.write(s.proj, "dev-map.yaml", MAP_TEXT.replace("t3\n    status: plan", "t3\n    status: wip"))
    s.write(s.proj, ARCHIVE, ARCHIVE_TEXT + "  - id: d5\n    status: done\n")
    refusal = load_queue("merge_queue_t12c").onto_head(s.proj, "dev-map.yaml")
    check("т12: снимок без d5, правка d5 в master не уступает архиву — отказ называет d5", True, "d5" in (refusal or ""))
    s = Stand(tmp / "t12b")
    returned = "  - id: d5\n    status: done\n"
    rest = "".join(f"  - id: z{n}\n    status: done\n" for n in range(4))
    s.change(s.proj, "dev-map.yaml", MAP_TEXT, "карта")
    s.change(s.proj, ARCHIVE, ARCHIVE_TEXT + returned + rest, "архив")
    s.change(s.proj, ARCHIVE, ARCHIVE_TEXT + rest, "d5 ушла из архива")
    s.change(s.proj, "dev-map.yaml", MAP_TEXT.replace("  - id: t1\n", returned + "  - id: t1\n"), "d5 вернулась в карту")
    s.write(s.proj, "dev-map.yaml", MAP_TEXT.replace("t3\n    status: plan", "t3\n    status: wip"))
    s.write(s.proj, ARCHIVE, ARCHIVE_TEXT + returned + rest + "  - id: z9\n    status: done\n")
    mq = load_queue("merge_queue_t12b")
    refusals = [mq.onto_head(s.proj, path) for path in ("dev-map.yaml", ARCHIVE)]
    check("т12: возвращённая d5 — в карте и не в архиве, записи писателя целы", ([None, None], 1, 0, True, True),
          (refusals, s.read("dev-map.yaml").count("id: d5\n"), s.read(ARCHIVE).count("id: d5\n"),
           "t3\n    status: wip" in s.read("dev-map.yaml"), "id: z9\n" in s.read(ARCHIVE)))


def devmap_checks(s: Stand) -> list:
    path = s.logs / "stub-devmap.log"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def case_map_moved_master(tmp: Path) -> None:
    # Поломка: сдвиг master одним коммитом карты гонит ворота заново (25–30 мин на круг
    # под нагрузкой, 21.11 ветка потеряла 3 часа) — прогонов ворот 2, повторов_без_ворот 0.
    print("кс) во время ворот master сдвинут только картой — ворота не повторяются")
    s = Stand(tmp / "кс")
    s.change(s.proj, "dev-map.yaml", MAP_TEXT, "карта")
    branch, wt = s.tree("ks")
    s.change(wt, "a.txt", "a-ks\n")
    code, data, _ = s.queue(branch, "--json", MQ_STUB_MOVE_ONCE=f"{s.proj}:dev-map.yaml")
    check("кс: код 0", 0, code)
    check("кс: ворота прогнаны 1 раз", 1, len(s.gate_blocks()))
    check("кс: повторов 1, повторов_без_ворот 1", (1, 1),
          (data.get("повторов"), data.get("повторов_без_ворот")))
    check("кс: в master правка ветки и сдвиг карты", ("a-ks\n", True),
          (s.read("a.txt"), s.read("dev-map.yaml").endswith("# сдвиг master\n")))
    check("кс: ветка не трогала карту — сверки карты нет", [], devmap_checks(s))


# Писатель карты дописывает её после каждого коммита карты очереди — как 17.12, когда коммит
# карты шёл полным pre-commit 8–10 мин и писатели успевали снова. Пишет и ключ лёгкого пути.
WRITER_AFTER_MAP_HOOK = """#!/usr/bin/env bash
case "$(git log -1 --format=%s)" in Карта:*) ;; *) exit 0 ;; esac
log={log}
echo "map_only=${{HARNESS_COMMIT_MAP_ONLY:-}}" >> "$log"
n=$(wc -l < "$log")
[ "$n" -gt {limit} ] || echo "# писатель $n" >> dev-map.yaml
"""


def case_own_map_commits_not_retries(tmp: Path) -> None:
    # Поломка: сдвиг master собственным коммитом карты очереди тратит повтор — пачка 2054323 17.12:
    # 8 повторов, итог 6 «master-не-стоит», 2 ч впустую. Поломка 2: коммит карты без ключа лёгкого
    # пути HARNESS_COMMIT_MAP_ONLY — хук гонит полный набор 8–10 мин.
    print("кс2) писатель пачкает карту после каждого коммита карты очереди — повторы не тратятся")
    s, branch = map_stand(tmp, "кс2")
    log = s.logs / "map-commits.log"
    limit = 2 * RETRIES + 3
    hook = s.proj / ".git/hooks/post-commit"
    hook.write_text(WRITER_AFTER_MAP_HOOK.format(log=log, limit=limit), encoding="utf-8")
    hook.chmod(0o755)
    s.write(s.proj, "dev-map.yaml", MAP_TEXT + "# писатель 0\n")
    code, data, out = s.queue(branch, "--json")
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    check("кс2: стенд — коммитов карты очереди больше предела повторов", True, len(lines) > RETRIES + 1)
    check("кс2: код 0, правка ветки в master", (0, True),
          (code, "t1\n    status: test" in s.read("dev-map.yaml")))
    check("кс2: повторов 0 — сдвиги своей картой не в счёт", 0, data.get("повторов"))
    check("кс2: ворота прогнаны 1 раз", 1, len(s.gate_blocks()))
    check("кс2: каждый коммит карты — с ключом лёгкого пути", {"map_only=1"}, set(lines))


# Дерево цепочки, созданное очередью: у `git worktree add` прежняя вершина — нули.
CHAIN_BUILT_HOOK = """#!/usr/bin/env bash
case "$1:$PWD" in 0000000*:*-chain) echo "$PWD" >> {log} ;; esac
"""


def case_map_written_mid_build(tmp: Path) -> None:
    # Поломка: запись писателя карты отказывает ff, и круг идёт заново — цепочка, сверка собранных
    # документов, выбор проверок: три круга подряд занимали полчаса у одной зелёной ветки.
    print("кс3) писатель меняет карту во время ворот — сборка одна, запись писателя в истории")
    lanes = {"пачка": {}, "хакатон": {"HARNESS_MODE": "хакатон", "HACKATHON_SCOPE": "copy"}}
    for lane, conf in lanes.items():
        s, branch = map_stand(tmp, f"ks3-{len(conf)}")
        set_conf(s, **conf)
        built = s.logs / "chain-built.log"
        hook = s.proj / ".git/hooks/post-checkout"
        hook.write_text(CHAIN_BUILT_HOOK.format(log=built), encoding="utf-8")
        hook.chmod(0o755)
        proc = spawn(s, branch, "--json", MQ_STUB_SLEEP="5")
        # Суд режима на холодном кэше сам идёт минуты.
        gated = wait_for(lambda: bool(s.gate_blocks()), 300, (proc,))
        s.write(s.proj, "dev-map.yaml", MAP_TEXT.replace("t3\n    status: plan", "t3\n    status: wip"))
        code, data, _ = collect(proc)
        check(f"кс3 ({lane}): стенд — ворота шли, путь тот", (True, "хакатон" if conf else None),
              (gated, data.get("путь")))
        check(f"кс3 ({lane}): код 0, повторов 0, ворота один раз", (0, 0, 1),
              (code, data.get("повторов"), len(s.gate_blocks())))
        check(f"кс3 ({lane}): цепочка собрана один раз", 1,
              len(built.read_text(encoding="utf-8").splitlines()) if built.exists() else 0)
        text = git(s.proj, "show", "master:dev-map.yaml")
        check(f"кс3 ({lane}): в master обе правки карты", (True, True),
              ("t1\n    status: test" in text, "t3\n    status: wip" in text))
        check(f"кс3 ({lane}): запись писателя — своим коммитом под веткой", True,
              git(s.proj, "log", "-1", "--skip=1", "--format=%s", "master").startswith("Карта: записи писателей карты"))
        # Быстрая дорожка сверяет карту ветки и при сборке, пачка — только сведённую.
        check(f"кс3 ({lane}): сведённую карту сверили, карта основного чиста", (1 + bool(conf), ""),
              (len(devmap_checks(s)), git(s.proj, "status", "--porcelain", "--", "dev-map.yaml")))


def case_quarantine_renewed(tmp: Path) -> None:
    # Поломка: продление зовёт коммит очереди не с теми доводами — TypeError, слиятель не доходит до пачки.
    print("кар-п) срок записи карантина кончается сегодня — продлён коммитом очереди, ветка слита")
    s = Stand(tmp / "кар-п")
    set_conf(s, GATES_QUARANTINE_RENEW_DAYS="3")
    rel, today = "harness/config/gates-quarantine.yaml", time.strftime("%Y-%m-%d")
    s.change(s.proj, rel, f'карантин:\n  - гейт: "проба-узла"\n    карточка: hr.mq-stand-card\n'
                          f'    заведено: "{today}"\n    владелец: "смена"\n    срок: "{today}"\n', "карантин")
    branch, wt = s.tree("karp")
    s.change(wt, "a.txt", "a-karp\n")
    code, _, out = s.queue(branch, "--json")
    check("кар-п: ветка слита, падения нет", (0, "a-karp\n", False), (code, s.read("a.txt"), "TypeError" in out))
    check("кар-п: продление в master, файл основного чист", (True, ""),
          (f'продлено: "{today}"' in git(s.proj, "show", f"master:{rel}"),
           git(s.proj, "status", "--porcelain", "--", rel)))


def case_other_moved_master(tmp: Path) -> None:
    # Поломка: проверка «только карта» пропускает любой сдвиг master — ворота не судили
    # чужой файл вместе с веткой (прогонов 1 вместо 2).
    print("кд) во время ворот master сдвинут другим файлом — ворота повторяются")
    s = Stand(tmp / "кд")
    s.change(s.proj, "dev-map.yaml", MAP_TEXT, "карта")
    branch, wt = s.tree("kd")
    s.change(wt, "a.txt", "a-kd\n")
    code, data, out = s.queue(branch, "--json", MQ_STUB_MOVE_ONCE=f"{s.proj}:b.txt")
    check("кд: код 0", 0, code)
    check("кд: ворота прогнаны 2 раза", 2, len(s.gate_blocks()))
    check("кд: повторов 1, повторов_без_ворот 0", (1, 0),
          (data.get("повторов"), data.get("повторов_без_ворот")))


def case_map_moved_branch_map(tmp: Path) -> None:
    # Поломка: ветка тоже правит карту, а после rebase карту никто не сверил — склейка
    # двух правок карты (дубль id) ушла бы в master без проверки; или прогнаны полные ворота.
    print("кк) master сдвинут картой, ветка тоже правит карту — только сверка карты")
    s, branch = map_stand(tmp, "kk")
    code, data, out = s.queue(branch, "--json", MQ_STUB_MOVE_ONCE=f"{s.proj}:dev-map.yaml")
    check("кк: код 0", 0, code)
    check("кк: полных ворот 1", 1, len(s.gate_blocks()))
    check("кк: сверка карты прогнана 1 раз", 1, len(devmap_checks(s)))
    check("кк: повторов_без_ворот 1", 1, data.get("повторов_без_ворот"))
    text = s.read("dev-map.yaml")
    check("кк: в master обе правки карты", (True, True),
          ("t1\n    status: test" in text, text.endswith("# сдвиг master\n")))
    check("кк: строка «master сдвинут только картой» в выводе", True,
          "master сдвинут только картой: ворота не повторяю" in out)


def case_map_moved_branch_map_red(tmp: Path) -> None:
    # Поломка: красная сверка карты после rebase не останавливает слияние — склейка
    # двух правок карты с дублем id легла бы в master.
    print("кк2) сверка карты ветки после rebase красная — код 3, master без ветки")
    s, branch = map_stand(tmp, "kk2")
    code, _, out = s.queue(branch, "--json", MQ_STUB_MOVE_ONCE=f"{s.proj}:dev-map.yaml",
                           MQ_STUB_DEVMAP_RED="1")
    check("кк2: код 3, полных ворот 1", (3, 1), (code, len(s.gate_blocks())))
    check("кк2: правки ветки в master нет", False, "t1\n    status: test" in s.read("dev-map.yaml"))


def case_u_broken_map(tmp: Path) -> None:
    # Поломка: невалидная карта закоммичена — сломанный YAML лёг бы в master.
    print("у) невалидная карта основного — не коммитится, код 4 с причиной")
    s, branch = map_stand(tmp, "u")
    broken = MAP_TEXT + "  - id: [t4\n"
    s.write(s.proj, "dev-map.yaml", broken)
    master = s.sha()
    code, data, out = s.queue(branch, "--json")
    check("у: код 4, мешает карта", (4, ["dev-map.yaml"]), (code, data.get("мешают")))
    check("у: причина — невалидная карта", True, "невалидн" in out)
    check("у: master на месте, карта не тронута", (master, broken), (s.sha(), s.read("dev-map.yaml")))


TASK_JOURNAL = ".tasks/t1/журнал.md"


def case_tj_dirty_task_journal(tmp: Path) -> None:
    # Поломка: незакоммиченный журнал задачи главного дерева держит пачку кодом 4 «мешают-правки»
    # (с 19.11 — 29 отказов, 01.12 23:27 — пачка из 3 веток целиком). Журнал только дописывается
    # и сливается union — очередь коммитит его, как карту; прочее в .tasks/ по-прежнему мешает.
    print("тж) журнал задачи грязен в главном — очередь коммитит его сама")
    for tracked in (True, False):
        s = Stand(tmp / f"тж-{int(tracked)}")
        s.change(s.proj, ".gitattributes",
                 f"{JOURNAL} merge=union\n.tasks/*/журнал.md merge=union\n", "union журналов")
        head = "# журнал\n" if tracked else ""
        if tracked:
            s.change(s.proj, TASK_JOURNAL, head, "журнал задачи")
        branch, wt = s.tree(f"tj{int(tracked)}")
        s.change(wt, TASK_JOURNAL, head + "- запись ветки\n")
        s.write(s.proj, TASK_JOURNAL, head + "- запись главного\n")
        code, data, out = s.queue(branch, "--json")
        tag = f"тж({'отслеживается' if tracked else 'не отслеживается'})"
        check(f"{tag}: код 0, мешающих нет", (0, []), (code, data.get("мешают", [])))
        text = git(s.proj, "show", f"master:{TASK_JOURNAL}", check=False)
        check(f"{tag}: в master обе записи", (True, True),
              ("- запись ветки" in text, "- запись главного" in text))
        check(f"{tag}: журнал главного чист", "",
              git(s.proj, "status", "--porcelain", "--", TASK_JOURNAL))
        want = "Журналы задач: записи главного дерева — коммит очереди слияния перед "
        check(f"{tag}: коммит журнала в истории", True,
              any(line.startswith(want)
                  for line in git(s.proj, "log", "--format=%s", "master").splitlines()))
        check(f"{tag}: сдвиг журналом — ворота один раз", 1, len(s.gate_blocks()))

    s = Stand(tmp / "тж-приказ")
    branch, wt = s.tree("tjo")
    s.change(wt, ".tasks/t1/приказ.md", "приказ ветки\n")
    s.write(s.proj, ".tasks/t1/приказ.md", "приказ главного\n")
    master = s.sha()
    code, data, _ = s.queue(branch, "--json")
    check("тж: не журнал в .tasks — код 4, файл не тронут",
          (4, [".tasks/t1/приказ.md"], master, "приказ главного\n"),
          (code, data.get("мешают"), s.sha(), s.read(".tasks/t1/приказ.md")))


def stand_with_queue(base: Path) -> Stand:
    """Стенд, чей проект несёт свою очередь с соседями: основная копия для перезапуска."""
    s = Stand(base)
    for rel in ("lib", "compare-with-package.py", "install-new.py", "git-commit-locked.sh",
                "select-checks.py", "gates_cache.py", "check-who-calls.py"):
        source = HERE / rel
        (shutil.copytree if source.is_dir() else shutil.copy2)(source, s.proj / "scripts" / rel)
    shutil.copy2(QUEUE, s.proj / "scripts/merge-queue.py")
    git(s.proj, "add", "-A")
    git(s.proj, "commit", "-qm", "очередь в проекте")
    return s


def case_v_called_from_tree(tmp: Path) -> None:
    # Поломка: очередь из дерева помощника грузит модули и держит cwd в дереве, которое
    # сама снимает, — итог падает ModuleNotFoundError/getcwd, JSON не печатается.
    print("в2) вызов из своего дерева: дерево снято, JSON «слито» пришёл")
    s = stand_with_queue(tmp / "в2")
    branch, wt = s.tree("v")
    tip = s.change(wt, "a.txt", "a1\n")
    proc = subprocess.run([sys.executable, "scripts/merge-queue.py", branch, "--json"],
                          capture_output=True, text=True, env=s.env(), cwd=wt, timeout=600)
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        data = {}
    check("в2: код 0 и JSON «слито»", (0, "слито"), (proc.returncode, data.get("итог")))
    check("в2: без ModuleNotFoundError и getcwd", "", "\n".join(
        line for line in proc.stderr.splitlines() if "ModuleNotFound" in line or "getcwd" in line))
    check("в2: master == вершина, дерево снято", (tip, False), (s.sha(), wt.exists()))


def case_main_copy_serves(tmp: Path) -> None:
    # Поломка: перезапуск только из .claude/worktrees — очередь из дерева вне него или из пакета
    # ведёт сама, и снятое дерево роняет её после сдвига master (23.12 20:29).
    print("ок) чужая копия очереди передаёт работу основной")
    s = stand_with_queue(tmp / "ок")
    own = s.read("scripts/merge-queue.py")
    foreign = own.replace('0: "слито"', '0: "слито чужой копией"')
    check("ок: чужая копия отличима", True, own != foreign)
    side = s.base / "дерево вне проекта"
    git(s.proj, "worktree", "add", "-q", "-b", "side", str(side), "master")
    s.change(side, "scripts/merge-queue.py", foreign, "ветка правит саму очередь")
    shutil.copytree(s.proj / "scripts", s.pkg / "harness/scripts", dirs_exist_ok=True)
    s.write(s.pkg, "harness/scripts/merge-queue.py", foreign)
    starts = {"дерево ветки": side / "scripts", "пакет": s.pkg / "harness/scripts",
              "основная": s.proj / "scripts"}
    for index, (label, scripts) in enumerate(starts.items(), 1):
        branch, wt = s.tree(f"ok{index}")
        tip = s.change(wt, f"{'abc'[index - 1]}.txt", "правка\n")
        code, data, _ = collect(spawn_copy(s, scripts / "merge-queue.py", branch, "--json"))
        check(f"ок: {label} — слила основная копия", (0, "слито", tip), (code, data.get("итог"), s.sha()))


FF_WAIT = 300      # до ff — целый круг ворот: под нагрузкой машины он длиннее MARK_WAIT


def own_tool(folder: Path) -> Path:
    """Каталог механизма, который проба вправе удалить: очередь копией, соседи и lib/ — ссылками."""
    (folder / "lib").mkdir(parents=True)
    for source, target in ((HERE, folder), (HERE / "lib", folder / "lib")):
        for entry in source.iterdir():
            if entry.name not in ("merge-queue.py", "lib", "__pycache__"):
                (target / entry.name).symlink_to(entry)
    shutil.copy2(QUEUE, folder / "merge-queue.py")
    return folder


def own_file(path: Path, text: str) -> None:
    """Ссылка каталога механизма → свой файл с этим текстом; живой исходник не тронут."""
    path.unlink()
    path.write_text(text, encoding="utf-8")


def queue_with_insert(folder: Path, anchor: str, insert: str) -> Path | None:
    """Копия механизма, где после якоря стоит вставка — в точке входа или в той части, где якорь
    живёт. None — якорь не найден ровно раз."""
    if queue_text().count(anchor) != 1:
        return None
    holder = next(path for path in queue_files() if anchor in path.read_text(encoding="utf-8"))
    tool = own_tool(folder)
    own_file(tool / holder.relative_to(QUEUE.parent),
             holder.read_text(encoding="utf-8").replace(anchor, anchor + insert))
    return tool / "merge-queue.py"


def case_part_is_own_code(tmp: Path) -> None:
    # Поломка: свежесть кода судится по точке входа и модулям, а части исполняются exec и в
    # sys.modules не видны — слиятель часами сливал бы кодом до правки части.
    print("части: правка любой части — новый код очереди")
    import importlib.util
    tool = own_tool(tmp / "части-свежесть")
    parts = sorted((tool / "lib").glob("merge_queue_*.py"))
    for path in parts:
        own_file(path, path.read_text(encoding="utf-8"))
    spec = importlib.util.spec_from_file_location("merge_queue_part_code", tool / "merge-queue.py")
    mq = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mq)
    check("части: есть (пусто — судить нечего)", True, len(parts) > 0)
    check("части: код прежний", False, mq.code_changed())
    unseen = []
    for path in parts:
        stamp = path.stat().st_mtime
        os.utime(path, (stamp + 60, stamp + 60))
        if not mq.code_changed():
            unseen.append(path.name)
        os.utime(path, (stamp, stamp))
    check("части: каждая новее — код новый", [], unseen)


# Сосед очереди, при первой загрузке кладущий на диск новую точку входа, — слияние под поднимающимся
# процессом: части уже прочитаны, точка входа сменилась.
MERGE_UNDER_START = """
import pathlib
_entry = pathlib.Path(__file__).parent.parent / "merge-queue.py"
_mark = _entry.with_name("слияние-было")
if not _mark.exists():
    _mark.touch()
    _entry.write_text(_entry.read_text(encoding="utf-8").replace('prog="merge-queue.py"', 'prog="mq-новая"'),
                      encoding="utf-8")
"""


def case_merge_under_start(tmp: Path) -> None:
    # Поломка: процесс поднялся посреди слияния и ведёт пачку точкой входа одной версии с частями
    # другой: code_changed() молчит, его отметка снята уже после слияния.
    print("части: слияние под поднимающимся процессом — перезапуск целиком новым кодом")
    s = Stand(tmp / "части-старт")
    tool = own_tool(s.base / "механизм")
    lock = tool / "lib/queue_lock.py"
    own_file(lock, lock.read_text(encoding="utf-8") + MERGE_UNDER_START)
    done = subprocess.run([sys.executable, str(tool / "merge-queue.py"), "--help"], capture_output=True,
                          text=True, env=s.env(), cwd=s.base, timeout=120)
    check("части: отвечает новая точка входа", (0, "usage: mq-новая"),
          (done.returncode, done.stdout.split(" [")[0]))


# Слияние между чтением точки входа и первым чтением частей: подставной difflib меняет её на диске.
MERGE_BEFORE_PARTS = """
import os, pathlib, sys
_entry = pathlib.Path(sys.argv[0])
_mark = _entry.with_name("слияние-было")
if not _mark.exists():
    _mark.touch()
    _entry.write_text(_entry.read_text(encoding="utf-8").replace('prog="merge-queue.py"', 'prog="mq-новая"'),
                      encoding="utf-8")
sys.path.remove(os.path.dirname(__file__))
del sys.modules["difflib"]
import difflib
"""


def case_merge_before_parts(tmp: Path) -> None:
    # Поломка: отметка точки входа снята уже после слияния — старый код точки входа с новыми частями.
    print("части: слияние после чтения точки входа, до чтения частей — перезапуск новым кодом")
    s = Stand(tmp / "части-до")
    tool = own_tool(s.base / "механизм")
    shim = s.base / "подмена"
    shim.mkdir()
    (shim / "difflib.py").write_text(MERGE_BEFORE_PARTS, encoding="utf-8")
    done = subprocess.run([sys.executable, str(tool / "merge-queue.py"), "--help"], capture_output=True,
                          text=True, env=s.env(PYTHONPATH=str(shim)), cwd=s.base, timeout=120)
    check("части: слияние прошло под стартом (иначе судить нечего)", True, (tool / "слияние-было").exists())
    check("части: отвечает точка входа, что на диске", (0, "usage: mq-новая"),
          (done.returncode, done.stdout.split(" [")[0]))


# Каждый модуль проекта, исполненный после старта работы, — строкой в журнал стенда.
LATE_LOADS_WATCH = """
_HOMES = (str(HERE), str((LIB_DIR / "events.py").resolve().parent.parent))    # соседи стенда — ссылки


def _watch_loads(event, args):
    if event == "exec" and str(getattr(args[0], "co_filename", "")).startswith(_HOMES):
        with open(os.environ["LOG_DIR"] + "/поздние-модули.log", "a", encoding="utf-8") as log:
            log.write(Path(args[0].co_filename).name + "\\n")


sys.addaudithook(_watch_loads)
"""


def late_loads(s: Stand, folder: Path, label: str) -> list | None:
    """Модули проекта, которые очередь загрузила уже посреди хода ветки; None — ветка не слита."""
    branch, wt = s.tree(label)
    s.change(wt, "scripts/tool.py", "новый\n")
    tool = own_tool(folder)
    entry = tool / "merge-queue.py"
    entry.write_text(entry.read_text(encoding="utf-8").replace(
        '\n\nif __name__ == "__main__":\n', LATE_LOADS_WATCH + '\n\nif __name__ == "__main__":\n'),
        encoding="utf-8")
    code, _ = run_copy(s, entry, branch, "--json", timeout=120)
    log = s.logs / "поздние-модули.log"
    return (log.read_text(encoding="utf-8").split() if log.exists() else []) if code == 0 else None


def case_no_late_loads(tmp: Path) -> None:
    # Поломка: сосед, взятый по первому зову посреди хода, — уже другой версии, чем загруженные при
    # старте: очередь только что слила его правку.
    print("части: после старта очередь не грузит ни одного модуля проекта")
    s = Stand(tmp / "поздние")
    check("части: поздних модулей нет", [], late_loads(s, s.base / "механизм", "pz"))


def case_tool_gone_after_ff(tmp: Path) -> None:
    # Поломка: модуль грузится после сдвига master — каталог механизма убрали, итог 6, пакет не
    # догнан (С14, 23.12 20:29). layer1 — потому что манифест считает build-public.py.
    print("мп) каталог механизма пропал после сдвига master")
    s = layer1_stand(tmp / "мп")
    tool = own_tool(s.base / "механизм")
    branch, wt = s.tree("mp")
    s.change(wt, "harness/self/standards.md", "# Стандарты\n\nновое\n")
    tip = s.change(wt, "scripts/tool.py", "новый\n")
    proc = subprocess.Popen([sys.executable, str(tool / "merge-queue.py"), branch, "--json"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=s.base,
                            env=s.env(MQ_TEST_PAUSE="после_ff:5"))
    check("мп: слиятель встал после ff", True, wait_for(pause_mark(s, "после_ff").exists, FF_WAIT, (proc,)))
    for entry in [*(tool / "lib").iterdir(), *tool.iterdir()]:
        if not entry.is_dir() or entry.is_symlink():
            entry.unlink()
    code, data, err = collect(proc)
    check("мп: код 0, master на вершине", (0, tip), (code, s.sha()))
    check("мп: пакет догнан с манифестом", ("новый\n", layer1_sums(s.pkg), ""),
          (s.read("harness/scripts/tool.py", s.pkg), s.read("harness/self/MANIFEST.sha256", s.pkg),
           git(s.pkg, "status", "--porcelain").strip()))


def index_lock(s: Stand, text: str = "", age: float = 3600) -> Path:
    """Замок индекса основного дерева возрастом age секунд."""
    lock = s.proj / ".git/index.lock"
    lock.write_text(text, encoding="utf-8")
    os.utime(lock, (time.time() - age,) * 2)
    return lock


@contextlib.contextmanager
def live_commit(s: Stand):
    """Настоящий `git commit -- путь` в основном дереве, стоящий в своём pre-commit: (процесс, замок)."""
    hook, gate = s.proj / ".git/hooks/pre-commit", s.base / "хук-отпущен"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f'#!/bin/sh\nwhile [ ! -e "{gate}" ]; do sleep 0.2; done\n', encoding="utf-8")
    hook.chmod(0o755)
    s.write(s.proj, "e.txt", "e-живой\n")
    lock = s.proj / ".git/index.lock"
    proc = subprocess.Popen(["git", "commit", "-qm", "живой коммит", "--", "e.txt"], cwd=s.proj, env=s.env(),
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        check("стенд: git держит непустой замок", True,
              wait_for(lambda: lock.exists() and lock.stat().st_size > 0, 20, (proc,)))
        proc.release = gate.touch
        yield proc, lock
    finally:
        gate.touch()
        proc.wait()


def index_alarms(s: Stand) -> list:
    """Метки тревоги о занятом индексе, которых дежурный ещё не отдал."""
    marks = [read_json(mq_dir(s, "тревоги") / name) for name in mq_names(s, "тревоги")]
    return [mark for mark in marks if mark.get("ключ") == "merge-queue:index-lock"]


def case_index_lock_live_commit(tmp: Path) -> None:
    # Поломка: живой git не узнан — ветка отказана за секунды, хотя коммит вот-вот кончится.
    print("зг) живой git commit в основном дереве — слияние дожидается его и сливает")
    s = Stand(tmp / "зг")
    branch, wt = s.tree("zg")
    s.change(wt, "a.txt", "a1\n")
    with live_commit(s) as (_, lock):
        proc = spawn(s, branch, "--json")
        check("зг: ворота идут при живом коммите", True,
              wait_for(lambda: bool(s.gate_blocks()), FF_WAIT, (proc,)))
        time.sleep(12)
        check("зг: коммит идёт — отказа нет, замок цел", (None, True), (proc.poll(), lock.exists()))
    code, _, _ = collect(proc)
    check("зг: коммит кончился — в master и он, и ветка", (0, "a1\n", "e-живой\n"),
          (code, s.read("a.txt"), git(s.proj, "show", "master:e.txt")))
    check("зг: тревоги нет", [], index_alarms(s))


def case_index_lock_killed(tmp: Path) -> None:
    # Поломка: git убит посреди коммита — каждая пачка ждёт мёртвого 900 с, а тревоги нет до суток;
    # либо тревога на каждую пачку; либо она горит, когда замок уже снят.
    print("зу) git убит посреди коммита — отказ за секунды, одна тревога, замок ушёл — погашена")
    s = Stand(tmp / "зу")
    trees = [s.tree(x) for x in ("zu1", "zu2", "zu3")]
    for k, (_, wt) in enumerate(trees):
        s.change(wt, f"u{k}.txt", f"u{k}\n")
    with live_commit(s) as (victim, lock):
        victim.kill()
        victim.wait()
    left = lock.read_bytes()
    os.utime(lock, (time.time() - 3600,) * 2)       # стар и ничей, но в нём индекс: снимать нельзя
    code, _, err = collect(spawn(s, trees[0][0], "--json"), timeout=240)
    check("зу: код 6 раньше предела, отказ называет файл и убитого", (6, True, True),
          (code, str(lock) in err, "git убит" in err))
    check("зу: замок не тронут, заявка лежит", (True, [trees[0][0]]),
          (lock.exists() and lock.read_bytes() == left, held_names(s)))
    check("зу: тревога записана и называет файл", [True], [str(lock) in mark["текст"] for mark in index_alarms(s)])
    Stand.write(s.proj, "scripts/alert-task.py", STUB_ALERT)
    key = "--key=merge-queue:index-lock"
    s.queue("--дослужить")
    check("зу: дежурный завёл карточку и не гасит её", ([key], []),
          (alert_calls(s, key), alert_calls(s, "--resolve=merge-queue:index-lock")))
    code, _, _ = collect(spawn(s, trees[1][0], "--json"), timeout=240)
    s.queue("--дослужить")
    check("зу: вторая пачка на том же замке новой тревоги не даёт", (6, [], [key]),
          (code, index_alarms(s), alert_calls(s, key)))
    lock.unlink(missing_ok=True)
    s.queue("--дослужить")
    s.queue("--дослужить")
    check("зу: замок ушёл — тревога погашена, один раз", ["--resolve=merge-queue:index-lock"],
          alert_calls(s, "--resolve=merge-queue:index-lock"))
    code, _, _ = s.queue(trees[0][0], "--json")
    check("зу: повторная подача слита", (0, "u0\n"), (code, s.read("u0.txt")))
    index_lock(s, "другой")
    collect(spawn(s, trees[2][0], "--json"), timeout=240)
    check("зу: новый случай — новая тревога", 1, len(index_alarms(s)))
    lock.unlink(missing_ok=True)
    s.queue("--дослужить")
    check("зу: замок ушёл раньше карточки — метка снята, карточки нет", ([], [key]),
          (index_alarms(s), alert_calls(s, key)))


def case_index_lock_unreadable_owner(tmp: Path) -> None:
    # Поломка: git, чей каталог не прочитать, принят за чужой — живой хозяин объявлен мёртвым.
    print("зч) git с нечитаемым каталогом — хозяин жив; чужого каталога — не хозяин")
    mq = load_queue("merge_queue_unreadable_owner")
    root, other = tmp / "зч", tmp / "зч-чужой"
    root.mkdir()
    other.mkdir()
    lock = root / "index.lock"
    lock.write_text("индекс", encoding="utf-8")

    def refuse(path):
        raise PermissionError(path)

    for label, where, comm, foreign, want in (
            ("не прочитать", refuse, "git", True, True), ("корень", lambda p: str(root), "git", False, True),
            ("чужой каталог", lambda p: str(other), "git", False, False),
            ("свой кончается", refuse, "git", False, False), ("не git", refuse, "bash", True, False)):
        mq.git_cwd = where
        mq.foreign_process = lambda proc, foreign=foreign: foreign
        mq.process_name = lambda proc, comm=comm: comm
        check(f"зч: {label}", want, mq.index_owner_alive(types.SimpleNamespace(project=root), lock))


def case_index_lock_exiting_git(tmp: Path) -> None:
    # Поломка: /proc отдаёт файлы кончающегося git root'у, и он принят за чужого держателя — на
    # машине, где git зовут всё время, брошенный замок через раз «занят».
    print("зб) свой git, который уже кончился, — не держатель и не хозяин")
    mq = load_queue("merge_queue_exiting_git")
    lock = tmp / "зб.lock"
    lock.touch()
    done = subprocess.Popen(["git", "--version"], stdout=subprocess.DEVNULL)
    state = Path("/proc", str(done.pid), "stat")
    ended = wait_for(lambda: state.read_text().rpartition(")")[2].split()[0] == "Z", 20)
    everything = Path.glob
    try:                                    # соседние git машины случаю не судьи
        mq.Path.glob = lambda self, mask: [Path("/proc", str(done.pid))] if str(self) == "/proc" \
            else everything(self, mask)
        check("зб: кончился, не держатель, не хозяин", (True, [], False),
              (ended, mq.index_lock_holders(lock), mq.index_owner_alive(types.SimpleNamespace(project=tmp), lock)))
    finally:
        Path.glob = everything
        done.wait()


def case_index_lock_dead(tmp: Path) -> None:
    # Поломка: убитый git оставил пустой замок индекса — пачка полчаса гоняет ворота, а слияние
    # отказывает кодом 6, и так каждая подача, пока файл не снимет человек.
    print("зи) пустой старый замок индекса без держателя — снят до ворот, со строкой в журнале")
    s = Stand(tmp / "зи")
    lock = index_lock(s)
    branch, wt = s.tree("zi")
    s.change(wt, "a.txt", "a1\n")
    proc = spawn(s, branch, "--json", MQ_STUB_SLEEP="3")
    started = wait_for(lambda: bool(s.gate_blocks()), FF_WAIT, (proc,))
    check("зи: к началу ворот замка нет", (True, False), (started, lock.exists()))
    code, _, _ = collect(proc)
    said = [r["data"] for r in s.rows() if r.get("event") == "mq.замок-индекса-снят"]
    check("зи: слито", (0, "a1\n"), (code, s.read("a.txt")))
    check("зи: строка журнала называет файл", [str(lock)], [data.get("файл") for data in said])


def case_index_lock_dead_mid_gates(tmp: Path) -> None:
    # Поломка: пустой замок без хозяина появился уже во время ворот — слияние отказывает зелёной пачке
    # целиком кодом 6 (круг из трёх веток, 1 ч 45 мин ворот).
    print("зм) пустой замок без хозяина появился во время ворот — снят слиянием, пачка из трёх слита")
    s = Stand(tmp / "зм")
    set_conf(s, GIT_COMMIT_LOCK_WAIT_S="20")
    trees = [s.tree(x) for x in ("zm1", "zm2", "zm3")]
    for k, (_, wt) in enumerate(trees):
        s.change(wt, f"m{k}.txt", f"m{k}\n")
    branches = [branch for branch, _ in trees]
    placed = []

    def abandon() -> None:
        if wait_for(lambda: bool(s.gate_blocks()), FF_WAIT):
            placed.append(index_lock(s, age=660))

    writer = threading.Thread(target=abandon)
    writer.start()
    res = submit_batch(s, "зм", branches, MQ_STUB_SLEEP="4")
    writer.join()
    lock = s.proj / ".git/index.lock"
    check("зм: замок появился после начала ворот", [lock], placed)
    check("зм: все три слиты одной пачкой, ворота один раз", ([0, 0, 0], ["m0\n", "m1\n", "m2\n"], branches, 1),
          ([res[b][0] for b in branches],
           [s.read(f"m{k}.txt") if (s.proj / f"m{k}.txt").exists() else "нет" for k in range(3)],
           (res[branches[0]][1].get("пачка") or {}).get("ветки"), len(s.gate_blocks())))
    check("зм: замок снят, возвратов, держаний и тревоги нет", (False, [], [], []),
          (lock.exists(), [r for b in branches for r in rows_of(s, b, "mq.возврат")], held_names(s), index_alarms(s)))


def case_index_lock_live(tmp: Path) -> None:
    # Поломка: живой коммит основного дерева отказывает пачке до ворот; либо замок живого git
    # снят — два писателя индекса, чужая правка потеряна (И-1).
    print("зж) живой замок ворот не держит и цел, слияние его дожидается")
    for label, text in (("пустой", ""), ("полный", "индекс")):
        s = Stand(tmp / f"зж-{label}")
        lock = index_lock(s, text)
        branch, wt = s.tree("zh")
        s.change(wt, "a.txt", "a1\n")
        with open(lock, encoding="utf-8") as held:              # держатель — сама проба
            proc = spawn(s, branch, "--json")
            check(f"зж: {label} — ворота идут при живом замке", True,
                  wait_for(lambda: bool(s.gate_blocks()), FF_WAIT, (proc,)))
            time.sleep(5)
            whole = lock.exists() and os.path.samestat(os.fstat(held.fileno()), lock.stat())
            check(f"зж: {label} — замок держателя цел, итога ещё нет", (True, None), (whole, proc.poll()))
        lock.unlink(missing_ok=True)
        code, _, _ = collect(proc)
        check(f"зж: {label} — держатель ушёл, ветка слита", (0, "a1\n", 1),
              (code, s.read("a.txt"), len(s.gate_blocks())))


def case_index_lock_dirty_map(tmp: Path) -> None:
    # Поломка: карта закоммичена при чужом замке, общий индекс помнит прежнюю — слияние ветки с
    # правкой карты отказано кодом 4, хотя карта на диске равна HEAD.
    print("зк) грязная карта и живой замок индекса — обе правки карты в master")
    s, branch = map_stand(tmp, "zk")
    s.write(s.proj, "dev-map.yaml", MAP_TEXT.replace("t3\n    status: plan", "t3\n    status: wip"))
    lock = index_lock(s, "индекс")
    proc = spawn(s, branch, "--json")
    check("зк: ворота идут при живом замке", True,
          wait_for(lambda: bool(s.gate_blocks()), FF_WAIT, (proc,)))
    lock.unlink(missing_ok=True)
    code, _, _ = collect(proc)
    text = s.read("dev-map.yaml")
    check("зк: код 0, обе правки в master", (0, True, True),
          (code, "t1\n    status: test" in text, "t3\n    status: wip" in text))
    check("зк: карта основного чиста", "", git(s.proj, "status", "--porcelain", "--", "dev-map.yaml"))


def case_index_lock_refused(tmp: Path) -> None:
    # Поломка: предел ожидания не из GIT_COMMIT_LOCK_WAIT_S; снят живой замок или только что взятый;
    # отказанная заявка пропала — подавать заново в хвост.
    print("зп) живой замок дольше предела — код 6 с именем файла, заявка лежит и повтор её сливает")
    for label in ("полный", "свежий"):
        s = Stand(tmp / f"зп-{label}")
        set_conf(s, GIT_COMMIT_LOCK_WAIT_S="3")
        branch, wt = s.tree("zp")
        s.change(wt, "a.txt", "a1\n")
        fresh = contextlib.nullcontext((None, s.proj / ".git/index.lock"))
        with live_commit(s) if label == "полный" else fresh as (_, lock):
            if label == "свежий":
                index_lock(s, "", -3600)    # время впереди: медленные ворота не состарят его до брошенного
            left = lock.read_bytes()
            code, _, err = collect(spawn(s, branch, "--json"), timeout=240)
            check(f"зп: {label} — код 6 после ворот, файл цел, отказ его называет", (6, True, True, 1),
                  (code, lock.exists() and lock.read_bytes() == left, f"{lock} держится дольше 3 с" in err,
                   len(s.gate_blocks())))
            kept = mq_names(s, "держатся")
            check(f"зп: {label} — заявка лежит, ветка цела, тревога есть", (1, True, 1),
                  (len(kept), s.branch_exists(branch), len(index_alarms(s))))
        lock.unlink(missing_ok=True)
        code, _, _ = s.queue(branch, "--json")
        check(f"зп: {label} — замок ушёл, повторная подача слила ту же заявку", (0, "a1\n", kept, []),
              (code, s.read("a.txt"), mq_names(s, "итоги"), mq_names(s, "держатся")))


def case_index_lock_reused_inode(tmp: Path) -> None:
    # Поломка: пока шёл обход /proc, брошенный замок ушёл, а живой git получил тот же inode —
    # сверка по одному inode снимает живой замок.
    print("зн) замок сменился под тем же inode, пока искали держателя, — не снят")
    mq = load_queue("merge_queue_reused_inode")
    mq.events.emit = lambda *a, **k: None
    old = time.time() - 3600
    for label, text, moment in (("новое время", "", old + 3600), ("новый размер", "индекс", old)):
        lock = tmp / f"зн-{label}.lock"
        lock.touch()
        os.utime(lock, (old, old))

        def swapped(path: Path, text=text, moment=moment) -> list:
            path.write_text(text, encoding="utf-8")
            os.utime(path, (moment, moment))
            return []

        mq.index_lock_holders = swapped
        inode = lock.stat().st_ino
        dropped = mq.drop_dead_index_lock(lock)
        check(f"зн: {label} — живой замок цел", (False, inode),
              (dropped, lock.stat().st_ino if lock.exists() else "снят"))


LAG = "пакет-не-догнан.json"


def killed_after_ff(s: Stand, label: str) -> str:
    """Ветка с правкой scripts/tool.py влита, слиятель убит до пакета. Возврат — вершина."""
    branch, wt = s.tree(label)
    tip = s.change(wt, "scripts/tool.py", "новый\n", "правка инструмента")
    proc = spawn(s, branch, "--json", MQ_TEST_PAUSE="после_ff:30")
    check(f"{label}: слиятель встал после ff", True,
          wait_for(pause_mark(s, "после_ff").exists, FF_WAIT, (proc,)))
    kill_hard(proc)
    check(f"{label}: master сдвинут, пакет отстал", (tip, "исходный\n"),
          (s.sha(), s.read("harness/scripts/tool.py", s.pkg)))
    return tip


def submit_file(s: Stand, label: str, rel: str, text: str) -> tuple:
    branch, wt = s.tree(label)
    s.change(wt, rel, text)
    return s.queue(branch)


def case_lag_caught_up(tmp: Path) -> None:
    # Поломка: ветка уже в master — итог 0 без пакета, и следующая правка того же файла получает 7.
    print("дг) пакет, не догнанный после сдвига master, догоняет следующий круг")
    s = Stand(tmp / "дг")
    tip = killed_after_ff(s, "dg1")
    code, _, out = submit_file(s, "dg2", "scripts/tool.py", "новый\nещё\n")
    check("дг: следующая правка того же файла — код 0", (0, "новый\nещё\n"),
          (code, s.read("harness/scripts/tool.py", s.pkg)))
    bodies = git(s.pkg, "log", "--format=%B", "-2")
    check("дг: у догнанной ветки свой коммит пакета", True,
          "правка инструмента" in bodies and f"worktree-agent-dg1 {tip[:12]}" in bodies)
    check("дг: пакет чист, метки нет", ("", False),
          (git(s.pkg, "status", "--porcelain").strip(), mq_dir(s, LAG).exists()))


def case_lag_duty(tmp: Path) -> None:
    # Поломка: дежурный выходит при пустой очереди раньше доделки — пакет ждёт человека.
    print("дд) дежурный догоняет пакет при пустой очереди")
    s = Stand(tmp / "дд")
    branch, wt = s.tree("dd")
    s.change(wt, "scripts/tool.py", "новый\n")
    lock = s.pkg / ".git/index.lock"
    lock.touch()
    code, _, _ = s.queue(branch)
    check("дд: пакет не закоммичен — код 9, очередь пуста", (9, [], []),
          (code, mq_names(s, "заявки"), mq_names(s, "взяты")))
    lock.unlink()
    beats = s.base / "метки"
    beats.mkdir()
    code, _, _ = s.queue("--дослужить", HEARTBEAT_DIR=str(beats))
    check("дд: дежурный закоммитил пакет, метки нет", (0, "", True, False),
          (code, git(s.pkg, "status", "--porcelain").strip(),
           "Очередь слияния" in git(s.pkg, "log", "-1", "--format=%B"), mq_dir(s, LAG).exists()))


def case_lag_foreign_edit(tmp: Path) -> None:
    # Поломка: доделка пишет поверх чужой правки пакета; отказ не говорит, чего ждёт пакет;
    # отставший пакет держит ветки, которым он не мешает.
    print("дч) чужая правка в отставшем пакете — стоп с текстом")
    s = Stand(tmp / "дч")
    killed_after_ff(s, "dch1")
    s.write(s.pkg, "harness/scripts/tool.py", "чужое\n")
    head = s.sha("HEAD", s.pkg)
    code, _, _ = submit_file(s, "dch2", "b.txt", "b1\n")
    check("дч: ветка мимо файла слита, чужая правка и HEAD пакета целы", (0, "чужое\n", head),
          (code, s.read("harness/scripts/tool.py", s.pkg), s.sha("HEAD", s.pkg)))
    alarms = "".join(p.read_text(encoding="utf-8") for p in mq_dir(s, "тревоги").glob("*.json"))
    check("дч: тревога называет ветку и файл", True,
          "worktree-agent-dch1" in alarms and "scripts/tool.py" in alarms)
    code, _, out = submit_file(s, "dch3", "scripts/tool.py", "новый\nещё\n")
    check("дч: правка того же файла — код 7, отказ называет отставшее слияние", (7, True),
          (code, "не догнан после слияния: worktree-agent-dch1" in out))
    s.write(s.pkg, "harness/scripts/tool.py", "исходный\n")
    code, _, _ = submit_file(s, "dch4", "c.txt", "c1\n")
    check("дч: чужая правка снята — пакет догнан, тревога снята", (0, "новый\n", False, []),
          (code, s.read("harness/scripts/tool.py", s.pkg), mq_dir(s, LAG).exists(), mq_names(s, "тревоги")))


def case_lag_already_ahead(tmp: Path) -> None:
    # Поломка: пакет догнали руками, и он ушёл дальше — доделка вернула бы прежнюю версию.
    print("дв) пакет уже новее отставшего слияния")
    s = Stand(tmp / "дв")
    killed_after_ff(s, "dv1")
    s.change(s.proj, "scripts/tool.py", "новее\n")
    s.change(s.pkg, "harness/scripts/tool.py", "новее\n")
    head = s.sha("HEAD", s.pkg)
    code, _, _ = submit_file(s, "dv2", "b.txt", "b1\n")
    check("дв: пакет не тронут, метки нет", (0, "новее\n", head, False),
          (code, s.read("harness/scripts/tool.py", s.pkg), s.sha("HEAD", s.pkg), mq_dir(s, LAG).exists()))


# ─── Д: уборка деревьев помощников (спека тяжёлых прогонов §Д, ревью-3 п.10–11) ───
# Стенд держит WORKTREE_IDLE_H=6 в своём harness.conf; время создания ветки — первая запись
# reflog (GIT_COMMITTER_DATE при `worktree add`), простой — mtime индекса дерева
# (.git/worktrees/<имя>/index). Очередь тяжёлых прогонов — $LOG_DIR/очередь-мутаций/очередь.json
# стенда, не боевая.
IDLE_H = 6
HOUR = 3600
TIDY_LINE = r"убрано \d+, оставлено \d+ \(грязных \d+, неслитых \d+, в очереди \d+\)"


def aged_tree(s: Stand, name: str, created_h: float, index_h: float,
              start: str = "master") -> tuple[str, Path]:
    """Дерево помощника без коммитов (одна запись reflog), созданное created_h часов назад,
    индекс которого не трогали index_h часов."""
    branch, where = f"worktree-agent-{name}", s.proj / ".claude/worktrees" / f"agent-{name}"
    created = int(time.time() - created_h * HOUR)
    subprocess.run(["git", "-C", str(s.proj), "worktree", "add", "-q", "-b", branch, str(where), start],
                   check=True, capture_output=True,
                   env={**os.environ, **GIT_ENV, "GIT_COMMITTER_DATE": f"@{created} +0000"})
    touch_index(s, name, index_h)
    return branch, where


def touch_index(s: Stand, name: str, index_h: float) -> None:
    index = s.proj / ".git" / "worktrees" / f"agent-{name}" / "index"
    when = time.time() - index_h * HOUR
    os.utime(index, (when, when))


def idle_stand(tmp: Path, name: str) -> Stand:
    s = Stand(tmp / name)
    with s.conf.open("a", encoding="utf-8") as fh:
        fh.write(f'WORKTREE_IDLE_H="{IDLE_H}"\n')
    return s


def case_w_idle_trees(tmp: Path) -> None:
    """Д(а)–(д), ревью-3 п.11: дерево без коммита снимается только при И (создано И индекс
    старше WORKTREE_IDLE_H), чистое, слитое, с reflog."""
    print("Д) уборка деревьев без коммита по возрасту")
    s = idle_stand(tmp, "Д")
    # (а) Поломка: helper_worked по-прежнему держит любую ветку с одной записью reflog —
    # 15 брошенных деревьев в .claude/worktrees так и лежат.
    b_a, w_a = aged_tree(s, "da", created_h=7, index_h=7)
    # (б) Поломка: возраст не смотрится вовсе (снимается любое без коммита).
    b_b, w_b = aged_tree(s, "db", created_h=5, index_h=7)
    # (в) Поломка: «создано ИЛИ индекс» — помощник, который час назад трогал индекс, теряет дерево.
    b_c, w_c = aged_tree(s, "dc", created_h=7, index_h=1)
    # (г) Поломка: возраст без проверки грязи — неотслеженный файл помощника уходит с деревом (И-1).
    b_d, w_d = aged_tree(s, "dd", created_h=7, index_h=7)
    s.write(w_d, "черновик.txt", "данные\n")
    touch_index(s, "dd", 7)
    # (д) Поломка: «по возрасту без слитости» — ветка с коммитом не в master и одной записью reflog.
    scratch = s.proj / ".claude/worktrees" / "mq-scratch"
    git(s.proj, "worktree", "add", "-q", "--detach", str(scratch), "master")
    foreign = s.change(scratch, "e.txt", "e-неслитое\n")
    git(s.proj, "worktree", "remove", "--force", str(scratch))
    b_e, w_e = aged_tree(s, "de", created_h=7, index_h=7, start=foreign)
    # (ж) ревью-3 п.11. Поломка: нет reflog → «время создания 0» → снято как древнее.
    b_g, w_g = aged_tree(s, "dg", created_h=7, index_h=7)
    (s.proj / ".git" / "logs" / "refs" / "heads" / b_g).unlink()
    code, _, out = s.queue("--убрать")
    check("Д: --убрать код 0", 0, code)
    check("Д(а): без коммита, без замка, чистое, создано и индекс 7 ч назад — снято (дерево и ветка)",
          (False, False), (w_a.exists(), s.branch_exists(b_a)))
    check("Д(б): создано 5 ч назад — оставлено", (True, True), (w_b.exists(), s.branch_exists(b_b)))
    check("Д(в): создано 7 ч, индекс 1 ч — оставлено (условие «И», не «ИЛИ»)", (True, True),
          (w_c.exists(), s.branch_exists(b_c)))
    check("Д(г): грязное (неотслеженный файл) — оставлено вместе с файлом", (True, "данные\n"),
          (w_d.exists(), s.read("черновик.txt", w_d) if w_d.exists() else None))
    check("Д(д): неслитое с одной записью reflog — оставлено", (True, True),
          (w_e.exists(), s.branch_exists(b_e)))
    check("Д(ж): у ветки нет reflog (время создания неизвестно) — оставлено", (True, True),
          (w_g.exists(), s.branch_exists(b_g)))
    check("Д: --убрать печатает «убрано N, оставлено M (грязных K, неслитых U, в очереди Q)»",
          True, bool(re.search(TIDY_LINE, out)))


def queue_request(s: Stand, tree: Path, taken: int | None) -> None:
    """Висящая заявка очереди тяжёлых прогонов стенда на дерево tree; taken — pid захода."""
    place = s.logs / "очередь-мутаций"
    place.mkdir(parents=True, exist_ok=True)
    request = {"знак": f"проба-{taken}", "ids": ["hr.проба"], "команда": ["true"], "с": time.time(),
               "заход": taken, "дерево": str(tree), "попыток": 0, "не_раньше": 0, "среда": {}}
    (place / "очередь.json").write_text(json.dumps({"заявки": [request], "итоги": {}},
                                                   ensure_ascii=False), encoding="utf-8")


def case_x_queued_tree(tmp: Path) -> None:
    """Д(е), ревью-3 п.10: дерево из поля «дерево» висящей заявки не снимается ни на пути
    merge_branch → finish_tree, ни в cleanup; висящая — и ожидающая, и взятая в заход."""
    print("Д(е) дерево с заявкой очереди тяжёлых прогонов")
    for label, taken in (("ожидающая", None), ("взятая в заход", os.getpid())):
        s = idle_stand(tmp, f"Де-{'взятая' if taken else 'ждёт'}")
        # Путь слияния. Поломка: проверка заявки только в cleanup — finish_tree снимает
        # дерево, в котором идёт (или вот-вот пойдёт) заход.
        branch, wt = s.tree("qe")
        s.change(wt, "a.txt", "a-qe\n")
        queue_request(s, wt, taken)
        code, data, _ = s.queue(branch, "--json")
        check(f"Д(е) {label}: слияние прошло (код 0)", 0, code)
        check(f"Д(е) {label}: merge_branch → finish_tree оставил дерево с заявкой", (True, True),
              (wt.exists(), s.branch_exists(branch)))
        check(f"Д(е) {label}: «оставлено» называет дерево", True,
              wt.name in json.dumps(data.get("оставлено"), ensure_ascii=False))
        # Путь уборки. Поломка: смотрится только `заход is None` (взятую снимают посреди захода)
        # или место очереди зашито боевым путём (заявку стенда не видно).
        branch2, wt2 = s.tree("qc")
        s.change(wt2, "b.txt", "b-qc\n")
        git(s.proj, "merge", "-q", "--ff-only", branch2)
        queue_request(s, wt2, taken)
        code, _, out = s.queue("--убрать")
        check(f"Д(е) {label}: --убрать оставил слитое чистое дерево с заявкой", (0, True, True),
              (code, wt2.exists(), s.branch_exists(branch2)))
        check(f"Д(е) {label}: печать считает его «в очереди 1»", True, "в очереди 1" in out)


def status_shim(s: Stand) -> tuple[str, Path]:
    """(PATH с заглушкой git, её журнал): заглушка пишет доводы каждого `git status` и зовёт настоящий git."""
    shim, log = s.base / "shim", s.base / "status.log"
    shim.mkdir()
    log.touch()
    (shim / "git").write_text(
        f'#!/bin/bash\ncase " $* " in *" status --porcelain "*) echo "$*" >> "{log}" ;; esac\n'
        f'exec {shutil.which("git")} "$@"\n', encoding="utf-8")
    (shim / "git").chmod(0o755)
    return f"{shim}:{os.environ['PATH']}", log


def dirty_trees(s: Stand, count: int) -> list:
    """Брошенные слитые деревья с неотслеженным черновиком: уборка их не снимает никогда."""
    trees = [s.tree(f"sw{i:02}") for i in range(count)]
    for _, where in trees:
        # Помощник коммитил (журнал ссылок длиннее записи): срок простоя такое дерево не прячет.
        git(where, "commit", "-q", "--allow-empty", "-m", "работа")
        git(where, "reset", "-q", "--hard", "HEAD~1")
        s.write(where, "черновик.txt", "данные\n")
    return trees


def case_sweep_status_calls(tmp: Path) -> None:
    """Слитые грязные деревья копятся сотнями: уборка перед пачкой не смотрит каждое каждый раз."""
    print("Д(з) счёт git status уборки перед пачкой")
    s = idle_stand(tmp, "Дз")
    trees = dirty_trees(s, 8)
    path, log = status_shim(s)

    def looked(*args: str) -> tuple[int, list]:
        log.write_text("", encoding="utf-8")
        code, _, _ = s.queue(*args, PATH=path)
        return code, [line for line in log.read_text(encoding="utf-8").splitlines() if "/agent-sw" in line]

    b1, w1 = s.tree("one")
    s.change(w1, "a.txt", "a-one\n")
    code, calls = looked(b1)
    print(f"  счёт: первая подача {len(calls)}")
    # Поломка: каждая уборка смотрит все деревья — 8 вызовов на каждую подачу.
    check("Д(з): первая подача влита, грязное дерево смотрено не больше раза", (0, True),
          (code, len(calls) == len(set(calls)) and len(calls) == 8))
    b2, w2 = s.tree("two")
    s.change(w2, "b.txt", "b-two\n")
    code, calls = looked(b2)
    print(f"  счёт: вторая подача {len(calls)}")
    check("Д(з): вторая подача влита, известные грязные не смотрены", (0, 0), (code, len(calls)))
    # Поломка: память сильнее правды — помощник закоммитил, а дерево судят по старому вердикту.
    branch, where = trees[0]
    git(where, "add", "-A")
    git(where, "commit", "-qm", "черновик")
    b3, w3 = s.tree("three")
    s.change(w3, "c.txt", "c-three\n")
    code, _ = looked(b3)
    check("Д(з): неслитый коммит помощника — дерево и ветка на месте", (0, True, True),
          (code, where.exists(), s.branch_exists(branch)))
    code, _ = looked(branch)
    check("Д(з): его ветка влита, дерево снято", (0, False), (code, where.exists()))
    # Поломка: ручная уборка верит памяти — вычищенное дерево лежит дальше.
    (trees[1][1] / "черновик.txt").unlink()
    code, calls = looked("--убрать")
    check("Д(з): --убрать смотрит все 7 и снимает только вычищенное", (0, 7, False, 6),
          (code, len(calls), trees[1][1].exists(), sum(where.exists() for _, where in trees)))


def case_sweep_looks_limit(tmp: Path) -> None:
    """Предел взглядов одной уборки перед пачкой; остальные деревья — следующим уборкам."""
    print("Д(и) предел взглядов уборки")
    s = idle_stand(tmp, "Ди")
    trees = dirty_trees(s, 15)
    (trees[14][1] / "черновик.txt").unlink()
    path, log = status_shim(s)
    seen = []
    for name, rel in (("one", "a.txt"), ("two", "b.txt")):
        branch, where = s.tree(name)
        s.change(where, rel, f"{name}\n")
        log.write_text("", encoding="utf-8")
        code, _, _ = s.queue(branch, PATH=path)
        lines = log.read_text(encoding="utf-8").splitlines()
        # Своё дерево ветки смотрят подача и сборка цепочки; между ними — первая уборка.
        own = [i for i, line in enumerate(lines) if f"/agent-{name}" in line]
        seen.append((code, sum("/agent-sw" in line for line in lines[own[0]:own[1]])))
    print(f"  счёт: {seen}")
    check("Д(и): уборка до сборки цепочки смотрит не больше 10 деревьев", True,
          all(code == 0 and looks <= 10 for code, looks in seen) and seen[0][1] > 0)
    check("Д(и): очередь дошла до последнего, чистого — снято; грязные целы", (False, 14),
          (trees[14][1].exists(), sum(where.exists() for _, where in trees)))


def case_y_unified_carried(tmp: Path) -> None:
    # Поломка: главы UNIFIED/ числятся живыми данными сверки — очередь их в пакет не
    # несёт, пакет отстаёт, раскладка отдаёт копиям старые главы (19.11: раздел RFC).
    print("y) главы UNIFIED/ уходят в пакет, как код")
    s = Stand(tmp / "y")
    chapter = "UNIFIED/05-ПАЙПЛАЙН.md"
    s.change(s.proj, chapter, "# Пайплайн\n", "глава в проекте")
    s.change(s.pkg, chapter, "# Пайплайн\n", "глава в пакете")
    branch, wt = s.tree("y")
    s.change(wt, chapter, "# Пайплайн\n\n## RFC\n", "Глава: раздел RFC")
    head = s.sha("HEAD", s.pkg)
    code, data, out = s.queue(branch, "--json")
    check("y: код 0", 0, code)
    check("y: глава в пакете стенда — как в ветке", "# Пайплайн\n\n## RFC\n",
          s.read(chapter, s.pkg))
    check("y: глава в коммите очереди пакета", [chapter],
          git(s.pkg, "-c", "core.quotepath=false", "show", "--format=", "--name-only",
              "HEAD").split() if s.sha("HEAD", s.pkg) != head else [])
    check("y: пакет_файлов 1", 1, data.get("пакет_файлов"))


def layer1_stand(base: Path) -> Stand:
    """Стенд со слоем 1 в проекте и пакете: одинаковые стандарты и роль, разные instance.yaml."""
    s = Stand(base)
    for rel, text in {"core.json": "{}\n", "standards.md": "# Стандарты\n",
                      "roles/worker.md": "# Роль\n"}.items():
        for root in (s.proj, s.pkg):
            s.write(root, f"harness/self/{rel}", text)
    s.write(s.proj, "harness/self/instance.yaml", "копия: стенд\n")
    s.write(s.pkg, "harness/self/instance.yaml", "копия: шаблон\n")
    s.write(s.pkg, "harness/self/MANIFEST.sha256", layer1_sums(s.pkg))
    for root in (s.proj, s.pkg):
        git(root, "add", "-A")
        git(root, "commit", "-qm", "слой 1")
    return s


def layer1_sums(package: Path) -> str:
    """Манифест своим счётом пробы: сверка с тем же кодом очереди не увидела бы его ошибки."""
    names = ("core.json", "roles/worker.md", "standards.md")
    return "".join(f"{hashlib.sha256((package / 'harness/self' / n).read_bytes()).hexdigest()}  {n}\n"
                   for n in names)


def case_layer1_carried(tmp: Path) -> None:
    # Поломка: у harness/self/ нет пары — правка стандартов слита, а пакет, эталон и копии её не
    # видят (04b0eff87 — 11 дней); перенос без манифеста — печать эталона отказывает.
    print("л1) стандарты и роль уходят в пакет вместе с манифестом")
    s = layer1_stand(tmp / "layer1")
    branch, wt = s.tree("layer1")
    s.change(wt, "harness/self/standards.md", "# Стандарты\n\nновое\n")
    s.change(wt, "harness/self/roles/worker.md", "# Роль\n\nновое\n")
    head = s.sha("HEAD", s.pkg)
    code, data, _ = s.queue(branch, "--json")
    check("л1: код 0", 0, code)
    check("л1: стандарты и роль в пакете — как в ветке", ("# Стандарты\n\nновое\n", "# Роль\n\nновое\n"),
          (s.read("harness/self/standards.md", s.pkg), s.read("harness/self/roles/worker.md", s.pkg)))
    check("л1: манифест пакета сходится с файлами", layer1_sums(s.pkg),
          s.read("harness/self/MANIFEST.sha256", s.pkg))
    check("л1: файлы и манифест — одним коммитом пакета, грязи нет",
          (["harness/self/MANIFEST.sha256", "harness/self/roles/worker.md", "harness/self/standards.md"], head, ""),
          (sorted(git(s.pkg, "show", "--format=", "--name-only", "HEAD").split()),
           s.sha("HEAD~1", s.pkg), git(s.pkg, "status", "--porcelain").strip()))
    check("л1: непереносимого нет", [], data.get("не_перенесено"))


def case_layer1_left_named(tmp: Path) -> None:
    # Поломка: instance.yaml (слой 2) или core.json (слова владельца) уехали в пакет; не уехали,
    # но отчёт об этом молчит.
    print("л2) слой 2 и ядро в пакет не едут и названы в отчёте")
    s = layer1_stand(tmp / "layer1-left")
    branch, wt = s.tree("layer1-left")
    s.change(wt, "harness/self/instance.yaml", "копия: стенд\nроль: новая\n")
    s.change(wt, "harness/self/core.json", '{"смысл": 1}\n')
    s.change(wt, "harness/нет-пары.txt", "x\n")
    s.change(wt, "a.txt", "a1\n")
    head = s.sha("HEAD", s.pkg)
    code, data, out = s.queue(branch, "--json")
    check("л2: код 0, пакет не тронут", (0, head, "копия: шаблон\n", "{}\n"),
          (code, s.sha("HEAD", s.pkg), s.read("harness/self/instance.yaml", s.pkg),
           s.read("harness/self/core.json", s.pkg)))
    left = data.get("не_перенесено") or []
    check("л2: в отчёте названы все три файла харнеса и только они",
          ["harness/self/core.json", "harness/self/instance.yaml", "harness/нет-пары.txt"],
          sorted(line.split(": ", 1)[0] for line in left))
    check("л2: они же названы в выводе", True, "в пакет не перенесено" in out)


def queue_declaring(folder: Path, keys: str) -> Path:
    """Копия механизма, чей public-build.yaml объявляет эти ключи живых настроек: данные ищутся от
    настоящего места live_settings.py, поэтому он в копии — файл, а не ссылка."""
    tool = own_tool(folder / "scripts")
    own_file(tool / "lib/live_settings.py", (HERE / "lib/live_settings.py").read_text(encoding="utf-8"))
    data = folder / "harness/config/public-build.yaml"
    data.parent.mkdir(parents=True)
    data.write_text(f"ключи_живых_настроек:\n{keys}", encoding="utf-8")
    return tool / "merge-queue.py"


def case_package_view_equals_transfer(tmp: Path) -> None:
    # Поломка: вид пакета для ворот собран не тем кодом, что перенос, — судили одно, лежит другое:
    # забыт манифест слоя 1, ключ живых настроек, исполняемость, вычищенный вид, файл соседа по пачке.
    print("вп1) вид пакета, с которым судили пачку, равен пакету после слияния")
    s = layer1_stand(tmp / "view")
    queue = queue_declaring(s.base / "механизм", "  читатели: [б]\n")
    s.argv = lambda *args: [sys.executable, str(queue), *args]
    pipeline, library = "harness/config/pipeline.yaml", "harness/config/process-library.json"

    def library_text(measure, note) -> str:
        return json.dumps({"процессы": [{"имя": "x", "доля_нагрузки": {"замер": measure, "приписка": note}}]},
                          indent=2, ensure_ascii=False) + "\n"

    s.change(s.proj, pipeline, "шаги: хозяин\n")
    s.change(s.pkg, pipeline, "шаги: пакет\n")
    s.change(s.proj, library, library_text(1, "п"))
    s.change(s.pkg, library, library_text("не измерено", "п"))
    first, wt1 = s.tree("view1")
    s.change(wt1, "harness/self/standards.md", "# Стандарты\n\nновое\n")
    s.change(wt1, library, library_text(7, "п2"))
    second, wt2 = s.tree("view2")
    s.change(wt2, pipeline, "шаги: хозяин\nчитатели: [а]\nличное: 7\n")
    s.write(wt2, "scripts/новый.sh", "#!/bin/sh\n")
    (wt2 / "scripts/новый.sh").chmod(0o755)
    git(wt2, "add", "-A")
    git(wt2, "commit", "-qm", "исполняемый")
    s.change(wt2, "scripts/probe_other.py", "print('вторая, правка')\n")
    s.write(s.pkg, "harness/scripts/tool2.py", "чужая незакоммиченная\n")
    head = s.sha("HEAD", s.pkg)
    res = submit_batch(s, "вп1", [first, second])
    fields = res[second][1]
    view = fields.get("пакет_судили") or "нет"
    check("вп1: обе влиты одной пачкой", (0, 0, [first, second]),
          (res[first][0], res[second][0], (fields.get("пачка") or {}).get("ветки")))
    check("вп1: вид — коммит поверх пакета до слияния, один на пачку", (head, view),
          (s.sha(f"{view}~1", s.pkg), res[first][1].get("пакет_судили")))
    names = ["harness/config/pipeline.yaml", library, "harness/scripts/probe_other.py", "harness/scripts/новый.sh",
             "harness/self/MANIFEST.sha256", "harness/self/standards.md"]
    check("вп1: в виде ровно файлы пачки, ключ живых настроек и манифест", sorted(names),
          sorted(git(s.pkg, "-c", "core.quotepath=false", "diff", "--name-only", head, view, check=False).split()))
    seen = git(s.pkg, "show", f"{view}:{pipeline}", check=False)
    check("вп1: объявленный ключ в виде — объявленным значением, значение пакета прежнее",
          {"шаги": "пакет", "читатели": ["б"]}, {k: v for k, v in (yaml.safe_load(seen) or {}).items() if k != "личное"})
    check("вп1: необъявленный ключ в вид не попал и назван в выводе", (False, True),
          ("личное" in seen, any("личное" in err and "не объявлен" in err for _, _, err in res.values())))
    check("вп1: дерево вида равно дереву пакета после переноса", s.sha("HEAD^{tree}", s.pkg),
          s.sha(f"{view}^{{tree}}", s.pkg))
    check("вп1: расхождения нет, чужая правка пакета цела", ([], "чужая незакоммиченная\n"),
          (fields.get("пакет_разошёлся"), s.read("harness/scripts/tool2.py", s.pkg)))


def case_package_drift_named(tmp: Path) -> None:
    # Поломка: за время ворот пакет ушёл чужим коммитом, а отчёт зелёный молча: судили не то, что лежит.
    print("вп2) пакет ушёл за время ворот — расхождение с судимым названо")
    s = Stand(tmp / "drift")
    branch, wt = s.tree("drift")
    s.change(wt, "scripts/tool.py", "новый\n")
    code, data, out = s.queue(branch, "--json", MQ_STUB_MOVE_ROOT=str(s.pkg),
                              MQ_STUB_MOVE_FILE="harness/scripts/tool2.py")
    check("вп2: код 0, назван ровно чужой файл", (0, ["harness/scripts/tool2.py"]),
          (code, data.get("пакет_разошёлся")))
    check("вп2: он же — в выводе", True, "не тот, с которым судили ворота" in out)


def case_sel_graph_red(tmp: Path) -> None:
    """Фаза 4, больной: ветка ломает пробу, задетую только графом «кто зовёт»."""
    # Поломка: очередь гоняет только pre-commit-gate (как до фазы 4) — код 0, ветка влита;
    # выбор без правила 3 — проба узла не выбрана, тот же исход; выбор «всё» вместо
    # задетого — запись называет и пробу-вторую.
    print("В1) ветка ломает пробу, задетую только графом")
    s = Stand(tmp / "В1")
    branch, wt = s.tree("g1")
    s.change(wt, "scripts/node_lib.py", "def verdict():\n    return 1\n")
    master = s.sha()
    code, data, out = s.queue(branch, "--json")
    check("В1: код 3", 3, code)
    check("В1: master на месте, ветка жива", (master, True), (s.sha(), s.branch_exists(branch)))
    # Второй вызов — узнавание красной на дереве master (спека шаг2 § 5а.1 п.3).
    check("В1: gates.sh звался с --только «проба-узла» и исполнил её (ветка, затем master)",
          ["только=проба-узла", "проверка=проба-узла"] * 2, s.gates_sh_log())
    check("В1: красная проба названа в выводе", True, "проба-узла" in out)
    check("В1: --json и журнал несут выбор [проба-узла]", (["проба-узла"], ["проба-узла"]),
          (data.get("выбор"), s.last_data().get("выбор")))
    check("В1: временного дерева mq-* нет", [], s.mq_trees())


def case_sel_heavy_all(tmp: Path) -> None:
    """Фаза 0 §0.1: выбор с тяжёлой пробой — gates.sh с --всё, иначе проба не идёт."""
    # Поломка: очередь зовёт `gates.sh --только` без --всё — тяжёлая выбрана, но раздел --всё
    # не открыт, проба не идёт, код 0 и ветка влита (слияние 24.11 11:03, «двери согласия»);
    # --всё всегда — лёгкий выбор платит пределом полного прогона; «тяжёлых_с» не пишется.
    print("В0) тяжёлая в выборе — gates.sh получает --всё, лёгкий выбор — нет")
    s = Stand(tmp / "В0")
    train = s.read("harness/config/release-train.yaml")
    s.change(s.proj, "harness/config/release-train.yaml",
             train + "входы_проб:\n  scripts/probe_heavy.py: [scripts/probe_heavy.py]\n",
             "стенд: тяжёлая проба во входах проб")
    args_log = s.logs / "stub-gates-args.log"
    read_args = lambda: args_log.read_text(encoding="utf-8").splitlines() if args_log.exists() else []  # noqa: E731

    branch, wt = s.tree("h1")
    s.change(wt, "scripts/probe_heavy.py", "print('тяжёлая')\n# правка ветки\n")
    code, data, out = s.queue(branch, "--json")
    check("В0: тяжёлая: код 0, ветка влита", (0, True),
          (code, s.read("scripts/probe_heavy.py").endswith("# правка ветки\n")))
    check("В0: тяжёлая: выбор [тяжёлая-проба] (стенд выбирает тяжёлую)", ["тяжёлая-проба"], data.get("выбор"))
    check("В0: тяжёлая: gates.sh звался один раз и с --всё", ["ключи=--всё"], read_args())
    check("В0: тяжёлая: проба исполнена", True, "проверка=тяжёлая-проба" in s.gates_sh_log())
    check("В0: тяжёлая: --json и журнал несут тяжёлых_с из строки ворот", (3, 3),
          (data.get("тяжёлых_с"), s.last_data().get("тяжёлых_с")))

    args_log.unlink(missing_ok=True)
    branch2, wt2 = s.tree("h2")
    s.change(wt2, "scripts/probe_other.py", "print('вторая')\n# правка ветки\n")
    code, data, out = s.queue(branch2, "--json")
    check("В0: лёгкая: код 0", 0, code)
    check("В0: лёгкая: выбор [проба-вторая]", ["проба-вторая"], data.get("выбор"))
    check("В0: лёгкая: gates.sh звался один раз и без --всё", ["ключи="], read_args())
    check("В0: лёгкая: поле тяжёлых_с есть и пусто (--json и журнал)", (True, None, None),
          ("тяжёлых_с" in data, data.get("тяжёлых_с"), s.last_data().get("тяжёлых_с", "нет-поля")))


def case_sel_doc_only(tmp: Path) -> None:
    """Фаза 4: правка документа — только pre-commit-gate, выбор пуст."""
    # Поломка: gates.sh зовётся и с пустым выбором (боевой gates.sh на `--только ""` падает,
    # без --только — полный прогон); поле выбор не пишется при пустом выборе.
    print("В2) правка документа — только pre-commit-gate")
    s = Stand(tmp / "В2")
    branch, wt = s.tree("g2")
    tip = s.change(wt, "docs/заметка.md", "текст\n")
    code, data, _ = s.queue(branch, "--json")
    check("В2: код 0, влито", (0, tip), (code, s.sha()))
    check("В2: pre-commit-gate шёл", True, bool(s.gate_blocks()))
    check("В2: gates.sh не звался", [], s.gates_sh_log())
    check("В2: --json и журнал несут выбор []", ([], []),
          (data.get("выбор"), s.last_data().get("выбор")))


def case_sel_ceiling(tmp: Path) -> None:
    """Фаза 4: выбор дольше выбор.потолок_мин — «не дошли», код 3."""
    # Поломка: потолок не читается из release-train.yaml (умолчание 15 мин — прогон ждёт
    # заглушку до конца); subprocess.run(timeout=…) без своей группы процессов — убитый bash
    # оставляет sleep, тот держит трубу, и очередь всё равно ждёт до конца сна; исход
    # «ворота красные» вместо «не дошли».
    print("В3) выбор дольше потолка — «не дошли»")
    s = Stand(tmp / "В3")
    s.change(s.proj, "harness/config/release-train.yaml",
             "выбор: { потолок_мин: 0.1 }\nвсегда_всё:\n  - scripts/shared_node.sh\n",
             "потолок стенда 6 с")
    branch, wt = s.tree("g3")
    s.change(wt, "scripts/node_lib.py", "def verdict():\n    return 0  # ок\n")
    master = s.sha()
    started = time.monotonic()
    code, _, out = s.queue(branch, MQ_STUB_GATES_SLEEP="60")
    elapsed = time.monotonic() - started
    check("В3: код 3", 3, code)
    check("В3: причина «не дошли»", True, "не дошли" in out)
    check("В3: master на месте, ветка жива", (master, True), (s.sha(), s.branch_exists(branch)))
    check("В3: очередь не ждала сна заглушки (< 40 с при потолке 6 с)", True, elapsed < 40)
    check("В3: временного дерева mq-* нет", [], s.mq_trees())
    # Поломка: по потолку убит один bash (proc.kill), а не группа — фоновый сон заглушки живёт.
    pid_file = s.logs / "stub-gates-sleep.pid"
    pid = int(pid_file.read_text().strip()) if pid_file.exists() else None
    deadline = time.monotonic() + 5
    while pid and alive(pid) and time.monotonic() < deadline:
        time.sleep(0.2)
    check("В3: потомок gates.sh (фоновый сон) убит вместе с группой", (True, False),
          (pid is not None, bool(pid) and alive(pid)))


def case_sel_record_ceiling(tmp: Path) -> None:
    """Узкий выбор: «не дошли» — причина и красные в записи, не только в say()."""
    # Поломка: причина пишется одной строкой для обоих исходов (из текста Stop) — «красные»
    # при потолке; красные берутся из выбора, а не из вывода — убитый выбор назвал бы пробу.
    print("З1) выбор дольше потолка — запись: причина «не дошли», красных нет")
    s = Stand(tmp / "З1")
    s.change(s.proj, "harness/config/release-train.yaml",
             "выбор: { потолок_мин: 0.1 }\nвсегда_всё:\n  - scripts/shared_node.sh\n",
             "потолок стенда 6 с")
    branch, wt = s.tree("z1")
    s.change(wt, "scripts/node_lib.py", "def verdict():\n    return 0  # ок\n")
    code, data, _ = s.queue(branch, "--json", MQ_STUB_GATES_SLEEP="60")
    row = s.last_data()
    check("З1: код 3", 3, code)
    check("З1: причина «не дошли» в --json и журнале", ("не дошли", "не дошли"),
          (data.get("причина"), row.get("причина")))
    check("З1: красные [] в --json и журнале", ([], []), (data.get("красные"), row.get("красные")))


def case_sel_record_red(tmp: Path) -> None:
    """Узкий выбор: красный выбор — причина «красные» и имена красных."""
    # Поломка: красные = весь выбор (проба-вторая зелёная, но названа); имена не разбираются из
    # строки «ПЛОХО · <имя> (код N)» боевого формата; поле только в --json, не в журнале.
    print("З2) красный выбор — запись: причина «красные», имя красной")
    s = Stand(tmp / "З2")
    branch, wt = s.tree("z2")
    s.change(wt, "scripts/node_lib.py", "def verdict():\n    return 1\n")
    s.change(wt, "scripts/probe_other.py", "print('вторая, зелёная')\n")
    code, data, _ = s.queue(branch, "--json")
    row = s.last_data()
    check("З2: код 3, выбор — обе пробы", (3, ["проба-узла", "проба-вторая"]), (code, data.get("выбор")))
    check("З2: причина «красные» в --json и журнале", ("красные", "красные"),
          (data.get("причина"), row.get("причина")))
    check("З2: красные — только проба-узла в --json и журнале", (["проба-узла"], ["проба-узла"]),
          (data.get("красные"), row.get("красные")))


def case_sel_record_red_strict(tmp: Path) -> None:
    """Узкий выбор: имя красной — из строки боевого формата целиком, вариант «соло» тоже."""
    # Поломка: разбор берёт любую строку со словом «ПЛОХО» — вывод самой пробы называет
    # красной несуществующую проверку; разбор без варианта «— красная и соло» теряет красную.
    print("З3) красная «соло» и строка «ПЛОХО» в выводе пробы — красные: только проба-узла")
    s = Stand(tmp / "З3")
    branch, wt = s.tree("z3")
    s.change(wt, "scripts/node_lib.py",
             "def verdict():\n    print('  ПЛОХО · обманка: строка вывода пробы')\n    return 1\n")
    code, data, _ = s.queue(branch, "--json", MQ_STUB_SOLO="проба-узла")
    check("З3: код 3, причина «красные»", (3, "красные"), (code, data.get("причина")))
    check("З3: красные — только проба-узла", ["проба-узла"], data.get("красные"))


def case_sel_range_from_rebase(tmp: Path) -> None:
    """Узкий выбор: диапазон — от sha master при rebase, не от имени master."""
    # Поломка: диапазон «master..вершина» читает master после pre-commit (2–6 мин): чужой коммит
    # за это время попадает в разницу, и выбор берёт его проверки. Чужой коммит здесь трогает
    # probe_other.py — файл проверки «проба-вторая»; ветка трогает только node_lib.py.
    print("Ш1) master сдвинулся между rebase и выбором — выбор без файлов чужого коммита")
    s = Stand(tmp / "Ш1")
    branch, wt = s.tree("w1")
    s.change(wt, "scripts/node_lib.py", "def verdict():\n    return 0  # ветка\n")
    code, _, _ = s.queue(branch, "--json", MQ_STUB_MOVE_FILE="scripts/probe_other.py",
                         MQ_STUB_MOVE_ROOT=str(s.proj))
    calls = [line for line in s.gates_sh_log() if line.startswith("только=")]
    check("Ш1: чужой коммит сделан (стенд жив)", True, (s.logs / "stub-moved").exists())
    check("Ш1: код 0 — влито после повтора", 0, code)
    check("Ш1: выбор первого круга не взял проба-вторая (файл чужого коммита)",
          [], [line for line in calls[:1] if "проба-вторая" in line])
    check("Ш1: выбор гонялся (проба-узла)", True, any("проба-узла" in line for line in calls))


def case_sel_by_key(tmp: Path) -> None:
    """Узкий выбор: правка одного ключа файла `читатели_по_ключу:` — только читатели ключа."""
    # Поломка: очередь зовёт select-checks с `--файлы` — диффа он не видит, ключей тоже, и файл
    # ключей судят все его читатели (здесь обе пробы); диапазоны не дошли до выбора.
    print("Ш3) правка одного ключа файла ключей — выбор: только читатель ключа")
    s = Stand(tmp / "Ш3")
    conf = 'CONF = "data/keys.conf"\n'
    s.change(s.proj, "data/keys.conf", 'MQ_KEY_NODE="1"\nMQ_KEY_OTHER="2"\n', "стенд: файл ключей")
    s.change(s.proj, "scripts/probe_other.py", conf + 'KEY = "MQ_KEY_OTHER"\nprint(\'вторая\')\n',
             "стенд: вторая читает свой ключ")
    s.change(s.proj, "scripts/node_lib.py", conf + 'KEY = "MQ_KEY_NODE"\n\n\ndef verdict():\n    return 0\n',
             "стенд: узел читает свой ключ")
    s.change(s.proj, "harness/config/release-train.yaml",
             s.read("harness/config/release-train.yaml") + "читатели_по_ключу:\n  - data/keys.conf\n",
             "стенд: файл ключей судится по ключу")
    branch, wt = s.tree("w3")
    s.change(wt, "data/keys.conf", 'MQ_KEY_NODE="10"\nMQ_KEY_OTHER="2"\n')
    code, data, _ = s.queue(branch, "--json")
    check("Ш3: код 0, выбор — только проба-узла (читатель MQ_KEY_NODE), не оба читателя файла",
          (0, ["проба-узла"]), (code, data.get("выбор")))


PRE_REBASE_GIT = """#!/usr/bin/env bash
# Обёртка git стенда Ш2: перед первым rebase — чужой коммит в master основного, т.е. между
# чтением sha master очередью и самим rebase. Дальше — настоящий git.
case " $* " in
  *" rebase --abort "*) ;;
  *" rebase "*)
    if [ ! -e "$LOG_DIR/pre-rebase-moved" ]; then
      : > "$LOG_DIR/pre-rebase-moved"
      echo "print('чужая')" > "$MQ_PRE_REBASE_ROOT/scripts/probe_other.py"
      env -u GIT_DIR -u GIT_INDEX_FILE -u GIT_WORK_TREE \\
        REAL_GIT -C "$MQ_PRE_REBASE_ROOT" commit -q -m "чужой коммит" -- scripts/probe_other.py
    fi ;;
esac
exec REAL_GIT "$@"
"""


def case_sel_range_before_rebase(tmp: Path) -> None:
    """Узкий выбор: master сдвинулся между чтением sha и rebase — чужой коммит не в диапазоне."""
    # Поломка: sha master читается до rebase, а rebase идёт на имя master: rebase ложится на
    # новый master, и диапазон «старый sha..вершина» втягивает чужой коммит (probe_other.py —
    # файл «проба-вторая»). Ш1 этого не ловит: там master уходит уже после rebase.
    print("Ш2) master сдвинулся между чтением sha и rebase — выбор без файлов чужого коммита")
    s = Stand(tmp / "Ш2")
    bin_dir = s.base / "bin"
    bin_dir.mkdir()
    wrapper = bin_dir / "git"
    wrapper.write_text(PRE_REBASE_GIT.replace("REAL_GIT", shutil.which("git")), encoding="utf-8")
    wrapper.chmod(0o755)
    branch, wt = s.tree("w2")
    s.change(wt, "scripts/node_lib.py", "def verdict():\n    return 0  # ветка\n")
    code, _, _ = s.queue(branch, "--json", MQ_PRE_REBASE_ROOT=str(s.proj),
                         PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    calls = [line for line in s.gates_sh_log() if line.startswith("только=")]
    check("Ш2: чужой коммит сделан перед rebase (стенд жив)", True,
          (s.logs / "pre-rebase-moved").exists())
    check("Ш2: код 0 — влито", 0, code)
    check("Ш2: выбор первого круга не взял проба-вторая (файл чужого коммита)",
          [], [line for line in calls[:1] if "проба-вторая" in line])
    check("Ш2: выбор гонялся (проба-узла)", True, any("проба-узла" in line for line in calls))


def alive(pid: int) -> bool:
    """Процесс жив и не зомби."""
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return False
    return state != "Z"


def case_sel_green(tmp: Path) -> None:
    """Фаза 4: зелёный выбор — влито, запись несёт выбор, выбор_с, дерево."""
    # Поломка: выбор_с не меряет прогон gates.sh (ноль, время select-checks); дерево — не
    # дерево вершины (master, sha коммита) или замаскировано в журнале как секрет
    # (нет в DIGEST_KEYS events.py); поля только в --json, не в журнале.
    print("В4) зелёный выбор — влито, поля записи")
    s = Stand(tmp / "В4")
    branch, wt = s.tree("g4")
    tip = s.change(wt, "scripts/node_lib.py", "def verdict():\n    return 0  # ещё ок\n")
    tip_tree = s.sha(f"{tip}^{{tree}}")
    code, data, _ = s.queue(branch, "--json", MQ_STUB_GATES_SLEEP="2")
    row = s.last_data()
    check("В4: код 0, влито", (0, tip), (code, s.sha()))
    check("В4: gates.sh исполнил пробу узла", ["только=проба-узла", "проверка=проба-узла"],
          s.gates_sh_log())
    check("В4: выбор [проба-узла] в --json и журнале", (["проба-узла"], ["проба-узла"]),
          (data.get("выбор"), row.get("выбор")))
    seconds = [d.get("выбор_с") for d in (data, row)]
    check("В4: выбор_с — число ≥ 2 (заглушка спала 2 с) в --json и журнале", True,
          all(isinstance(v, (int, float)) and v >= 2 for v in seconds))
    trees = [str(d.get("дерево") or "") for d in (data, row)]
    check("В4: дерево — дерево вершины (≥ 8 знаков префикса) в --json и журнале", True,
          all(len(v) >= 8 and tip_tree.startswith(v) for v in trees))


READERS_STUB = """import os
import runpy
import sys
if __name__ == "__main__":
    with open(os.path.join(os.environ["LOG_DIR"], "stub-select.log"), "a", encoding="utf-8") as log:
        log.write("вызван\\n")
    print("проба-узла")
    print("шум выбора: не для журнала", file=sys.stderr)
    print("читатели: x — 9 проверок", file=sys.stderr)
    print("не прогнано, тяжёлые: окно перезагрузки", file=sys.stderr)
    sys.exit(0)
# Как модуль (merge-queue грузит heavy_names) — настоящий выбор.
globals().update(runpy.run_path({real!r}))
"""


def queue_with_stub_selection(tmp: Path, stub: str) -> Path:
    """Копия механизма, у которой select-checks.py — подставной: дверь копии из докстринга
    (соседи — ссылки на scripts/*), только выбор свой. Возврат — путь копии merge-queue.py."""
    folder = tmp / "mq-stub-select"
    folder.mkdir(parents=True)
    for entry in HERE.iterdir():
        if entry.name not in ("merge-queue.py", "select-checks.py"):
            (folder / entry.name).symlink_to(entry)
    shutil.copy2(QUEUE, folder / "merge-queue.py")
    (folder / "select-checks.py").write_text(stub.format(real=str(HERE / "select-checks.py")),
                                             encoding="utf-8")
    return folder / "merge-queue.py"


def case_sel_readers_visible(tmp: Path) -> None:
    """Фаза 2 С3 (Р-6, Ф-5 «а»): отказ правила «читает файл» при коде 0 виден в выводе очереди."""
    # Поломка: stderr выбора при коде 0 выброшен — «читатели:» в журнале очереди нет; say() в
    # pick_checks есть, но текст зелёного прогона ворот (буфер run_prefix) до подачи не доходит;
    # весь stderr в say() — шум выбора тоже в выводе.
    print("В5р) отказ «читатели:» выбора виден в выводе очереди, шум — нет")
    s = Stand(tmp / "В5-читатели")
    queue = queue_with_stub_selection(tmp / "В5-читатели-копия", READERS_STUB)
    branch, wt = s.tree("g5")
    tip = s.change(wt, "scripts/node_lib.py", "def verdict():\n    return 0  # читатели\n")
    proc = subprocess.run([sys.executable, str(queue), branch], capture_output=True, text=True,
                          env=s.env(), cwd=s.base, timeout=600)
    out = proc.stdout + proc.stderr
    called = s.logs / "stub-select.log"
    check("В5: код 0, влито, подставной выбор звался", (0, tip, ["вызван"]),
          (proc.returncode, s.sha(), called.read_text(encoding="utf-8").splitlines()
           if called.exists() else []))
    check("В5: строка «читатели: x — 9 проверок» в выводе очереди", True,
          "читатели: x — 9 проверок" in out.splitlines())
    check("В5: строка «не прогнано, тяжёлые: …» в выводе очереди", True,
          "не прогнано, тяжёлые: окно перезагрузки" in out.splitlines())
    check("В5: шум stderr выбора в вывод не ушёл", False, "шум выбора" in out)


def case_sel_shared_node(tmp: Path) -> None:
    """Фаза 4, К-1 ревью (вариант 2, 20.11): общий узел в очереди — не «всё», а задетые."""
    # Поломка: правило 4 осталось в очереди («всё» шло 32–87 мин при потолке 30 — такую
    # ветку очередь не сливала никогда) — выбор называет и пробу-вторую; узел из всегда_всё
    # выкинут из графа целиком — выбор пуст, звавшую узел пробу не судит никто.
    print("В5) общий узел — только задетые проверки, не «всё»")
    s = Stand(tmp / "В5")
    branch, wt = s.tree("g5")
    tip = s.change(wt, "scripts/shared_node.sh", "# общий узел стенда, правка\n")
    code, data, _ = s.queue(branch, "--json")
    check("В5: код 0, влито", (0, tip), (code, s.sha()))
    check("В5: выбор — только проба, зовущая узел", ["проба-узла"], data.get("выбор"))
    check("В5: gates.sh получил только её", ["только=проба-узла", "проверка=проба-узла"],
          s.gates_sh_log())


def case_sel_slot_wait(tmp: Path) -> None:
    """Фаза 4, И-2 ревью: ожидание места heavy-slot не съедает потолок выбора."""
    # Поломка: часы потолка идут от запуска gates.sh (communicate(timeout=потолок)) — 10 с
    # ожидания места при потолке 6 с дают «не дошли» по чужой вине; выбор_с считает и
    # ожидание (медиана §11 «≤ 10 мин» мерит очередь мест, а не прогон).
    print("В7) ожидание места дольше потолка — не «не дошли»")
    s = Stand(tmp / "В7")
    s.change(s.proj, "harness/config/release-train.yaml",
             "выбор: { потолок_мин: 0.1 }\nвсегда_всё:\n  - scripts/shared_node.sh\n",
             "потолок стенда 6 с")
    branch, wt = s.tree("g7")
    tip = s.change(wt, "scripts/node_lib.py", "def verdict():\n    return 0  # место\n")
    code, data, out = s.queue(branch, "--json", MQ_STUB_SLOT_WAIT="10")
    check("В7: место ждали (заглушка пула спала)", True, "место: жду 10" in s.gates_sh_log())
    check("В7: код 0, влито — не «не дошли»", (0, tip, False), (code, s.sha(), "не дошли" in out))
    check("В7: проба узла исполнена", True, "проверка=проба-узла" in s.gates_sh_log())
    check("В7: выбор_с без ожидания места (< 10 с)", True,
          isinstance(data.get("выбор_с"), (int, float)) and data["выбор_с"] < 10)


def case_sel_slot_never(tmp: Path) -> None:
    """Фаза 4, §7.3: места нет совсем — ждут не дольше потолка и идут без места."""
    # Поломка: снят --не-дольше у heavy-slot — пул ждёт место без предела, очередь убивает
    # группу по 2 × потолок, и ветка с зелёным выбором получает «не дошли».
    print("В9) места нет никогда — выбор идёт без места после потолка")
    s = Stand(tmp / "В9")
    s.change(s.proj, "harness/config/release-train.yaml",
             "выбор: { потолок_мин: 0.1 }\nвсегда_всё:\n  - scripts/shared_node.sh\n",
             "потолок стенда 6 с")
    branch, wt = s.tree("g9")
    tip = s.change(wt, "scripts/node_lib.py", "def verdict():\n    return 0  # без места\n")
    code, _, out = s.queue(branch, "--json", MQ_STUB_SLOT_FOREVER="1")
    check("В9: пул ждал с пределом 6 с", True, "место: нет, жду 6" in s.gates_sh_log())
    check("В9: код 0, влито — не «не дошли»", (0, tip, False), (code, s.sha(), "не дошли" in out))
    check("В9: проба узла исполнена", True, "проверка=проба-узла" in s.gates_sh_log())


def case_sel_ceiling_from_master(tmp: Path) -> None:
    """Фаза 4, Н-1 ревью: потолок выбора — из master (проекта), ветка его не поднимает."""
    # Поломка: потолок читается из дерева ветки — ветка ставит себе 15 мин, и выбор, который
    # дольше потолка master (6 с), ждут до конца сна заглушки (60 с), а не «не дошли».
    print("В10) ветка поднимает себе потолок — действует потолок master")
    s = Stand(tmp / "В10")
    # Пакет — как проект: правку release-train.yaml ветки очередь несёт в пакет, не код 7.
    for root in (s.proj, s.pkg):
        s.change(root, "harness/config/release-train.yaml",
                 "выбор: { потолок_мин: 0.1 }\nвсегда_всё:\n  - scripts/shared_node.sh\n",
                 "потолок стенда 6 с")
    branch, wt = s.tree("g10")
    s.change(wt, "harness/config/release-train.yaml",
             "выбор: { потолок_мин: 15 }\nвсегда_всё:\n  - scripts/shared_node.sh\n",
             "ветка: потолок 15 мин")
    s.change(wt, "scripts/node_lib.py", "def verdict():\n    return 0  # свой потолок\n")
    master = s.sha()
    started = time.monotonic()
    code, _, out = s.queue(branch, MQ_STUB_GATES_SLEEP="60")
    elapsed = time.monotonic() - started
    check("В10: код 3 «не дошли» по потолку master", (3, True), (code, "не дошли" in out))
    check("В10: очередь не ждала сна заглушки (< 40 с)", True, elapsed < 40)
    check("В10: master на месте", master, s.sha())


def case_lock_wait_covers_ceiling(tmp: Path) -> None:
    """Фаза 4, И-3 ревью: предел ожидания замка очереди покрывает потолок выбора."""
    # Поломка: предел ожидания — голый MERGE_QUEUE_WAIT_MIN (30 мин живьём при потолке 30):
    # пока первая ветка сидит в выборе, вторая получает код 8; предел снят совсем — замок,
    # занятый сверх предела, ждут бесконечно (вторая часть случая).
    print("В8) вторая ветка во время долгого выбора первой — не код 8")
    s = Stand(tmp / "В8")
    s.change(s.proj, "harness/config/release-train.yaml",
             "выбор: { потолок_мин: 0.2 }\nвсегда_всё:\n  - scripts/shared_node.sh\n",
             "потолок стенда 12 с")
    # 0,05 мин = 3 с: голый предел короче выбора первой ветки (6 с сна заглушки).
    s.conf.write_text(s.conf.read_text(encoding="utf-8").replace(
        'MERGE_QUEUE_WAIT_MIN="2"', 'MERGE_QUEUE_WAIT_MIN="0.05"'), encoding="utf-8")
    b1, w1 = s.tree("g8a")
    b2, w2 = s.tree("g8b")
    s.change(w1,"scripts/node_lib.py", "def verdict():\n    return 0  # первая\n")
    s.change(w2, "docs/вторая.md", "текст\n")
    env = s.env(MQ_STUB_GATES_SLEEP="6")
    first = subprocess.Popen(s.argv(b1, "--json"), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, env=env, cwd=s.base)
    deadline = time.monotonic() + 60
    while not s.gates_sh_log() and time.monotonic() < deadline and first.poll() is None:
        time.sleep(0.2)
    check("В8: первая дошла до выбора (держит замок)", True, bool(s.gates_sh_log()))
    code2, data2, out2 = s.queue(b2, "--json")
    first_out, _ = first.communicate(timeout=600)
    try:
        code1 = json.loads(first_out).get("код")
    except ValueError:
        code1 = None
    check("В8: обе ветки влиты (коды 0, 0), вторая не код 8", (0, 0), (code1, code2))
    check("В8: вторая ждала замок дольше голого предела 3 с", True,
          float(data2.get("ожидание_с") or 0) > 3)
    check("В8: в master обе правки", (True, True),
          ("первая" in s.read("scripts/node_lib.py"), (s.proj / "docs/вторая.md").exists()))
    # Предел остаётся пределом: замок, занятый дольше «голый предел + 2 × потолок» (3 + 24 с),
    # даёт код 8, а не вечное ожидание.
    import fcntl  # noqa: PLC0415 — нужен только здесь
    b3, w3 = s.tree("g8c")
    s.change(w3, "docs/третья.md", "текст\n")
    with open(s.logs / "merge-queue.lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        started = time.monotonic()
        try:
            code3 = subprocess.run(s.argv(b3, "--json"), capture_output=True, text=True,
                                   env=s.env(), cwd=s.base, timeout=90).returncode
        except subprocess.TimeoutExpired:
            code3 = "ждала замок без предела (> 90 с)"
        waited = time.monotonic() - started
    check("В8: замок, занятый сверх предела, — код 8", 8, code3)
    check("В8: код 8 не раньше потолка выбора и не позже 60 с (предел из потолка)", True,
          20 <= waited < 60)


def case_sel_same_tree(tmp: Path) -> None:
    """Фаза 4: зелёная запись хука на то же дерево снимает только pre-commit, не выбор."""
    # Поломка: выбор встроен после раннего возврата checked_tree — помощник, чей master не
    # ушёл (дерево вершины = дерево, судимое хуком при коммите), сливает красный выбор.
    print("В6) то же дерево, что судил хук, — выбор всё равно гоняется")
    s = Stand(tmp / "В6")
    branch, wt = s.tree("g6")
    tip = s.change(wt, "scripts/node_lib.py", "def verdict():\n    return 1\n")
    master = s.sha()
    row = {"gate": "pre-commit", "tree": s.sha(f"{tip}^{{tree}}"), "base": master,
           "verdict": "pass"}
    (s.logs / "gates.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    code, _, _ = s.queue(branch, "--json")
    check("В6: pre-commit не гонялся (то же дерево)", [], s.gate_blocks())
    check("В6: код 3 — выбор гонялся и красный", 3, code)
    check("В6: master на месте", master, s.sha())
    # Второй вызов — узнавание красной на дереве master (спека шаг2 § 5а.1 п.3).
    check("В6: gates.sh исполнил пробу узла (ветка, затем master)",
          ["только=проба-узла", "проверка=проба-узла"] * 2, s.gates_sh_log())


# ───────── Очередь пачкой и замок данными (спека ит.3 §6) ─────────
# Пробы П1–П29 написаны до кода: на нынешней очереди (один flock на прогон, без заявок) они
# красные. Каталог очереди — $LOG_DIR/merge-queue/{заявки,взяты,итоги,отменены,битые}, файл пульс.
# Гонки ловит дверь MQ_TEST_PAUSE=<точка>:<секунд> (§4.4): слиятель кладёт метку
# $LOG_DIR/mq-pause-<точка> и спит; проба ждёт метку, а не удачу sleep.

MQ = "merge-queue"
REQUEST_KEYS = {"ветка", "дерево", "pid", "подано", "попыток", "одна", "слиятель", "orig_sha", "сирота", "первой"}
RFC3339 = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?([+-]\d\d:\d\d|Z)$")
QUEUED_WAIT = 60   # столько проба ждёт, что подача положила заявку: под нагрузкой один старт шёл дольше 10 с
MARK_WAIT = 60     # столько проба ждёт метку двери


def mq_dir(s: Stand, sub: str = "") -> Path:
    return s.logs / MQ / sub if sub else s.logs / MQ


def mq_names(s: Stand, sub: str) -> list:
    """Имена заявок подкаталога без недописанных `.tmp-*` — по порядку подачи."""
    where = mq_dir(s, sub)
    return sorted(p.name for p in where.iterdir() if not p.name.startswith(".tmp-")) \
        if where.is_dir() else []


def read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def results_by_branch(s: Stand) -> dict:
    """{ветка: отчёт} из итоги/*.json — итог заявки без живого слушателя виден только тут."""
    found = {}
    for name in mq_names(s, "итоги"):
        report = read_json(mq_dir(s, "итоги") / name).get("отчёт") or {}
        if report.get("ветка"):
            found[report["ветка"]] = report
    return found


def wait_for(predicate, timeout: float, alive: tuple = ()) -> bool:
    """Ждать условие; все процессы alive вышли — дальше ждать нечего."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        if alive and all(p.poll() is not None for p in alive):
            return bool(predicate())
        time.sleep(0.1)
    return bool(predicate())


def spawn(s: Stand, *args: str, cwd: Path | None = None, **extra: str) -> subprocess.Popen:
    return subprocess.Popen(s.argv(*args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, env=s.env(**extra), cwd=cwd or s.base)


def collect(proc: subprocess.Popen, timeout: float = 300) -> tuple:
    """(код, объект --json, stderr); висящий процесс убит — код «висит»."""
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        return "висит", {}, err
    try:
        return proc.returncode, json.loads(out), err
    except ValueError:
        return proc.returncode, {}, err


def set_conf(s: Stand, **keys: str) -> None:
    text = s.conf.read_text(encoding="utf-8")
    for key, value in keys.items():
        line = f'{key}="{value}"'
        text, hits = re.subn(rf'^{key}=".*"$', line, text, flags=re.M)
        if not hits:
            text += line + "\n"
    s.conf.write_text(text, encoding="utf-8")


def fast_limit(s: Stand, wait_min: str, ceiling_min: str) -> None:
    """Предел кода 8 = WAIT_MIN + 2 × потолок выбора (минуты). Потолок читается из master
    проекта — коммит до создания деревьев. Ветки этих проб правят только *.txt и GATE_RED:
    выбор пуст, короткий потолок его не режет."""
    rel = "harness/config/release-train.yaml"
    s.change(s.proj, rel, s.read(rel).replace("потолок_мин: 15", f"потолок_мин: {ceiling_min}"),
             "потолок стенда")
    set_conf(s, MERGE_QUEUE_WAIT_MIN=wait_min)


class HeldLock:
    """Замок очереди держит проба, как чужой слиятель. pulse — проба ещё и двигает пульс,
    как живой слиятель: тогда короткий предел пробы не даёт подачам код 8."""

    def __init__(self, s: Stand, pulse: bool = False):
        self.s, self.pulse = s, pulse

    def __enter__(self):
        self.s.logs.mkdir(parents=True, exist_ok=True)
        self.handle = open(self.s.logs / "merge-queue.lock", "w")
        fcntl.flock(self.handle, fcntl.LOCK_EX)
        self.beat()
        return self

    def beat(self) -> None:
        if self.pulse:
            mq_dir(self.s).mkdir(parents=True, exist_ok=True)
            (mq_dir(self.s) / "пульс").touch()

    def __exit__(self, *exc):
        self.handle.close()


def submit_batch(s: Stand, label: str, branches: list, pulse: bool = True, **extra: str) -> dict:
    """Пачка детерминированно: замок у пробы, подачи по одной, каждая кладёт заявку (порядок
    имён = порядок подачи), потом замок отпущен — один слиятель забирает всех разом.
    → {ветка: (код, --json, stderr)}."""
    procs = []
    queued = True
    with HeldLock(s, pulse) as held:
        for branch in branches:
            procs.append((branch, spawn(s, branch, "--json", **extra)))
            want = len(procs)
            if queued:
                queued = wait_for(lambda: held.beat() or len(mq_names(s, "заявки")) >= want,
                                  QUEUED_WAIT)
        check(f"{label}: все {len(branches)} заявки легли в заявки/, пока замок у пробы", True, queued)
    return {branch: collect(proc) for branch, proc in procs}


def rows_of(s: Stand, branch: str, event: str | None = None) -> list:
    return [r for r in s.rows() if (r.get("data") or {}).get("ветка") == branch
            and (event is None or r.get("event") == event)]


def write_request(s: Stand, sub: str, branch: str, tree: Path, **fields) -> str:
    """Заявка по схеме §4.1 (+ «сирота» ревью-2) — как её положила бы подача/слиятель."""
    name = f"{time.time_ns()}-{fields.get('pid', 999999)}.json"
    body = {"ветка": branch, "дерево": str(tree), "pid": 999999,
            "подано": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()), "попыток": 0,
            "одна": False, "слиятель": None, "orig_sha": None, "сирота": 0, **fields}
    mq_dir(s, sub).mkdir(parents=True, exist_ok=True)
    (mq_dir(s, sub) / name).write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    return name


def in_master(s: Stand, sha: str) -> bool:
    return subprocess.run(["git", "-C", str(s.proj), "merge-base", "--is-ancestor", sha, "master"],
                          capture_output=True).returncode == 0


def pause_mark(s: Stand, point: str) -> Path:
    return s.logs / f"mq-pause-{point}"


def kill_hard(proc: subprocess.Popen) -> None:
    proc.send_signal(signal.SIGKILL)
    proc.wait()


def case_p1_code8_by_pulse(tmp: Path) -> None:
    """Код 8 значит «очередь не двигалась дольше предела», а не «долго стоял в хвосте». Сегодня
    запись кода 8 несёт ожидание_с 0.0 (31 строка за 19–21.11) — улику не с чем сравнить."""
    # Поломка: ожидание только в --json (судим и журнал); код 8 вернули, а заявка осталась в
    # заявки/ и позже слилась чужим слиятелем (судим отменены/ и master после отпуска).
    print("П1) код 8 по пульсу: ожидание пишется, заявка отменена, ветка не влита")
    s = Stand(tmp / "П1")
    fast_limit(s, "0", "0.025")                     # предел 3 с
    branch, wt = s.tree("p1")
    s.change(wt, "a.txt", "a-p1\n")
    with HeldLock(s):                               # пульса нет: считать «подано»
        code, data, _ = collect(spawn(s, branch, "--json"), timeout=60)
        row = s.last_data()
        check("П1(Ф0): код 8", 8, code)
        check("П1(Ф0): ожидание_с ≥ 3 в --json и в журнале", (True, True),
              (float(data.get("ожидание_с") or 0) >= 3, float(row.get("ожидание_с") or 0) >= 3))
        check("П1: предел_с == 3 в --json", True, abs(float(data.get("предел_с") or 0) - 3) < 0.05)
        check("П1: заявка в отменены/, заявки/ пуст", (1, []),
              (len(mq_names(s, "отменены")), mq_names(s, "заявки")))
    other, wt2 = s.tree("p1b")
    s.change(wt2, "b.txt", "b-p1b\n")
    code2, _, _ = collect(spawn(s, other, "--json"))
    check("П1: после отпуска чужая подача слита, отменённая ветка — нет", (0, "a0\n"),
          (code2, s.read("a.txt")))


def case_p2_precommit_names(tmp: Path) -> None:
    """Красный pre-commit пишет в журнал имена упавших гейтов — без них «почему красное»
    приходится искать по хвосту вывода руками."""
    # Поломка: имена из любой строки с «GATE FAIL» — приманка без префикса [pre-commit] попала бы
    # в красные; ступень не различает pre-commit и выбор.
    print("П2) красный pre-commit — ступень и имена красных в журнале")
    s = Stand(tmp / "П2")
    branch, wt = s.tree("p2")
    s.change(wt, "GATE_RED", "[pre-commit] GATE FAIL: гейт-икс\nGATE FAIL: приманка\n")
    code, data, _ = s.queue(branch, "--json")
    row = s.last_data()
    check("П2: код 3", 3, code)
    check("П2(Ф0): ступень pre-commit в --json и журнале", ("pre-commit", "pre-commit"),
          (data.get("ступень"), row.get("ступень")))
    check("П2(Ф0): красные == [гейт-икс], приманки нет, в --json и журнале",
          (["гейт-икс"], ["гейт-икс"]), (data.get("красные"), row.get("красные")))
    check("П2(Ф0): причина «красные» в журнале", "красные", row.get("причина"))
    branch2, wt2 = s.tree("p2b")
    s.change(wt2, "scripts/node_lib.py", "def verdict():\n    return 1\n")
    code2, _, _ = s.queue(branch2, "--json")
    check("П2(Ф0): красный выбор — код 3, ступень «выбор» в журнале", (3, "выбор"),
          (code2, s.last_data().get("ступень")))


def case_p2_gate_words(tmp: Path) -> None:
    """Отказ pre-commit хранит слова красного гейта: по имени «пайплайн» не видно, что чинить."""
    # Поломка: в записи хвост всего вывода — слова гейта вытеснены гейтами, что шли после него;
    # чужие слова зелёного гейта; секрет лёг в итог заявки немаскированным, разрезан цветом — тоже;
    # управляющие символы гейта дошли до терминала читателя; строка без предела раздула журнал.
    print("П2г) красный pre-commit — слова гейта в --json, журнале и итоге")
    s = Stand(tmp / "П2г")
    branch, wt = s.tree("p2g")
    key = s.sha()
    after = "".join(f"[pre-commit] гейт зелёный-{n} судил runner\n" for n in range(20))
    s.change(wt, "GATE_RED", "слова зелёного\n[pre-commit] гейт первый судил runner\n"
             f"\x1b[31mбумага от прошлого кода\x1b[0m\a\nключ {key[:9]}\x1b[1m{key[9:]}\n{'д' * 9000}\n"
             f"[pre-commit] GATE FAIL: гейт-икс\n{after}")
    _, data, _ = s.queue(branch, "--json")
    words = ["бумага от прошлого кода", "ключ <СКРЫТО>", "д" * 500, "[pre-commit] GATE FAIL: гейт-икс"]
    check("П2г: слова гейта, секрет вырезан, соседних гейтов нет", words, data.get("хвост"))
    check("П2г: те же слова в журнале", words, s.last_data().get("хвост"))
    kept = [json.loads(p.read_text(encoding="utf-8"))["отчёт"].get("хвост")
            for p in (s.logs / "merge-queue" / "итоги").glob("*.json")]
    check("П2г: те же слова в итоге заявки", [words], kept)


def case_p3_no_reasonless_code3(tmp: Path) -> None:
    """У кода 3 не остаётся пустой причины: «выбор не получен» отличим от красных."""
    # Поломка: причина константой «красные» — проба ждёт именно «нет выбора». «Не развёрнута»
    # пробой не судится (нужен битый объект) — мутант «без причины у не развёрнута» зелёный.
    print("П3) выбор не получен — код 3 с причиной «нет выбора»")
    s = Stand(tmp / "П3")
    branch, wt = s.tree("p3")
    s.change(wt, "harness/config/mechanisms.yaml", "механизмы: [\n")   # select-checks падает
    code, data, out = s.queue(branch, "--json")
    check("П3: код 3, «выбор проверок не получен» в выводе", (3, True),
          (code, "выбор проверок не получен" in out))
    check("П3(Ф0): причина «нет выбора» в --json и журнале", ("нет выбора", "нет выбора"),
          (data.get("причина"), s.last_data().get("причина")))


def case_p4_single_as_today(tmp: Path) -> None:
    """Одиночная подача ведёт себя как сегодня: те же поля и значения, одна строка журнала."""
    # Поломка: лишняя строка журнала от подачи (вторая к строке слиятеля) — строк должно быть 1.
    print("П4) одиночная подача — как сегодня, пачка из одной")
    s = Stand(tmp / "П4")
    branch, wt = s.tree("p4")
    tip = s.change(wt, "a.txt", "a-p4\n")
    before = s.sha()
    code, data, _ = collect(spawn(s, branch, "--json"))
    old = {"код": 0, "итог": "слито", "ветка": branch, "sha_до": before, "sha_после": tip,
           "файлов": 1, "пакет_файлов": 0, "повторов": 0, "конфликт": [], "мешают": [],
           "ключи_машины": []}
    check("П4: код 0 и прежние поля с прежними значениями", old,
          {k: data.get(k) for k in old})
    check("П4: прежние ключи все на месте (новые только добавлены)", True,
          {"ожидание_с", "ворота_с", "выбор", "выбор_с", "дерево", "оставлено"} <= set(data))
    check("П4: пачка из одной, прогонов 1", ([branch], 1),
          ((data.get("пачка") or {}).get("ветки"), (data.get("пачка") or {}).get("прогонов")))
    check("П4: строк журнала по ветке ровно 1", 1, len(rows_of(s, branch)))
    branch2, wt2 = s.tree("p4b")
    s.change(wt2, "b.txt", "b-p4b\n")
    code2, _, out2 = s.queue(branch2)
    check("П4: без --json — строка «merge-queue: слито <ветка> <sha>..<sha>»", (0, True),
          (code2, any(l.startswith(f"merge-queue: слито {branch2} ") for l in out2.splitlines())))


def case_p5_atomic_and_broken(tmp: Path) -> None:
    """Недописанная заявка не читается, битая не валит пачку — иначе одна оборванная запись
    останавливает всю очередь."""
    # Поломка: слиятель читает все файлы заявки/ — пачка падает на мусоре или .tmp съеден.
    print("П5) .tmp-заявка не тронута, битая — в битые/, настоящая слита")
    s = Stand(tmp / "П5")
    branch, wt = s.tree("p5")
    s.change(wt, "a.txt", "a-p5\n")
    mq_dir(s, "заявки").mkdir(parents=True)
    half = '{"ветка": "worktree-agent-p'
    (mq_dir(s, "заявки") / ".tmp-123").write_text(half, encoding="utf-8")
    (mq_dir(s, "заявки") / "0-мусор.json").write_text("мусор{", encoding="utf-8")   # голова очереди
    code, _, _ = collect(spawn(s, branch, "--json"))
    check("П5: настоящая заявка — код 0", 0, code)
    check("П5: .tmp-123 не тронут", half,
          (mq_dir(s, "заявки") / ".tmp-123").read_text(encoding="utf-8")
          if (mq_dir(s, "заявки") / ".tmp-123").exists() else "нет файла")
    check("П5: битая — в битые/", ["0-мусор.json"], mq_names(s, "битые"))
    check("П5: строка mq.битая в журнале", True, any(r.get("event") == "mq.битая" for r in s.rows()))


def case_p6_queued_while_locked(tmp: Path) -> None:
    """Подача при занятом замке встаёт в очередь файлом с полной схемой и абсолютным деревом:
    слиятель с чужим cwd должен найти дерево сам."""
    # Поломка: подача ждёт flock без файла — проба смотрит каталог, пока замок держится.
    print("П6) подача при занятом замке — заявка с полной схемой §4.1")
    s = Stand(tmp / "П6")
    branch, wt = s.tree("p6")
    s.change(wt, "a.txt", "a-p6\n")
    with HeldLock(s):
        proc = spawn(s, branch, "--json")
        queued = wait_for(lambda: mq_names(s, "заявки"), QUEUED_WAIT)
        check("П6: заявка появилась, пока замок держится", True, queued)
        body = read_json(mq_dir(s, "заявки") / mq_names(s, "заявки")[0]) if queued else {}
    check("П6: ключи заявки — схема §4.1 + сирота", sorted(REQUEST_KEYS), sorted(body))
    check("П6: ветка, абсолютное дерево, pid подачи", (branch, str(wt), proc.pid),
          (body.get("ветка"), body.get("дерево"), body.get("pid")))
    check("П6: подано — RFC 3339 со смещением", True, bool(RFC3339.match(str(body.get("подано")))))
    check("П6: попыток 0, одна false, слиятель/orig_sha null, сирота 0", (0, False, None, None, 0),
          tuple(body.get(k, "нет") for k in ("попыток", "одна", "слиятель", "orig_sha", "сирота")))
    check("П6: после отпуска — код 0", 0, collect(proc)[0])


def case_p7_release_race(tmp: Path) -> None:
    """Заявка, пришедшая в окне «слиятель решил отпустить → отпустил», не висит до предела."""
    # Поломка: подача пробует flock один раз — висит до предела (30 с) и уходит с кодом 8.
    print("П7) гонка отпуска: вторая подача слита сразу после отпуска")
    s = Stand(tmp / "П7")
    fast_limit(s, "0.5", "0.025")                   # предел 33 с
    b1, w1 = s.tree("p7a")
    b2, w2 = s.tree("p7b")
    s.change(w1, "a.txt", "a-p7a\n")
    s.change(w2, "b.txt", "b-p7b\n")
    first = spawn(s, b1, "--json", MQ_TEST_PAUSE="перед_отпуском:3")
    marked = wait_for(pause_mark(s, "перед_отпуском").exists, MARK_WAIT, (first,))
    check("П7: слиятель встал в точке перед_отпуском", True, marked)
    second = spawn(s, b2, "--json")
    code1, _, _ = collect(first)
    released = time.monotonic()
    code2, _, _ = collect(second, timeout=90)
    check("П7: обе — код 0", (0, 0), (code1, code2))
    check("П7: вторая слита ≤ 10 с после отпуска (не ждала предел)", True,
          time.monotonic() - released <= 10)


def case_p8_batch_one_gate(tmp: Path) -> None:
    """Пришедшие, пока шли ворота, вливаются одной проверкой — главная экономия задачи."""
    # Поломка: ворота на каждую ветку — блоков 3, а не 2 (первая одна + пачка из двух).
    print("П8) пачка — одни ворота на всех пришедших во время прогона")
    s = Stand(tmp / "П8")
    names = [s.tree(x) for x in ("p8a", "p8b", "p8c")]
    for (branch, wt), rel in zip(names, ("a.txt", "b.txt", "c.txt")):
        s.change(wt, rel, f"{rel}-{branch}\n")
    first = spawn(s, names[0][0], "--json", MQ_STUB_SLEEP="4")
    in_gates = wait_for(lambda: s.gate_blocks(), MARK_WAIT, (first,))
    check("П8: первый слиятель в воротах", True, in_gates)
    rest = []
    queued = True
    for branch, _ in names[1:]:
        rest.append(spawn(s, branch, "--json"))
        want = len(rest)
        queued = queued and wait_for(lambda: len(mq_names(s, "заявки")) >= want, QUEUED_WAIT)
    check("П8: вторая и третья встали в заявки/ во время ворот первой", True, queued)
    results = [collect(first)] + [collect(p) for p in rest]
    check("П8: все — код 0", [0, 0, 0], [r[0] for r in results])
    check("П8: блоков ворот 2", 2, len(s.gate_blocks()))
    batches = [(r[1].get("пачка") or {}).get("ветки") for r in results[1:]]
    check("П8: у второй и третьей общая пачка [вторая, третья]",
          [[names[1][0], names[2][0]]] * 2, batches)


def case_p9_conflict_master(tmp: Path) -> None:
    """Ветка, не сложившаяся с master, выпадает с кодом 1; соседи по пачке едут."""
    # Поломка: выпавшая остаётся в кандидате — её файл в master или пачка целиком с кодом 1.
    print("П9) конфликт с master посреди пачки")
    s = Stand(tmp / "П9")
    trees = [s.tree(x) for x in ("p9a", "p9b", "p9c")]
    s.change(trees[0][1], "a.txt", "a-p9a\n")
    s.change(trees[1][1], "c.txt", "c-p9b\n")
    s.change(trees[2][1], "b.txt", "b-p9c\n")
    s.change(s.proj, "c.txt", "c-master\n")
    res = submit_batch(s, "П9", [b for b, _ in trees])
    check("П9: коды 0, 1, 0", [0, 1, 0], [res[b][0] for b, _ in trees])
    check("П9: конфликт_с master у средней", "master", res[trees[1][0]][1].get("конфликт_с"))
    check("П9: в master крайние, средней нет", ("a-p9a\n", "b-p9c\n", "c-master\n"),
          (s.read("a.txt"), s.read("b.txt"), s.read("c.txt")))
    check("П9: ворота один раз на пачку", 1, len(s.gate_blocks()))


def merger_first(s: Stand, label: str, first: str, others: list, first_cwd: Path | None = None) -> tuple:
    """Слиятель известен заранее: первая подача встаёт в точке перед_забором, остальные кладут
    заявки, пока она стоит. → (процесс первой, [(ветка, процесс)], заявки остальных)."""
    lead = spawn(s, first, "--json", cwd=first_cwd, MQ_TEST_PAUSE="перед_забором:4")
    marked = wait_for(pause_mark(s, "перед_забором").exists, MARK_WAIT, (lead,))
    check(f"{label}: первая — слиятель, встала перед забором", True, marked)
    procs, bodies = [], []
    for item in others:
        branch, args, cwd = item if isinstance(item, tuple) else (item, (item,), None)
        procs.append((branch, spawn(s, *args, "--json", cwd=cwd)))
        want = len(procs) + 1
        ok = wait_for(lambda: len(mq_names(s, "заявки")) >= want, QUEUED_WAIT)
        names = mq_names(s, "заявки")
        bodies.append(read_json(mq_dir(s, "заявки") / names[-1]) if ok and names else {})
    return lead, procs, bodies


def case_p9b_conflict_neighbour(tmp: Path) -> None:
    """Конфликт с соседом по пачке называет соседа, а текст конфликта доходит до своей подачи."""
    # Поломка: конфликт_с всегда «master»; глобальный say — имя файла у слиятеля, не у подачи.
    print("П9б) конфликт с соседом по пачке — имя соседа и файл у своей подачи")
    # Соседи с общим файлом в одну пачку не идут (П3); общей остаётся карта — её пачка не делит,
    # а rebase не сводит.
    s = Stand(tmp / "П9б")
    b1, w1 = s.tree("p9first")
    b2, w2 = s.tree("p9second")
    s.change(w1, "dev-map.yaml", MAP_TEXT.replace("plan", "test", 1))
    s.change(w2, "dev-map.yaml", MAP_TEXT.replace("plan", "wip", 1))
    lead, procs, _ = merger_first(s, "П9б", b1, [b2])
    code1, _, _ = collect(lead)
    code2, data2, err2 = collect(procs[0][1])
    check("П9б: первая 0, вторая 1", (0, 1), (code1, code2))
    check("П9б: конфликт_с — имя первой", b1, data2.get("конфликт_с"))
    check("П9б: имя файла в stderr подачи второй", True, "dev-map.yaml" in err2)


def red_selection(s: Stand, where: Path) -> str:
    """Коммит, красный на ступени выбора: виновную такого круга ищет деление с полными воротами.
    GATE_RED красен уже на pre-commit — там деление дешёвое, и хвост в очередь не уходит."""
    return s.change(where, "scripts/probe_other.py", "raise SystemExit(1)\n")


def case_p10_bisect_last(tmp: Path) -> None:
    """Красная пачка: убирать последнюю, пока не зелено, — виновна найденная, не первая."""
    # Поломка: бисекция убирает первую — влиты 2–3, а красная 3 слилась бы.
    print("П10) бисекция находит последнюю")
    s = Stand(tmp / "П10")
    trees = [s.tree(x) for x in ("p10a", "p10b", "p10c")]
    s.change(trees[0][1], "a.txt", "a-p10\n")
    s.change(trees[1][1], "b.txt", "b-p10\n")
    red_selection(s, trees[2][1])
    res = submit_batch(s, "П10", [b for b, _ in trees])
    check("П10: коды 0, 0, 3", [0, 0, 3], [res[b][0] for b, _ in trees])
    check("П10: пачка.прогонов == 2 у виновной", 2,
          (res[trees[2][0]][1].get("пачка") or {}).get("прогонов"))
    check("П10: блоков ворот 2, красной в master нет", (2, False),
          (len(s.gate_blocks()), "SystemExit" in s.read("scripts/probe_other.py")))


def case_gates_judge_batch_base(tmp: Path) -> None:
    """Ворота пачки судят её против base, от которого собрана цепочка, а не против master,
    ушедшего вперёд за время ворот."""
    # Поломка: временное дерево ворот стоит на текущем master — карточка, записанная в master
    # во время ворот, выглядит «потерянной» пачкой (29.11 13:57 и 15:03: «карта_теряет_задачи»
    # на hr.evo-sample-35-…, hr.fix-server-…, очередь не слила ничего 3 ч).
    print("ббп) master получил карточку во время ворот пачки — префикс не краснеет пропажей")
    s = Stand(tmp / "ббп")
    gate = lay_keeps_tasks_gate(s)
    s.write(s.proj, "scripts/pre-commit-gate.sh", STUB_GATE.replace(
        'if [ -n "${MQ_STUB_SLEEP:-}" ]',
        'git diff --cached --name-only | python3 scripts/check-map-keeps-tasks.py || exit 1\n'
        'if [ -n "${MQ_STUB_SLEEP:-}" ]', 1))
    s.write(s.proj, "dev-map.yaml", MAP_TEXT)
    git(s.proj, "add", "--", *gate, "scripts/pre-commit-gate.sh", "dev-map.yaml")
    git(s.proj, "commit", "-qm", "карта и гейт пропажи задач")
    trees = [s.tree(x) for x in ("bbpa", "bbpb")]
    s.change(trees[0][1], "a.txt", "a-bbp\n")
    s.change(trees[1][1], "GATE_RED", "красная\n")
    res = submit_batch(s, "ббп", [b for b, _ in trees],
                       MQ_STUB_MOVE_ONCE=f"{s.proj}:dev-map.yaml", MQ_STUB_MOVE_TEXT="  - id: t9")
    check("ббп: коды 0 и 3", [0, 3], [res[b][0] for b, _ in trees])
    check("ббп: пропажа t9 не названа", False,
          any("ИСЧЕЗЛИ БЕССЛЕДНО" in r[2] for r in res.values()))
    check("ббп: в master правка первой и карточка t9", ("a-bbp\n", True),
          (s.read("a.txt"), "t9" in map_ids(git(s.proj, "show", "master:dev-map.yaml"))))


def case_p12_tail_back(tmp: Path) -> None:
    """Хвост за виновной не осуждается: назад в очередь ровно своими коммитами (П12), числа
    прогонов — по строке на прогон (П14б), невлитые ветки не тронуты цепочкой (П15)."""
    # Поломка П12: хвост осуждён вместе с красной — ждём 0 у 3 и 4.
    # Поломка П14б: одна строка с ворота_с на пачку — 1 ≠ 3, commit-friction завысил бы хук.
    # Поломка П15: цепочка в деревьях помощников — sha ветки 3/4 ≠ orig, в ней коммит ветки 2.
    print("П12/П14б/П15) пачка из четырёх, красная вторая")
    s = Stand(tmp / "П12")
    trees = [s.tree(x) for x in ("p12a", "p12b", "p12c", "p12d")]
    tips = [s.change(trees[0][1], "a.txt", "a-p12\n"), red_selection(s, trees[1][1]),
            s.change(trees[2][1], "b.txt", "b-p12\n"), s.change(trees[3][1], "c.txt", "c-p12\n")]
    mark = pause_mark(s, "перед_забором")
    procs = []
    queued = True
    with HeldLock(s):
        for branch, _ in trees:
            procs.append((branch, spawn(s, branch, "--json", MQ_TEST_PAUSE="перед_забором:3")))
            want = len(procs)
            queued = queued and wait_for(lambda: len(mq_names(s, "заявки")) >= want, QUEUED_WAIT)
        check("П12: четыре заявки легли, пока замок у пробы", True, queued)
    alive = tuple(p for _, p in procs)
    first_pause = wait_for(mark.exists, MARK_WAIT, alive)
    if first_pause:
        mark.unlink()
    second_pause = first_pause and wait_for(mark.exists, MARK_WAIT, alive)
    check("П15: слиятель встал перед забором второй пачки", True, second_pause)
    if second_pause:
        check("П15: на метке ветки 3 и 4 — на своём orig_sha", tips[2:],
              [s.sha(trees[2][0]), s.sha(trees[3][0])])
        check("П15: в ветках 3 и 4 нет коммита ветки 2", [False, False],
              [subprocess.run(["git", "-C", str(s.proj), "merge-base", "--is-ancestor", tips[1],
                               trees[k][0]], capture_output=True).returncode == 0 for k in (2, 3)])
    res = {branch: collect(proc) for branch, proc in procs}
    check("П12: коды 0, 3, 0, 0", [0, 3, 0, 0], [res[b][0] for b, _ in trees])
    check("П12: возврат 3 и 4 — строки mq.возврат", [1, 1],
          [len(rows_of(s, trees[k][0], "mq.возврат")) for k in (2, 3)])
    check("П12: блоков 4 (бисекция 4 → 2 → 1 + 1 хвост)", 4, len(s.gate_blocks()))
    guilty = rows_of(s, trees[1][0])
    batch_id = ((guilty[-1].get("data") or {}).get("пачка") or {}).get("id") if guilty else None
    # Маскировщик журнала скрывал «<ns>-<pid>.json» при семизначном pid — все пачки сливались в одну.
    check("П14б: id пачки в журнале не скрыт маскировщиком", True,
          bool(batch_id) and "СКРЫТО" not in str(batch_id))
    # Строки mq.префикс несут «пачка» строкой-id, а не словарём итога ветки — их здесь не считаем.
    numbered = [(r.get("data") or {}).get("ветка") for r in s.rows()
                if isinstance((r.get("data") or {}).get("пачка"), dict)
                and r["data"]["пачка"].get("id") == batch_id
                and isinstance((r.get("data") or {}).get("ворота_с"), (int, float))]
    check("П14б: строк первой пачки с числом в ворота_с — 3, у последних веток прогонов 4, 2, 1",
          sorted(trees[k][0] for k in (0, 1, 3)), sorted(numbered) if batch_id else ["нет пачки"])


def case_p36_red_first_bisect_halves(tmp: Path) -> None:
    """Красная первая из четырёх: виновную ищет деление префикса пополам, а не снятие по одной
    с хвоста. 28–29.11 краснела 35 из 87 веток с воротами: при «убрать последнюю» пачка из 4
    дала бы 217 прогонов против 87 одиночками — поэтому пачку и держали в 1."""
    # Поломка: «убрать последнюю» — префиксы 4, 3, 2, 1 красные + хвост 2–4 отдельно = 5 блоков.
    print("П36) пачка из четырёх, красная первая — бисекция пополам")
    s = Stand(tmp / "П36")
    set_conf(s, MERGE_QUEUE_BATCH_MAX="4")
    trees = [s.tree(x) for x in ("p36a", "p36b", "p36c", "p36d")]
    red_selection(s, trees[0][1])
    for (_, wt), rel in zip(trees[1:], ("a.txt", "b.txt", "c.txt")):
        s.change(wt, rel, f"{rel}-p36\n")
    res = submit_batch(s, "П36", [b for b, _ in trees])
    check("П36: коды 3, 0, 0, 0", [3, 0, 0, 0], [res[b][0] for b, _ in trees])
    check("П36: блоков ворот не больше 5 (4 → 2 → 1 пополам + хвост), красной в master нет",
          (True, False), (len(s.gate_blocks()) <= 5, "SystemExit" in s.read("scripts/probe_other.py")))


def lock_free(s: Stand) -> bool:
    with open(s.logs / "merge-queue.lock", "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
    return True


def case_release_yield(tmp: Path) -> None:
    """Выпуск ждёт замок (30.11: поезд отказал «очередь занята дольше 1800 с» — пачка с красной
    веткой делила себя 1–2 ч): очередь доводит текущий прогон ворот и уступает, не начиная
    следующий; знак с мёртвым pid не держит очередь."""
    # Поломка: знак не читается — деление идёт вторым прогоном, заявки взяты, замок занят.
    print("Выпуск ждёт) очередь уступает замок после текущего прогона ворот")
    s = Stand(tmp / "выпуск")
    trees = [s.tree(x) for x in ("ry1", "ry2", "ry3")]
    s.change(trees[0][1], "a.txt", "a-ry\n")
    s.change(trees[1][1], "b.txt", "b-ry\n")
    s.change(trees[2][1], "GATE_RED", "красная\n")
    release = subprocess.Popen(["sleep", "300"])
    procs = []
    try:
        with HeldLock(s, pulse=True) as held:
            for branch, _ in trees:
                procs.append(spawn(s, branch, "--json", MQ_STUB_RELEASE_PID=str(release.pid)))
                want = len(procs)
                wait_for(lambda: held.beat() or len(mq_names(s, "заявки")) >= want, QUEUED_WAIT)
        yielded = wait_for(lambda: len(mq_names(s, "заявки")) == 3 and bool(s.gate_blocks())
                           and lock_free(s), 120, tuple(procs))
        check("Выпуск ждёт: один прогон ворот, три заявки вернулись, замок свободен",
              (True, 1, [], True), (yielded, len(s.gate_blocks()), mq_names(s, "взяты"), lock_free(s)))
    finally:
        release.kill()
        release.wait()
    codes = [collect(p)[0] for p in procs]
    check("Выпуск ждёт: знак с мёртвым pid — очередь довела пачку: 0, 0, 3", [0, 0, 3], codes)


YIELD_LIMIT_SECONDS = 10   # от знака до свободного замка; стенд держит выбор 60 с
YIELD_STAGE_SECONDS = "60"


def release_yield_in_selection(tmp: Path, label: str, stage_line: str, **stub: str) -> None:
    """Знак «выпуск ждёт» кладётся, когда пачка уже в выборе (stage_line в журнале заглушки
    gates.sh/пула): замок очереди свободен за секунды, master не сдвинут, заявка в заявки/;
    знак снят — та же ветка влита."""
    s = Stand(tmp / label)
    branch, wt = s.tree(label)
    tip = s.change(wt, "scripts/node_lib.py", f"def verdict():\n    return 0  # {label}\n")
    master = s.sha()
    release = subprocess.Popen(["sleep", "300"])
    proc = spawn(s, branch, "--json", **stub)
    try:
        staged = wait_for(lambda: any(line.startswith(stage_line) for line in s.gates_sh_log()),
                          60, (proc,))
        check(f"{label}: пачка дошла до выбора ({stage_line}…)", True, staged)
        mq_dir(s).mkdir(parents=True, exist_ok=True)
        (mq_dir(s) / "выпуск-ждёт").write_text(f"{release.pid} {int(time.time())}\n", encoding="utf-8")
        signed = time.monotonic()
        freed = wait_for(lambda: lock_free(s), YIELD_LIMIT_SECONDS * 2, (proc,))
        spent = time.monotonic() - signed
        check(f"{label}: замок очереди свободен не позже {YIELD_LIMIT_SECONDS} с от знака",
              (True, True), (freed, spent <= YIELD_LIMIT_SECONDS))
        check(f"{label}: пока знак жив — master на месте, заявка вернулась в заявки/",
              (master, 1), (s.sha(), len(mq_names(s, "заявки"))))
        sleeper = s.logs / "stub-gates-sleep.pid"
        if sleeper.exists():
            check(f"{label}: прерванный выбор погашен группой", False,
                  alive(int(sleeper.read_text().strip())))
    finally:
        release.kill()
        release.wait()
    code, _, _ = collect(proc)
    check(f"{label}: знак снят — ветка влита (код 0)", (0, tip), (code, s.sha()))


def case_release_yield_slot_wait(tmp: Path) -> None:
    # Поломка: знак читается только между прогонами ворот — пачка, ждущая место пула для
    # выбора, держит замок всё ожидание, поезд ждёт её (01.12: 12–40 мин на поезд).
    print("Выпуск ждёт, место) пачка ждёт место выбора — замок отдан сразу")
    release_yield_in_selection(tmp, "ryw", "место: жду", MQ_STUB_SLOT_WAIT=YIELD_STAGE_SECONDS)


def case_release_yield_in_selection(tmp: Path) -> None:
    # Поломка: начатый выбор доводится при знаке — поезд ждёт выбор пачки целиком
    # (выбор_с до 1584 с 01.12); прерванный выбор не погашен группой — сирота держит пул.
    print("Выпуск ждёт, выбор) пачка в выборе — выбор прерван, замок отдан сразу")
    release_yield_in_selection(tmp, "rys", "только=", MQ_STUB_GATES_SLEEP=YIELD_STAGE_SECONDS)


def case_p38_red_found_map_retry(tmp: Path) -> None:
    """Виновная найдена, ff отказан сдвигом master картой: повтор судит только зелёный префикс,
    и сдвиг картой проходит без ворот. 30.11 03:37–06:4x каждый отказ ff после деления запускал
    полный круг по всей пачке (34–50 мин), три круга сгорели."""
    # Поломка: на повторе last = None — вся пачка заново: 2 прогона деления + 2 повтора = 4.
    print("П38) красная последняя из трёх, master сдвинут картой — повтор только зелёных")
    s = Stand(tmp / "П38")
    s.change(s.proj, "dev-map.yaml", MAP_TEXT, "карта")
    trees = [s.tree(x) for x in ("p38a", "p38b", "p38c")]
    s.change(trees[0][1], "a.txt", "a-p38\n")
    s.change(trees[1][1], "b.txt", "b-p38\n")
    red_selection(s, trees[2][1])
    res = submit_batch(s, "П38", [b for b, _ in trees], MQ_STUB_MOVE_ONCE=f"{s.proj}:dev-map.yaml")
    check("П38: коды 0, 0, 3", [0, 0, 3], [res[b][0] for b, _ in trees])
    check("П38: прогонов ворот 2 (деление 3 → 2, повтор картой без ворот)", 2, len(s.gate_blocks()))
    check("П38: у зелёных повторов_без_ворот 1", [1, 1],
          [res[trees[k][0]][1].get("повторов_без_ворот") for k in (0, 1)])
    check("П38: в master правки зелёных, красной нет", ("a-p38\n", "b-p38\n", False),
          (s.read("a.txt"), s.read("b.txt"), "SystemExit" in s.read("scripts/probe_other.py")))

def case_p39_notes_shift_no_gates(tmp: Path) -> None:
    """Сдвиг master записями писателей в память/ (отметки, ORDERS) — повтор без ворот, как
    картой: ворота их не судят, а круг стоит 25–50 мин (владелец 30.11). Память, которую
    правит и ветка, — уже не чужая запись: ворота повторяются."""
    # Поломка: «только картой» без память/ — 2 прогона; без сверки с файлами ветки — 1 у второго.
    print("П39) master сдвинут записью в память/ — ворота не повторяются")
    s = Stand(tmp / "П39")
    s.change(s.proj, TRAIN_REL, SHIFT_DATA)
    notes = "".join(f"строка {k}\n" for k in range(10))
    s.change(s.proj, "память/x.md", notes, "память")
    branch, wt = s.tree("p39a")
    s.change(wt, "a.txt", "a-p39\n")
    code, data, _ = s.queue(branch, "--json", MQ_STUB_MOVE_ONCE=f"{s.proj}:память/x.md")
    check("П39: код 0, прогонов ворот 1, повторов_без_ворот 1", (0, 1, 1),
          (code, len(s.gate_blocks()), data.get("повторов_без_ворот")))
    s = Stand(tmp / "П39б")
    s.change(s.proj, TRAIN_REL, SHIFT_DATA)
    s.change(s.proj, "память/x.md", notes, "память")
    branch, wt = s.tree("p39b")
    s.change(wt, "память/x.md", "ветка\n" + notes)
    code, data, _ = s.queue(branch, "--json", MQ_STUB_MOVE_ONCE=f"{s.proj}:память/x.md")
    check("П39б: память ветки задета сдвигом — код 0, прогонов ворот 2, повторов_без_ворот 0",
          (0, 2, 0), (code, len(s.gate_blocks()), data.get("повторов_без_ворот")))


TRAIN_REL = "harness/config/release-train.yaml"
SHIFT_DATA = "данные_смены:\n  - память/*\n  - STATE.md\n  - docs/handover/*\n"


def stub_marks(s: Stand) -> list:
    """Метки пачки, какими их видел каждый прогон заглушки ворот."""
    path = s.logs / "stub-marks.log"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return [json.loads(line) for line in lines if line.strip()]


def case_p39c_shift_data_no_gates(tmp: Path) -> None:
    """Сдвиг master данными смены (`данные_смены:` в release-train.yaml: память, STATE.md,
    передача) — повтор без ворот; причина каждого круга — в метке пачки «причина_раунда»."""
    # Поломка: класс писателей — только префикс память/ (STATE.md и передача гонят второй прогон);
    # причина круга не пишется в метку.
    print("П39в) master сдвинут данными смены — ворота не повторяются, причина круга в метке")
    for rel in ("память/.tasks-triaged", "STATE.md", "docs/handover/SESSION-HANDOFF.md"):
        s = Stand(tmp / f"П39в-{Path(rel).name}")
        s.change(s.proj, TRAIN_REL, SHIFT_DATA)
        s.change(s.proj, rel, "запись\n", "данные смены")
        branch, wt = s.tree("p39c")
        s.change(wt, "a.txt", "a-p39c\n")
        code, data, _ = s.queue(branch, "--json", MQ_STUB_MOVE_ONCE=f"{s.proj}:{rel}")
        check(f"П39в: {rel} — код 0, прогонов ворот 1, повторов_без_ворот 1", (0, 1, 1),
              (code, len(s.gate_blocks()), data.get("повторов_без_ворот")))
    s = Stand(tmp / "П39в-код")
    s.change(s.proj, TRAIN_REL, SHIFT_DATA)
    branch, wt = s.tree("p39c2")
    s.change(wt, "a.txt", "a-p39c\n")
    code, _, _ = s.queue(branch, "--json", MQ_STUB_MOVE_ONCE=f"{s.proj}:b.txt")
    check("П39в: сдвиг кодом — два прогона, причины кругов в метке",
          (0, ["первый круг", "сдвиг master задел правила выбора: полный круг"]),
          (code, [m.get("причина_раунда") for m in stub_marks(s)]))


def batch_size_state(s: Stand) -> int | None:
    path = s.logs / "merge-queue" / "размер-пачки.json"
    return json.loads(path.read_text(encoding="utf-8")).get("размер") if path.exists() else None


def put_batch_size(s: Stand, size: int) -> None:
    (s.logs / "merge-queue").mkdir(parents=True, exist_ok=True)
    (s.logs / "merge-queue" / "размер-пачки.json").write_text(json.dumps({"размер": size}),
                                                             encoding="utf-8")


def case_p37_adaptive_batch_size(tmp: Path) -> None:
    """Размер пачки по обстановке (владелец 29.11): зелёная пачка — следующая на 2 больше,
    красная — вдвое меньше; сверху — ждущие заявки и потолок MERGE_QUEUE_BATCH_MAX. Размер —
    файл состояния очереди: следующий слиятель (другой процесс) берёт его, а не ключ."""
    # Поломка: рост на 1 — 3 → 4 → 5, пачки 3 и 2 не сходятся; красная −1 вместо вдвое — 6;
    # без потолка — 5 при потолке 4; размер не читается из файла — пачка из 5 одним блоком.
    print("П37) размер пачки: +2 за зелёную, вдвое за красную, потолок, файл состояния")
    s = Stand(tmp / "П37")
    set_conf(s, MERGE_QUEUE_BATCH_MAX="12", MERGE_QUEUE_BATCH_MIN="1")
    put_batch_size(s, 3)
    trees = [s.tree(f"p37{x}") for x in "abcde"]
    for (_, wt), name in zip(trees, "abcef"):
        s.change(wt, f"{name}.txt", f"{name}-p37\n")
    res = submit_batch(s, "П37", [b for b, _ in trees])
    packs = []
    for branch, _ in trees:
        names = (res[branch][1].get("пачка") or {}).get("ветки") or []
        if names not in packs:
            packs.append(names)
    check("П37: коды 0 ×5", [0] * 5, [res[b][0] for b, _ in trees])
    check("П37: пачки 3 и 2 (размер 3, затем 5 при двух ждущих)", [3, 2], [len(p) for p in packs])
    check("П37: после двух зелёных размер 3 → 5 → 7", 7, batch_size_state(s))
    put_batch_size(s, 7)  # каждая ступень — от своего размера: поломка роста не прячет деление
    branch, wt = s.tree("p37r")
    s.change(wt, "GATE_RED", "красная\n")
    code = submit_batch(s, "П37 красная", [branch])[branch][0]
    check("П37: красная пачка — код 3, размер 7 → 3", (3, 3), (code, batch_size_state(s)))
    set_conf(s, MERGE_QUEUE_BATCH_MAX="4")
    put_batch_size(s, 3)
    branch, wt = s.tree("p37g")
    s.change(wt, "g.txt", "g-p37\n")
    code = submit_batch(s, "П37 потолок", [branch])[branch][0]
    check("П37: зелёная при потолке 4 — размер 3 → 4, не 5", (0, 4), (code, batch_size_state(s)))
    # Ключ снижен ниже записанного размера: пачку режет потолок, а не файл состояния.
    set_conf(s, MERGE_QUEUE_BATCH_MAX="2")
    put_batch_size(s, 9)
    low = [s.tree(f"p37l{x}") for x in "abc"]
    for (_, wt), name in zip(low, "hij"):
        s.change(wt, f"{name}.txt", f"{name}-p37\n")
    res = submit_batch(s, "П37 снижен", [b for b, _ in low])
    sizes = {len((res[b][1].get("пачка") or {}).get("ветки") or []) for b, _ in low}
    check("П37: потолок 2 при размере 9 в файле — пачки не больше 2", 2, max(sizes))


def case_p37c_batch_floor(tmp: Path) -> None:
    """Размер не падает ниже MERGE_QUEUE_BATCH_MIN: на размере 1 каждый прогон ворот берёт
    одну ветку при полной очереди."""
    # Поломка: предел только при записи — прежний файл с 1 даёт пачку из одной; предел выше
    # потолка — потолок 2 не держит.
    print("П37в) нижний предел размера: умолчание 4, ключ, не выше потолка")
    s = Stand(tmp / "П37в")
    set_conf(s, MERGE_QUEUE_BATCH_MAX="12")
    put_batch_size(s, 1)
    trees = [s.tree(f"p37v{x}") for x in "abcd"]
    for (_, wt), name in zip(trees, ("a.txt", "b.txt", "c.txt", "d.txt")):
        s.change(wt, name, f"{name}-p37v\n")
    res = submit_batch(s, "П37в", [b for b, _ in trees])
    first = (res[trees[0][0]][1].get("пачка") or {}).get("ветки") or []
    check("П37в: в файле размер 1 — взята пачка из 4", 4, len(first))
    put_batch_size(s, 4)
    branch, wt = s.tree("p37vr")
    s.change(wt, "GATE_RED", "красная\n")
    code = submit_batch(s, "П37в красная", [branch])[branch][0]
    check("П37в: красная пачка — код 3, размер 4, не 2", (3, 4), (code, batch_size_state(s)))
    mq = load_queue("merge_queue_floor")
    red = types.SimpleNamespace(guilty=("e",), green=[], rest=[])
    sizes = {}
    for floor, ceiling in ((None, 12), (6, 12), (4, 2)):
        ctx = types.SimpleNamespace(queue_dir=s.logs / "merge-queue", batch_max=ceiling,
                                    batch_min=mq.batch_floor({"MERGE_QUEUE_BATCH_MIN": floor}, ceiling))
        put_batch_size(s, 1)
        sizes[floor, ceiling] = (mq.batch_size(ctx), mq.next_batch_size(8, red, None, ctx.batch_min, ceiling))
    check("П37в: умолчание 4, ключ 6, предел 4 при потолке 2 — 2",
          {(None, 12): (4, 4), (6, 12): (6, 6), (4, 2): (2, 2)}, sizes)


def case_p37b_size_kept_without_branch_fault(tmp: Path) -> None:
    """Размер режется только виной ветки (замер 24 ч к 11.12: размер сидел на 3, 16 из 39 пачек
    многораундовые). Красное только master'а — не вина: пачка слита и растёт, как зелёная. Отказ
    не ворот (код 7) — размер прежний. Вина ветки — пополам, зелёная — +2 — судит П37."""
    # Поломка: красная по master режет 6 → 3; отказ кодом 7 (пачка без суда) растит 6 → 8;
    # «прежний» спутан с потолком или единицей — не 6.
    print("П37б) красное только master'а и код 7 — размер не режется")
    s = Stand(tmp / "П37б")
    set_conf(s, MERGE_QUEUE_BATCH_MAX="12")
    master_change(s, "scripts/node_lib.py", RED_NODE, "master красный")
    put_batch_size(s, 6)
    branch, wt = s.tree("p37bheld")
    s.change(wt, "scripts/node_lib.py", "# правка ветки\n" + RED_NODE)
    code, data, _ = s.queue(branch, "--json")
    check("П37б: красна только по master — код 0, красны_на_master [проба-узла], размер 8",
          (0, ["проба-узла"], 8), (code, data.get("красны_на_master"), batch_size_state(s)))
    put_batch_size(s, 6)
    branch, wt = s.tree("p37bpkg")
    s.change(wt, "scripts/tool2.py", "вершина\n")
    s.write(s.pkg, "harness/scripts/tool2.py", "третье\n")
    code, _, _ = s.queue(branch)
    check("П37б: пакет разошёлся — код 7, размер 6", (7, 6), (code, batch_size_state(s)))


def case_p13_orphan_live_pid(tmp: Path) -> None:
    """Всё во взяты/ при взятии замка — сироты убитого слиятеля, даже если pid жив (pid
    переиспользуется): иначе заявка висит вечно."""
    # Поломка: проверка os.kill(pid, 0) — сирота с живым pid не возвращается и не сливается.
    print("П13) сирота с живым pid возвращена и слита")
    s = Stand(tmp / "П13")
    bx, wx = s.tree("p13x")
    tip = s.change(wx, "a.txt", "a-p13x\n")
    by, wy = s.tree("p13y")
    s.change(wy, "b.txt", "b-p13y\n")
    sleeper = subprocess.Popen(["sleep", "300"])
    try:
        write_request(s, "взяты", bx, wx, pid=sleeper.pid, слиятель=sleeper.pid, orig_sha=tip)
        code, _, _ = collect(spawn(s, by, "--json"))
    finally:
        kill_hard(sleeper)
    check("П13: новая подача — код 0", 0, code)
    check("П13: сирота — итог 0 в итоги/, её правка в master", (0, "a-p13x\n"),
          ((results_by_branch(s).get(bx) or {}).get("код"), s.read("a.txt")))
    check("П13: взяты/ пуст", [], mq_names(s, "взяты"))


def case_duty_serves_orphans(tmp: Path) -> None:
    """Дежурный по расписанию (`--дослужить`): заявки без живых подач — сирота во взяты/ и
    заявка в заявки/ — сливает он сам; замок занят — уходит, ничего не тронув; пусто — молчит.
    Иначе заявки сессии, упёршейся в лимит, лежат до чьей-то новой подачи."""
    # Поломка: ключа нет или дежурный не сливает, когда замок свободен — (а) краснеет; берёт
    # замок с ожиданием или трогает очередь при занятом — (б); пишет при пустой очереди — (в).
    print("ПД) дежурный дослуживает сирот очереди слияния")
    s = Stand(tmp / "ПД")
    bx, wx = s.tree("pdx")
    tip = s.change(wx, "a.txt", "a-pdx\n")
    by, wy = s.tree("pdy")
    s.change(wy, "b.txt", "b-pdy\n")
    beats = s.base / "метки"
    beats.mkdir()
    write_request(s, "взяты", bx, wx, слиятель=999999, orig_sha=tip)
    write_request(s, "заявки", by, wy)
    with HeldLock(s):
        # Короткий предел: дежурный, ждущий замок, висел бы до предела очереди — здесь «висит».
        code, _, _ = collect(spawn(s, "--дослужить", HEARTBEAT_DIR=str(beats)), timeout=30)
        check("ПД(б): замок занят — код 0, очередь не тронута, итогов нет",
              (0, 1, 1, [], "a0\n"), (code, len(mq_names(s, "взяты")), len(mq_names(s, "заявки")),
                                     mq_names(s, "итоги"), s.read("a.txt")))
    code, _, out = s.queue("--дослужить", HEARTBEAT_DIR=str(beats))
    check("ПД(а): замок свободен — код 0, обе заявки слиты с итогом 0",
          (0, 0, 0, "a-pdx\n", "b-pdy\n"),
          (code, (results_by_branch(s).get(bx) or {}).get("код"),
           (results_by_branch(s).get(by) or {}).get("код"), s.read("a.txt"), s.read("b.txt")))
    check("ПД(а): заявки/ и взяты/ пусты, метка жизни дежурного поставлена",
          ([], [], True), (mq_names(s, "заявки"), mq_names(s, "взяты"),
                           (beats / "merge-queue").is_file()))
    rows, pulse = len(s.rows()), (mq_dir(s) / "пульс").stat().st_mtime_ns
    code, _, out = s.queue("--дослужить", HEARTBEAT_DIR=str(beats))
    check("ПД(в): пусто — код 0, вывода нет, журнал очереди и пульс не тронуты",
          (0, "", rows, pulse), (code, out, len(s.rows()), (mq_dir(s) / "пульс").stat().st_mtime_ns))


def case_duty_release_yield(tmp: Path) -> None:
    """Дежурный уступает выпуску: при живом знаке «выпуск ждёт» новую пачку не берёт и отпускает
    замок. 05.12 23:00–06.12 02:10 дежурный pid 9350 брал пачку, ворота уступали знаку, заявки
    возвращались — и он брал их снова: 47 mq.возврат без ворот, поезд отказал по пределу 1800 с."""
    # Поломка: merge_released не смотрит знак — дежурный крутит пачку «взял → вернул» без конца
    # и не выходит (висит), замок занят; при выходе с пачкой — есть mq.возврат.
    print("ПД-выпуск) дежурный при знаке «выпуск ждёт» не берёт пачку и отдаёт замок")
    s = Stand(tmp / "ПДв")
    branches = []
    for label in ("pdrx", "pdry"):
        branch, wt = s.tree(label)
        s.change(wt, f"{label}.txt", f"{label}\n")
        write_request(s, "заявки", branch, wt)
        branches.append(branch)
    release = subprocess.Popen(["sleep", "300"])
    try:
        (mq_dir(s) / "выпуск-ждёт").write_text(f"{release.pid} {int(time.time())}\n", encoding="utf-8")
        code, _, _ = collect(spawn(s, "--дослужить"), timeout=30)
        returns = sum(len(rows_of(s, b, "mq.возврат")) for b in branches)
        check("ПД-выпуск: код 0, замок свободен, заявки на месте, ворот и возвратов нет",
              (0, True, 2, [], 0, 0),
              (code, lock_free(s), len(mq_names(s, "заявки")), mq_names(s, "взяты"),
               len(s.gate_blocks()), returns))
    finally:
        release.kill()
        release.wait()


STUB_ALERT = """import json, os, sys
with open(os.path.join(os.environ["LOG_DIR"], "alert-calls.jsonl"), "a", encoding="utf-8") as out:
    out.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\\n")
"""
# Заглушка двери канала: стенд НИКОГДА не зовёт живой tg_send.sh — merge-queue.py ищет дверь
# в PROJECT_DIR стенда, а там лежит только эта запись довода в журнал.
STUB_TG = """#!/usr/bin/env bash
printf '%s\\0' "$1" >> "$LOG_DIR/tg-calls.log"
"""


# Писатель тревог, вставший за замком тревог (16.12: держатель 63 мин): пишет pid и спит.
STUB_ALERT_STUCK = """import os, sys, time
with open(os.path.join(os.environ["LOG_DIR"], "alert-stuck.pid"), "a", encoding="utf-8") as out:
    out.write(f"{os.getpid()}\\n")
time.sleep(float(os.environ.get("STUB_ALERT_SLEEP", "120")))
"""


def case_duty_alert_stuck(tmp: Path) -> None:
    """Дежурный не ждёт alert-task.py без предела и не плодится. 16.12 18:07–19:10 зов тревоги
    встал за замком тревоги-ждут.lock; ~97 дежурных `--дослужить` (cron раз в 10 мин, старейший
    14 ч) ждали своих alert-task — нагрузка 16 на 8 ядрах, очередь 3 ч без движения."""
    # Поломка: subprocess.run без предела — (а) «висит»; предел обрывает зов (kill) — (а) зов
    # мёртв; второй дежурный не смотрит замок дежурного — (б) ждёт или идёт вторым.
    print("ПТ) дежурный: тревога с пределом, второй дежурный выходит сразу")
    s = Stand(tmp / "ПТ")
    Stand.write(s.proj, "scripts/alert-task.py", STUB_ALERT_STUCK)
    marks = mq_dir(s) / "тревоги"
    marks.mkdir(parents=True, exist_ok=True)
    (marks / "merge-queue_crash_x.json").write_text(json.dumps(
        {"ключ": "merge-queue:crash:x", "заголовок": "Очередь слияния: слиятель падает",
         "текст": "конфликт"}, ensure_ascii=False), encoding="utf-8")
    with s.conf.open("a", encoding="utf-8") as conf:
        conf.write('MERGE_QUEUE_ALERT_WAIT_SEC="2"\n')
    first = spawn(s, "--дослужить")
    pids = s.logs / "alert-stuck.pid"
    deadline = time.monotonic() + 30
    while not pids.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    started = time.monotonic()
    code, _, _ = collect(spawn(s, "--дослужить"), timeout=10)
    second = time.monotonic() - started
    check("ПТ(б): второй дежурный при живом первом — код 0 за 5 с, зова тревоги не делал",
          (0, True, 1), (code, second < 5, len(pids.read_text(encoding="utf-8").split())
                         if pids.exists() else 0))
    code, _, _ = collect(first, timeout=30)
    alive, called = [], pids.read_text(encoding="utf-8").split() if pids.exists() else []
    for pid in called:
        try:
            os.kill(int(pid), 0)
            alive.append(pid)
        except ProcessLookupError:
            pass
    # Зовы — гашения и метка тревоги, каждый встаёт до предела.
    check("ПТ(а): дежурный за зависшими зовами выходит сам (код 0), зовы живы — не оборваны, метка цела",
          (0, True, True), (code, bool(called) and alive == called,
                            (marks / "merge-queue_crash_x.json").exists()))
    duty_rows = (s.logs / "merge-queue-duty.jsonl")
    check("ПТ(а): событие mq.тревога-без-итога записано", True,
          duty_rows.exists() and "mq.тревога-без-итога" in duty_rows.read_text(encoding="utf-8"))
    for pid in alive:
        os.kill(int(pid), signal.SIGKILL)


def case_duty_pack_stall(tmp: Path) -> None:
    """Дежурный (`--дослужить`) заводит тревогу merge-queue:pack-stall, когда пачка живого
    слиятеля идёт дольше MERGE_QUEUE_STALL_MIN без итога, а заявки ждут; свежая пачка, пустая
    очередь или мёртвый слиятель — гасит. 02.12.2026 пачка стояла 4 ч без слияния, и никто
    не заметил."""
    # Поломка: дежурный смотрит после try_lock (стоящая пачка держит замок) — (а) молчит;
    # порог не читается или сравнение перевёрнуто — (а) или (б) краснеет; мёртвый pid метки
    # даёт тревогу — (г); метка пачки не снимается по итогу — (д); весть владельцу не уходит
    # или уходит на каждом обходе той же пачки — (а); стояние судится по времени пачки, а не
    # от последнего движения (свежий живой потомок слиятеля) — (е): 06.12 и 07.12 тревога
    # «стоит 61 мин» легла на пачки, чьи ворота шли живыми четвёртым раундом; зомби-потомок
    # считается движением — (ж); новый круг ворот, записанный в метку, движением не считается — (з):
    # владелец получал бы весть о простое пачки, чей круг начался меньше часа назад.
    print("ПС) дежурный: пачка стоит дольше порога — тревога, иначе гасит")
    s = Stand(tmp / "ПС")
    Stand.write(s.proj, "scripts/alert-task.py", STUB_ALERT)
    Stand.write(s.proj, "scripts/tg_send.sh", STUB_TG)
    calls_log, mark = s.logs / "alert-calls.jsonl", mq_dir(s) / "пачка-идёт.json"
    tg_log = s.logs / "tg-calls.log"

    def told() -> list:
        return [x for x in tg_log.read_text(encoding="utf-8").split("\0") if x] \
            if tg_log.exists() else []
    by, wy = s.tree("psy")
    s.change(wy, "b.txt", "b-psy\n")
    write_request(s, "заявки", by, wy)

    def duty(started: float | None, pid: int, written: float | None = None) -> tuple:
        """written — когда слиятель писал метку последний раз; None — тогда же, когда завёл."""
        calls_log.unlink(missing_ok=True)
        mark.unlink(missing_ok=True)
        if started is not None:
            mark.write_text(json.dumps({"пачка": "пачка-пс", "ветки": [by], "с": started,
                                        "раунд": 2, "слиятель": pid}, ensure_ascii=False),
                            encoding="utf-8")
            os.utime(mark, (written or started,) * 2)
        with HeldLock(s):
            code, _, _ = collect(spawn(s, "--дослужить"), timeout=30)
        lines = calls_log.read_text(encoding="utf-8").splitlines() if calls_log.exists() else []
        # Гашение по списку («--settle») судят пробы брошенных и перенесённых веток.
        return code, [x for x in map(json.loads, lines) if x[0] != "--settle"]

    check("ПС: дверь канала в проекте стенда — заглушка, не живой tg_send.sh",
          True, (s.proj / "scripts/tg_send.sh").read_text(encoding="utf-8") == STUB_TG)
    # Слиятель без потомков — стоит; слиятель, чей потомок родился сейчас, — работает. Свой
    # процесс пробы слиятелем не годится: дежурный — его потомок, и он сам выглядел бы движением.
    idle = subprocess.Popen(["sleep", "300"])
    busy = subprocess.Popen(["bash", "-c", "sleep 300 & wait"], start_new_session=True)
    time.sleep(0.5)
    code, calls = duty(time.time() - 61 * 60, idle.pid)
    raised = [c for c in calls if "--key=merge-queue:pack-stall" in c]
    said = " ".join(sum(raised, []))
    check("ПС(а): пачка 61 мин при пороге 60 и заявках — код 0, одна тревога с пачкой и раундом",
          (0, 1, True, True), (code, len(raised), "пачка-пс" in said, "раунд ворот 2" in said))
    news = told()
    check("ПС(а): одна весть владельцу — минуты, ветка, «заявок 1», не длиннее 300 знаков",
          (1, True, True, True, True),
          (len(news), *(news and ("61 мин" in news[0], by in news[0], "заявок 1" in news[0],
                                  len(news[0]) <= 300) or (False,) * 4)))
    duty(time.time() - 62 * 60, idle.pid)
    check("ПС(а): второй обход той же пачки — новой вести нет", 1, len(told()))
    for label, started, pid in (
            ("ПС(б): пачка 5 мин — тревоги нет, гашение", time.time() - 300, idle.pid),
            ("ПС(в): пачки нет — тревоги нет, гашение", None, 0),
            ("ПС(г): слиятель метки мёртв — тревоги нет, гашение", time.time() - 7200, 999999),
            ("ПС(е): пачка 61 мин, у слиятеля свежий живой потомок — работает, гашение",
             time.time() - 61 * 60, busy.pid)):
        tg_log.unlink(missing_ok=True)
        code, calls = duty(started, pid)
        check(label + ", вестей нет", (0, [["--resolve=merge-queue:pack-stall"]], []),
              (code, calls, told()))
    tg_log.unlink(missing_ok=True)
    code, calls = duty(time.time() - 66 * 60, idle.pid, written=time.time() - 47 * 60)
    check("ПС(з): пачке 66 мин, новый круг записан 47 мин назад — работает, гашение, вестей нет",
          (0, [["--resolve=merge-queue:pack-stall"]], []), (code, calls, told()))
    code, calls = duty(time.time() - 130 * 60, idle.pid, written=time.time() - 61 * 60)
    check("ПС(з): и круг старше порога — стоит, весть с минутами от него", (0, 1, True),
          (code, len(told()), "61 мин" in "".join(told())))
    # Свежий потомок-зомби — не движение: sleep после exec своего ребёнка не собирает.
    zombie = subprocess.Popen(["bash", "-c", "sleep 0 & exec sleep 300"], start_new_session=True)
    time.sleep(0.5)
    code, calls = duty(time.time() - 61 * 60, zombie.pid)
    check("ПС(ж): пачка 61 мин, у слиятеля только свежий зомби — стоит, тревога",
          (0, 1), (code, len([c for c in calls if "--key=merge-queue:pack-stall" in c])))
    idle.kill()
    os.killpg(busy.pid, signal.SIGKILL)
    os.killpg(zombie.pid, signal.SIGKILL)
    idle.wait(), busy.wait(), zombie.wait()
    mark.unlink(missing_ok=True)
    code, _, _ = s.queue(by)
    check("ПС(д): пачка слита — код 0, метки идущей пачки нет", (0, False), (code, mark.exists()))


def case_p14_gate_seconds_plain(tmp: Path) -> None:
    """Строк пачки с числом в ворота_с столько же, сколько прогонов ворот: commit-friction
    вычитает их из строк pre-commit gates.jsonl."""
    # Поломка: число ворота_с у каждой строки пачки — 2 ≠ 1, хук занижен.
    print("П14) ворота_с без бисекции — одна строка с числом на пачку из двух")
    s = Stand(tmp / "П14")
    trees = [s.tree(x) for x in ("p14a", "p14b")]
    s.change(trees[0][1], "a.txt", "a-p14\n")
    s.change(trees[1][1], "b.txt", "b-p14\n")
    res = submit_batch(s, "П14", [b for b, _ in trees])
    check("П14: коды 0, 0", [0, 0], [res[b][0] for b, _ in trees])
    ids = {((res[b][1].get("пачка") or {}).get("id")) for b, _ in trees}
    check("П14: одна пачка на обе", True, len(ids) == 1 and None not in ids)
    numbered = [r for r in s.rows() if isinstance((r.get("data") or {}).get("ворота_с"), (int, float))
                and ((r.get("data") or {}).get("пачка") or {}).get("id") in ids]
    check("П14: строк с числом в ворота_с == блоков (1)", (1, 1), (len(numbered), len(s.gate_blocks())))


def case_p16_return_no_code8(tmp: Path) -> None:
    """Возврат в очередь не даёт код 8: предел меряется от пульса, а не от подачи."""
    # Поломка: предел от подачи — третья (4 прогона по 3 с > 9 с от подачи) уходит с кодом 8.
    # Предел 9 с, а не 3: под нагрузкой 10–12 на 8 ядрах промежуток между пульсами слиятеля
    # (прогон заглушки и работа с деревом) уходил за 3 с при сне 1 с — код 8 без поломки.
    print("П16) вернувшаяся после бисекции не получает код 8")
    s = Stand(tmp / "П16")
    fast_limit(s, "0", "0.075")                     # предел 9 с
    trees = [s.tree(x) for x in ("p16a", "p16b", "p16c")]
    s.change(trees[0][1], "a.txt", "a-p16\n")
    red_selection(s, trees[1][1])
    s.change(trees[2][1], "b.txt", "b-p16\n")
    res = submit_batch(s, "П16", [b for b, _ in trees], MQ_STUB_SLEEP="3")
    check("П16: коды 0, 3, 0 (третья не 8)", [0, 3, 0], [res[b][0] for b, _ in trees])
    check("П16: прогонов ворот 4 — дольше предела от подачи", 4, len(s.gate_blocks()))
    # Поломка «предел от подачи» в пачке выше не видна: вернувшаяся сразу берёт свободный замок.
    # Здесь замок держит живой слиятель-проба с движущимся пульсом дольше предела.
    late, wl = s.tree("p16d")
    s.change(wl, "c.txt", "c-p16d\n")
    with HeldLock(s, pulse=True) as held:
        proc = spawn(s, late, "--json")
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline and proc.poll() is None:
            held.beat()
            time.sleep(0.5)
    check("П16: ждала 12 с при живом пульсе (предел 9 с) — код 0, не 8", 0, collect(proc)[0])


def case_p17_release_after_own(tmp: Path) -> None:
    """Слиятель отпускает замок после пачки со своей заявкой: его вызывающий не простаивает,
    publish и memory-commit не голодают."""
    # Поломка: держание до пустой очереди — A выходит после итога B.
    print("П17) слиятель уходит после своей пачки, не дожидаясь чужих")
    s = Stand(tmp / "П17")
    trees = [s.tree(x) for x in ("p17a", "p17b", "p17c")]
    for (branch, wt), rel in zip(trees, ("a.txt", "b.txt", "c.txt")):
        s.change(wt, rel, f"{rel}-{branch}\n")
    lead = spawn(s, trees[0][0], "--json", MQ_STUB_SLEEP="3")
    check("П17: A в воротах", True, wait_for(lambda: s.gate_blocks(), MARK_WAIT, (lead,)))
    rest = []
    queued = True
    for branch, _ in trees[1:]:
        rest.append(spawn(s, branch, "--json", MQ_STUB_SLEEP="3"))
        want = len(rest)
        queued = queued and wait_for(lambda: len(mq_names(s, "заявки")) >= want, QUEUED_WAIT)
    check("П17: B и C встали в очередь во время ворот A", True, queued)
    code_a, _, _ = collect(lead)
    check("П17: A вышел (код 0) раньше, чем появился итог B", (0, False),
          (code_a, trees[1][0] in results_by_branch(s)))
    check("П17: B и C — код 0", [0, 0], [collect(p)[0] for p in rest])


def case_p18_killed_after_result(tmp: Path) -> None:
    """Слиятель убит между итогом и снятием взяты/: итог не перезаписан, ветка не прогнана снова."""
    # Поломка: возврат сироты без проверки итога — X прогнан снова, итог перезаписан кодом 2.
    print("П18) слиятель убит после итога")
    s = Stand(tmp / "П18")
    bx, wx = s.tree("p18x")
    s.change(wx, "a.txt", "a-p18x\n")
    by, wy = s.tree("p18y")
    s.change(wy, "b.txt", "b-p18y\n")
    proc = spawn(s, bx, "--json", MQ_TEST_PAUSE="после_итога:30")
    marked = wait_for(pause_mark(s, "после_итога").exists, MARK_WAIT, (proc,))
    check("П18: слиятель встал после итога", True, marked)
    if marked:
        kill_hard(proc)
    else:
        collect(proc)
    blocks = len(s.gate_blocks())
    before = results_by_branch(s).get(bx)
    code_y, _, _ = collect(spawn(s, by, "--json"))
    check("П18: Y — код 0", 0, code_y)
    check("П18: итог X — 0 и не перезаписан", (0, before), ((before or {}).get("код"),
                                                           results_by_branch(s).get(bx)))
    check("П18: X не прогнан снова (блоков +1 от Y)", 1, len(s.gate_blocks()) - blocks)
    check("П18: дверь пишет строку mq.пауза в журнал", True,
          any(r.get("event") == "mq.пауза" for r in s.rows()))


def case_p19_killed_after_ff(tmp: Path) -> None:
    """Слиятель убит после ff, до итогов: ветка уже в master — итог 0 без ворот, ветка
    переставлена (предок master), иначе её дерево не уберётся никогда (ревью-2 В2)."""
    # Поломка: нет правила «уже в master» — лишний блок ворот или код 1; пустой вклад без
    # reset --keep — ветка X не предок master.
    print("П19) слиятель убит после ff")
    s = Stand(tmp / "П19")
    bx, wx = s.tree("p19x")
    s.change(wx, "a.txt", "a-p19x\n", "правка X п19")
    s.change(s.proj, "h.txt", "h-master\n", "master ушёл п19")   # rebase X даст новый sha
    by, wy = s.tree("p19y")
    s.change(wy, "b.txt", "b-p19y\n")
    proc = spawn(s, bx, "--json", MQ_TEST_PAUSE="после_ff:30")
    marked = wait_for(pause_mark(s, "после_ff").exists, MARK_WAIT, (proc,))
    check("П19: слиятель встал после ff", True, marked)
    if marked:
        kill_hard(proc)
    else:
        collect(proc)
    blocks = len(s.gate_blocks())
    code_y, _, _ = collect(spawn(s, by, "--json"))
    check("П19: Y — код 0", 0, code_y)
    check("П19: X — итог 0 в итоги/", 0, (results_by_branch(s).get(bx) or {}).get("код"))
    check("П19: X без ворот (блоков +1 от Y)", 1, len(s.gate_blocks()) - blocks)
    check("П19: коммит X в master один раз", 1,
          git(s.proj, "log", "--format=%s", "master").splitlines().count("правка X п19"))
    check("П19: ветка X снята или предок master", True,
          not s.branch_exists(bx) or in_master(s, s.sha(bx)))


def case_p20_killed_submit(tmp: Path) -> None:
    """Убитая подача и повторная: одна заявка, одно слияние; старые итоги убираются."""
    # Поломка: повторная подача пишет вторую заявку — две строки mq.слито; без уборки старый итог
    # лежит вечно.
    print("П20) убитая подача, повторная подача той же ветки, уборка итогов")
    s = Stand(tmp / "П20")
    branch, wt = s.tree("p20")
    s.change(wt, "a.txt", "a-p20\n")
    old = mq_dir(s, "итоги") / "старый.json"
    old.parent.mkdir(parents=True)
    old.write_text('{"отчёт": {}, "вывод": ""}', encoding="utf-8")
    two_days = time.time() - 2 * 86400
    os.utime(old, (two_days, two_days))
    with HeldLock(s):
        first = spawn(s, branch, "--json")
        queued = wait_for(lambda: mq_names(s, "заявки"), QUEUED_WAIT)
        check("П20: первая подача положила заявку", True, queued)
        kill_hard(first)
        again = spawn(s, branch, "--json")
        time.sleep(2)
        check("П20: при повторной подаче заявка одна", 1 if queued else "нет заявки",
              len(mq_names(s, "заявки")) if queued else "нет заявки")
    code, _, _ = collect(again)
    check("П20: повторная — код 0", 0, code)
    check("П20: строк mq.слито по ветке — 1", 1, len(rows_of(s, branch, "mq.слито")))
    check("П20: итог двухсуточной давности снят при взятии замка", False, old.exists())


def case_p21_package_mid_chain(tmp: Path) -> None:
    """Код 7 посреди цепочки: ветка выпадает, вершина цепочки не сдвигается на неё."""
    # Поломка: top сдвинут на ветку с кодом 7 — её файлы в master, sha_до третьей ≠ sha_после первой.
    print("П21) код 7 посреди цепочки")
    s = Stand(tmp / "П21")
    trees = [s.tree(x) for x in ("p21a", "p21b", "p21c")]
    s.change(trees[0][1], "a.txt", "a-p21\n")
    orig = s.change(trees[1][1], "scripts/tool2.py", "вершина\n")
    s.change(trees[2][1], "b.txt", "b-p21\n")
    s.write(s.pkg, "harness/scripts/tool2.py", "третье\n")          # пакет разошёлся
    res = submit_batch(s, "П21", [b for b, _ in trees])
    check("П21: коды 0, 7, 0", [0, 7, 0], [res[b][0] for b, _ in trees])
    check("П21: в master нет правки средней", "второй\n", s.read("scripts/tool2.py"))
    check("П21: ветка средней на orig_sha", orig, s.sha(trees[1][0]))
    first, third = res[trees[0][0]][1], res[trees[2][0]][1]
    check("П21: sha_до третьей == sha_после первой", True,
          bool(first.get("sha_после")) and third.get("sha_до") == first.get("sha_после"))


def case_p27_package_against_master(tmp: Path) -> None:
    """Сверка пакета ветки k опирается на master, не на before_k (ит.3 §4.2 п.5–6): иначе правка
    ветки j<k читается как «пакет удалил строки» — ложный код 7."""
    # Поломка: опора package_plan — before_k; вторая ветка того же файла получила бы код 7.
    # Общий файл теперь делит пачку (П3), и здесь ветки идут в двух пачках: опора на master
    # при соседе той же пачки осталась без пробы — она достижима лишь при сбое чтения файлов
    # ветки (pack_files отдаёт пусто), а такой сбой стенд не воспроизводит.
    print("П27) две ветки правят один файл пакета в двух пачках (П3)")
    s = Stand(tmp / "П27")
    text = "один\nдва\nтри\nчетыре\nпять\n"
    s.change(s.proj, "scripts/tool.py", text)
    s.change(s.pkg, "harness/scripts/tool.py", text)
    trees = [s.tree(x) for x in ("p27x", "p27y")]
    s.change(trees[0][1], "scripts/tool.py", text.replace("один", "ОДИН"))
    s.change(trees[1][1], "scripts/tool.py", text.replace("пять", "ПЯТЬ"))
    res = submit_batch(s, "П27", [b for b, _ in trees])
    check("П27: обе — код 0", [0, 0], [res[b][0] for b, _ in trees])
    # Общий файл делит пачку (П3): соседство одного файла в пачке теперь бывает только при сбое
    # чтения файлов ветки, а вторая сверяется уже на master с первой.
    check("П27: общий файл — две пачки", True,
          len({str((res[b][1].get("пачка") or {}).get("ветки")) for b, _ in trees}) == 2
          and bool((res[trees[0][0]][1].get("пачка") or {}).get("ветки")))
    check("П27: в пакете обе правки", text.replace("один", "ОДИН").replace("пять", "ПЯТЬ"),
          s.read("harness/scripts/tool.py", s.pkg))


def case_p22_output_to_submitter(tmp: Path) -> None:
    """Текст для человека (файлы конфликта) приходит той подаче, чья ветка, а не слиятелю;
    в журнал вывод не попадает."""
    # Поломка: глобальный say — имя файла в stderr слиятеля, у подачи пусто.
    print("П22) вывод не-слиятелю")
    s = Stand(tmp / "П22")
    b1, w1 = s.tree("p22a")
    b2, w2 = s.tree("p22b")
    s.change(w1, "a.txt", "a-p22\n")
    s.change(w2, "c.txt", "c-p22\n")
    s.change(s.proj, "c.txt", "c-master\n")
    lead, procs, _ = merger_first(s, "П22", b1, [b2])
    code1, _, err1 = collect(lead)
    code2, _, err2 = collect(procs[0][1])
    check("П22: слиятель 0, вторая 1", (0, 1), (code1, code2))
    check("П22: c.txt в stderr второй, не у слиятеля", (True, False), ("c.txt" in err2, "c.txt" in err1))
    check("П22: в журнале нет поля вывод", [], [r.get("event") for r in s.rows()
                                               if "вывод" in (r.get("data") or {})])


def case_p23_relative_target(tmp: Path) -> None:
    """Подача «.» из своего дерева при чужом слиятеле: цель разбирает подача, не слиятель."""
    # Поломка: в заявку ушла цель как дана — у слиятеля (cwd проект) «.» = проект, код 2.
    print("П23) относительный путь при чужом слиятеле")
    s = Stand(tmp / "П23")
    b1, w1 = s.tree("p23a")
    b2, w2 = s.tree("p23b")
    s.change(w1, "a.txt", "a-p23\n")
    s.change(w2, "b.txt", "b-p23\n")
    lead, procs, bodies = merger_first(s, "П23", b1, [(b2, (".",), w2)], first_cwd=s.proj)
    check("П23: в заявке ветка и абсолютное дерево подачи", (b2, str(w2)),
          (bodies[0].get("ветка"), bodies[0].get("дерево")))
    check("П23: обе — код 0", (0, 0), (collect(lead)[0], collect(procs[0][1])[0]))


def case_p24_no_code3_for_returns(tmp: Path) -> None:
    """Число возвратов на решение не влияет: невиновный хвост не осуждается за чужие пачки."""
    # Поломка: правило «попыток > RETRIES → код 3» оставлено — зелёная ветка получает 3.
    print("П24) заявка с попыток 5 — зелёная, код 0")
    s = Stand(tmp / "П24")
    bx, wx = s.tree("p24x")
    s.change(wx, "a.txt", "a-p24x\n")
    by, wy = s.tree("p24y")
    s.change(wy, "b.txt", "b-p24y\n")
    write_request(s, "заявки", bx, wx, попыток=5)
    code, _, _ = collect(spawn(s, by, "--json"))
    check("П24: подача — код 0", 0, code)
    check("П24: заявка с попыток 5 — итог 0, правка в master", (0, "a-p24x\n"),
          ((results_by_branch(s).get(bx) or {}).get("код"), s.read("a.txt")))


def case_p25_two_live_submits(tmp: Path) -> None:
    """Две живые подачи одной ветки (одна заявка): обе выходят с кодом 8, никто не висит и не
    держит замок вечно (ревью-2 Б1)."""
    # Поломка: «FileNotFoundError при отмене → ждать» — вторая висит до предела пробы.
    print("П25) две живые подачи одной ветки — обе код 8, не висят")
    s = Stand(tmp / "П25")
    fast_limit(s, "0", "0.025")                     # предел 3 с
    branch, wt = s.tree("p25")
    s.change(wt, "a.txt", "a-p25\n")
    with HeldLock(s):
        started = time.monotonic()
        first = spawn(s, branch, "--json")
        queued = wait_for(lambda: mq_names(s, "заявки"), QUEUED_WAIT, (first,))
        second = spawn(s, branch, "--json")
        res = [collect(first, timeout=20), collect(second, timeout=20)]
        spent = time.monotonic() - started
        check("П25: первая положила заявку", True, queued)
        check("П25: обе — код 8", [8, 8], [r[0] for r in res])
        check("П25: обе вышли не позже предела + 2 с (+3 с запаса на запуск)", True, spent <= 8)
        check("П25: одна заявка на две подачи — в отменены/, заявки/ пуст", (1, []),
              (len(mq_names(s, "отменены")), mq_names(s, "заявки")))


def case_p26_orphan_kills_merger(tmp: Path) -> None:
    """Заявка, на которой слиятель умер дважды, судится одна: роняет его она — соседи целы, убит он
    не ею — ветка слита без новой подачи."""
    # Поломка: без счётчика «сирота» заявка идёт с соседями одной пачкой — ворота один раз.
    print("П26) слиятель дважды убит на заявке — судится одна, очередь идёт")
    s = Stand(tmp / "П26")
    trees = {x: s.tree(x) for x in ("p26x", "p26z", "p26w")}
    for x, rel in (("p26x", "a.txt"), ("p26z", "b.txt"), ("p26w", "c.txt")):
        s.change(trees[x][1], rel, f"{rel}-{x}\n")
    mark = pause_mark(s, "после_забора")
    kills = 0
    for x in ("p26x", "p26z"):
        proc = spawn(s, trees[x][0], "--json", MQ_TEST_PAUSE="после_забора:30")
        if wait_for(mark.exists, MARK_WAIT, (proc,)):
            kill_hard(proc)
            mark.unlink()
            kills += 1
        else:
            collect(proc)
    check("П26: слиятель дважды встал после забора и убит", 2, kills)
    code_w, _, _ = collect(spawn(s, trees["p26w"][0], "--json"))
    found = results_by_branch(s)
    x = found.get(trees["p26x"][0]) or {}
    check("П26: X — слита пачкой из одной себя", (0, [trees["p26x"][0]]),
          (x.get("код"), (x.get("пачка") or {}).get("ветки")))
    check("П26: Z — итог 0, W — код 0", (0, 0), ((found.get(trees["p26z"][0]) or {}).get("код"), code_w))
    check("П26: ворота дважды (X, затем пачка Z, W)", 2, len(s.gate_blocks()))
    check("П26: правка X в master", "a.txt-p26x\n", s.read("a.txt"))


def case_p26b_orphan_by_reboot(tmp: Path) -> None:
    """Слиятель, умерший до последней загрузки системы, убит перезагрузкой, а не заявкой:
    «сирота» не растёт, заявка — назад в заявки/ (17.12: две ветки получили 6 за перезагрузку)."""
    # Поломка: без сравнения с загрузкой последняя смерть даёт итог 6 и в случае «до загрузки».
    print("П26б) сирота перезагрузки не копит счётчик, сирота после загрузки — итог 6")
    import io
    from types import SimpleNamespace
    mq = load_queue("merge_queue_reboot")
    finished = []
    mq.finish = lambda ctx, entry, code, info: finished.append(code)
    mq.Entry = lambda ctx, name, request: SimpleNamespace(
        out=io.StringIO(), report=SimpleNamespace(fields={}))
    mq.lone_info = lambda entry: {}
    saved = os.environ.get("MQ_BOOT_TIME")
    for label, taken_ago, boot_ago in (("до-загрузки", 600, 60), ("после-загрузки", 60, 600)):
        queue = tmp / "П26б" / label
        ctx = SimpleNamespace(queue_dir=queue)
        (queue / "заявки").mkdir(parents=True)
        now = time.time()
        os.environ["MQ_BOOT_TIME"] = str(now - boot_ago)
        mq.write_json_atomic(queue / "взяты" / "1-1.json",
                             {"ветка": "b", "дерево": str(tmp), "сирота": 2, "слиятель": 5})
        os.utime(queue / "взяты" / "1-1.json", (now - taken_ago, now - taken_ago))
        finished.clear()
        mq.resolve_orphans(ctx)
        back = queue / "заявки" / "1-1.json"
        result = (back.is_file(), json.loads(back.read_text()).get("сирота") if back.is_file() else None,
                  list(finished))
        expected = (True, 2, []) if label == "до-загрузки" else (False, None, [6])
        check(f"П26б: {label} — (в заявки/, сирота, итоги)", expected, result)
    os.environ.pop("MQ_BOOT_TIME") if saved is None else os.environ.update(MQ_BOOT_TIME=saved)


def case_p28_reset_keep_refused(tmp: Path) -> None:
    """Отказ reset --keep в дереве помощника (он правил файл, который приносит цепочка) — работа
    всё равно влита: итог 0, причина в выводе и оставлено, дерево с правкой цело (ит.3 §4.2 п.7)."""
    # Поломка: отказ роняет ветку в код 6, или finish_tree снимает дерево вместе с правкой.
    print("П28) отказ reset --keep — итог 0, дерево и правка целы")
    s = Stand(tmp / "П28")
    branch, wt = s.tree("p28")
    s.change(wt, "a.txt", "a-p28\n")
    # master уходит файлом h.txt: вершина цепочки ≠ orig_sha и h.txt у них разный — незакоммиченная
    # правка h.txt заставит reset --keep отказать (правку a.txt git перенёс бы молча).
    s.change(s.proj, "h.txt", "h-master\n", "master ушёл п28")
    proc = spawn(s, branch, "--json", MQ_TEST_PAUSE="после_ff:3")
    marked = wait_for(pause_mark(s, "после_ff").exists, MARK_WAIT, (proc,))
    check("П28: слиятель встал после ff", True, marked)
    if marked:
        s.write(wt, "h.txt", "правка помощника после подачи\n")
    code, data, err = collect(proc)
    check("П28: код 0 (влито)", 0, code)
    check("П28: «ветка не переставлена» в выводе подачи и в оставлено", (True, True),
          ("ветка не переставлена" in err,
           "ветка не переставлена" in json.dumps(data.get("оставлено"), ensure_ascii=False)))
    check("П28: дерево на месте, правка помощника цела", (True, "правка помощника после подачи\n"),
          (wt.exists(), s.read("h.txt", wt) if (wt / "h.txt").exists() else "нет файла"))


def case_p29_cleanup_spares_queued(tmp: Path) -> None:
    """cleanup не снимает дерево и ветку, чья заявка ещё в очереди: иначе слитая ветка придёт
    к своей очереди без дерева и получит код 2 вместо 0 (ит.3 §4.2 п.2)."""
    # Поломка: cleanup пропускает только ветки пачки — дерево X снято при пачке Y, X код 2.
    print("П29) cleanup не снимает ветку из очереди")
    s = Stand(tmp / "П29")
    by, wy = s.tree("p29y")
    s.change(wy, "b.txt", "b-p29y\n")
    bx, wx = s.tree("p29x")
    s.change(wx, "a.txt", "a-p29x\n")
    git(s.proj, "merge", "-q", "--ff-only", bx)               # X уже в master
    write_request(s, "заявки", by, wy, одна=True)               # впереди: Y пачкой из одной
    mark = pause_mark(s, "перед_забором")
    proc = spawn(s, bx, "--json", MQ_TEST_PAUSE="перед_забором:3")
    first = wait_for(mark.exists, MARK_WAIT, (proc,))
    if first:
        mark.unlink()
    second = first and wait_for(mark.exists, MARK_WAIT, (proc,))
    check("П29: слиятель встал перед забором пачки X (после пачки Y)", True, second)
    if second:
        check("П29: после пачки Y дерево и ветка X на месте", (True, True),
              (wx.exists(), s.branch_exists(bx)))
    code, _, _ = collect(proc)
    check("П29: Y — итог 0, X — код 0 (не 2)", (0, 0),
          ((results_by_branch(s).get(by) or {}).get("код"), code))


def case_p30_foreign_tree_in_request(tmp: Path) -> None:
    """Слиятель сверяет путь дерева из заявки с деревом её ветки: заявку пишет любой, кто
    пишет в LOG_DIR, а в этом пути слиятель зовёт git (ревью кода)."""
    # Поломка: слиятель верит полю «дерево» — заявка X с деревом Y слита кодом 0.
    print("П30) заявка с чужим деревом — код 5, ветка не влита")
    s = Stand(tmp / "П30")
    bx, wx = s.tree("p30x")
    s.change(wx, "a.txt", "a-p30x\n")
    by, wy = s.tree("p30y")
    s.change(wy, "b.txt", "b-p30y\n")
    write_request(s, "заявки", bx, wy)
    code_y, _, _ = collect(spawn(s, by, "--json"))
    check("П30: Y — код 0, X — итог 5, правки X нет в master", (0, 5, "a0\n"),
          (code_y, (results_by_branch(s).get(bx) or {}).get("код"), s.read("a.txt")))


def case_p31_broken_yaml_keeps_package(tmp: Path) -> None:
    """Непарсящийся YAML вершины сверка не судит кодом 7 сама по себе, но правку пакета, которой
    нет в вершине, видит строками (ревью кода): иначе зелёные ворота затёрли бы её."""
    # Поломка: сверка молчит на непарсящемся YAML — правка пакета «другой: 2» затёрта, код 0.
    print("П31) битый YAML вершины при правке пакета — код 7, пакет цел")
    s = Stand(tmp / "П31")
    s.change(s.proj, "scripts/data.yaml", "ключ: 1\n")
    s.change(s.pkg, "harness/scripts/data.yaml", "ключ: 1\nдругой: 2\n")
    branch, wt = s.tree("p31")
    s.change(wt, "scripts/data.yaml", "ключ: [\n")
    code, _, _ = s.queue(branch, "--json")
    check("П31: код 7, пакет не тронут", (7, "ключ: 1\nдругой: 2\n"),
          (code, s.read("harness/scripts/data.yaml", s.pkg)))


def case_p32_in_master_before_clean(tmp: Path) -> None:
    """«Уже в master» судится по orig_sha ДО require_clean (ит.3 §4.2 п.2): слитая ветка, чей
    помощник после слияния начал новую правку, получает итог 0, а не код 5 (мутации ревью)."""
    # Поломка: правила «уже в master» нет — пустой вклад после rebase тоже даёт 0, но только
    # после require_clean: грязное дерево слитой ветки — код 5.
    print("П32) слитая ветка с грязным деревом — итог 0 без ворот")
    s = Stand(tmp / "П32")
    bx, wx = s.tree("p32x")
    s.change(wx, "a.txt", "a-p32x\n")
    git(s.proj, "merge", "-q", "--ff-only", bx)
    s.write(wx, "e.txt", "новая правка помощника\n")
    by, wy = s.tree("p32y")
    s.change(wy, "b.txt", "b-p32y\n")
    write_request(s, "заявки", bx, wx)
    code_y, _, _ = collect(spawn(s, by, "--json"))
    check("П32: Y — код 0, X — итог 0, ворота один раз (только Y)", (0, 0, 1),
          (code_y, (results_by_branch(s).get(bx) or {}).get("код"), len(s.gate_blocks())))


def case_p33_commits_after_claim(tmp: Path) -> None:
    """Помощник коммитит после забора: влито поданное, ветка и дерево не тронуты, новый коммит
    не потерян и не снят вместе с деревом (ит.3 §4.2 п.7; мутации ревью)."""
    # Поломка: reset --keep без проверки HEAD — новый коммит выпал из ветки (И-1); finish_tree
    # без «ветка переставлена» — дерево с неслитым коммитом снято.
    print("П33) коммит помощника после забора — влито поданное, ветка и дерево целы")
    s = Stand(tmp / "П33")
    branch, wt = s.tree("p33")
    s.change(wt, "a.txt", "a-p33\n")
    proc = spawn(s, branch, "--json", MQ_TEST_PAUSE="после_забора:3")
    marked = wait_for(pause_mark(s, "после_забора").exists, MARK_WAIT, (proc,))
    check("П33: слиятель встал после забора", True, marked)
    later = s.change(wt, "b.txt", "b-p33 после подачи\n") if marked else ""
    code, _, err = collect(proc)
    check("П33: код 0, правка a.txt в master, b.txt нет", (0, "a-p33\n", "b0\n"),
          (code, s.read("a.txt"), s.read("b.txt")))
    check("П33: «коммиты после подачи не влиты» в выводе подачи", True,
          "коммиты после подачи не влиты" in err)
    check("П33: дерево на месте, ветка на новом коммите", (True, later),
          (wt.exists(), s.sha(branch) if s.branch_exists(branch) else "нет ветки"))


def case_p34_conflict_first(tmp: Path) -> None:
    """Конфликт первой ветки пачки снимает свой rebase в дереве цепочки: следующая ветка
    ложится на чистое дерево (мутации ревью)."""
    # Поломка: забытый rebase --abort — дерево цепочки в середине rebase, вторая ветка
    # получает ложный код 1 (или 6), хотя с master не конфликтует.
    print("П34) первая ветка пачки конфликтует с master — вторая слита")
    s = Stand(tmp / "П34")
    trees = [s.tree(x) for x in ("p34a", "p34b")]
    s.change(trees[0][1], "c.txt", "c-p34a\n")
    s.change(trees[1][1], "a.txt", "a-p34b\n")
    s.change(s.proj, "c.txt", "c-master\n")
    res = submit_batch(s, "П34", [b for b, _ in trees])
    check("П34: коды 1, 0; правка второй в master", ([1, 0], "a-p34b\n"),
          ([res[b][0] for b, _ in trees], s.read("a.txt")))


def case_p35_map_retry_chain_changed(tmp: Path) -> None:
    """Повтор без ворот (master сдвинут картой) — только для той же цепочки, что судили ворота:
    выпала ветка на повторе — над base стоит другое дерево, его ворота не видели (spec-REVIEW Н1)."""
    # Поломка: цепочка повтора не сверена с судимой — первая ветка конфликтует со сдвигом
    # карты и выпадает, вторая ложится на master одна, а ворота её одну не судили (1 прогон).
    print("П35) сдвиг master картой, на повторе выпала первая ветка — ворота заново")
    s = Stand(tmp / "П35")
    s.change(s.proj, "dev-map.yaml", MAP_TEXT, "карта")
    trees = [s.tree(x) for x in ("p35a", "p35b")]
    s.change(trees[0][1], "dev-map.yaml", MAP_TEXT + "# ветка p35a\n", "карта ветки")
    s.change(trees[1][1], "a.txt", "a-p35b\n")
    res = submit_batch(s, "П35", [b for b, _ in trees], MQ_STUB_MOVE_ONCE=f"{s.proj}:dev-map.yaml")
    check("П35: коды 1, 0", [1, 0], [res[b][0] for b, _ in trees])
    check("П35: ворота прогнаны 2 раза (цепочка повтора другая)", 2, len(s.gate_blocks()))
    check("П35: повторов_без_ворот у второй 0", 0, res[trees[1][0]][1].get("повторов_без_ворот"))


def case_queue_keys_in_sample(tmp: Path) -> None:
    """Ключ очереди — в образце harness.conf с комментарием (§4.5): MERGE_QUEUE_BATCH_MAX — потолок
    размера пачки (сам размер — состояние очереди, П37). Ключа потолка поиска пополам нет: запас
    выводится из длины цепочки, второе ручное число отстало бы от потолка пачки."""
    # Поломка: ключа нет в образце — до машин не доходит (deliver_new_keys); BISECT_MAX остался —
    # поднимут потолок пачки и забудут его, поиск пополам упрётся и включит одиночки.
    print("К) ключ MERGE_QUEUE_BATCH_MAX=4 (потолок) в образце, MERGE_QUEUE_BISECT_MAX — нет")
    lines = (HERE.parent / SAMPLE).read_text(encoding="utf-8").splitlines()
    batch = next((i for i, l in enumerate(lines) if re.fullmatch(r'MERGE_QUEUE_BATCH_MAX="?4"?', l)), -1)
    check("К: потолок 4 в образце, над ним комментарий о потолке", (True, True),
          (batch > 0, batch > 0 and "потолок" in lines[batch - 1]))
    floor = next((i for i, l in enumerate(lines) if re.fullmatch(r'MERGE_QUEUE_BATCH_MIN="?4"?', l)), -1)
    check("К: нижний предел 4 в образце, над ним комментарий о пределе", (True, True),
          (floor > 0, floor > 0 and "предел" in lines[floor - 1]))
    check("К: ключа MERGE_QUEUE_BISECT_MAX в образце нет", False,
          any(l.startswith("MERGE_QUEUE_BISECT_MAX=") for l in lines))


def case_conflict_utf8_path(tmp: Path) -> None:
    """П0 (спека §0): пути конфликта — читаемыми в выводе и журнале; список разобран по NUL."""
    # Поломка: git без core.quotepath=off — в выводе «\320\266…» вместо кириллицы; разбор без -z —
    # путь с табуляцией git закавычит («".tasks/x/a\tb.md"»), и строка в конфликт не та.
    print("П0) конфликт в кириллическом пути и в пути с табуляцией")
    s = Stand(tmp / "П0-пути")
    paths = (".tasks/x/журнал.md", ".tasks/x/a\tb.md")
    for rel in paths:
        s.write(s.proj, rel, "начало\n")
    git(s.proj, "add", "--", *paths)
    git(s.proj, "commit", "-qm", "журнал задачи", "--", *paths)
    branch, wt = s.tree("p0")
    for rel in paths:
        s.write(wt, rel, "начало\nветка\n")
        s.write(s.proj, rel, "начало\nmaster\n")
    git(wt, "commit", "-qam", "ветка пишет журнал")
    git(s.proj, "commit", "-qam", "master пишет журнал")
    code, data, out = s.queue(branch, "--json")
    check("П0: код 1", 1, code)
    check("П0: кириллический путь в выводе подачи, восьмеричных escape нет", (True, False),
          (paths[0] in out, "\\3" in out))
    check("П0: конфликт в --json и в журнале — оба пути ровно строками", (sorted(paths), sorted(paths)),
          (sorted(data.get("конфликт") or []), sorted(s.last_data().get("конфликт") or [])))


# Список входов выбора стенда Ф0b (спека §4.0 ветвь 2): без ключа — полный повтор, как сегодня.
REGATE_INPUTS = ("выбор_входы:\n  - scripts/gates.sh\n  - harness/config/mechanisms.yaml\n"
                 "  - harness/config/release-train.yaml\n")
# Вход «проба-вторая» в механизме: сдвиг этим файлом задевает её правилом 2.
SHIFT_INPUT_MECHANISM = ("механизмы:\n- файл: scripts/probe_other.py\n  входы:\n"
                         "  - scripts/shift_input.py\n")
# «проба-вторая» краснеет один раз: метку кладёт проба, проверка её снимает (П28б).
RED_ONCE_PROBE = ("import os\nimport pathlib\nimport sys\n\n"
                  "mark = pathlib.Path(os.environ['LOG_DIR'], 'x-red-once')\n"
                  "if mark.exists():\n    mark.unlink()\n    sys.exit(1)\n")


def regate_stand(tmp: Path, name: str, inputs: str | None = REGATE_INPUTS,
                 files: dict | None = None) -> Stand:
    """Стенд узкого повтора: в master файлы сдвига (`заметки/x.md`, `scripts/shift_input.py`),
    карта, ключ `выбор_входы:` и свои файлы случая. Файлы под пакетом — и в пакет: иначе правка
    ветки читалась бы как «пакет удалил строки master» (код 7 раньше, чем судит выбор)."""
    s = Stand(tmp / f"узкий-{name}")   # своё имя: «П26», «П27», «П30» у прежних случаев
    rel = "harness/config/release-train.yaml"
    own = {"заметки/x.md": "# заметки\n", "scripts/shift_input.py": "# вход сдвига\n",
           "dev-map.yaml": MAP_TEXT, **(files or {})}
    if inputs:
        own[rel] = s.read(rel) + inputs
    for path, text in own.items():
        s.write(s.proj, path, text)
    git(s.proj, "add", "--", *own)
    git(s.proj, "commit", "-qm", "стенд узкого повтора", "--", *own)
    carried = [p for p in own if p.startswith("scripts/")] + ["harness/config/mechanisms.yaml"]
    for path in carried:
        s.write(s.pkg, path if path.startswith("harness/") else "harness/" + path, s.read(path))
    git(s.pkg, "add", "-A")
    git(s.pkg, "commit", "-qm", "стенд узкого повтора")
    return s


def selection_calls(s: Stand) -> list:
    return [line for line in s.gates_sh_log() if line.startswith("только=")]


def branch_probe_node(s: Stand, name: str) -> tuple[str, Path]:
    """Ветка правит файл «проба-узла»: выбор первого круга непуст."""
    branch, wt = s.tree(name)
    s.change(wt, "scripts/probe_node.py", s.read("scripts/probe_node.py") + "# ветка\n")
    return branch, wt


def case_regate_outside(tmp: Path) -> None:
    """П26: сдвиг master вне входов проверок — повтор только pre-commit, выбор пуст."""
    # Поломка: полный повтор — две строки «только=»; узкий без pre-commit — один блок; счётчик
    # повторов_без_выбора или повторы_с не пишется — поля нет. Сон 1 с у pre-commit: время
    # повтора не ноль, повторы_с ≥ 1 (м7 ревью-3).
    print("П26) узкий повтор: сдвиг master вне входов — выбор не гонится")
    s = regate_stand(tmp, "П26")
    branch, _ = branch_probe_node(s, "r26")
    code, data, _ = s.queue(branch, "--json", MQ_STUB_SLEEP="1",
                            MQ_STUB_MOVE_ONCE=f"{s.proj}:заметки/x.md")
    check("П26: код 0, повторов 1", (0, 1), (code, data.get("повторов")))
    check("П26: выбор гонялся один раз (первый круг)", ["только=проба-узла"], selection_calls(s))
    check("П26: pre-commit — на обоих кругах", 2, len(s.gate_blocks()))
    check("П26: повторов_без_выбора 1", 1, data.get("повторов_без_выбора"))
    check("П26: итог несёт выбор ветки, узкий — свой пустой (м8 ревью-3)", (["проба-узла"], []),
          (data.get("выбор"), (data.get("узкий") or {}).get("выбор")))
    seconds = data.get("повторы_с")
    check("П26: повторы_с — число ≥ 1 (сон pre-commit на повторе)", True,
          isinstance(seconds, (int, float)) and seconds >= 1)


def case_regate_tip_rules(tmp: Path) -> None:
    """П27: сдвиг задел проверку по правилам из дерева вершины — узкий выбор её берёт."""
    # Поломка: диапазон base..tip — «только=проба-узла»; правила из master — входа нет, строки нет;
    # полный повтор с объединением — «проба-узла|проба-вторая».
    print("П27) узкий повтор: выбор по сдвигу, правила из дерева вершины")
    s = regate_stand(tmp, "П27")
    branch, wt = branch_probe_node(s, "r27")
    s.change(wt, "harness/config/mechanisms.yaml", SHIFT_INPUT_MECHANISM, "вход проба-вторая")
    code, _, _ = s.queue(branch, "--json", MQ_STUB_MOVE_ONCE=f"{s.proj}:scripts/shift_input.py")
    check("П27: код 0", 0, code)
    check("П27: второй выбор — ровно проба-вторая", ["только=проба-узла", "только=проба-вторая"],
          selection_calls(s))


def case_regate_heavy_secs(tmp: Path) -> None:
    """Фаза 0 §0.1: узкий повтор выбрал тяжёлую — «тяжёлых_с» итога из узкого прогона (мера §8)."""
    # Поломка: narrow_regate не копирует тяжёлых_с — у пачки, слитой после узкого повтора,
    # поле остаётся от лёгкого первого круга (None), и мера §8 пуста ровно для пачек (м8b ревью).
    print("П27т) узкий повтор с тяжёлой — тяжёлых_с итога из узкого прогона")
    s = regate_stand(tmp, "П27т", inputs=REGATE_INPUTS
                     + "входы_проб:\n  scripts/probe_heavy.py: [scripts/shift_input.py]\n")
    branch, _ = branch_probe_node(s, "r27h")
    code, data, _ = s.queue(branch, "--json", MQ_STUB_MOVE_ONCE=f"{s.proj}:scripts/shift_input.py")
    check("П27т: код 0, повторов 1", (0, 1), (code, data.get("повторов")))
    check("П27т: узкий выбор — тяжёлая-проба", ["только=проба-узла", "только=тяжёлая-проба"],
          selection_calls(s))
    check("П27т: --json и журнал несут тяжёлых_с узкого прогона", (3, 3),
          (data.get("тяжёлых_с"), s.last_data().get("тяжёлых_с")))


def case_regate_chain_changed(tmp: Path) -> None:
    """П28(а), проба сохранности: на повторе выпала ветка — полный круг без диапазона сдвига."""
    # Поломка: узкий повтор при иной цепочке или полный с prev_tip..tip — в выбор второго круга
    # входит проба-вторая (файл выпавшей ветки и сдвига).
    print("П28а) цепочка изменилась на повторе — выбор только оставшейся ветки")
    s = regate_stand(tmp, "П28а")
    set_conf(s, MERGE_QUEUE_BATCH_MAX="2")
    first, _ = branch_probe_node(s, "r28a1")
    second, wt2 = s.tree("r28a2")
    s.change(wt2, "scripts/probe_other.py", s.read("scripts/probe_other.py") + "# ветка\n")
    res = submit_batch(s, "П28а", [first, second],
                       MQ_STUB_MOVE_ONCE=f"{s.proj}:scripts/probe_other.py")
    check("П28а: коды 0, 1", [0, 1], [res[first][0], res[second][0]])
    check("П28а: второй выбор — только выбор оставшейся ветки",
          ["только=проба-узла|проба-вторая", "только=проба-узла"], selection_calls(s))


def case_regate_red_once(tmp: Path) -> None:
    """П28(б): узкий красный — полный круг на том же base, повтор не тратится, поля чисты."""
    # Поломка: красный узкий как итог — код 3; узкий красный тратит повтор — повторов 2; поля
    # причина/красные остались от узкого — «красные» при коде 0; поля узкий нет.
    print("П28б) узкий повтор красный один раз — полный круг зелёный")
    s = regate_stand(tmp, "П28б", files={"scripts/probe_other.py": RED_ONCE_PROBE})
    branch, _ = branch_probe_node(s, "r28b")
    (s.logs / "x-red-once").touch()
    code, data, _ = s.queue(branch, "--json", MQ_STUB_MOVE_ONCE=f"{s.proj}:scripts/probe_other.py")
    check("П28б: код 0, повторов 1", (0, 1), (code, data.get("повторов")))
    # Красный узкий — красный выбор: М4 один раз гонит его на master (узнать, красна ли и там).
    check("П28б: выбор — первый круг, узкий, узнавание на master, полный с объединением",
          ["только=проба-узла", "только=проба-вторая", "только=проба-вторая",
           "только=проба-узла|проба-вторая"],
          selection_calls(s))
    check("П28б: узкий.красные — [проба-вторая]", ["проба-вторая"],
          (data.get("узкий") or {}).get("красные"))
    check("П28б: причина и красные итога пусты", (None, None),
          (data.get("причина") or None, data.get("красные") or None))


def case_regate_map_only(tmp: Path) -> None:
    """П28(в), проба сохранности: сдвиг только картой — ворот нет, как сегодня (Р3)."""
    # Поломка: узкий повтор и на сдвиге картой — второй блок pre-commit.
    print("П28в) сдвиг только картой при ключе выбор_входы — ворот нет")
    s = regate_stand(tmp, "П28в")
    branch, _ = branch_probe_node(s, "r28c")
    code, data, _ = s.queue(branch, "--json", MQ_STUB_MOVE_ONCE=f"{s.proj}:dev-map.yaml")
    check("П28в: код 0, блоков pre-commit 1, выбор 1 раз", (0, 1, 1),
          (code, len(s.gate_blocks()), len(selection_calls(s))))
    check("П28в: повторов_без_ворот 1", 1, data.get("повторов_без_ворот"))


def case_regate_shift_red(tmp: Path) -> None:
    """П28(г): сдвиг ломает проверку, которой ветка не трогала — полный круг её не теряет."""
    # Поломка: полный круг только по base..tip — проба-вторая не гонится (прогонов её меньше 3).
    print("П28г) сдвиг ломает проба-вторая — и узкий, и полный круг её гонят")
    s = regate_stand(tmp, "П28г")
    branch, _ = branch_probe_node(s, "r28d")
    code, _, _ = s.queue(branch, "--json", MQ_STUB_MOVE_ONCE=f"{s.proj}:scripts/probe_other.py",
                         MQ_STUB_MOVE_TEXT="raise SystemExit(1)")
    check("П28г: код 0 (красна только сдвигом master), правка ветки в master", (0, True),
          (code, s.read("scripts/probe_node.py").endswith("# ветка\n")))
    # Третий прогон — узнавание М4 на master после красного узкого; полный круг его не повторяет.
    check("П28г: проба-вторая — в узком, узнавании на master и полном прогоне", 3,
          s.gates_sh_log().count("проверка=проба-вторая"))


def case_regate_race(tmp: Path) -> None:
    """П28(д): решение о повторе — по разности вершин после build_chain, а не в момент отказа ff."""
    # Поломка: «только картой» по base..master до паузы — ворот нет, проба-вторая не гонится; точки
    # паузы нет — метка не появляется. Пауза 15 с и повторов 1 (м2 ревью-3): опоздание стенда
    # дало бы третий круг — громко, а не тихо.
    print("П28д) после отказа ff master сдвинут входом — второй круг его судит")
    s = regate_stand(tmp, "П28д", files={"harness/config/mechanisms.yaml": SHIFT_INPUT_MECHANISM})
    branch, _ = branch_probe_node(s, "r28e")
    proc = spawn(s, branch, "--json", MQ_TEST_PAUSE="после_отказа_ff:15",
                 MQ_STUB_MOVE_ONCE=f"{s.proj}:dev-map.yaml")
    marked = wait_for(pause_mark(s, "после_отказа_ff").exists, MARK_WAIT, (proc,))
    if marked:
        s.change(s.proj, "scripts/shift_input.py", s.read("scripts/shift_input.py") + "# гонка\n",
                 "сдвиг входом во время паузы")
    code, data, _ = collect(proc)
    check("П28д: слиятель встал после отказа ff", True, marked)
    check("П28д: код 0, повторов 1", (0, 1), (code, data.get("повторов")))
    check("П28д: второй круг гонит проба-вторая", True,
          "проверка=проба-вторая" in s.gates_sh_log())


# Новая проверка сдвига: упоминает файл ветки — выбрать её может только выбор ветки.
ZET_CHECK = "проверка \"проба-зет\" bash -c 'echo scripts/tool2.py; exit 0'\n"


def case_regate_rules_moved(tmp: Path) -> None:
    """П30: сдвиг меняет правила выбора (gates.sh) — полный круг; без ключа — тоже полный."""
    # Поломка: выбор только по файлам сдвига — gates.sh ни у кого не вход, tool2.py не в сдвиге,
    # проба-зет не гонится; пустой список как «правила не задеты» — второй стенд узкий.
    # Красная до кода: точки паузы после_отказа_ff нет (м1 ревью-3).
    print("П30) сдвиг вписал проверку в gates.sh — второй круг её гонит")
    s = regate_stand(tmp, "П30", inputs="выбор_входы: [scripts/gates.sh]\n")
    branch, wt = s.tree("r30")
    s.change(wt, "scripts/tool2.py", "второй, ветка\n")
    proc = spawn(s, branch, "--json", MQ_TEST_PAUSE="после_отказа_ff:15",
                 MQ_STUB_MOVE_ONCE=f"{s.proj}:заметки/x.md")
    marked = wait_for(pause_mark(s, "после_отказа_ff").exists, MARK_WAIT, (proc,))
    if marked:
        gates = s.read("scripts/gates.sh").replace("exit $red\n", ZET_CHECK + "exit $red\n")
        s.change(s.proj, "scripts/gates.sh", gates, "новая проверка в gates.sh")
    code, _, _ = collect(proc)
    check("П30: слиятель встал после отказа ff", True, marked)
    check("П30: код 0, второй круг гонит проба-зет", (0, True),
          (code, "проверка=проба-зет" in s.gates_sh_log()))
    bare = regate_stand(tmp, "П30б", inputs=None)
    branch, _ = branch_probe_node(bare, "r30b")
    code, _, _ = bare.queue(branch, "--json", MQ_STUB_MOVE_ONCE=f"{bare.proj}:заметки/x.md")
    check("П30б: без ключа выбор_входы — второй круг полный", (0, ["только=проба-узла"] * 2),
          (code, selection_calls(bare)))


def case_regate_rules_list_shrunk(tmp: Path) -> None:
    """П30в (м4 ревью-3): сдвиг вынес gates.sh из списка и тут же вписал проверку — полный круг."""
    # Поломка: список только из base — там gates.sh уже нет, сдвиг судится узко, проба-зет
    # (её выбирает лишь файл ветки) не гонится. Список прошлой вершины его ещё несёт.
    print("П30в) сдвиг вынес gates.sh из выбор_входы и поменял gates.sh — второй круг полный")
    s = regate_stand(tmp, "П30в", inputs="выбор_входы: [scripts/gates.sh]\n")
    branch, wt = s.tree("r30c")
    s.change(wt, "scripts/tool2.py", "второй, ветка\n")
    proc = spawn(s, branch, "--json", MQ_TEST_PAUSE="после_отказа_ff:15",
                 MQ_STUB_MOVE_ONCE=f"{s.proj}:заметки/x.md")
    marked = wait_for(pause_mark(s, "после_отказа_ff").exists, MARK_WAIT, (proc,))
    if marked:
        rel = "harness/config/release-train.yaml"
        s.change(s.proj, rel, s.read(rel).replace("выбор_входы: [scripts/gates.sh]\n",
                                                  "выбор_входы: [harness/config/mechanisms.yaml]\n"),
                 "gates.sh вынесен из выбор_входы")
        gates = s.read("scripts/gates.sh").replace("exit $red\n", ZET_CHECK + "exit $red\n")
        s.change(s.proj, "scripts/gates.sh", gates, "новая проверка в gates.sh")
    code, _, _ = collect(proc)
    check("П30в: слиятель встал после отказа ff", True, marked)
    check("П30в: код 0, второй круг гонит проба-зет", (0, True),
          (code, "проверка=проба-зет" in s.gates_sh_log()))


def case_regate_no_selection(tmp: Path) -> None:
    """П28е: узкий выбор не получен (сдвиг сломал mechanisms.yaml вне списка) — не слито."""
    # Поломка: «нет выбора» узкого как зелёный — круг из одного pre-commit, ветка слита без выбора.
    print("П28е) сдвиг ломает mechanisms.yaml вне выбор_входы — узкий без выбора не сливает")
    s = regate_stand(tmp, "П28е", inputs="выбор_входы: [scripts/gates.sh]\n")
    branch, _ = branch_probe_node(s, "r28f")
    code, data, _ = s.queue(branch, "--json", MQ_STUB_MOVE_TEXT="механизмы: [",
                            MQ_STUB_MOVE_ONCE=f"{s.proj}:harness/config/mechanisms.yaml")
    check("П28е: не слито — код 3, правки ветки в master нет", (3, False),
          (code, s.read("scripts/probe_node.py").endswith("# ветка\n")))
    check("П28е: узкий — ступень «выбор»", "выбор", (data.get("узкий") or {}).get("ступень"))


def case_red_names(tmp: Path) -> None:
    """Код 3 несёт имена красных: повтор подачи без чтения gates-run-*.out."""
    # БОЛЬНОЙ СЛУЧАЙ 21.11.2026: 26 подач с кодом 3 за сутки, 8,3 ч стены ворот; запись очереди
    # говорила только «ворота красные», и каждый повтор начинался с поиска красного в выводе.
    # Поломка: поля нет или оно пусто; берётся одна форма строк (ПЛОХО без GATE FAIL — stderr);
    # строка общего предела не названа; повтор соло («— красная и соло») — второе имя.
    print("кр) код 3 — поле «красные» в --json и в журнале")
    s = Stand(tmp / "кр")
    branch, wt = s.tree("r")
    s.change(wt, "a.txt", "a1\n")
    master = s.sha()
    code, data, _ = s.queue(branch, "--json", MQ_STUB_RED_LINES="1")
    check("кр: код 3, master на месте", (3, master), (code, s.sha()))

    def verdict(red) -> str:
        if not isinstance(red, list):
            return f"не список: {red!r}"
        named = [n for n in red if "предел" not in str(n)]
        limit = [n for n in red if "предел" in str(n)]
        return "ок" if (named == ["проба-первая", "проба-вторая"] and len(limit) == 1) else repr(red)

    check("кр: --json «красные» — проба-первая (один раз), проба-вторая, общий предел", "ок",
          verdict(data.get("красные")))
    check("кр: журнал merge-queue.jsonl несёт те же «красные»", "ок",
          verdict(s.last_data().get("красные")))


def no_recheck_log(s: Stand) -> list:
    """Строки заглушки gates.sh «без_соло=<имена>|узел=<первая строка node_lib.py>» по вызову."""
    path = s.logs / "stub-no-recheck.log"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def master_memory(s: Stand, raw: bool = False) -> dict:
    """Память итогов master; без raw — только {sha, красна}: срок «когда» судят свои случаи."""
    path = s.logs / "mq-master-red.json"
    memory = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return memory if raw else {n: {"sha": v["sha"], "красна": v["красна"]} for n, v in memory.items()}


def case_master_unrun_not_remembered(tmp: Path) -> None:
    """Имя, не прогнанное в узнавании на master (master его не знает), в память не идёт."""
    # БОЛЬНОЙ СЛУЧАЙ 29.11.2026: «вывод помощников» из ветки на master не прогонялось, а память
    # записала его «красна на master» — и прощала эту красную каждой следующей ветке.
    # Поломка: learn_master пишет все имена узнавания, а не только прогнанные.
    print("М4-1н) не прогнанное на master — не в памяти, не «красна на master»")
    s = Stand(tmp / "м41н")
    branch, wt = s.tree("n1")
    s.change(wt, "scripts/node_lib.py", "# n1\ndef verdict():\n    return 1\n")
    code, data, _ = s.queue(branch, "--json", MQ_STUB_UNRUN_ON_MASTER="проба-узла")
    check("М4-1н: код 3, узнавание на master было", (3, 2), (code, len(no_recheck_log(s))))
    check("М4-1н: память пуста, «красны_на_master» []", ({}, []),
          (master_memory(s), data.get("красны_на_master")))


def case_master_memory_expires(tmp: Path) -> None:
    """Итог master в памяти живёт MERGE_QUEUE_MASTER_MEMORY_TTL_H часов с узнавания: перенос на
    новый sha срок не продлевает, протухший итог не переносится — узнавание заново."""
    # БОЛЬНОЙ СЛУЧАЙ 29.11.2026: «отправители» держалась «красной на master» с 28.11 12:50 —
    # master_verdicts переносил итог на каждый новый sha без конца.
    # Поломка: срок не судится; перенос ставит «когда» заново; ключ конфига не читается.
    print("М4-1с) срок итога master: свежий переносится со своим «когда», протухший — узнаётся")
    s = Stand(tmp / "м41с")
    set_conf(s, MERGE_QUEUE_MASTER_MEMORY_TTL_H="2")
    s.change(s.proj, "scripts/node_lib.py", "def verdict():\n    return 1\n", "master красный")
    s.change(s.pkg, "harness/scripts/node_lib.py", "def verdict():\n    return 1\n", "master красный")
    fresh = time.time() - 3600
    s.logs.mkdir(parents=True, exist_ok=True)
    memory = s.logs / "mq-master-red.json"
    memory.write_text(json.dumps({"проба-узла": {"sha": s.sha(), "красна": True, "когда": fresh}},
                                 ensure_ascii=False), encoding="utf-8")
    branch1, wt1 = s.tree("e1")
    s.change(wt1, "scripts/node_lib.py", "# e1\ndef verdict():\n    return 1\n")
    s.queue(branch1, "--json")
    check("М4-1с: свежий (1 ч из 2) — узнавания нет, «когда» прежнее",
          (["без_соло=проба-узла|узел=# e1"], fresh),
          (no_recheck_log(s), master_memory(s, raw=True).get("проба-узла", {}).get("когда")))

    memory.write_text(json.dumps({"проба-узла": {"sha": s.sha(), "красна": True,
                                                 "когда": time.time() - 3 * 3600}},
                                 ensure_ascii=False), encoding="utf-8")
    branch2, wt2 = s.tree("e2")
    s.change(wt2, "scripts/node_lib.py", "# e2\ndef verdict():\n    return 1\n")
    s.queue(branch2, "--json")
    learned = master_memory(s, raw=True).get("проба-узла", {}).get("когда") or 0
    check("М4-1с: протухший (3 ч из 2) — ветка с соло, узнавание заново, «когда» свежее",
          # Первая ветка «не хуже master» слита: master несёт её узел.
          (["без_соло=|узел=# e2", "без_соло=проба-узла|узел=# e1"], True),
          (no_recheck_log(s)[1:], time.time() - learned < 600))


# Очередь зовёт выбор диапазонами: задет ли файл — из диффа, как у настоящего select-checks.
STUB_TOUCHES = """import os
import runpy
import subprocess
import sys


def touches(rel):
    args = sys.argv
    root = args[args.index("--корень") + 1]
    spans = [args[i + 1] for i, arg in enumerate(args) if arg == "--диапазон"]
    return any(rel in subprocess.run(["git", "-c", "core.quotepath=false", "-C", root, "diff",
                                      "--name-only", span], capture_output=True, text=True).stdout
               for span in spans)


"""
FULL_RUN_STUB = STUB_TOUCHES + """\
# Выбор отдаёт docs/читаемое.md полному прогону (как owner-senders.yaml в очереди); иначе — настоящий.
if __name__ == "__main__" and touches("docs/читаемое.md"):
    print("читатели: docs/читаемое.md — 9 проверок, судит полный прогон", file=sys.stderr)
    print("")
    sys.exit(0)
globals().update(runpy.run_path({real!r}, run_name=__name__))
"""


def case_master_memory_full_run(tmp: Path) -> None:
    """Сдвиг master файлом, который выбор отдаёт полному прогону, — память итогов сброшена."""
    # БОЛЬНОЙ СЛУЧАЙ 03.12.2026: «писатель тревог» держался «красной на master» 7,2 ч — починка
    # 480922cb8 в owner-senders.yaml, а его выбор в очереди пуст («судит полный прогон»).
    # Поломка: master_verdicts переносит итог, если пустой выбор диапазона его не называет.
    print("М4-1п) master сдвинут файлом «судит полный прогон» — итог master узнаётся заново")
    s = Stand(tmp / "м41п")
    queue = queue_with_stub_selection(tmp / "м41п-копия", FULL_RUN_STUB)
    s.change(s.proj, "scripts/node_lib.py", "def verdict():\n    return 1\n", "master красный")
    s.change(s.pkg, "harness/scripts/node_lib.py", "def verdict():\n    return 1\n", "master красный")
    s.logs.mkdir(parents=True, exist_ok=True)
    (s.logs / "mq-master-red.json").write_text(json.dumps(
        {"проба-узла": {"sha": s.sha(), "красна": True, "когда": time.time() - 600}},
        ensure_ascii=False), encoding="utf-8")
    s.change(s.proj, "docs/читаемое.md", "починка читаемого\n", "читаемое")
    branch, wt = s.tree("p1")
    s.change(wt, "scripts/node_lib.py", "# p1\ndef verdict():\n    return 1\n")
    subprocess.run([sys.executable, str(queue), branch, "--json"], capture_output=True, text=True,
                   env=s.env(), cwd=s.base, timeout=600)
    check("М4-1п: ветка с соло, затем узнавание на master без соло",
          ["без_соло=|узел=# p1", "без_соло=проба-узла|узел=def verdict():"], no_recheck_log(s))


def case_master_red(tmp: Path) -> None:
    """М4-1: красная на самом master — соло-повтор не гонится; итог помнится по sha master."""
    # БОЛЬНОЙ СЛУЧАЙ 21.11.2026: с 14:47 master красен по 5 проверкам, каждая подача гнала общий
    # прогон и соло-повтор КАЖДОЙ красной — выбор_с 3286 с на подачу (mq.ворота 21:46).
    # Поломка: очередь не узнаёт красную master — вторая подача снова «без_соло=» пусто; узнаёт
    # на дереве ветки, а не master (узел=# правка); узнаёт каждый раз (лишний вызов gates.sh);
    # память не снимается, когда master тронул файлы проверки (узнавания после сдвига нет);
    # снимается на любом сдвиге master (правка документа — узнавание снова).
    print("М4-1) красная на master — соло не гонится, итог по sha master")
    s = Stand(tmp / "м41")

    def master_node(text: str, message: str) -> None:
        # node_lib.py лежит и в пакете стенда: правка master без пакета — код 7 до ворот.
        s.change(s.proj, "scripts/node_lib.py", text, message)
        s.change(s.pkg, "harness/scripts/node_lib.py", text, message)

    master_node("def verdict():\n    return 1\n", "master красный")
    branch1, wt1 = s.tree("m1")
    s.change(wt1, "scripts/node_lib.py", "# правка 1\ndef verdict():\n    return 1\n")
    code1, data1, _ = s.queue(branch1, "--json")
    master = s.sha()
    # Ветка «не хуже master» сливается; итог красной помнится на её вершине — новом master.
    check("М4-1: первая подача — код 0", 0, code1)
    check("М4-1: ветка с соло, затем узнавание на дереве master без соло",
          ["без_соло=|узел=# правка 1", "без_соло=проба-узла|узел=def verdict():"], no_recheck_log(s))
    check("М4-1: память — проба-узла красна на sha master",
          {"проба-узла": {"sha": master, "красна": True}}, master_memory(s))
    check("М4-1: запись несёт «красны_на_master» [проба-узла]", (["проба-узла"], ["проба-узла"]),
          (data1.get("красны_на_master"), s.last_data().get("красны_на_master")))

    branch2, wt2 = s.tree("m2")
    s.change(wt2, "scripts/node_lib.py", "# правка 2\ndef verdict():\n    return 1\n")
    code2, data2, _ = s.queue(branch2, "--json")
    check("М4-1: вторая подача на слитом master — код 0, один вызов gates.sh без соло для проба-узла",
          (0, ["без_соло=проба-узла|узел=# правка 2"]), (code2, no_recheck_log(s)[2:]))
    check("М4-1: вторая подача — «красны_на_master» [проба-узла]", ["проба-узла"],
          data2.get("красны_на_master"))

    s.change(s.proj, "docs/заметка.md", "сдвиг master документом\n", "документ")
    branch3, wt3 = s.tree("m3")
    s.change(wt3, "scripts/node_lib.py", "# правка 3\ndef verdict():\n    return 1\n")
    s.queue(branch3, "--json")
    check("М4-1: master сдвинут документом — память жива, узнавания нет",
          ["без_соло=проба-узла|узел=# правка 3"], no_recheck_log(s)[3:])

    master_node("# master\ndef verdict():\n    return 1\n", "узел в master")
    branch4, wt4 = s.tree("m4")
    s.change(wt4, "scripts/node_lib.py", "# правка 4\ndef verdict():\n    return 1\n")
    s.queue(branch4, "--json")
    check("М4-1: master тронул файл проверки — память снята, ветка с соло и узнавание заново",
          ["без_соло=|узел=# правка 4", "без_соло=проба-узла|узел=# master"], no_recheck_log(s)[4:])


def case_master_green_remembered(tmp: Path) -> None:
    """М4-1: зелёная на master тоже помнится — красная ветки не гонит master второй раз."""
    # Поломка: память пишет только красные — каждая красная подача при зелёном master платит
    # лишний прогон на master; зелёная записана красной — соло ветки снят на ветке-виновнице.
    print("М4-1з) зелёная на master помнится, соло ветки остаётся")
    s = Stand(tmp / "м41з")
    for name in ("z1", "z2"):
        branch, wt = s.tree(name)
        s.change(wt, "scripts/node_lib.py", f"# {name}\ndef verdict():\n    return 1\n")
        code, data, _ = s.queue(branch, "--json")
        check(f"М4-1з: {name} — код 3, «красны_на_master» []", (3, []), (code, data.get("красны_на_master")))
    # Master гонится без соло (спека шаг2 § 5а.1 п.3), как в М4-1.
    check("М4-1з: обе ветки с соло, master гонялся один раз без соло",
          ["без_соло=|узел=# z1", "без_соло=проба-узла|узел=def verdict():", "без_соло=|узел=# z2"],
          no_recheck_log(s))
    check("М4-1з: память — проба-узла зелёна на master",
          {"проба-узла": {"sha": s.sha(), "красна": False}}, master_memory(s))


SPANS_LOG_STUB = """import os
import runpy
import sys
from pathlib import Path

# Заглушка пишет диапазоны каждого своего запуска и отвечает настоящим выбором.
if __name__ == "__main__":
    spans = [sys.argv[i + 1] for i, arg in enumerate(sys.argv) if arg == "--диапазон"]
    with Path(os.environ["LOG_DIR"], "spans.log").open("a", encoding="utf-8") as log:
        print(" ".join(spans), file=log)
globals().update(runpy.run_path({real!r}, run_name=__name__))
"""


def memory_spans(tmp: Path, label: str, red: bool) -> tuple[int, int]:
    """(код зелёной ветки, сколько раз выбор считан по диапазону «узнавание..master») при одном итоге в памяти."""
    s = Stand(tmp / label)
    queue = queue_with_stub_selection(tmp / f"{label}-копия", SPANS_LOG_STUB)
    s.logs.mkdir(parents=True, exist_ok=True)
    anchor = s.sha()
    (s.logs / "mq-master-red.json").write_text(json.dumps(
        {"проба-узла": {"sha": anchor, "красна": red, "когда": time.time() - 600}}, ensure_ascii=False), encoding="utf-8")
    s.change(s.proj, "docs/заметка.md", "сдвиг master\n", "документ")
    branch, wt = s.tree("p1")
    s.change(wt, "a.txt", "a1\n")
    code, _ = run_copy(s, queue, branch, "--json")
    path = s.logs / "spans.log"
    spans = path.read_text(encoding="utf-8").split() if path.exists() else []
    return code, sum(span.startswith(anchor) for span in spans)


def case_master_memory_green_is_lazy(tmp: Path) -> None:
    """Память без красных master на зелёном круге не сверяется: сверка — ещё один полный выбор."""
    # Одна зелёная запись в памяти стоила бы каждому кругу второго выбора, больше минуты, а нужна она
    # только ветке со своей красной.
    # Поломка: master_verdicts сверяет память всегда; или не сверяет и красную — master краснеет чужим соло.
    print("М4-1л) зелёный итог master сверяется, только когда нужен")
    check("М4-1л: в памяти зелёная — код 0, выбора по сдвигу master нет", (0, 0), memory_spans(tmp, "м41л", False))
    check("М4-1л: в памяти красная — код 0, выбор по сдвигу master один", (0, 1), memory_spans(tmp, "м41л-к", True))


def quarantine_queue(s: Stand, name: str, quarantined_on_branch: bool) -> tuple[int, dict, str]:
    """Ветка красит проба-узла; карантин стенда — на ветке (своя запись) или уже в master."""
    branch, wt = s.tree(name)
    if quarantined_on_branch:
        s.change(wt, "QUARANTINE.txt", "проба-узла\n", "своя запись карантина")
    s.change(wt, "scripts/node_lib.py", f"# {name}\ndef verdict():\n    return 1\n")
    master = s.sha()
    code, data, _ = s.queue(branch, "--json")
    return code, data, master


def case_quarantine_new_red(tmp: Path) -> None:
    """Красная под карантином, зелёная на master, — новая: ветка возвращается с именем гейта."""
    # БОЛЬНОЙ СЛУЧАЙ 03.12.2026: 6 красных вошли в master под карантином master, а поезд судит
    # типовую копию и по карантинным гейтам (у копии карантина нет) — три хода поезда по ~55 мин.
    # Поломка: очередь верит коду ворот 0 (карантин простил); судит своей записью ветки;
    # прощает и красную, зелёную на master; не узнаёт итог master.
    print("кар) красная под карантином, зелёная на master — ветка возвращается")
    for label, own in (("кар-ветка", True), ("кар-master", False)):
        s = Stand(tmp / label)
        if not own:
            s.change(s.proj, "QUARANTINE.txt", "проба-узла\n", "карантин master")
        code, data, master = quarantine_queue(s, "q" + label[-1], own)
        check(f"кар: {label} — код 3, master на месте, ступень выбор, красные [проба-узла], "
              f"красны_на_master []", (3, master, "выбор", ["проба-узла"], []),
              (code, s.sha(), data.get("ступень"), data.get("красные"), data.get("красны_на_master")))


def case_quarantine_red_on_master(tmp: Path) -> None:
    """Красная под карантином, красная и на master, — не новая: ветка сливается."""
    # Поломка: карантинная красная возвращается всегда (master тоже красен — ветка не виновна;
    # держание ждало бы зелёного master до снятия карантина).
    print("кар-м) красная под карантином и на master — слито")
    s = Stand(tmp / "кар-м")
    s.change(s.proj, "QUARANTINE.txt", "проба-узла\n", "карантин master")
    s.change(s.proj, "scripts/node_lib.py", "def verdict():\n    return 1\n", "master красный")
    s.change(s.pkg, "harness/scripts/node_lib.py", "def verdict():\n    return 1\n", "master красный")
    code, data, master = quarantine_queue(s, "qm", False)
    # Итог master судится по памяти: зелёная пачка несёт в отчёт только секунды, не «красны_на_master».
    check("кар-м: код 0, master ушёл вперёд, память — проба-узла красна на master", (0, True, True),
          (code, s.sha() != master, master_memory(s).get("проба-узла", {}).get("красна")))


def case_queue_own_files(tmp: Path) -> None:
    """М4-2: проверка из «очередь_без_входов» выбирается своими файлами, не входами механизма."""
    # Улика 21.11.2026: «обновление» и «население кода» — входы механизма scripts/** (кэш прав:
    # им нужна вся раскладка), и выбор брал их на каждую подачу, 950–2100 с дважды.
    # Поломка: очередь зовёт выбор без --очередь; ключ не читается; правило снимает и свой файл.
    print("М4-2) входы механизма не выбирают проверку из «очередь_без_входов»")
    mech = ("механизмы:\n  - имя: вторая\n    файл: scripts/probe_other.py\n"
            "    входы: ['scripts/**']\n")
    control = Stand(tmp / "м42к")
    control.change(control.proj, "harness/config/mechanisms.yaml", mech)
    branch, wt = control.tree("k")
    control.change(wt, "scripts/tool.py", "правка\n")
    _, data, _ = control.queue(branch, "--json")
    check("М4-2: контроль — без ключа входы механизма выбирают проба-вторая", ["проба-вторая"],
          data.get("выбор"))

    s = Stand(tmp / "м42")
    s.change(s.proj, "harness/config/mechanisms.yaml", mech)
    s.change(s.proj, "harness/config/release-train.yaml",
             s.read("harness/config/release-train.yaml") + "очередь_без_входов: [проба-вторая]\n")
    branch1, wt1 = s.tree("q1")
    tip = s.change(wt1, "scripts/tool.py", "правка\n")
    code1, data1, _ = s.queue(branch1, "--json")
    check("М4-2: правка чужого скрипта — выбор пуст, влито", ([], 0, tip), (data1.get("выбор"), code1, s.sha()))
    branch2, wt2 = s.tree("q2")
    s.change(wt2, "scripts/probe_other.py", "print('вторая, правка')\n")
    _, data2, _ = s.queue(branch2, "--json")
    check("М4-2: правка своего файла проверки — проба-вторая выбрана", ["проба-вторая"], data2.get("выбор"))


# ───────────── lq1: отказ не по вине ветки ─────────────
# Красные до кода: очередь не пересобирает собранные документы при конфликте и не держит заявку с кодом 3 по вине master.

BUILT_DOC = "docs/список.md"
BUILD_STUB = "scripts/build_stub.py"
# Генератор стенда: документ из data/*.txt; --проверить — совпадает ли; каждый зов — в журнал.
BUILD_STUB_TEXT = """import os
import sys
from pathlib import Path

root = Path(__file__).resolve().parent.parent
with open(os.path.join(os.environ["LOG_DIR"], "stub-build.log"), "a", encoding="utf-8") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
text = "".join(f"{p.stem}: {p.read_text(encoding='utf-8').strip()}\\n"
               for p in sorted((root / "data").glob("*.txt")))
target = root / "docs" / "список.md"
if "--проверить" in sys.argv[1:]:
    sys.exit(0 if target.exists() and target.read_text(encoding="utf-8") == text else 1)
target.parent.mkdir(parents=True, exist_ok=True)
target.write_text(text, encoding="utf-8")
"""
# Список «файл → генератор» — данные реестра (поле собирает:, как у update.py), не код очереди.
BUILT_MECHANISMS = f"механизмы:\n- файл: {BUILD_STUB}\n  собирает: {BUILT_DOC}\n"
HELD = "держатся"
RED_NODE = "def verdict():\n    return 1\n"


def commit_files(root: Path, files: dict, message: str) -> str:
    """Несколько файлов одним коммитом: собранный документ едет вместе со своим источником."""
    for rel, text in files.items():
        Stand.write(root, rel, text)
    git(root, "add", "--", *files)
    git(root, "commit", "-qm", message)
    return git(root, "rev-parse", "HEAD").strip()


def built_doc(a: str, b: str) -> str:
    return f"a: {a}\nb: {b}\n"


def built_stand(tmp: Path, name: str, plain_conflict: bool, generator: str = BUILD_STUB_TEXT) -> tuple:
    """Ветка двумя коммитами правит data/a.txt и пересобранный документ, master — data/b.txt и
    документ: смежные строки документа конфликтуют на КАЖДОМ коммите rebase. plain_conflict —
    ветка и master ещё и правят обычный c.txt по-разному. generator — текст генератора стенда.
    → (стенд, ветка, вершина ветки)."""
    s = Stand(tmp / name)
    commit_files(s.proj, {BUILD_STUB: generator, "harness/config/mechanisms.yaml": BUILT_MECHANISMS,
                          "data/a.txt": "a0\n", "data/b.txt": "b0\n", BUILT_DOC: built_doc("a0", "b0")},
                 "собранный документ стенда")
    commit_files(s.pkg, {"harness/" + BUILD_STUB: generator}, "генератор стенда")
    branch, wt = s.tree("built")
    first = {"data/a.txt": "a1\n", BUILT_DOC: built_doc("a1", "b0")}
    if plain_conflict:
        first["c.txt"] = "помощник\n"
    commit_files(wt, first, "ветка: a1")
    tip = commit_files(wt, {"data/a.txt": "a2\n", BUILT_DOC: built_doc("a2", "b0")}, "ветка: a2")
    master_side = {"data/b.txt": "b1\n", BUILT_DOC: built_doc("a0", "b1")}
    if plain_conflict:
        master_side["c.txt"] = "master\n"
    commit_files(s.proj, master_side, "master: b1")
    return s, branch, tip


def case_lq1_built_conflict_rebuilt(tmp: Path) -> None:
    """lq1-а: конфликт только в собранном документе — очередь пересобирает его генератором на
    каждом коммите rebase и сливает."""
    # Поломка: код 1 как сегодня; взята одна сторона без пересборки (в документе нет строки
    # второй стороны); пересобран только последний коммит (у первого документ разошёлся с
    # данными); генератор не из данных реестра (собирает:), а из списка в коде.
    print("lq1-а) конфликт только в собранном документе — пересборка, слито")
    s, branch, _ = built_stand(tmp, "lq1а", plain_conflict=False)
    code, data, _ = s.queue(branch, "--json")
    check("lq1-а: код 0", 0, code)
    check("lq1-а: документ master равен выводу генератора на обеих сторонах", built_doc("a2", "b1"),
          s.read(BUILT_DOC))
    first = git(s.proj, "log", "--format=%H", "--grep=ветка: a1", "master").strip()
    check("lq1-а: и на первом коммите ветки документ пересобран", built_doc("a1", "b1"),
          git(s.proj, "show", f"{first}:{BUILT_DOC}", check=False) if first else "нет коммита")
    proc = subprocess.run([sys.executable, str(s.proj / BUILD_STUB), "--проверить"],
                          env=s.env(), cwd=s.proj, capture_output=True)
    check("lq1-а: генератор --проверить на master = 0", 0, proc.returncode)
    check("lq1-а: отчёт называет пересобранный документ", [BUILT_DOC], data.get("пересобрано"))


def case_lq1_built_and_plain_conflict(tmp: Path) -> None:
    """lq1-б: конфликт в собранном и в обычном файле — прежний код 1. Проба сохранности:
    сегодня зелёная; живость — мутацией «пересобирать, если собранный есть среди конфликтных»."""
    # Поломка: пересборка снимает конфликт собранного и молча берёт сторону обычного файла.
    print("lq1-б) конфликт в собранном и обычном — код 1")
    s, branch, tip = built_stand(tmp, "lq1б", plain_conflict=True)
    master = s.sha()
    code, data, out = s.queue(branch, "--json")
    check("lq1-б: код 1", 1, code)
    check("lq1-б: конфликт — только обычный файл", ["c.txt"], data.get("конфликт"))
    check("lq1-б: собранный документ — в «пересоберёт», не в конфликте", [BUILT_DOC], data.get("пересоберёт"))
    check("lq1-б: вывод объясняет, что документ соберёт очередь", True,
          f"собранные документы {BUILT_DOC} — сторона любая, пересоберёт очередь (генератор: {BUILD_STUB})" in out)
    check("lq1-б: master и ветка на прежних sha", (master, tip), (s.sha(), s.sha(branch)))
    check("lq1-б: пересборки нет в отчёте", [], data.get("пересобрано") or [])


# Генератор, чей документ расходится с данными: --проверить всегда 1.
BUILD_STUB_CHECK_FAILS = BUILD_STUB_TEXT.replace(
    'sys.exit(0 if target.exists() and target.read_text(encoding="utf-8") == text else 1)', "sys.exit(1)")
# Генератор, который сам оставляет маркер конфликта, а --проверить у него честно 0.
BUILD_STUB_MARKER = BUILD_STUB_TEXT.replace('text = "".join(', 'text = "<<<<<<< стенд\\n" + "".join(')


def case_lq1_bad_generator(tmp: Path) -> None:
    """lq1-а2: генератор отказал проверкой или оставил маркер — прежний код 1, rebase снят."""
    # Поломка: --проверить не зовётся (документ, расходящийся с данными, влит); маркер
    # «<<<<<<<» в пересобранном документе не ищется (маркер влит в master).
    print("lq1-а2) генератор: --проверить = 1 или маркер в документе — код 1")
    for label, generator in (("проверить", BUILD_STUB_CHECK_FAILS), ("маркер", BUILD_STUB_MARKER)):
        s, branch, tip = built_stand(tmp, f"lq1а2-{label}", plain_conflict=False, generator=generator)
        master = s.sha()
        code, data, _ = s.queue(branch, "--json")
        check(f"lq1-а2: {label} — код 1, конфликт [документ], пересборки нет", (1, [BUILT_DOC], []),
              (code, data.get("конфликт"), data.get("пересобрано") or []))
        check(f"lq1-а2: {label} — master и ветка на прежних sha", (master, tip), (s.sha(), s.sha(branch)))


# ───────────── Д1/Д2: чистый rebase и смешанный конфликт ─────────────
# Красные до кода: после чистого rebase документ не пересобирался; смешанный конфликт отдавал собранный помощнику.

# Генератор с шапкой «всего: N»: две стороны, добавившие по строке, правят шапку одинаково —
# rebase без конфликта, а верное число — сумма.
BUILD_STUB_COUNT = BUILD_STUB_TEXT.replace(
    'target = root', 'text = f"всего: {text.count(chr(10))}\\n" + text\ntarget = root', 1)
# Генератор, у которого сборка падает, а --проверить честно видит расхождение.
BUILD_STUB_BREAKS = BUILD_STUB_COUNT.replace("target.parent.mkdir(parents=True, exist_ok=True)", "sys.exit(1)", 1)
BASE_ROWS = {"a": "a0", **{f"m{i}": f"m{i}" for i in range(1, 9)}}
REBUILD_SUBJECT = "Очередь слияния: пересборка собранных документов после rebase"


def count_doc(rows: dict) -> str:
    return f"всего: {len(rows)}\n" + "".join(f"{k}: {v}\n" for k, v in sorted(rows.items()))


def rebuild_stand(tmp: Path, name: str, generator: str, master_rows: dict, master_doc: dict) -> tuple:
    """Ветка добавляет data/b.txt (документ у неё верный для неё одной), master — строки
    master_rows (с документом master_doc). → (стенд, ветка, вершина ветки)."""
    s = Stand(tmp / name)
    data = {f"data/{k}.txt": f"{v}\n" for k, v in BASE_ROWS.items()}
    commit_files(s.proj, {BUILD_STUB: generator, "harness/config/mechanisms.yaml": BUILT_MECHANISMS,
                          **data, BUILT_DOC: count_doc(BASE_ROWS)}, "собранный документ стенда")
    commit_files(s.pkg, {"harness/" + BUILD_STUB: generator}, "генератор стенда")
    branch, wt = s.tree("rebuild")
    tip = commit_files(wt, {"data/b.txt": "b\n", BUILT_DOC: count_doc({**BASE_ROWS, "b": "b"})}, "ветка: b")
    commit_files(s.proj, {**{f"data/{k}.txt": f"{v}\n" for k, v in master_rows.items()},
                          **master_doc}, "master: правка")
    return s, branch, tip


def master_added(rows: dict) -> tuple:
    """(строки, файл документа) мастера: добавил строки rows, документ у него верный для него."""
    full = {**BASE_ROWS, **rows}
    return rows, {BUILT_DOC: count_doc(full)}


def case_rebuild_after_clean_rebase(tmp: Path) -> None:
    """Д1: rebase чистый, но документ разошёлся с данными двух сторон — очередь пересобирает
    его коммитом поверх ветки, в master документ равен сборке."""
    # Поломка: пересборки после чистого rebase нет (документ влит с шапкой «10», верно «11»);
    # пересборка есть, но коммита нет (документ не в master); путь не в «пересобрано».
    print("Д1) чистый rebase, документ разошёлся — пересборка коммитом очереди")
    rows, doc = master_added({"y": "y"})
    s, branch, tip = rebuild_stand(tmp, "д1", BUILD_STUB_COUNT, rows, doc)
    code, data, _ = s.queue(branch, "--json")
    full = {**BASE_ROWS, "b": "b", "y": "y"}
    check("Д1: код 0", 0, code)
    check("Д1: документ master равен сборке по данным обеих сторон", count_doc(full), s.read(BUILT_DOC))
    proc = subprocess.run([sys.executable, str(s.proj / BUILD_STUB), "--проверить"],
                          env=s.env(), cwd=s.proj, capture_output=True)
    check("Д1: генератор --проверить на master = 0", 0, proc.returncode)
    check("Д1: отчёт называет пересобранный документ", [BUILT_DOC], data.get("пересобрано"))
    subjects = git(s.proj, "log", "--format=%s", "master").splitlines()
    check("Д1: коммит пересборки в master один", 1, subjects.count(REBUILD_SUBJECT))
    check("Д1: он поверх коммита ветки", "ветка: b", subjects[subjects.index(REBUILD_SUBJECT) + 1])


def case_rebuild_generator_fails(tmp: Path) -> None:
    """Д1б: генератор падает на пересборке — код 3, master и ветка помощника на прежних sha."""
    # Поломка: сбой генератора глотается (документ с неверной шапкой влит); сбой даёт код 1 или
    # исключение вместо 3; ветка помощника сдвинута.
    print("Д1б) генератор падает на пересборке — код 3, ветка цела")
    rows, doc = master_added({"y": "y"})
    s, branch, tip = rebuild_stand(tmp, "д1б", BUILD_STUB_BREAKS, rows, doc)
    master = s.sha()
    code, data, out = s.queue(branch, "--json")
    check("Д1б: код 3", 3, code)
    check("Д1б: причина названа «пересборка: <генератор>»", True, f"пересборка: {BUILD_STUB}" in out)
    check("Д1б: master и ветка на прежних sha", (master, tip), (s.sha(), s.sha(branch)))


def case_rebuild_failure_named(tmp: Path) -> None:
    """Д1г: упавший генератор назван кодом и хвостом вывода — в отказе и в журнале, секрет под маской."""
    # Поломка: пересборка упала, а почему — не узнать: вывод и код генератора выброшены.
    print("Д1г) генератор упал — код и хвост вывода в отказе и журнале")
    secret = "ghp_" + "a1B2" * 9
    breaks = f'(print("нет файла данных {secret}", file=sys.stderr), sys.exit(7))'
    rows, doc = master_added({"y": "y"})
    clean = rebuild_stand(tmp, "д1г", BUILD_STUB_BREAKS.replace("sys.exit(1)", breaks, 1), rows, doc)
    text = BUILD_STUB_TEXT.replace("target.parent.mkdir(parents=True, exist_ok=True)", breaks, 1)
    for label, want, (s, branch, _) in (("после rebase", 3, clean),
                                        ("в конфликте", 1, built_stand(tmp, "д1г-к", False, text))):
        code, _, out = s.queue(branch, "--json")
        check(f"Д1г: {label} — код и причина в отказе", (want, True, True), (code, "код 7" in out, "нет файла данных" in out))
        said = [r["data"] for r in s.rows() if r.get("event") == "mq.пересборка-упала"]
        check(f"Д1г: {label} — генератор и причина в журнале", (True, True),
              (BUILD_STUB in str(said), "код 7: нет файла данных" in str(said)))
        check(f"Д1г: {label} — секрета нет ни там, ни там", (False, False), (secret in out, secret in str(said)))


def case_rebuild_marks_named(tmp: Path) -> None:
    """Д1д: сборщик вернул 0, а метки конфликта в документе остались — отказ и журнал называют файл."""
    # Поломка: оба зова сборщика зелёные, отказ молчит о причине: метки из коммита ветки ищут руками.
    print("Д1д) метки конфликта в собранном документе — файл назван")
    s, branch, _ = built_stand(tmp, "д1д", False, BUILD_STUB_MARKER)
    code, _, out = s.queue(branch, "--json")
    want = f"метки конфликта остались в {BUILT_DOC}"
    check("Д1д: код 1, файл с метками назван", (1, True), (code, want in out))
    check("Д1д: и в журнале", True,
          want in str([r["data"] for r in s.rows() if r.get("event") == "mq.пересборка-упала"]))


def case_rebuild_fresh_doc_untouched(tmp: Path) -> None:
    """Д1в: документ свежий — коммита пересборки нет, «пересобрано» пусто."""
    # Поломка: коммит пересборки делается всегда (пустой или повторный); путь попадает в отчёт
    # без пересборки.
    print("Д1в) документ свежий — лишнего коммита нет")
    s, branch, tip = rebuild_stand(tmp, "д1в", BUILD_STUB_COUNT, {}, {"other.txt": "чужое\n"})
    code, data, _ = s.queue(branch, "--json")
    check("Д1в: код 0", 0, code)
    check("Д1в: «пересобрано» пусто", [], data.get("пересобрано"))
    check("Д1в: коммита пересборки нет", 0, git(s.proj, "log", "--format=%s", "master").splitlines().count(REBUILD_SUBJECT))
    check("Д1в: документ — как у ветки", count_doc({**BASE_ROWS, "b": "b"}), s.read(BUILT_DOC))


def master_change(s: Stand, rel: str, text: str, message: str) -> None:
    """Правка scripts/ в master и в пакете: без пакета подача упала бы кодом 7 до ворот."""
    s.change(s.proj, rel, text, message)
    s.change(s.pkg, "harness/" + rel, text, message)


def held_names(s: Stand) -> list:
    return [read_json(mq_dir(s, HELD) / n).get("ветка") for n in mq_names(s, HELD)]


def held_request(s: Stand) -> dict:
    """Единственная держимая заявка стенда ({} — нет ни одной или их несколько)."""
    names = mq_names(s, HELD)
    return read_json(mq_dir(s, HELD) / names[0]) if len(names) == 1 else {}


def queued_names(s: Stand) -> list:
    return [read_json(mq_dir(s, "заявки") / n).get("ветка") for n in mq_names(s, "заявки")]


# Починка проба-узла: проба зовёт узел, но итог — 0. Правит файл пробы, не node_lib.py ветки.
FIXED_PROBE = GRAPH_FILES["scripts/probe_node.py"].replace(
    "sys.exit(node_lib.verdict())", "node_lib.verdict()\nsys.exit(0)")


def case_lq1_blameless_merged(tmp: Path) -> None:
    """lq1-в: все красные красны и на master — ветка «не хуже master» сливается (18.12: держание
    до 24 ч стопорило и ветку-починку), одна строка mq.слито, в держатся/ не ложится."""
    # Поломка: заявка теряется или ложится в держатся/ (код 11) — ветка ждёт чужой починки master.
    print("lq1-в) красное только master'а — ветка слита")
    s = Stand(tmp / "lq1в")
    master_change(s, "scripts/node_lib.py", RED_NODE, "master красный")
    branch, wt = s.tree("foreign")
    s.change(wt, "scripts/node_lib.py", "# правка ветки\n" + RED_NODE)
    code, data, _ = s.queue(branch, "--json")
    check("lq1-в: код 0, красны_на_master [проба-узла]", (0, ["проба-узла"]),
          (code, data.get("красны_на_master")))
    check("lq1-в: правка ветки в master, держатся/ пуст", (True, []),
          (s.read("scripts/node_lib.py").startswith("# правка ветки"), held_names(s)))
    check("lq1-в: одна строка mq.слито, mq.держится нет", (1, 0),
          (len(rows_of(s, branch, "mq.слито")), len(rows_of(s, branch, "mq.держится"))))


def case_lq1_blameless_pack_no_bisect(tmp: Path) -> None:
    """lq1-п: пачка красна только по красным master — бисекции нет, слита вся пачка."""
    # БОЛЬНОЙ СЛУЧАЙ 02.12.2026: пачка из 5 красна по 14 проверкам, все 14 красны и на master
    # (узнавание 17:23); бисекция гнала префиксы 3, 2, 1 по 50–110 мин — каждый несёт те же
    # красные master, виновной быть не может. Очередь стояла 4 ч, 9 заявок ждали.
    # Поломка: бисекция после безвинного прогона (вызовов выбора 4, а не 2); слита только
    # часть, остальные назад в очередь — и следующая пачка снова краснеет на тех же красных.
    print("lq1-п) пачка красна только по master — без бисекции, слита вся")
    s = Stand(tmp / "lq1п")
    set_conf(s, MERGE_QUEUE_BATCH_MAX="3")
    master_change(s, "scripts/node_lib.py", RED_NODE, "master красный")
    # Свой вход пробы на ветку: ветки с общим файлом в одну пачку не идут (П3).
    master_change(s, "scripts/node_lib2.py", "# второй узел\n", "второй узел")
    probe = s.read("scripts/probe_node.py").replace("import node_lib\n", "import node_lib\nimport node_lib2\n")
    master_change(s, "scripts/probe_node.py", probe, "проба зовёт второй узел")
    trees = [s.tree(f"lq1p{k}") for k in range(3)]
    for (_, wt), rel in zip(trees, ("scripts/node_lib.py", "scripts/probe_node.py", "scripts/node_lib2.py")):
        s.change(wt, rel, s.read(rel, wt).replace("\n", "\n# ветка\n", 1))
    res = submit_batch(s, "lq1-п", [b for b, _ in trees])
    check("lq1-п: коды 0, 0, 0", [0, 0, 0], [res[b][0] for b, _ in trees])
    calls = [line for line in s.gates_sh_log() if line.startswith("только=")]
    check("lq1-п: выбор гнан дважды — пачка и узнавание на master, бисекции нет", 2, len(calls))
    check("lq1-п: у каждой одна строка mq.слито, держатся/ пуст", ([1] * 3, []),
          ([len(rows_of(s, b, "mq.слито")) for b, _ in trees], held_names(s)))
    check("lq1-п: у каждой «красны_на_master» [проба-узла]", [["проба-узла"]] * 3,
          [res[b][1].get("красны_на_master") for b, _ in trees])


def case_lq1_own_fault_not_held(tmp: Path) -> None:
    """lq1-е: код 3 по вине ветки (своя красная, в том числе рядом с красной master) — не
    держится. Проба сохранности: сегодня не держится ничего; живость — мутацией «держать при
    непустом пересечении» вместо «все красные красны на master»."""
    print("lq1-е) код 3 по вине ветки — не держится")
    s = Stand(tmp / "lq1е")
    branch, wt = s.tree("own")
    s.change(wt, "scripts/node_lib.py", "# своя поломка\n" + RED_NODE)
    code, data, _ = s.queue(branch, "--json")
    check("lq1-е: своя красная — код 3, красны_на_master [], не держится", (3, [], None, []),
          (code, data.get("красны_на_master"), data.get("держится") or None, held_names(s)))

    s = Stand(tmp / "lq1е-смесь")
    master_change(s, "scripts/node_lib.py", RED_NODE, "master красный")
    branch, wt = s.tree("mixed")
    s.change(wt, "scripts/node_lib.py", "# правка\n" + RED_NODE)
    s.change(wt, "scripts/probe_other.py", "import sys\nsys.exit(1)\n")
    code, data, _ = s.queue(branch, "--json")
    check("lq1-е: смесь — код 3, на master красна только проба-узла", (3, ["проба-узла"]),
          (code, data.get("красны_на_master")))
    check("lq1-е: смесь — не держится, строки mq.держится нет", (None, [], 0),
          (data.get("держится") or None, held_names(s), len(rows_of(s, branch, "mq.держится"))))


def case_lq1_unrun_not_held(tmp: Path) -> None:
    """lq1-л (MINOR-2 ревью фазы 0): имя «выбрано, не прогнано» — не красная на master. Его не
    гонят на master, заявка не держится: код 3, причина «не прогнано», имя — в «не_прогнано»."""
    # Поломка: red_names кладёт не прогнанное в «красные», learn_master гонит его на master, там
    # оно тоже не прогнано — «красна и на master», blameless → заявка держится до зелёного master,
    # которого для этого имени не будет (держание до потолка и срока на каждой подаче).
    print("lq1-л) выбрано, не прогнано — не держится, на master не гонится")
    s = Stand(tmp / "lq1л")
    branch, _ = branch_probe_node(s, "unrun")
    code, data, _ = s.queue(branch, "--json", MQ_STUB_UNRUN="проба-узла")
    check("lq1-л: код 3, причина «не прогнано», не_прогнано [проба-узла]",
          (3, "не прогнано", ["проба-узла"]), (code, data.get("причина"), data.get("не_прогнано")))
    check("lq1-л: на master не гонялось — выбор звался один раз", ["только=проба-узла"],
          selection_calls(s))
    check("lq1-л: красны_на_master пусто, не держится, строки mq.держится нет", ([], None, [], 0),
          (data.get("красны_на_master") or [], data.get("держится") or None, held_names(s),
           len(rows_of(s, branch, "mq.держится"))))


def case_selection_fails_unnamed(tmp: Path) -> None:
    """Ворота выбора вышли не нулём без строки красной проверки (беда карантина: запись на карточку,
    ушедшую в архив) — отказ не «красные» с пустым списком, а «сбой ступени» с кодом и хвостом."""
    # Поломка: причина «красные» при «красные» [] — ветку некому чинить, повод не назван (06.12:
    # 7 отказов подряд, каждый прогон выбора — код 1, красных 0, «бед карантина 1»); код ступени
    # или хвост вывода не в записи — журнал слиятеля пуст, причину не прочесть.
    print("сс) выбор вышел кодом 1 без красной — «сбой ступени», код и хвост в записи")
    s = Stand(tmp / "сс")
    branch, _ = branch_probe_node(s, "unnamed")
    code, data, _ = s.queue(branch, "--json", MQ_STUB_QUAR_BAD="1")
    check("сс: код 3, причина «сбой ступени», красных нет, код ступени 1",
          (3, "сбой ступени", [], 1), (code, data.get("причина"), data.get("красные"), data.get("код_ступени")))
    check("сс: хвост вывода несёт строку беды карантина", True,
          any("ПЛОХО · карантин" in line for line in data.get("хвост") or []))
    check("сс: журнал merge-queue.jsonl несёт те же причину и хвост", ("сбой ступени", data.get("хвост")),
          (s.last_data().get("причина"), s.last_data().get("хвост")))
    check("сс: не держится — беда не красная на master", (None, []), (data.get("держится"), held_names(s)))


STUB_MEMORY = """#!/usr/bin/env bash
printf '%s\\n' "${MERGE_QUEUE_LOCK_HELD:-нет}" >> "$LOG_DIR/stub-memory.log"
git add -- память && git commit -qm "Сохранил в git файлы памяти" -- память
"""


def case_memory_before_pack(tmp: Path) -> None:
    # Поломка: очередь не зовёт демона памяти перед пачкой — под её замком он откладывает
    # коммит, и пачки подряд держали бы память без конца (30.11 03:37–07:0x).
    print("пм) память, отложенная замком, — коммитом очереди до пачки")
    s = Stand(tmp / "пм")
    s.change(s.proj, "harness/demons/memory-commit.sh", STUB_MEMORY, "демон памяти стенда")
    branch, wt = s.tree("pm")
    s.change(wt, "a.txt", "a1\n", "правка ветки")
    s.write(s.proj, "память/ORDERS.md", "указание\n")
    results = submit_batch(s, "пм", [branch])
    check("пм: код 0", 0, results[branch][0])
    log = s.logs / "stub-memory.log"
    check("пм: демона памяти звали с замком очереди", [str(s.logs / "merge-queue.lock")],
          log.read_text(encoding="utf-8").split() if log.exists() else [])
    subjects = git(s.proj, "log", "--format=%s", "master").splitlines()[:2]
    check("пм: память в master до слитой ветки", ["правка ветки", "Сохранил в git файлы памяти"],
          subjects)
    check("пм: память до пачки — ворота один раз", 1, len(s.gate_blocks()))


# ───── очередь без повторных кругов: красные до кода ─────


def live_release(s: Stand) -> subprocess.Popen:
    """Знак «выпуск ждёт» с pid живого процесса — как его кладёт publish.sh."""
    release = subprocess.Popen(["sleep", "300"])
    mq_dir(s).mkdir(parents=True, exist_ok=True)
    (mq_dir(s) / "выпуск-ждёт").write_text(f"{release.pid} {int(time.time())}\n", encoding="utf-8")
    return release


def case_duty_yields_to_release(tmp: Path) -> None:
    """0а: под знаком выпуска дежурный (`--дослужить`) замок не берёт: сирота не возвращается,
    заявка не забирается."""
    # Обманет: проверка знака в merge_released при её отсутствии в serve_orphans — кольца нет,
    # и только сирота с «сирота: 0» видит, что дежурный брал замок (resolve_orphans звался).
    print("0а-д) знак выпуска — дежурный не берёт замок")
    s = Stand(tmp / "0а-д")
    bx, wx = s.tree("0ad-x")
    s.change(wx, "a.txt", "a-0ad\n")
    by, wy = s.tree("0ad-y")
    tip_y = s.change(wy, "b.txt", "b-0ad\n")
    write_request(s, "заявки", bx, wx)
    write_request(s, "взяты", by, wy, слиятель=999999, orig_sha=tip_y)
    master = s.sha()
    release = live_release(s)
    try:
        code, _, _ = collect(spawn(s, "--дослужить"), timeout=10)
        check("0а-д: --дослужить вышел с кодом 0 за 10 с (не «висит»)", 0, code)
        check("0а-д: заявка в заявки/", [bx], queued_names(s))
        orphans = [read_json(mq_dir(s, "взяты") / n) for n in mq_names(s, "взяты")]
        check("0а-д: сирота во взяты/ с «сирота: 0» — замок не брался",
              [(by, 0)], [(r.get("ветка"), r.get("сирота")) for r in orphans])
        check("0а-д: строк mq.возврат 0, master на месте",
              (0, master), (len(rows_of(s, bx, "mq.возврат")) + len(rows_of(s, by, "mq.возврат")), s.sha()))
    finally:
        release.kill()
        release.wait()


JUDGE_ROUND_ANCHOR = "def judge_round(ctx: Context, base: str, chain: list, pack: list, last) -> tuple:\n"


def queue_crashing_round(tmp: Path) -> Path | None:
    """Копия механизма, у которой круг падает: первой строкой тела judge_round — исключение.
    Двери «упасть в круге» в боевом коде нет и не нужно; судимый код (send_back, счётчики,
    предел) в копии тот же. Копия берётся с QUEUE — дверь мутаций идёт сквозь. None — якорь
    не найден ровно раз: переименование функции не должно делать пробу пустой."""
    return queue_with_insert(tmp / "mq-crash-round", JUDGE_ROUND_ANCHOR,
                             '    raise RuntimeError("проба: круг упал")\n')


def run_copy(s: Stand, queue: Path, *args: str, timeout: float = 300, **extra: str) -> tuple:
    """(код, вывод) копии механизма; cwd — не проект; не уложилась в timeout — код «висит»."""
    try:
        proc = subprocess.run([sys.executable, str(queue), *args], capture_output=True, text=True,
                              env=s.env(**extra), cwd=s.base, timeout=timeout)
    except subprocess.TimeoutExpired:
        return "висит", ""
    return proc.returncode, proc.stdout + proc.stderr


def return_fields(row: dict) -> tuple:
    """(причина_возврата, возвратов_хвостом, уступок_выпуску, падений, попыток) строки mq.возврат."""
    data = row.get("data") or {}
    return tuple(data.get(k) for k in ("причина_возврата", "возвратов_хвостом", "уступок_выпуску",
                                       "падений", "попыток"))


def case_return_reason_release(tmp: Path) -> None:
    """0: возврат уступкой выпуску несёт причину «выпуск» и свой счётчик; «попыток» — сумма,
    как была (её читают разборы журнала)."""
    # Обманет: мутация «все три вызова с причиной хвост» — её ловит «выпуск» здесь.
    print("0-в) причина возврата: уступка выпуску")
    s = Stand(tmp / "0-в")
    trees = [s.tree(x) for x in ("0v-a", "0v-b")]
    s.change(trees[0][1], "a.txt", "a-0v\n")
    s.change(trees[1][1], "GATE_RED", "красная\n")
    release = subprocess.Popen(["sleep", "300"])
    procs = []
    try:
        with HeldLock(s, pulse=True) as held:
            for branch, _ in trees:
                procs.append(spawn(s, branch, "--json", MQ_STUB_RELEASE_PID=str(release.pid)))
                want = len(procs)
                wait_for(lambda: held.beat() or len(mq_names(s, "заявки")) >= want, QUEUED_WAIT)
        yielded = wait_for(lambda: len(mq_names(s, "заявки")) == 2 and bool(s.gate_blocks())
                           and lock_free(s), 120, tuple(procs))
        check("0-в: стенд — пачка уступила, обе заявки назад", True, yielded)
        rows = [rows_of(s, b, "mq.возврат") for b, _ in trees]
        check("0-в: у обеих первая строка mq.возврат — причина «выпуск», хвостом 0, уступок 1, "
              "падений 0, попыток 1", [("выпуск", 0, 1, 0, 1)] * 2,
              [return_fields(r[0]) if r else None for r in rows])
    finally:
        release.kill()
        release.wait()
    check("0-в: знак мёртв — пачка доведена: 0, 3", [0, 3], [collect(p)[0] for p in procs])


def case_return_reason_crash(tmp: Path) -> None:
    """0: возврат падением слиятеля несёт причину «исключение» и счётчик «падений»."""
    # Обманет: мутация «все три вызова с причиной хвост» — её ловит «исключение» здесь.
    print("0-и) причина возврата: исключение в круге")
    s = Stand(tmp / "0-и")
    queue = queue_crashing_round(tmp / "0-и-копия")
    check("0-и: якорь judge_round в механизме найден ровно раз", True, queue is not None)
    if queue is None:
        return
    branch, wt = s.tree("0i")
    s.change(wt, "a.txt", "a-0i\n")
    code, out = run_copy(s, queue, branch, "--json", timeout=120)
    check("0-и: стенд — подача кодом 6, трасса круга в выводе", (6, True), (code, "проба: круг упал" in out))
    check("0-и: заявка вернулась в заявки/", [branch], queued_names(s))
    rows = rows_of(s, branch, "mq.возврат")
    check("0-и: строка mq.возврат — причина «исключение», хвостом 0, уступок 0, падений 1, попыток 1",
          ("исключение", 0, 0, 1, 1), return_fields(rows[0]) if rows else None)


def case_return_reason_tail(tmp: Path) -> None:
    """0 (В-5 ревью): возврат хвостом за виновной несёт причину «хвост»."""
    # Обманет: мутация «вызов в settle_rest с причиной исключение» — без этой третьей ветки
    # две пробы выше её не видят.
    print("0-х) причина возврата: хвост за виновной")
    s = Stand(tmp / "0-х")
    (ba, wa), (bb, wb) = s.tree("0x-a"), s.tree("0x-b")
    red_selection(s, wa)
    s.change(wb, "a.txt", "a-0x\n")
    res = submit_batch(s, "0-х", [ba, bb])
    check("0-х: стенд — коды A 3, B 0", [3, 0], [res[ba][0], res[bb][0]])
    rows = rows_of(s, bb, "mq.возврат")
    check("0-х: первая строка mq.возврат B — причина «хвост», хвостом 1, уступок 0, падений 0, попыток 1",
          ("хвост", 1, 0, 0, 1), return_fields(rows[0]) if rows else None)


READERS_NAMED_STUB = STUB_TOUCHES + """\
# Отказ «читатели:» вместе со строкой имён читателей (флаг --читатели-имена); иначе — настоящий.
if __name__ == "__main__" and touches("docs/читаемое.md"):
    print("читатели: docs/читаемое.md — 9 проверок, судит полный прогон", file=sys.stderr)
    print("читатели-имена: docs/читаемое.md — @@ИМЕНА@@", file=sys.stderr)
    print("")
    sys.exit(0)
globals().update(runpy.run_path({real!r}, run_name=__name__))
"""


def readers_named_log(tmp: Path, label: str, readers: str) -> list:
    """Стенд case_master_memory_full_run, но выбор называет читателей docs/читаемое.md.
    → строки «без_соло=…|узел=…» заглушки gates.sh."""
    s = Stand(tmp / label)
    queue = queue_with_stub_selection(tmp / f"{label}-копия", READERS_NAMED_STUB.replace("@@ИМЕНА@@", readers))
    s.change(s.proj, "scripts/node_lib.py", "def verdict():\n    return 1\n", "master красный")
    s.change(s.pkg, "harness/scripts/node_lib.py", "def verdict():\n    return 1\n", "master красный")
    s.logs.mkdir(parents=True, exist_ok=True)
    (s.logs / "mq-master-red.json").write_text(json.dumps(
        {"проба-узла": {"sha": s.sha(), "красна": True, "когда": time.time() - 600}},
        ensure_ascii=False), encoding="utf-8")
    s.change(s.proj, "docs/читаемое.md", "правка читаемого\n", "читаемое")
    branch, wt = s.tree("p1")
    s.change(wt, "scripts/node_lib.py", "# p1\ndef verdict():\n    return 1\n")
    run_copy(s, queue, branch, "--json")
    return no_recheck_log(s)


def case_master_memory_readers_named(tmp: Path) -> None:
    """1(в), В-6 ревью: файл сверх потолка читателей сбрасывает только итоги своих читателей.
    05.12: коммиты STATE.md и память/* сбрасывали все итоги master — «двери согласия»
    узнавалась заново, держимые шли полным кругом."""
    # Обманет: стенд, где красная X читает задетый файл, — поэтому вторая половина: X среди
    # читателей — итог сброшен, узнавание на master есть (зелёная и до кода).
    print("М4-1и) читатели названы — сброс только их итогов")
    check("М4-1и: X не читает задетый файл — итог перенесён, узнавания на master нет",
          ["без_соло=проба-узла|узел=# p1"],
          readers_named_log(tmp, "м41и", "проба-вторая|тяжёлая-проба"))
    check("М4-1и: X среди читателей задетого файла — итог сброшен, узнавание на master",
          ["без_соло=|узел=# p1", "без_соло=проба-узла|узел=def verdict():"],
          readers_named_log(tmp, "м41и-x", "проба-вторая|проба-узла"))


EARLY_NAME = "0000000000000000000-{k}.json"   # раньше имени заявки подачи (<time_ns>-<pid>.json)
LATE_NAME = "9999999999999999999-{k}.json"    # позже


def put_request(s: Stand, name: str, branch: str, tree: Path) -> None:
    """Заявка под заданным именем: имя решает место в пачке (list_names сортирует)."""
    body = {"ветка": branch, "дерево": str(tree), "pid": 999999,
            "подано": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()), "попыток": 0,
            "одна": False, "слиятель": None, "orig_sha": None, "сирота": 0}
    mq_dir(s, "заявки").mkdir(parents=True, exist_ok=True)
    (mq_dir(s, "заявки") / name).write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")


def tail_limit(tmp: Path, label: str, limit: int, **conf: str) -> None:
    """Хвост B за новой виновной A_k каждый круг (В-2 ревью: без новой подачи виновной B второй
    раз хвостом не стал бы). B подан с паузой перед каждым забором; на паузе проба кладёт A_k
    с именем раньше B и размер пачки 2 (красная пачка режет его вдвое). После limit хвостов
    A_{limit+1} кладётся ПОСЛЕ B: без «одна» пачка [B, A] слила бы B зелёным префиксом."""
    s = Stand(tmp / label)
    set_conf(s, MERGE_QUEUE_BATCH_MIN="2", **conf)
    guilty = [s.tree(f"{label}-a{k}") for k in range(1, limit + 2)]
    for _, wt in guilty:
        red_selection(s, wt)
    bb, wb = s.tree(f"{label}-b")
    s.change(wb, "b.txt", f"b-{label}\n")
    mark = pause_mark(s, "перед_забором")
    proc = spawn(s, bb, "--json", MQ_TEST_PAUSE="перед_забором:5")
    paused = 0
    for k, (ba, wa) in enumerate(guilty, start=1):
        if not wait_for(mark.exists, MARK_WAIT, (proc,)):
            break
        put_request(s, (EARLY_NAME if k <= limit else LATE_NAME).format(k=k), ba, wa)
        put_batch_size(s, 2)
        mark.unlink()
        paused += 1
    code, _, _ = collect(proc, timeout=300)
    check(f"{label}: стенд — {limit + 1} пауз перед забором, B влита", (limit + 1, 0), (paused, code))
    results = results_by_branch(s)
    check(f"{label}: стенд — виновные A1…A{limit} осуждены кодом 3", [3] * limit,
          [(results.get(b) or {}).get("код") for b, _ in guilty[:limit]])
    backs = rows_of(s, bb, "mq.возврат")
    check(f"{label}: строк mq.возврат B — {limit}, у последней «одна: true»", (limit, True),
          (len(backs), ((backs[-1].get("data") or {}).get("одна") if backs else None)))
    merged = rows_of(s, bb, "mq.слито")
    check(f"{label}: B слита пачкой из одной себя", [bb],
          ((merged[-1].get("data") or {}).get("пачка") or {}).get("ветки") if merged else None)


def case_tail_limit_alone(tmp: Path) -> None:
    """2: хвост после MERGE_QUEUE_RETURN_LIMIT (умолчание 3) возвратов судится один."""
    # Обманет: проба без новой подачи виновной перед каждым кругом (закрыто В-2: A_k на паузе).
    print("2-х) хвост трижды — следующий круг один")
    tail_limit(tmp, "2х", 3)


def case_tail_limit_from_key(tmp: Path) -> None:
    """2: предел берётся из ключа MERGE_QUEUE_RETURN_LIMIT."""
    # Обманет: ничего — мутация «константа 3 вместо ключа» даёт 3 строки, а не 2.
    print("2-к) предел возвратов из ключа: 2")
    tail_limit(tmp, "2к", 2, MERGE_QUEUE_RETURN_LIMIT="2")


def alert_calls(s: Stand, prefix: str) -> list:
    """Доводы вызовов заглушки alert-task.py, начинающиеся с prefix."""
    log = s.logs / "alert-calls.jsonl"
    calls = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
    return [a for c in calls for a in c if a.startswith(prefix)]


def case_crash_limit_held_alarm(tmp: Path) -> None:
    """2, В-1 ревью: слиятель упал на заявке трижды — заявка в держатся/ с причиной «падение»,
    одна карточка тревоги по трассе (тип исключения и функция последнего кадра) через дежурного:
    alert-task.py отказывает зову из сессии, а слиятель — чаще всего подача помощника."""
    # Обманет: ключ карточки по ветке — вызов назван не тем ключом; падение назад в заявки/ —
    # заявки/ не пуст; уборка возвращает «падение» на сдвиге master — проверка --убрать.
    print("2-п) три падения — держится, одна карточка")
    s = Stand(tmp / "2-п")
    queue = queue_crashing_round(tmp / "2-п-копия")
    check("2-п: якорь judge_round в механизме найден ровно раз", True, queue is not None)
    if queue is None:
        return
    branch, wt = s.tree("2p")
    s.change(wt, "a.txt", "a-2p\n")
    codes = [run_copy(s, queue, branch, "--json", timeout=120)[0] for _ in range(3)]
    check("2-п: стенд — три подачи, каждая код 6", [6, 6, 6], codes)
    request = held_request(s)
    check("2-п: заявка в держатся/ с причиной «падение», падений 3; заявки/ пуст",
          ([branch], "падение", 3, []),
          (held_names(s), request.get("причина"), request.get("падений"), queued_names(s)))
    check("2-п: одна метка тревоги", 1, len(mq_names(s, "тревоги")))
    Stand.write(s.proj, "scripts/alert-task.py", STUB_ALERT)
    key = "--key=merge-queue:crash:RuntimeError:judge_round"
    code, _ = run_copy(s, queue, "--дослужить", timeout=60)
    check("2-п: дежурный — код 0, один вызов alert-task с ключом по трассе, метка снята",
          (0, [key], []), (code, alert_calls(s, "--key=merge-queue:crash"), mq_names(s, "тревоги")))
    run_copy(s, queue, "--дослужить", timeout=60)
    check("2-п: второй обход — новых вызовов нет", [key], alert_calls(s, "--key=merge-queue:crash"))
    s.change(s.proj, "docs/сдвиг.md", "сдвиг master\n", "сдвиг master")
    # --убрать зовёт release_held всегда; дежурный при пустых заявки/ и взяты/ его не зовёт —
    # проверка через него была бы пустой.
    code, _ = run_copy(s, queue, "--убрать", timeout=60)
    check("2-п: сдвиг master и --убрать — заявка в держатся/, не в заявки/ (не кольцо)",
          (0, [branch], []), (code, held_names(s), queued_names(s)))


def spawn_copy(s: Stand, queue: Path, *args: str) -> subprocess.Popen:
    """Подача копией механизма фоном — как spawn, но не боевой QUEUE."""
    return subprocess.Popen([sys.executable, str(queue), *args], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, env=s.env(), cwd=s.base)


def case_crash_limit_waiter_exits(tmp: Path) -> None:
    """2, Б-2 ревью кода: пачка из двух веток упала в третий раз — обе в держатся/, и подача
    ветки, которую слиятель не обслуживал, получает итог 6 сразу. Без итога она видела
    «держатся», брала свободный замок, serve выходил сразу — и так по кругу до срока держания
    (24 ч), а её пульс прятал от других подач настоящую остановку очереди."""
    # Обманет: пачка из одной (2-п) — подача там сама слиятель, Stop(6) выводит её без итога.
    print("2-пж) падение пачки из двух — вторая подача выходит с итогом 6")
    s = Stand(tmp / "2-пж")
    queue = queue_crashing_round(tmp / "2-пж-копия")
    check("2-пж: якорь judge_round в механизме найден ровно раз", True, queue is not None)
    if queue is None:
        return
    trees = [s.tree(x) for x in ("2pw-a", "2pw-b")]
    for k, (_, wt) in enumerate(trees):
        s.change(wt, f"w{k}.txt", f"w{k}-2pw\n")
        write_request(s, "заявки", trees[k][0], wt, попыток=2, падений=2)
    procs = [spawn_copy(s, queue, branch, "--json") for branch, _ in trees]
    codes = [collect(p, timeout=60)[0] for p in procs]
    check("2-пж: обе подачи вышли кодом 6 за 60 с (не «висит»)", [6, 6], codes)
    results = results_by_branch(s)
    check("2-пж: обе в держатся/, у обеих итог 6",
          (sorted(b for b, _ in trees), [6, 6]),
          (sorted(held_names(s)), [(results.get(b) or {}).get("код") for b, _ in trees]))


def case_crash_resubmit_resets_count(tmp: Path) -> None:
    """2: подача ветки, лежащей по падению, обнуляет счётчик падений: новое падение — первое,
    заявка назад в заявки/, а не снова в держатся/ с первого же круга."""
    # Обманет: стенд без исчерпанного счётчика — падений меньше предела и без обнуления.
    print("2-пс) подача держимой по падению обнуляет падения")
    s = Stand(tmp / "2-пс")
    queue = queue_crashing_round(tmp / "2-пс-копия")
    check("2-пс: якорь judge_round в механизме найден ровно раз", True, queue is not None)
    if queue is None:
        return
    branch, wt = s.tree("2ps")
    s.change(wt, "a.txt", "a-2ps\n")
    write_request(s, HELD, branch, wt, попыток=3, падений=3, причина="падение")
    code, _ = run_copy(s, queue, branch, "--json", timeout=120)
    rows = rows_of(s, branch, "mq.возврат")
    check("2-пс: код 6; заявка в заявки/, держатся/ пуст; падений 1",
          (6, [branch], [], 1),
          (code, queued_names(s), held_names(s), (rows[-1].get("data") or {}).get("падений") if rows else None))


def case_release_yield_alarm_per_pack(tmp: Path) -> None:
    """2, В-5 ревью кода: тревога — «≥ 5 уступок у одной пачки» (спека), не за жизнь заявки.
    Заявка с 4 уступками в прошлых пачках уступает раз в новой — метки нет."""
    # Обманет: порог по счётчику головы пачки — голова здесь свежая; по счётчику любой
    # заявки пачки — ловит B с 4 прошлыми уступками.
    print("2-вп) уступки прошлых пачек не копятся в тревогу новой")
    s = Stand(tmp / "2-вп")
    (ba, wa), (bb, wb) = s.tree("2vp-a"), s.tree("2vp-b")
    s.change(wa, "a.txt", "a-2vp\n")
    s.change(wb, "GATE_RED", "красная\n")
    release = subprocess.Popen(["sleep", "300"])
    procs = []
    try:
        with HeldLock(s, pulse=True) as held:
            procs.append(spawn(s, ba, "--json", MQ_STUB_RELEASE_PID=str(release.pid)))
            wait_for(lambda: held.beat() or len(mq_names(s, "заявки")) >= 1, QUEUED_WAIT)
            # Уступки прошлой пачки — со своим id: счёт пачки не наследует их.
            write_request(s, "заявки", bb, wb, попыток=4, уступок_выпуску=4,
                          пачка_уступки="0-прошлая-пачка", уступок_пачки=4)
            procs.append(spawn(s, bb, "--json", MQ_STUB_RELEASE_PID=str(release.pid)))
            time.sleep(1)
        yielded = wait_for(lambda: len(mq_names(s, "заявки")) == 2 and bool(s.gate_blocks())
                           and lock_free(s), 120, tuple(procs))
        check("2-вп: стенд — пачка уступила, обе назад; у B уступок 5 за жизнь", (True, 5),
              (yielded, ((rows_of(s, bb, "mq.возврат") or [{}])[0].get("data") or {}).get("уступок_выпуску")))
        check("2-вп: меток тревоги нет — пачка уступила один раз", [], mq_names(s, "тревоги"))
    finally:
        release.kill()
        release.wait()
    check("2-вп: знак мёртв — пачка доведена: 0, 3", [0, 3], [collect(p)[0] for p in procs])


def case_release_yield_alarm(tmp: Path) -> None:
    """2: пачка уступила выпуску пять раз — метка тревоги «выпуск и очередь мешают друг другу»
    по id пачки, дежурный заводит одну карточку. Ветку уступки не наказывают."""
    # Обманет: метка по ветке, а не по пачке — ключ не тот; порог выше 5 — метки нет.
    print("2-в) пять уступок выпуску — одна карточка")
    s = Stand(tmp / "2-в")
    trees = [s.tree(x) for x in ("2v-a", "2v-b")]
    s.change(trees[0][1], "a.txt", "a-2v\n")
    s.change(trees[1][1], "GATE_RED", "красная\n")
    sign = mq_dir(s) / "выпуск-ждёт"
    release = subprocess.Popen(["sleep", "300"])
    procs = []
    first = trees[0][0]
    pack = None
    try:
        with HeldLock(s, pulse=True) as held:
            for branch, _ in trees:
                procs.append(spawn(s, branch, "--json", MQ_STUB_RELEASE_PID=str(release.pid)))
                want = len(procs)
                wait_for(lambda: held.beat() or len(mq_names(s, "заявки")) >= want, QUEUED_WAIT)
            names = mq_names(s, "заявки")
            pack = names[0].removesuffix(".json") if names else None
        yields = 0
        for k in range(1, 6):
            # Ждём k-ю уступку: заявки назад, замок свободен; знак снят — подача берёт замок сама,
            # заглушка ворот ставит знак снова после прогона.
            if not wait_for(lambda: len(rows_of(s, first, "mq.возврат")) >= k
                            and len(mq_names(s, "заявки")) == 2 and lock_free(s), 120, tuple(procs)):
                break
            yields = k
            if k < 5:
                sign.unlink(missing_ok=True)
        check("2-в: стенд — пять уступок подряд", 5, yields)
        alarms = [read_json(mq_dir(s, "тревоги") / n) for n in mq_names(s, "тревоги")]
        check("2-в: одна метка тревоги с ключом по id пачки",
              [f"merge-queue:release-yield:{pack}"], [a.get("ключ") for a in alarms])
    finally:
        release.kill()
        release.wait()
    check("2-в: знак мёртв — пачка доведена: 0, 3", [0, 3], [collect(p)[0] for p in procs])
    Stand.write(s.proj, "scripts/alert-task.py", STUB_ALERT)
    code, _, _ = collect(spawn(s, "--дослужить"), timeout=60)
    check("2-в: дежурный — один вызов alert-task с ключом пачки",
          (0, [f"--key=merge-queue:release-yield:{pack}"]),
          (code, alert_calls(s, "--key=merge-queue:release-yield")))


CASES = (case_a_fast_forward, case_memory_before_pack, case_b_master_moved, case_c_conflict, case_d_red_gate,
         case_e_dirty_helper, case_branch_without_tree, case_f_dirty_main, case_g_locked, case_h_package,
         case_p_package_superset,
         case_i_two_queues, case_j_union, case_k_heal_hook, case_l_retries, case_m_cleanup,
         case_n_rollback, case_bad_call, case_built_files_list, case_first_request, case_pack_disjoint_files,
         case_merger_releases_on_new_code, case_part_is_own_code, case_merge_under_start,
         case_merge_before_parts, case_no_late_loads,
         case_index_lock_dead, case_index_lock_dead_mid_gates, case_index_lock_live, case_index_lock_dirty_map, case_index_lock_refused,
         case_index_lock_reused_inode, case_index_lock_live_commit, case_index_lock_killed,
         case_index_lock_unreadable_owner, case_index_lock_exiting_git,
         case_waiter_reexecs_on_new_code,case_q_new_sample_key, case_q3_sample_period_changed, case_q4_sample_value_changed,
         case_q5_deliver_keys_once,
         case_r_key_unwritable,
         case_r2_key_root_dir,
         case_s_package_carried, case_t_dirty_map, case_t2_map_with_archive,
         # лок карты занят дольше ожидания (14.12 09:47, пачка из 4 веток кодом 4): красный до кода
         case_t6_map_lock_busy_long,
         case_map_moved_master, case_own_map_commits_not_retries,
         case_map_written_mid_build,
         case_quarantine_renewed,
         case_other_moved_master, case_map_moved_branch_map, case_map_moved_branch_map_red,
         # карта писателей сверх потолка summary (тормоза поезда 01.12, п.7): красный до кода
         case_t3_map_weeded,
         # старый снимок карты писателя откатывал master (2e72b0bac 13.12): красный до кода
         case_t4_stale_map_snapshot, case_t5_stale_map_conflict, case_t9_editor_between_read_and_write,
         case_t10_archive_move_from_head, case_t11_stale_snapshot_with_archive_move,
         case_t12_archive_move_keeps_head_edit,
         case_t7_merge_waits_map_writer, case_t8_fast_lane_map_lock_busy,
         case_u_broken_map, case_tj_dirty_task_journal,
         # сбой после сдвига master (С14, 23.12): красные до кода
         case_main_copy_serves, case_tool_gone_after_ff, case_lag_caught_up, case_lag_duty,
         case_lag_foreign_edit, case_lag_already_ahead,
         case_v_called_from_tree, case_w_idle_trees, case_x_queued_tree, case_sweep_status_calls, case_sweep_looks_limit,
         case_y_unified_carried, case_layer1_carried, case_layer1_left_named,
         case_package_view_equals_transfer, case_package_drift_named,
         case_sel_graph_red, case_sel_heavy_all, case_sel_doc_only, case_sel_ceiling, case_sel_green,
         case_sel_readers_visible,
         case_sel_shared_node, case_sel_same_tree, case_sel_slot_wait,
         case_lock_wait_covers_ceiling, case_sel_slot_never, case_sel_ceiling_from_master,
         case_sel_record_ceiling, case_sel_record_red, case_sel_range_from_rebase,
         case_sel_range_before_rebase, case_sel_record_red_strict, case_sel_by_key,
         # очередь пачкой (спека ит.3 §6): красные до кода
         case_p1_code8_by_pulse, case_p2_precommit_names, case_p2_gate_words, case_p3_no_reasonless_code3,
         case_p4_single_as_today, case_p5_atomic_and_broken, case_p6_queued_while_locked,
         case_p7_release_race, case_p8_batch_one_gate, case_p9_conflict_master,
         case_p9b_conflict_neighbour, case_p10_bisect_last, case_gates_judge_batch_base,
         case_p12_tail_back, case_p13_orphan_live_pid, case_p14_gate_seconds_plain,
         case_p16_return_no_code8, case_p17_release_after_own, case_p18_killed_after_result,
         case_p19_killed_after_ff, case_p20_killed_submit, case_p21_package_mid_chain,
         case_p27_package_against_master, case_p22_output_to_submitter,
         case_p23_relative_target, case_p24_no_code3_for_returns, case_p25_two_live_submits,
         case_p26_orphan_kills_merger, case_p26b_orphan_by_reboot,
         case_p28_reset_keep_refused,
         case_p29_cleanup_spares_queued, case_p30_foreign_tree_in_request,
         case_p31_broken_yaml_keeps_package, case_p32_in_master_before_clean,
         case_p33_commits_after_claim, case_p34_conflict_first,
         case_p35_map_retry_chain_changed, case_queue_keys_in_sample,
         # очередь пачками: деление красной пачки пополам — красные до кода
         case_p36_red_first_bisect_halves,
         case_release_yield,
         # тормоза поезда 01.12, п.9: красные до кода
         case_release_yield_slot_wait, case_release_yield_in_selection,
         case_p38_red_found_map_retry,
         case_p39_notes_shift_no_gates,
         case_p39c_shift_data_no_gates,
         # размер пачки по обстановке (владелец 29.11): красные до кода
         case_p37_adaptive_batch_size, case_p37c_batch_floor, case_p37b_size_kept_without_branch_fault,
         # дежурный по расписанию дослуживает сирот ушедших сессий
         case_duty_serves_orphans,
         # дежурный уступает выпуску (06.12: петля «взял → вернул» держала замок, поезд стоял)
         case_duty_release_yield,
         # тревога: пачка стоит дольше MERGE_QUEUE_STALL_MIN (02.12: 4 ч без слияния)
         case_duty_pack_stall,
         # 16.12: дежурные ждали тревогу без предела и копились (97 копий)
         case_duty_alert_stuck,
         # читаемые пути и узкий повтор (спека пропускной способности очереди §0, §4.0)
         case_conflict_utf8_path, case_regate_outside, case_regate_tip_rules,
         case_regate_heavy_secs,
         case_regate_chain_changed, case_regate_red_once, case_regate_map_only,
         case_regate_shift_red, case_regate_race, case_regate_rules_moved,
         case_regate_rules_list_shrunk, case_regate_no_selection,
         case_red_names,
         case_master_red, case_master_green_remembered, case_queue_own_files,
         case_master_unrun_not_remembered, case_master_memory_expires,
         case_master_memory_full_run,
         case_master_memory_green_is_lazy,
         # карантин master не пускает новую красную: красные до кода
         case_quarantine_new_red, case_quarantine_red_on_master,
         # отказ не по вине ветки (lq1): красные до кода
         case_lq1_built_conflict_rebuilt, case_lq1_built_and_plain_conflict,
         case_lq1_blameless_merged, case_lq1_blameless_pack_no_bisect,
         case_lq1_own_fault_not_held, case_lq1_bad_generator,
         case_rebuild_after_clean_rebase, case_rebuild_generator_fails, case_rebuild_failure_named,
         case_rebuild_marks_named, case_rebuild_fresh_doc_untouched,
         case_lq1_unrun_not_held,
         case_selection_fails_unnamed,
         # очередь без повторных кругов (06.12): красные до кода
         case_duty_yields_to_release,
         case_return_reason_release, case_return_reason_crash, case_return_reason_tail,
         case_master_memory_readers_named,
         case_tail_limit_alone, case_tail_limit_from_key, case_crash_limit_held_alarm,
         case_release_yield_alarm,
         # круг правок 1 по ревью кода: красные до кода
         case_crash_limit_waiter_exits, case_release_yield_alarm_per_pack, case_crash_resubmit_resets_count)


def shard_of(cases: list, spec: str) -> list:
    """Доля `i/N` набора: случай с номером k (с нуля) идёт в шард k % N + 1. Порядок CASES один — деление
    детерминировано; довод вне 1…N или не «i/N» — ValueError."""
    left, sep, right = spec.partition("/")
    if not (sep and left.isdigit() and right.isdigit() and 1 <= int(left) <= int(right)):
        raise ValueError(spec)
    index, count = int(left), int(right)
    return [case for k, case in enumerate(cases) if k % count + 1 == index]


def main() -> int:
    global checked, failed
    argv = sys.argv[1:]
    shard = argv[argv.index("--шард") + 1] if "--шард" in argv[:-1] else None
    if "--шард" in argv and shard is None:
        print("--шард: нужен довод i/N", file=sys.stderr)
        return 2
    if not QUEUE.exists():
        print(f"нет {QUEUE}: случаи идут, механизма нет — красные")
    # MQ_TEST_ONLY=<регулярка по имени случая> — прогон части набора (долгий набор целиком — ночью).
    # MQ_CASES=<имена через запятую> — то же точными именами (синоним, им зовут прежние записи).
    names = [re.escape(n) for n in os.environ.get("MQ_CASES", "").split(",") if n]
    only = re.compile(os.environ.get("MQ_TEST_ONLY") or (f"^({'|'.join(names)})$" if names else ""))
    cases = [case for case in CASES if only.search(case.__name__)]
    if shard is not None:
        try:
            cases = shard_of(cases, shard)
        except ValueError:
            print(f"--шард {shard}: нужен вид i/N, 1 <= i <= N", file=sys.stderr)
            return 2
    if "--список" in argv:
        print("\n".join(case.__name__ for case in cases))
        return 0
    if not cases:
        print(f"MQ_TEST_ONLY={only.pattern!r}: ни одного случая — провал")
        return 1
    with tempfile.TemporaryDirectory() as raw:
        for case in cases:
            try:
                case(Path(raw))
            except Exception as exc:  # noqa: BLE001 — падение случая = провал, не падение пробы
                checked += 1
                failed += 1
                print(f"  ПЛОХО {case.__name__}: исключение {type(exc).__name__}: {exc}")
    print(f"SELFTEST: {'зелёный' if not failed else 'КРАСНЫЙ'} ({checked} проверок, "
          f"{len(cases)} случаев, неудач {failed})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
