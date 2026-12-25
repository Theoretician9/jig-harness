#!/usr/bin/env python3
"""Пробы демона постоянного прогона harness/demons/master-gates.sh — до кода (Ф3.3, спека §5.2).

Демон судит master по ПРИРОСТУ: судить «прошлый выпуск..HEAD» каждый раз — три четверти машины
(спека §5.2, 41 прогон × 2106 с × 6 процессов в сутки). Контракт, который судят пробы:

  bash harness/demons/master-gates.sh            (cron раз в 10 мин, без доводов)
  * MASTER_GATES=0 (умолчание harness.conf) — выход 0, ничего не судится, строк нет;
  * судья — scripts/judge-slice.sh (спека §5.1, второй копии нет), дверь MASTER_GATES_JUDGE;
    зовётся через пул тяжёлых scripts/heavy-slot.sh (дверь MASTER_GATES_HEAVY_SLOT) обычным
    местом (класса «постоянный» в пуле ещё нет — строка несёт `место: обычное`);
  * доводы судьи: --дерево <PROJECT_DIR/.claude/worktrees/master-gates-*> на HEAD master,
    --пакет-sha <HEAD пакета> (или --пакет <вид> на нём), --журнал <файл>, --диапазон S0..S,
    где S0 — sha последней судимой строки, а первый прогон после выпуска — «прошлый выпуск..S»;
    прошлый выпуск — из журнала поезда, дверь стенда MASTER_GATES_PREV="<тег> <sha>";
  * судья идёт с GATES_JOBS=${MASTER_GATES_JOBS:-2} и nice 19, без метки выпуска;
  * master не ушёл от S0 — судья не зовётся, метка жизни ставится;
  * итог — строка $LOG_DIR/постоянный-прогон.jsonl (поля спеки §5.2), `покрыто` — по выбору
    select-checks.py --поезд «прошлый выпуск..S» и зелёным вердиктам строк, не задетым после;
  * каждая строка с итогом питает стоп-линию: scripts/stop-line.py --источник постоянный --sha S
    --чисто true --журнал <вывод судьи> (дверь MASTER_GATES_STOP_LINE); итога нет (код 2) —
    стоп-линия не зовётся, тревога master-gates:broken (спека §3.1 п. 6);
  * бюджет: сумма `секунды.цпу` строк за сутки ≥ MASTER_GATES_CPU_H × 3600 — судья не зовётся,
    строка {"отказ": "бюджет"}; метка выпуска жива — не стартует; замок очереди слияния
    ($LOG_DIR/merge-queue.lock) занят дольше 5 с — пропуск, не ожидание; но HEAD пакета с меткой
    очереди о коммите master даёт пару (проект метки, HEAD пакета) без замка (К17);
  * один экземпляр (свой замок); дерево демона уходит после прогона и не сносится
    train_sweep_trees (publish.sh сносит только release-train-*).

Стенд свой: git-проект с подставным gates.sh (альфа ← scripts/a.sh, бета ← scripts/b.sh) и
НАСТОЯЩИМ select-checks.py (ссылка), git-пакет, свой LOG_DIR/HEARTBEAT_DIR/harness.conf,
подставные судья, пул, стоп-линия, tg_send.sh и alert-task.py — пишут доводы в журналы стенда.

Под cron HARNESS_STARTER нет: К15/К16 судят, что демон находит пакет так же, как
konf_katalog_paketa (STARTER_DIR паспорта → /home/<AGENT_USER>/starter/STARTER-PACKAGE), и что
настоящий judge-slice.sh (его строка PACKAGE_DIR=…) получает тот же пакет.

Двери мутаций: MASTER_GATES_UNDER_TEST (демон), HARNESS_PUBLISH (publish.sh для train_sweep_trees).
Прогон: python3 scripts/test_master_gates.py
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent               # scripts/ (harness/scripts/ в пакете)
ROOT = HERE.parent


def first_existing(*paths: Path) -> Path:
    return next((p for p in paths if p.exists()), paths[0])


DAEMON = Path(os.environ.get("MASTER_GATES_UNDER_TEST")
              or first_existing(ROOT / "harness/demons/master-gates.sh", ROOT / "demons/master-gates.sh"))
PUBLISH = Path(os.environ.get("HARNESS_PUBLISH") or HERE / "publish.sh")
CONF = first_existing(ROOT / "harness/config/harness.conf", ROOT / "config/harness.conf")
sys.path.insert(0, str(HERE / "lib"))
import demon_parts  # noqa: E402
import config  # noqa: E402
from stand import git_with  # noqa: E402

JOURNAL = "постоянный-прогон.jsonl"

checked = failed = 0


def check(name: str, expected, actual) -> None:
    global checked, failed
    checked += 1
    if expected == actual:
        print(f"  ок    {name}")
    else:
        failed += 1
        print(f"  ПЛОХО {name}: ждали «{expected}», вышло «{actual}»")


def write(path: Path, text: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)


git = git_with(config=("user.name=t", "user.email=t@t"))


# ── стенд ─────────────────────────────────────────────────────────────────────────────────────
STAND_GATES = r'''#!/usr/bin/env bash
ONLY="${2:-}"
cd "$(dirname "$0")/.." || exit 2
проверка() {
    local n="$1"; shift
    case "|$ONLY|" in *"|$n|"*) ;; *) return ;; esac
    "$@" > /dev/null 2>&1 && printf '  ок · %s\n' "$n" || printf '  ПЛОХО · %s (код 1)\n' "$n"
}
проверка "альфа" bash scripts/a.sh
проверка "бета" bash scripts/b.sh
'''

# Судья стенда: доводы и среда — строкой JSON в «судья.log»; вердикты — из файла «вердикты»,
# код — из «код», «спать» держит его N секунд, «жечь» — секунду процессорного времени,
# «глух-к-TERM» — сигнал снятия уже опоздал: судья доходит до вердикта.
# «пакет_судьи» — каталог, из которого НАСТОЯЩИЙ judge-slice.sh строил бы вид пакета при
# --пакет-sha: его строка PACKAGE_DIR=… исполняется в среде, которую дал демон.
STUB_JUDGE = r'''#!/usr/bin/env bash
S="$STAND"
TREE=""; VIEW=""; LOG=""
a=("$@")
for ((i = 0; i < ${#a[@]}; i++)); do
    case "${a[$i]}" in
        --дерево) TREE="${a[$((i + 1))]}" ;;
        --пакет) VIEW="${a[$((i + 1))]}" ;;
        --журнал) LOG="${a[$((i + 1))]}" ;;
    esac
done
PKG_LINE="$(grep -m1 -E '^[[:space:]]*PACKAGE_DIR=' "$JUDGE_REAL")"
PKG_REPO="строка PACKAGE_DIR= в judge-slice.sh не найдена"
[ -n "$PKG_LINE" ] && PKG_REPO="$(eval "$PKG_LINE"; printf '%s' "$PACKAGE_DIR")"
python3 -I - "$S/судья.log" "$TREE" "$VIEW" "$(nice)" "$PKG_REPO" "$@" <<'PY'
import json, os, subprocess, sys
log, tree, view, niceness, pkg_repo, *args = sys.argv[1:]
head = lambda d: subprocess.run(["git", "-C", d, "rev-parse", "HEAD"], capture_output=True,
                                text=True).stdout.strip() if d else ""
row = {"доводы": args, "дерево_head": head(tree), "вид_head": head(view), "nice": niceness,
       "пакет_судьи": pkg_repo, "пакет_судьи_head": head(pkg_repo),
       "GATES_JOBS": os.environ.get("GATES_JOBS", ""),
       "HARNESS_RELEASE_PID": os.environ.get("HARNESS_RELEASE_PID", ""),
       "HEAVY_SLOT_HELD": os.environ.get("HEAVY_SLOT_HELD", ""),
       "GATES_CHECK_TIMEOUT_SEC": os.environ.get("GATES_CHECK_TIMEOUT_SEC", "нет"),
       "JUDGE_CEILING_SIGNAL": os.environ.get("JUDGE_CEILING_SIGNAL", "нет"),
       "HARNESS_GATES_JOBS": os.environ.get("HARNESS_GATES_JOBS", "нет")}
with open(log, "a", encoding="utf-8") as f:
    f.write(json.dumps(row, ensure_ascii=False) + "\n")
PY
[ -f "$S/выпуск-во-время-суда" ] && cp "$S/выпуск-во-время-суда" "$S/метка-выпуска"
[ -f "$S/глух-к-TERM" ] && trap '' TERM
[ -f "$S/спать" ] && sleep "$(cat "$S/спать")"
[ -f "$S/жечь" ] && python3 -I -c 'import time
t = time.process_time()
while time.process_time() - t < 1.0: pass'
OUT="$(cat "$S/вердикты" 2>/dev/null)"
[ -n "$LOG" ] && printf '%s\n' "$OUT" >> "$LOG"
printf '%s\n' "$OUT"
exit "$(cat "$S/код" 2>/dev/null || echo 0)"
'''

STUB_HEAVY = r'''#!/usr/bin/env bash
printf '%s\n' "$*" >> "$STAND/пул.log"
# «ждать-места» — секунды очереди за местом до запуска команды (все места заняты).
[ -f "$STAND/ждать-места" ] && sleep "$(cat "$STAND/ждать-места")"
[ "${1:-}" = "--" ] || { while [ $# -gt 0 ] && [ "$1" != "--" ]; do shift; done; }
shift
export HEAVY_SLOT_HELD=1
exec "$@"
'''

# Стоп-линия стенда: доводы — JSON, и копия журнала, который ей дали.
STUB_STOP_LINE = r'''import json, os, sys
args = sys.argv[1:]
row = {"доводы": args}
if "--журнал" in args:
    try:
        row["журнал"] = open(args[args.index("--журнал") + 1], encoding="utf-8").read()
    except OSError as e:
        row["журнал"] = f"не прочитан: {e}"
with open(os.path.join(os.environ["STAND"], "стоп-линия.log"), "a", encoding="utf-8") as f:
    f.write(json.dumps(row, ensure_ascii=False) + "\n")
print("стоп-линия: стенд")
'''

STUB_TG = '#!/usr/bin/env bash\nprintf \'%s\\n\' "$*" >> "$STAND/tg.log"\n'
STUB_ALERT = ('import os, sys\nwith open(os.path.join(os.environ["STAND"], "alert.log"), "a", '
              'encoding="utf-8") as f:\n    f.write(" ".join(sys.argv[1:]) + "\\n")\n')
# «сирот-осталось» — сколько первых уборок ответят кодом 3: прогон ждёт места, снимать на runner ещё нечего.
STUB_RUNNER = STUB_ALERT.replace("alert.log", "runner.log") + r'''
left = os.path.join(os.environ["STAND"], "сирот-осталось")
count = int(open(left, encoding="utf-8").read()) if os.path.exists(left) else 0
if count:
    open(left, "w", encoding="utf-8").write(str(count - 1))
    sys.exit(3)
'''


class Stand:
    def __init__(self, base: Path):
        self.base = base
        self.proj, self.pkg = base / "проект", base / "пакет"
        self.log, self.hb = base / "лог", base / "hb"
        for d in (self.log, self.hb, self.pkg):
            d.mkdir(parents=True)
        p = self.proj
        write(p / "scripts/gates.sh", STAND_GATES, 0o755)
        write(p / "scripts/a.sh", "exit 0\n")
        write(p / "scripts/b.sh", "exit 0\n")
        write(p / "scripts/tg_send.sh", STUB_TG, 0o755)
        write(p / "scripts/alert-task.py", STUB_ALERT)
        write(p / "harness/config/release-train.yaml", "выбор: { потолок_мин: 2 }\n")
        write(p / "harness/config/mechanisms.yaml", "механизмы: []\n")
        (p / "scripts/select-checks.py").symlink_to(HERE / "select-checks.py")
        write(p / ".gitignore", ".claude/\n")
        subprocess.run(["git", "init", "-q", "-b", "master", str(p)], check=True)
        git(p, "add", "-A")
        git(p, "commit", "-qm", "прошлый выпуск")
        self.prev = git(p, "rev-parse", "HEAD")
        subprocess.run(["git", "init", "-q", "-b", "master", str(self.pkg)], check=True)
        write(self.pkg / "README", "пакет\n")
        git(self.pkg, "add", "-A")
        git(self.pkg, "commit", "-qm", "пакет")
        self.pkg_head = git(self.pkg, "rev-parse", "HEAD")
        write(base / "stub/judge-slice.sh", STUB_JUDGE, 0o755)
        write(base / "stub/heavy-slot.sh", STUB_HEAVY, 0o755)
        write(base / "stub/stop-line.py", STUB_STOP_LINE)
        write(base / "stub/remote-run.py", STUB_RUNNER)
        write(base / "harness.conf", "MASTER_GATES=1\nMASTER_GATES_CPU_H=1\n")
        write(base / "install.conf", "")
        self.prev_release = f"v0.1.0 {self.prev}"

    def commit(self, rel: str) -> str:
        with (self.proj / rel).open("a", encoding="utf-8") as f:
            f.write("# правка\n")
        git(self.proj, "commit", "-qam", f"правка {rel}")
        return git(self.proj, "rev-parse", "HEAD")

    def verdicts(self, text: str, code: int = 0) -> None:
        write(self.base / "вердикты", text)
        write(self.base / "код", str(code))

    def env(self, **extra: str) -> dict:
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("MASTER_GATES", "GATES_JOBS", "HARNESS_RELEASE", "HEAVY_SLOT"))
               and k not in ("HARNESS_HOME", "CLAUDE_CODE_SESSION_ID")}
        env.update({
            "STAND": str(self.base), "PROJECT_DIR": str(self.proj), "HARNESS_STARTER": str(self.pkg),
            "LOG_DIR": str(self.log), "HEARTBEAT_DIR": str(self.hb),
            "HARNESS_CONF": str(self.base / "harness.conf"),
            "HARNESS_INSTALL_CONF": str(self.base / "install.conf"),
            "HARNESS_RELEASE_MARK": str(self.base / "метка-выпуска"),
            "MASTER_GATES_JUDGE": str(self.base / "stub/judge-slice.sh"),
            "MASTER_GATES_HEAVY_SLOT": str(self.base / "stub/heavy-slot.sh"),
            "MASTER_GATES_STOP_LINE": str(self.base / "stub/stop-line.py"),
            "MASTER_GATES_RUNNER_CLIENT": str(self.base / "stub/remote-run.py"),
            "MASTER_GATES_PREV": self.prev_release,
            "JUDGE_REAL": str(HERE / "judge-slice.sh"),
        })
        env.update(extra)
        return env

    def popen(self, env: dict | None = None, **extra: str) -> subprocess.Popen:
        return subprocess.Popen(["timeout", "-k", "5", "90", "bash", str(DAEMON)], env=env or self.env(**extra),
                                cwd=self.base, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, text=True, errors="replace")

    def run(self, env: dict | None = None, **extra: str) -> tuple[int, str, float]:
        if not DAEMON.is_file():
            return 127, f"нет {DAEMON}", 0.0
        t0 = time.monotonic()
        proc = self.popen(env, **extra)
        out, _ = proc.communicate()
        return proc.returncode, out, time.monotonic() - t0

    def lines(self, name: str) -> list:
        path = self.base / name
        if not path.exists():
            return []
        return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]

    def rows(self) -> list:
        path = self.log / JOURNAL
        if not path.exists():
            return []
        return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]

    def judge_calls(self) -> list:
        return self.lines("судья.log")

    def stop_calls(self) -> list:
        return self.lines("стоп-линия.log")

    def text(self, name: str) -> str:
        path = self.base / name
        return path.read_text(encoding="utf-8") if path.exists() else ""


def arg(call: dict | None, flag: str) -> str:
    args = (call or {}).get("доводы", [])
    return args[args.index(flag) + 1] if flag in args and args.index(flag) + 1 < len(args) else "нет довода"


def last(items: list) -> dict:
    return items[-1] if items else {}


def now_iso(hours_ago: float = 0) -> str:
    return (dt.datetime.now().astimezone() - dt.timedelta(hours=hours_ago)).isoformat(timespec="seconds")


# ── случаи ────────────────────────────────────────────────────────────────────────────────────
def case_exists() -> None:
    print("К0) демон есть, bash его разбирает, судья — judge-slice.sh, своей копии судьи нет")
    check("К0: harness/demons/master-gates.sh есть", True, DAEMON.is_file())
    syntax = subprocess.run(["bash", "-n", str(DAEMON)], capture_output=True) if DAEMON.is_file() else None
    check("К0: bash -n — код 0", 0, syntax.returncode if syntax else None)
    text = DAEMON.read_text(encoding="utf-8") if DAEMON.is_file() else ""
    # Поломка: демон гонит gates.sh сам — вторая копия «окружения поезда» (спека §5.1).
    check("К0: демон называет judge-slice.sh", True, "judge-slice.sh" in text)
    check("К0: своего вызова gates.sh в демоне нет", [], re.findall(r'gates\.sh"?\s+--', text))
    # Поломка: демон ставит метку выпуска — пул не даёт мест никому (heavy-slot.sh, спека §5.2).
    check("К0: демон не ставит метку выпуска", False, "release_mark_take" in text)


def case_off(tmp: Path) -> None:
    print("К1) MASTER_GATES=0 — демон молчит: ни судьи, ни строк")
    st = Stand(tmp / "К1")
    st.commit("scripts/a.sh")
    code, out, _ = st.run(MASTER_GATES="0")
    check("К1: код 0", 0, code)
    check("К1: судья не позван, строк нет", (0, 0), (len(st.judge_calls()), len(st.rows())))


def case_chain(tmp: Path) -> None:
    st = Stand(tmp / "К2")

    print("К2) первый прогон после выпуска: «прошлый выпуск..S», дерево master-gates-*, пул, строка")
    c1 = st.commit("scripts/a.sh")
    st.verdicts("  ок · альфа — 0 с\n")
    (st.base / "жечь").touch()
    code, out, _ = st.run()
    (st.base / "жечь").unlink()
    calls, rows = st.judge_calls(), st.rows()
    call, row = last(calls), last(rows)
    check("К2: код демона 0", 0, code)
    check("К2: судья позван один раз", 1, len(calls))
    check("К2: --диапазон прошлый выпуск..HEAD", f"{st.prev}..{c1}", arg(call, "--диапазон"))
    tree = arg(call, "--дерево")
    check("К2: дерево — PROJECT_DIR/.claude/worktrees/master-gates-*", True,
          tree.startswith(f"{st.proj}/.claude/worktrees/master-gates-"))
    check("К2: дерево на HEAD master", c1, call.get("дерево_head"))
    package = arg(call, "--пакет-sha") if "--пакет-sha" in call.get("доводы", []) else call.get("вид_head")
    check("К2: пакет судьи — HEAD пакета", st.pkg_head, package)
    check("К2: --журнал назван", True, arg(call, "--журнал") != "нет довода")
    check("К2: GATES_JOBS=2 и nice 19", ("2", "19"), (call.get("GATES_JOBS"), call.get("nice")))
    check("К2: без метки выпуска", "", call.get("HARNESS_RELEASE_PID", "не позван"))
    check("К2: судья идёт через пул тяжёлых", ("1", True),
          (call.get("HEAVY_SLOT_HELD"), "judge-slice.sh" in st.text("пул.log")))
    check("К2: дерево демона убрано после прогона", [],
          sorted(x.name for x in (st.proj / ".claude/worktrees").glob("master-gates-*")))
    check("К2: строка в постоянный-прогон.jsonl", 1, len(rows))
    check("К2: строка — sha проекта и пакета, выпуск, судимый_с",
          (c1, st.pkg_head, "v0.1.0", st.prev, st.prev),
          (row.get("sha_проекта"), row.get("sha_пакета"), row.get("прошлый_выпуск"),
           row.get("прошлый_sha_проекта"), row.get("судимый_с")))
    check("К2: строка — вердикты", (0, 0, [], ["альфа"], 1),
          (row.get("код"), row.get("красных"), row.get("красные"), row.get("зелёные"), row.get("выбрано")))
    check("К2: судья — sha256", True, bool(re.fullmatch(r"[0-9a-f]{64}", str(row.get("судья", "")))))
    check("К2: покрыто true (выбор прошлый..S = {альфа}, альфа зелёна на S)", True, row.get("покрыто"))
    cpu = (row.get("секунды") or {}).get("цпу")
    check("К2: секунды.цпу — процессорное время судьи (≥ 0,5 с при секунде счёта)", True,
          isinstance(cpu, (int, float)) and cpu >= 0.5)
    check("К2: место в пуле записано — обычное", "обычное", row.get("место"))
    check("К2: метка жизни master-gates", True, (st.hb / "master-gates").is_file())
    sl = last(st.stop_calls())
    check("К2: стоп-линия — источник постоянный, sha S, чисто true", ("постоянный", c1, "true"),
          (arg(sl, "--источник"), arg(sl, "--sha"), arg(sl, "--чисто")))
    check("К2: стоп-линии дан вывод судьи", True, "ок · альфа" in sl.get("журнал", ""))

    print("К3) master не ушёл — судья не зовётся, метка жизни свежая")
    mark = st.hb / "master-gates"
    if mark.exists():
        os.utime(mark, (time.time() - 3600, time.time() - 3600))
    code, out, _ = st.run()
    check("К3: код 0", 0, code)
    check("К3: судья не позван", 1, len(st.judge_calls()))
    check("К3: метка жизни обновлена", True, mark.exists() and time.time() - mark.stat().st_mtime < 120)

    print("К4) прирост: S0..S, покрыто — по зелёным прошлых строк, не задетым после")
    c2 = st.commit("scripts/b.sh")
    st.verdicts("  ок · бета — 0 с\n")
    st.run()
    call, row = last(st.judge_calls()), last(st.rows())
    check("К4: --диапазон S0..S", f"{c1}..{c2}", arg(call, "--диапазон"))
    check("К4: судимый_с = S0", c1, row.get("судимый_с"))
    check("К4: покрыто true (альфа зелёна на S0 и не задета, бета зелёна на S)", True, row.get("покрыто"))

    print("К5) БОЛЬНОЙ: задетая после зелёного проверка без пересуда — не покрыто")
    # Поломка «покрытие без пересуда задетых»: альфа зелёна на c1, c3 правит a.sh, а судья её
    # не назвал — старый зелёный вердикт засчитан.
    st.commit("scripts/a.sh")
    st.verdicts("  ок · бета — 0 с\n")
    st.run()
    row = last(st.rows())
    check("К5: код 0, покрыто false", (0, False), (row.get("код"), row.get("покрыто")))

    print("К6) задета и красна: строка красная, стоп-линия получает ПЛОХО, карантин разобран")
    c4 = st.commit("scripts/a.sh")
    st.verdicts("  ПЛОХО · альфа (код 1) — упала\n  карантин · бета — красный, запись до 31.12\n", 1)
    st.run()
    row, sl = last(st.rows()), last(st.stop_calls())
    check("К6: код 1, красных 1, красные [альфа], покрыто false", (1, 1, ["альфа"], False),
          (row.get("код"), row.get("красных"), row.get("красные"), row.get("покрыто")))
    check("К6: в_карантине [бета]", ["бета"], row.get("в_карантине"))
    check("К6: стоп-линия на sha S с ПЛОХО в журнале", (c4, True),
          (arg(sl, "--sha"), "ПЛОХО · альфа" in sl.get("журнал", "")))

    print("К7) новый выпуск: диапазон снова «прошлый выпуск..S», не S0..S")
    c2_tag = f"v0.2.0 {c2}"
    c5 = st.commit("scripts/b.sh")
    st.verdicts("  ок · альфа — 0 с\n  ок · бета — 0 с\n")
    st.run(MASTER_GATES_PREV=c2_tag)
    call, row = last(st.judge_calls()), last(st.rows())
    check("К7: --диапазон прошлый выпуск..S", f"{c2}..{c5}", arg(call, "--диапазон"))
    check("К7: прошлый_выпуск v0.2.0", ("v0.2.0", c2), (row.get("прошлый_выпуск"), row.get("прошлый_sha_проекта")))

    print("К8) БОЛЬНОЙ: судья не дошёл (код 2) — не зелёное, стоп-линия молчит, тревога broken")
    st.commit("scripts/a.sh")
    stops = len(st.stop_calls())
    st.verdicts("", 2)
    st.run(MASTER_GATES_PREV=c2_tag)
    row = last(st.rows())
    check("К8: строка код 2, покрыто false", (2, False), (row.get("код"), row.get("покрыто")))
    check("К8: стоп-линия не позвана", stops, len(st.stop_calls()))
    check("К8: тревога master-gates:broken", True,
          "master-gates:broken" in st.text("tg.log") + st.text("alert.log"))
    check("К8: весть под капот, карточка по ключу", True,
          "--вид служебное --task master-gates:broken" in st.text("tg.log"))


def case_budget(tmp: Path) -> None:
    print("К9) бюджет CPU за сутки: сверх MASTER_GATES_CPU_H — отказ строкой, вчерашнее не в счёт")
    st = Stand(tmp / "К9")
    st.commit("scripts/a.sh")
    st.verdicts("  ок · альфа — 0 с\n")
    old = {"ts": now_iso(1), "отказ": None, "код": 0, "секунды": {"цпу": 4000}}
    write(st.log / JOURNAL, json.dumps(old, ensure_ascii=False) + "\n")
    code, out, _ = st.run()
    row = last(st.rows())
    check("К9: судья не позван", 0, len(st.judge_calls()))
    check("К9: строка {отказ: бюджет}", "бюджет", row.get("отказ"))
    check("К9: метка жизни и в отказе", True, (st.hb / "master-gates").is_file())
    old["ts"] = now_iso(25)
    write(st.log / JOURNAL, json.dumps(old, ensure_ascii=False) + "\n")
    st.run()
    check("К9: строка старше суток бюджет не ест — судья позван", 1, len(st.judge_calls()))


def proc_start(pid: int) -> str:
    stat = Path(f"/proc/{pid}/stat").read_text()
    return stat.rsplit(") ", 1)[1].split()[19]


def case_release_mark(tmp: Path) -> None:
    print("К10) метка выпуска стоит — демон не стартует")
    st = Stand(tmp / "К10")
    st.commit("scripts/a.sh")
    st.verdicts("  ок · альфа — 0 с\n")
    holder = subprocess.Popen(["sleep", "60"])
    try:
        write(st.base / "метка-выпуска", f"{holder.pid} {proc_start(holder.pid)}\n")
        code, out, _ = st.run()
    finally:
        holder.kill()
        holder.wait()
    check("К10: код 0, судья не позван", (0, 0), (code, len(st.judge_calls())))


def case_queue_lock(tmp: Path) -> None:
    print("К11) замок очереди слияния занят — пропуск за ≤ 5 с ожидания, не ожидание до конца")
    st = Stand(tmp / "К11")
    st.commit("scripts/a.sh")
    st.verdicts("  ок · альфа — 0 с\n")
    holder = subprocess.Popen(["flock", "-x", str(st.log / "merge-queue.lock"), "sleep", "40"])
    try:
        time.sleep(0.5)
        code, out, took = st.run()
    finally:
        holder.kill()
        holder.wait()
    check("К11: судья не позван", 0, len(st.judge_calls()))
    check("К11: демон вышел быстрее 15 с", True, 0 < took < 15)



def labeled_package(st: Stand, project_sha: str) -> str:
    """Коммит пакета с меткой очереди слияния о project_sha — как его кладёт merge-queue.py."""
    write(st.pkg / "README", f"пакет {project_sha[:7]}\n")
    git(st.pkg, "commit", "-qam", f"правка\n\nОчередь слияния: worktree-agent-x {project_sha[:12]}")
    return git(st.pkg, "rev-parse", "HEAD")


def case_queue_pair_without_lock(tmp: Path) -> None:
    print("К17) замок очереди занят, HEAD пакета несёт метку очереди — пара из метки, судья позван")
    # Решение оркестратора 20.12 (f3f4, вариант 2): 68 из 116 ходов демона — пропуск на замке
    # очереди. Замок нужен был лишь затем, чтобы не прочесть master с веткой при пакете без неё;
    # метка коммита пакета называет коммит проекта, из которого очередь его сделала, — пара целая.
    # Поломка, которую ловит: демон ждёт замок и пропускает ход; судит master, а не проект метки
    # (коммит проекта мимо пакета разорвал бы пару); пакет судьи — не помеченный HEAD.
    st = Stand(tmp / "К17")
    c1 = st.commit("scripts/a.sh")
    pkg = labeled_package(st, c1)
    st.commit("scripts/b.sh")  # коммит проекта мимо пакета (передача, карта): пары не меняет
    st.verdicts("  ок · альфа — 0 с\n")
    holder = subprocess.Popen(["flock", "-x", str(st.log / "merge-queue.lock"), "sleep", "40"])
    try:
        time.sleep(0.5)
        code, out, took = st.run()
    finally:
        holder.kill()
        holder.wait()
    call, row = last(st.judge_calls()), last(st.rows())
    check("К17: код 0, судья позван", (0, 1), (code, len(st.judge_calls())))
    check("К17: дерево — проект метки, --пакет-sha — помеченный HEAD", (c1, pkg),
          (call.get("дерево_head"), arg(call, "--пакет-sha")))
    check("К17: строка — пара метки", (c1, pkg), (row.get("sha_проекта"), row.get("sha_пакета")))

    print("К17б) метка о коммите вне master — пары нет, замок занят — пропуск, как К11")
    st = Stand(tmp / "К17б")
    st.commit("scripts/a.sh")
    labeled_package(st, "f" * 40)
    st.verdicts("  ок · альфа — 0 с\n")
    holder = subprocess.Popen(["flock", "-x", str(st.log / "merge-queue.lock"), "sleep", "40"])
    try:
        time.sleep(0.5)
        code, out, took = st.run()
    finally:
        holder.kill()
        holder.wait()
    check("К17б: судья не позван, пропуск на замке", (0, True), (len(st.judge_calls()), "замок очереди слияния занят" in out))

def case_queue_lock_path_failed(tmp: Path) -> None:
    print("К11б) путь замка очереди не получен — своё слово и код 1, не «занят — пропуск»")
    st = Stand(tmp / "К11б")
    st.commit("scripts/a.sh")
    st.verdicts("  ок · альфа — 0 с\n")
    shim = st.base / "shim"
    shim.mkdir()
    real = shutil.which("python3")
    write(shim / "python3", f'''#!/usr/bin/env bash
case "$*" in *queue_lock.py*path*) echo "стенд: путь не посчитан" >&2; exit 3 ;; esac
exec {real} "$@"
''', 0o755)
    code, out, _ = st.run(PATH=f"{shim}:{os.environ['PATH']}")
    check("К11б: код 1", 1, code)
    check("К11б: слово про путь замка", True, "путь замка очереди не получен" in out)
    check("К11б: не «занят»", False, "занят" in out)
    check("К11б: судья не позван", 0, len(st.judge_calls()))


def case_single(tmp: Path) -> None:
    print("К12) один экземпляр: второй запуск при идущем прогоне выходит сразу")
    st = Stand(tmp / "К12")
    st.commit("scripts/a.sh")
    st.verdicts("  ок · альфа — 0 с\n")
    write(st.base / "спать", "6")
    if not DAEMON.is_file():
        check("К12: первый прогон начался", True, False)
        return
    first = st.popen()
    deadline = time.monotonic() + 30
    while not st.judge_calls() and time.monotonic() < deadline and first.poll() is None:
        time.sleep(0.2)
    code, out, took = st.run()
    first.communicate()
    check("К12: второй вышел быстрее 4 с (не ждал первого)", True, took < 4)
    check("К12: судья позван один раз на два запуска", 1, len(st.judge_calls()))


def case_sweep(tmp: Path) -> None:
    print("К13) train_sweep_trees сносит release-train-*, дерево master-gates-* цело")
    st = Stand(tmp / "К13")
    wt = st.proj / ".claude/worktrees"
    for name in ("master-gates-x", "release-train-y"):
        git(st.proj, "worktree", "add", "-q", "--detach", str(wt / name), "HEAD")
    text = demon_parts.text_at(PUBLISH)
    body = re.search(r"^train_sweep_trees\(\) \{.*?^\}", text, re.S | re.M)
    if not body:
        check("К13: train_sweep_trees найдена в publish.sh", True, False)
        return
    subprocess.run(["bash", "-c", body.group(0) + "\ntrain_sweep_trees"],
                   env={**os.environ, "PROJECT_DIR": str(st.proj)}, check=False)
    check("К13: master-gates-x цело, release-train-y снесено", (True, False),
          ((wt / "master-gates-x").is_dir(), (wt / "release-train-y").exists()))


# Под cron окружение пустое: пакет называет только паспорт (STARTER_DIR) или конвенция установки
# /home/<AGENT_USER>/starter/STARTER-PACKAGE. Каталог cron — дом, не git-дерево.
CRON_ABSENT = ("HARNESS_STARTER", "STARTER_DIR", "PACKAGE_DIR", "JUDGE_PACKAGE_REPO", "AGENT_USER")


def cron_env(st: Stand) -> dict:
    env = st.env()
    for key in CRON_ABSENT:
        env.pop(key, None)
    return env


def judge_package_checks(tag: str, st: Stand) -> None:
    st.commit("scripts/a.sh")
    st.verdicts("  ок · альфа — 0 с\n")
    code, out, _ = st.run(cron_env(st))
    call, row = last(st.judge_calls()), last(st.rows())
    # Поломка: путь пакета только из окружения — демон молча выходит 0 и не судит никогда.
    check(f"{tag}: пакет прочитан (нет «HEAD пакета не прочитан»)", False, "HEAD пакета не прочитан" in out)
    check(f"{tag}: судья позван", 1, len(st.judge_calls()))
    check(f"{tag}: строка — sha пакета стенда", st.pkg_head, row.get("sha_пакета"))
    # Поломка: демон пакет нашёл, но судье не передал — судья строит вид пакета из пустого пути.
    check(f"{tag}: судья строит вид из пакета стенда", st.pkg_head, call.get("пакет_судьи_head"))


def case_starter_from_passport(tmp: Path) -> None:
    print("К15) cron без HARNESS_STARTER: пакет — STARTER_DIR паспорта, судье он тоже дан")
    st = Stand(tmp / "К15")
    with (st.base / "harness.conf").open("a", encoding="utf-8") as f:
        f.write(f'STARTER_DIR="{st.pkg}"\n')
    judge_package_checks("К15", st)


def case_starter_by_convention(tmp: Path) -> None:
    print("К16) cron без HARNESS_STARTER, STARTER_DIR пуст, как в паспорте: пакет — /home/<AGENT_USER>/starter/STARTER-PACKAGE")
    st = Stand(tmp / "К16")
    # Пакет по конвенции стенд не создаёт: /home ему не принадлежит, а в коробке runner закрыт
    # целиком (ProtectHome, d---------), и путь через него не проходит. Судится путь, который демон
    # назвал, не найдя там пакета; что найденный пакет доходит до судьи, судит К15.
    user = f"harness-stand-{os.getpid()}-{time.monotonic_ns()}"
    with (st.base / "harness.conf").open("a", encoding="utf-8") as f:
        f.write('STARTER_DIR=""\n')
    write(st.base / "install.conf", f'AGENT_USER="{user}"\n')
    st.commit("scripts/a.sh")
    code, out, _ = st.run(cron_env(st))
    # Поломка: путь пакета только из окружения — демон ищет пакет в пустом пути, а не в доме AGENT_USER.
    check("К16: пакет ищется в /home/<AGENT_USER>/starter/STARTER-PACKAGE", True,
          f"HEAD пакета не прочитан (/home/{user}/starter/STARTER-PACKAGE)" in out)
    check("К16: пакета нет — код 0, судья не позван, строки нет", (0, 0, 0),
          (code, len(st.judge_calls()), len(st.rows())))


def case_slot_wait_not_in_limit(tmp: Path) -> None:
    # 20.12: судья дважды за сутки «код 2» на стене ~2 ч — выбор оборван потолком 120 мин (release-train.yaml),
    # проверки «обновление i/3» — пределом 3600 с, хотя шли (nice 19 при load 22–26). Слово владельца 15.12:
    # превышение срока — сигнал с разбивкой по шагам, обрыв — только зависание; предел демона — MAX_MIN.
    print("К18) ожидание места не съедает MASTER_GATES_MAX_MIN; потолки судьи — сигнал, не обрыв")
    st = Stand(tmp / "К18")
    st.commit("scripts/a.sh")
    st.verdicts("  ок · альфа — 0 с\n")
    # Поломка: timeout оборачивает пул — 4 с очереди за местом съедают предел 3 с, судья не идёт.
    write(st.base / "ждать-места", "4")
    code, out, _ = st.run(MASTER_GATES_MAX_MIN="0.05")
    rows, call = st.rows(), last(st.judge_calls())
    check("К18: судья позван и дошёл — код демона 0", (0, 1), (code, len(st.judge_calls())))
    check("К18: строка с итогом, не «не дошёл»", 0, last(rows).get("код"))
    wait = re.search(r"ожидание места (\d+) с, работа (\d+) с", st.text("лог/master-gates.log") + out)
    check("К18: ожидание места — отдельной строкой, ≥ 4 с", True, bool(wait) and int(wait.group(1)) >= 4)
    # Поломка: потолок выбора и предел проверки обрывают работающий прогон фоновой машины.
    check("К18: судье — потолок выбора как сигнал (JUDGE_CEILING_SIGNAL=1)", "1", call.get("JUDGE_CEILING_SIGNAL"))
    check("К18: судье — без предела одной проверки (GATES_CHECK_TIMEOUT_SEC=0)", "0",
          call.get("GATES_CHECK_TIMEOUT_SEC"))


def run_beside_train(st: Stand, event: str, covers: bool) -> tuple[int, str]:
    """Прогон демона, во время суда которого начался выпуск; последнее событие поезда — event."""
    cut = st.commit("scripts/a.sh")
    st.verdicts("  ок · альфа — 0 с\n")
    write(st.base / "спать", "8")
    write(st.log / "release-train.jsonl", json.dumps(
        {"src": "scripts/release-train.py", "event": event,
         "data": {"срез_проекта": cut if covers else st.prev}}, ensure_ascii=False) + "\n")
    holder = subprocess.Popen(["sleep", "80"])
    try:
        write(st.base / "выпуск-во-время-суда", f"{holder.pid} {proc_start(holder.pid)}\n")
        code, out, _ = st.run(MASTER_GATES_POLL_SEC="1")
    finally:
        holder.kill()
        holder.wait()
    return code, out


def judge_finished(st: Stand) -> bool:
    """Судья стенда пишет вердикты в журнал последним делом: снятый туда не доходит."""
    return "альфа" in (st.log / "master-gates-last.log").read_text(encoding="utf-8")


def case_train_covers(tmp: Path) -> None:
    # 24.12 17:20: ход поезда начался на 36 с раньше демона, метки выпуска ещё не было; демон два часа
    # судил на втором сервере прирост, который целиком судил и поезд.
    print("К20) начавшийся ход везёт срез с S — судья снят, строки и тревоги нет; чужой ход суда не снимает")
    for tag, event, covers, taken in (("К20", "train.cut", True, True),
                                      ("К20б: срез хода без S", "train.cut", False, False),
                                      ("К20в: ход кончился", "train.day", True, False)):
        st = Stand(tmp / tag.split(":")[0])
        write(st.base / "сирот-осталось", "2")
        code, out = run_beside_train(st, event, covers)
        check(f"{tag}: код 0, судья позван, строк в журнале", (0, 1, 0 if taken else 1),
              (code, len(st.judge_calls()), len(st.rows())))
        check(f"{tag}: судья дошёл до конца", not taken, judge_finished(st))
        check(f"{tag}: снятие названо словом", taken, "судья снят" in out)
        check(f"{tag}: тревоги нет", False, "--вид авария" in st.text("tg.log"))
        # Две уборки застали прогон ждущим места: третья его сняла.
        check(f"{tag}: уборка сирот повторена, пока прогон не снят", 3 if taken else 0,
              st.text("runner.log").count("сироты"))
        check(f"{tag}: код отмены в журнале", taken, "прогон на runner: отмена — код 0" in out)

    st = Stand(tmp / "К20г")
    (st.base / "глух-к-TERM").touch()
    code, out = run_beside_train(st, "train.cut", True)
    check("К20г: судья кончил в миг снятия — вердикт записан, снятия и уборки нет", (0, 1, 0, False, ""),
          (code, len(st.rows()), last(st.rows()).get("код"), "судья снят" in out, st.text("runner.log")))

    st = Stand(tmp / "К20д")
    write(st.base / "harness.conf", "MASTER_GATES=1\nMASTER_GATES_CPU_H=1\nRUNNER_WAIT_SEC=2\n")
    write(st.base / "сирот-осталось", "99")
    code, out = run_beside_train(st, "train.cut", True)
    check("К20д: прогон не снимается — уборка кончилась по сроку, неудача названа", (0, True, True),
          (code, 2 <= st.text("runner.log").count("сироты") <= 10, "прогон на runner: отмена — код 3" in out))


def case_heavy_stage(tmp: Path) -> None:
    print("К19) тяжёлые пробы задетых предметов — ступень после обычных; выпуск и обрыв список не теряют")
    st = Stand(tmp / "К19")
    with (st.proj / "scripts/gates.sh").open("a", encoding="utf-8") as f:
        f.write('if [ "${1:-}" = "--всё" ]; then\n    проверка "тяж-а" bash scripts/heavy-a.sh\n'
                '    проверка "тяж-б" bash scripts/heavy-b.sh\nfi\n')
    write(st.proj / "scripts/heavy-a.sh", 'D="${X_DOOR:-$HERE/a.sh}"\n')
    write(st.proj / "scripts/heavy-b.sh", 'D="${X_DOOR:-$HERE/b.sh}"\n')
    git(st.proj, "add", "-A")
    git(st.proj, "commit", "-qm", "тяжёлые")
    prev = f"v0.1.0 {git(st.proj, 'rev-parse', 'HEAD')}"
    pending = st.log / "master-gates-тяжёлые.txt"
    waiting = lambda: pending.read_text(encoding="utf-8").split() if pending.exists() else []  # noqa: E731

    st.verdicts("  ок · альфа — 0 с\n")
    holder = subprocess.Popen(["sleep", "60"])
    try:
        # Поломка: метка сверяется только на старте — тяжёлые идут поверх начавшегося выпуска.
        write(st.base / "выпуск-во-время-суда", f"{holder.pid} {proc_start(holder.pid)}\n")
        st.commit("scripts/a.sh")
        _, out, _ = st.run(MASTER_GATES_PREV=prev)
    finally:
        holder.kill()
        holder.wait()
    (st.base / "выпуск-во-время-суда").unlink()
    (st.base / "метка-выпуска").unlink(missing_ok=True)
    check("К19: выпуск начался во время суда — тяжёлые не гонятся", 1, len(st.judge_calls()))
    check("К19: список отложен", ["тяж-а"], waiting())

    cut = st.commit("scripts/b.sh")
    st.run(MASTER_GATES_PREV=prev)
    calls = st.judge_calls()
    check("К19: следующий прогон — обычные, потом отложенные и новые тяжёлые одной ступенью",
          ["нет довода", "тяж-а|тяж-б"], [arg(c, "--имена") for c in calls[1:]])
    check("К19: ступень с диапазоном, --всё и долей потоков runner", (True, True, "2"),
          (arg(last(calls), "--диапазон").endswith(cut), "--всё" in last(calls).get("доводы", []),
           last(calls).get("HARNESS_GATES_JOBS")))
    check("К19: стоп-линия — своим источником", "тяжёлые", arg(last(st.stop_calls()), "--источник"))
    check("К19: дошедшая ступень список снимает", [], waiting())
    check("К19: строка прогона одна на срез, тяжёлые её вердикт не меняют", (2, ["альфа"]),
          (len(st.rows()), last(st.rows()).get("зелёные")))

    # Поломка: недошедшая ступень снимает список — тяжёлые не прогонит никто.
    st.commit("scripts/a.sh")
    st.verdicts("", 2)
    stub = st.base / "stub/judge-slice.sh"
    stub.write_text(stub.read_text(encoding="utf-8").replace(
        'exit "$(cat "$S/код"', 'case "$*" in *--имена*) ;; *) exit 0 ;; esac\nexit "$(cat "$S/код"'), encoding="utf-8")
    st.run(MASTER_GATES_PREV=prev)
    check("К19: ступень не дошла (код 2) — список остаётся", ["тяж-а"], waiting())


def case_conf() -> None:
    print("К14) ключи в harness.conf: MASTER_GATES=0 (откат), бюджет, места")
    keys = config.из_файла(str(CONF))
    check("К14: MASTER_GATES=0", "0", keys.get("MASTER_GATES"))
    check("К14: MASTER_GATES_CPU_H — число", True, bool(re.fullmatch(r"\d+(\.\d+)?", keys.get("MASTER_GATES_CPU_H", ""))))
    check("К14: MASTER_GATES_JOBS=2", "2", keys.get("MASTER_GATES_JOBS"))


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="master-gates-proba-") as tmp_s:
        tmp = Path(tmp_s)
        case_exists()
        case_off(tmp)
        case_chain(tmp)
        case_budget(tmp)
        case_release_mark(tmp)
        case_queue_lock(tmp)
        case_queue_pair_without_lock(tmp)
        case_queue_lock_path_failed(tmp)
        case_single(tmp)
        case_sweep(tmp)
        case_starter_from_passport(tmp)
        case_starter_by_convention(tmp)
        case_slot_wait_not_in_limit(tmp)
        case_train_covers(tmp)
        case_heavy_stage(tmp)
        case_conf()
        # Деревья стенда регистрирует git стенда; каталог снимает TemporaryDirectory.
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"master-gates --selftest: проверок {checked}, неудач {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
