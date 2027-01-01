#!/usr/bin/env python3
"""Пробы судьи среза scripts/judge-slice.sh — до кода (поезд всегда зелёного master, Ф3.1, спека §5.1).

Один судья у поезда и у очереди: «окружение поезда» в двух копиях расходится (стенд и бой
разошлись в поездах №2–3), а очередь, судившая живыми проектом и пакетом, пропускала то, что
поезд находил красным в срезе. Контракт, который судят пробы:

  bash scripts/judge-slice.sh --дерево <каталог> (--пакет <вид> | --пакет-sha <sha>) --журнал <файл>
                              (--диапазон <прошлый>..<срез> | --имена "<a|b>" [--всё])
  * проверки идут с PROJECT_DIR = дерево и HARNESS_STARTER = вид пакета (не живые);
  * карточки агентов пересобраны под дерево: `python3 -I scripts/self-prompt.py --карточки --в <дерево>/.claude/agents`;
  * --диапазон — путь поезда: ядро release-train.yaml, выбор select-checks.py --поезд, gates.sh с --всё;
  * --имена — путь очереди: выбор уже сделан по задетому пачкой, ядра нет, --всё — только если
    его передали (очередь передаёт, когда в выборе есть тяжёлая);
  * --пакет-sha — вид пакета на этом sha строит сам судья во временном каталоге и убирает его;
  * код 0 — зелёный, 1 — красный, 2 — не дошли; вывод ворот — в stdout (очередь берёт из него
    имена красных по строкам «  ПЛОХО · имя (код N)»).
publish.sh судью не повторяет: зовёт judge-slice.sh, своего вызова `gates.sh" --только` в нём нет.
Очередь (merge-queue.py) при MQ_JUDGE=slice (и без ключа) судит через judge-slice.sh;
MQ_JUDGE=legacy — прежний вызов gates.sh в окружении очереди.

Двери мутаций копии: HARNESS_JUDGE_SLICE (судья), HARNESS_MERGE_QUEUE (очередь, как у
test_merge_queue.py), HARNESS_PUBLISH (publish.sh).

Прогон: python3 scripts/test_judge_slice.py
"""
from __future__ import annotations

import datetime as dt
import fnmatch
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
JUDGE = Path(os.environ.get("HARNESS_JUDGE_SLICE") or SCRIPTS / "judge-slice.sh")
PUBLISH = Path(os.environ.get("HARNESS_PUBLISH") or SCRIPTS / "publish.sh")
SAMPLE_CONF = ROOT / "harness/config/harness.conf"
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
sys.path.insert(0, str(SCRIPTS / "lib"))
import demon_parts  # noqa: E402
import config  # noqa: E402
import yaml  # noqa: E402

# Журнал хода поезда — рядом с журналом ворот (judge-slice.sh: TRAIN_JOURNAL).
TRAIN_JOURNAL_NAME = "release-train.jsonl"


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# Стенд очереди — тот же, что у test_merge_queue.py: проект, пакет, заглушки ворот и пула.
mq = load("mq_stand_judge", SCRIPTS / "test_merge_queue.py")

checked = failed = 0


def check(name: str, expected, actual) -> None:
    global checked, failed
    checked += 1
    if expected == actual:
        print(f"  ок    {name}")
    else:
        failed += 1
        print(f"  ПЛОХО {name}: ждали «{expected}», вышло «{actual}»")


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


# ── стенд поезда: срез проекта с подставными gates.sh, ядром и сборщиком карточек ─────────────
# Выбор считает НАСТОЯЩИЙ select-checks.py (ссылка) по подставному gates.sh, как в самотесте
# publish.sh: «правленая» задета диапазоном, «старая красная» красна, но вне диапазона.
STAND_GATES = r'''#!/usr/bin/env bash
echo "gates $*" >> "$D/звали"
echo "среда PROJECT_DIR=${PROJECT_DIR:-} HARNESS_STARTER=${HARNESS_STARTER:-}" >> "$D/звали"
echo "без_соло=${HARNESS_GATES_NO_RECHECK:-}" >> "$D/звали"
ONLY="${2:-}"; GREEN=0; RED=0
cd "$(dirname "$0")/.." || exit 2
проверка() {
    local n="$1"; shift
    case "|$ONLY|" in *"|$n|"*) ;; *) return ;; esac
    if "$@" > /dev/null 2>&1; then GREEN=$((GREEN + 1)); else RED=$((RED + 1)); printf '  ПЛОХО · %s (код 1)\n' "$n"; fi
}
проверка "правленая" bash scripts/a.sh
проверка "старая красная" bash scripts/old-red.sh
echo "=== итог: зелёных $GREEN, красных $RED ==="
[ "$RED" = 0 ]
'''


def train_stand(base: Path) -> tuple[Path, Path, str, str]:
    """(проект, вид пакета, прошлый, срез): срез правит только scripts/a.sh."""
    proj, view = base / "проект", base / "вид-пакета"
    view.mkdir(parents=True)
    write(proj / "scripts/gates.sh", f'D="{base}"\n' + STAND_GATES.split("\n", 1)[1])
    write(proj / "scripts/a.sh", f'[ -e "{base}/a-красная" ] && exit 1\nexit 0\n')
    write(proj / "scripts/old-red.sh", "exit 1\n")
    write(proj / "scripts/core.sh", f'echo "ядро $*" >> "{base}/звали"\n'
                                    f'exit "$(cat "{base}/ядро-код" 2>/dev/null || echo 0)"\n')
    write(proj / "scripts/self-prompt.py",
          f'import sys\nwith open("{base}/звали", "a", encoding="utf-8") as f:\n'
          f'    f.write(f"карточки isolated={{sys.flags.isolated}} {{chr(32).join(sys.argv[1:])}}\\n")\n')
    write(proj / "harness/config/release-train.yaml",
          'ядро:\n  - имя: секреты по диапазону\n    команда: "bash scripts/core.sh {прошлый}..{срез}"\n'
          'ядро_потолок_мин: 1\nвыбор: { потолок_мин: 2 }\n')
    write(proj / "harness/config/mechanisms.yaml", "механизмы: []\n")
    (proj / "scripts/select-checks.py").symlink_to(SCRIPTS / "select-checks.py")
    subprocess.run(["git", "-C", str(proj), "init", "-q", "-b", "master"], check=True)
    subprocess.run(["git", "-C", str(proj), "add", "-A"], check=True)
    subprocess.run([*GIT, "-C", str(proj), "commit", "-qm", "прошлый выпуск"], check=True)
    prev = subprocess.run(["git", "-C", str(proj), "rev-parse", "HEAD"], capture_output=True,
                          text=True, check=True).stdout.strip()
    with (proj / "scripts/a.sh").open("a", encoding="utf-8") as f:
        f.write("# правка\n")
    subprocess.run([*GIT, "-C", str(proj), "commit", "-qam", "правка a.sh"], check=True)
    cut = subprocess.run(["git", "-C", str(proj), "rev-parse", "HEAD"], capture_output=True,
                         text=True, check=True).stdout.strip()
    return proj, view, prev, cut


def run_judge(base: Path, *args: str) -> tuple[int, str, list]:
    """Судья вызван не из дерева, при «живых» PROJECT_DIR и HARNESS_STARTER — их он обязан заменить."""
    (base / "звали").unlink(missing_ok=True)
    env = {**os.environ, "PROJECT_DIR": str(base / "живой-проект"),
           "HARNESS_STARTER": str(base / "живой-пакет"), "LOG_DIR": str(base / "лог")}
    (base / "лог").mkdir(exist_ok=True)
    if not JUDGE.exists():
        return 127, f"нет {JUDGE}", []
    proc = subprocess.run(["bash", str(JUDGE), *args], capture_output=True, text=True, errors="replace",
                          env=env, cwd=base, timeout=300)
    called = (base / "звали").read_text(encoding="utf-8").splitlines() if (base / "звали").exists() else []
    return proc.returncode, proc.stdout + proc.stderr, called


def case_a_judge_exists() -> None:
    print("А0) судья среза — отдельный скрипт, bash его разбирает")
    check("А0: scripts/judge-slice.sh есть", True, JUDGE.is_file())
    syntax = subprocess.run(["bash", "-n", str(JUDGE)], capture_output=True) if JUDGE.is_file() else None
    check("А0: bash -n judge-slice.sh — код 0", 0, syntax.returncode if syntax else None)


def case_a_publish_delegates() -> None:
    # Поломка: судья вынесен, а publish.sh оставил свою копию (вызов gates.sh, пересборку карточек)
    # — две копии «окружения поезда», расходятся за неделю (спека §5.1).
    print("А1) publish.sh зовёт judge-slice.sh и не держит второй копии судьи")
    text = demon_parts.text_at(PUBLISH)
    check("А1: publish.sh называет judge-slice.sh", True, "judge-slice.sh" in text)
    check("А1: в publish.sh нет своего вызова gates.sh --только", [],
          re.findall(r'gates\.sh"? --только', text))
    check("А1: в publish.sh нет своей пересборки карточек", [], re.findall(r"--карточки --в", text))
    judge = JUDGE.read_text(encoding="utf-8") if JUDGE.is_file() else ""
    check("А1: пересборка карточек и вызов gates.sh живут в judge-slice.sh", (True, True),
          ("--карточки --в" in judge, bool(re.search(r'gates\.sh"? --только', judge))))


def case_a_train_range(tmp: Path) -> None:
    # Поломка: судья гонит выбор в живом PROJECT_DIR/HARNESS_STARTER (не срез), забыл ядро,
    # карточки или --всё — поезд судит не то, что везёт.
    print("А2) путь поезда (--диапазон): срез, вид пакета, ядро, карточки, --всё")
    base = tmp / "А2"
    proj, view, prev, cut = train_stand(base)
    code, out, called = run_judge(base, "--дерево", str(proj), "--пакет", str(view),
                                  "--журнал", str(base / "лог/ворота.log"), "--диапазон", f"{prev}..{cut}")
    check("А2: зелёный срез — код 0", 0, code)
    check("А2: выбор по диапазону с --всё", True, "gates --только правленая --всё" in called)
    check("А2: проверки видят PROJECT_DIR = дерево среза, HARNESS_STARTER = вид пакета", True,
          f"среда PROJECT_DIR={proj} HARNESS_STARTER={view}" in called)
    check("А2: ядро позвано с диапазоном", True, f"ядро {prev}..{cut}" in called)
    check("А2: карточки пересобраны под дерево, питон с -I", True,
          f"карточки isolated=1 --карточки --в {proj}/.claude/agents" in called)

    (base / "a-красная").touch()
    code, out, called = run_judge(base, "--дерево", str(proj), "--пакет", str(view),
                                  "--журнал", str(base / "лог/ворота2.log"), "--диапазон", f"{prev}..{cut}")
    (base / "a-красная").unlink()
    check("А2: красная в выборе — код 1 и строка «ПЛОХО ·» в выводе", (1, True),
          (code, "  ПЛОХО · правленая (код 1)" in out))

    (base / "ядро-код").write_text("1", encoding="utf-8")
    code, out, called = run_judge(base, "--дерево", str(proj), "--пакет", str(view),
                                  "--журнал", str(base / "лог/ворота3.log"), "--диапазон", f"{prev}..{cut}")
    (base / "ядро-код").unlink()
    check("А2: красное ядро — код 1, выбор не гоняется", (1, False),
          (code, any(line.startswith("gates ") for line in called)))


def case_a_queue_names(tmp: Path) -> None:
    # Поломка: путь очереди зовёт ядро (диапазона у пачки нет), пересчитывает выбор сам
    # или ставит --всё без просьбы — лёгкая пачка платит пределом полного прогона.
    print("А3) путь очереди (--имена): тот же срез и вид, без ядра, --всё только по просьбе")
    base = tmp / "А3"
    proj, view, _, _ = train_stand(base)
    code, out, called = run_judge(base, "--дерево", str(proj), "--пакет", str(view),
                                  "--журнал", str(base / "лог/ворота.log"), "--имена", "правленая")
    check("А3: код 0", 0, code)
    check("А3: gates.sh звался с названными именами и без --всё", ["gates --только правленая"],
          [line for line in called if line.startswith("gates ")])
    check("А3: окружение — дерево и вид пакета", True,
          f"среда PROJECT_DIR={proj} HARNESS_STARTER={view}" in called)
    check("А3: ядра нет", False, any(line.startswith("ядро ") for line in called))
    check("А3: карточки пересобраны", True,
          f"карточки isolated=1 --карточки --в {proj}/.claude/agents" in called)
    code, out, called = run_judge(base, "--дерево", str(proj), "--пакет", str(view),
                                  "--журнал", str(base / "лог/ворота2.log"), "--имена", "правленая", "--всё")
    check("А3: с --всё — gates.sh получает --всё", ["gates --только правленая --всё"],
          [line for line in called if line.startswith("gates ")])


# ── очередь: стенд test_merge_queue.py, заглушка gates.sh пишет своё окружение ─────────────────
ENV_LINE = ('echo "среда PROJECT_DIR=${PROJECT_DIR:-} HARNESS_STARTER=${HARNESS_STARTER:-} PWD=$PWD '
            'пакет_head=$(git -C "${HARNESS_STARTER:-/nonexistent}" rev-parse HEAD 2>/dev/null)" '
            '>> "$LOG_DIR/stub-judge-env.log"\n')
ENV_ANCHOR = 'echo "ключи=$*" >> "$LOG_DIR/stub-gates-args.log"\n'


def queue_stand(tmp: Path, name: str):
    s = mq.Stand(tmp / name)
    gates = s.read("scripts/gates.sh")
    assert ENV_ANCHOR in gates, "якорь заглушки gates.sh test_merge_queue.py сменился"
    patched = gates.replace(ENV_ANCHOR, ENV_ANCHOR + ENV_LINE)
    s.change(s.proj, "scripts/gates.sh", patched, "стенд: gates.sh пишет окружение")
    s.change(s.pkg, "harness/scripts/gates.sh", patched, "стенд: gates.sh пишет окружение")
    return s


def env_lines(s) -> list[dict]:
    path = s.logs / "stub-judge-env.log"
    rows = []
    for line in (path.read_text(encoding="utf-8").splitlines() if path.exists() else []):
        rows.append(dict(re.findall(r"(\w+)=(\S*)", line)))
    return rows


def queue_tmp(base: Path) -> Path:
    tmpdir = base / "tmpdir"
    tmpdir.mkdir(parents=True, exist_ok=True)
    return tmpdir


def case_b_queue_default_slice(tmp: Path) -> None:
    # Поломка: очередь судит в живом окружении (PROJECT_DIR не задан — паспорт, HARNESS_STARTER —
    # живой пакет): проверки «по паспорту» видят master, а не ветку; 28 случаев «очередь
    # выбирала, поезд красный».
    print("Б) очередь без ключа MQ_JUDGE: судья среза — дерево ветки и вид пакета")
    s = queue_stand(tmp, "Б")
    tmpdir = queue_tmp(s.base)
    branch, wt = s.tree("b1")
    s.change(wt, "scripts/probe_other.py", "print('вторая')\n# правка ветки\n")
    package_head = s.sha(root=s.pkg)
    code, data, out = s.queue(branch, "--json", TMPDIR=str(tmpdir))
    check("Б: код 0, выбор [проба-вторая]", (0, ["проба-вторая"]), (code, data.get("выбор")))
    rows = env_lines(s)
    check("Б: gates.sh звался один раз", 1, len(rows))
    row = rows[-1] if rows else {}
    check("Б: PROJECT_DIR = дерево очереди (mq-*), где идут ворота", (True, True),
          ("/mq-" in row.get("PROJECT_DIR", ""), row.get("PROJECT_DIR") == row.get("PWD")))
    check("Б: HARNESS_STARTER — вид пакета, не живой пакет", True,
          bool(row.get("HARNESS_STARTER")) and row.get("HARNESS_STARTER") != str(s.pkg))
    # Поломка: вид стоит на HEAD пакета до слияния — «обновление» проверяет прежнюю дверь укладки,
    # а новую первым видит поезд (21.12.2026: очередь зелёная, поезд красный).
    view = row.get("пакет_head") or "нет"
    check("Б: вид пакета — коммит поверх HEAD пакета до слияния", package_head, s.sha(f"{view}~1", s.pkg))
    check("Б: файл ветки в виде пакета — как в вершине ветки", s.read("scripts/probe_other.py"),
          mq.git(s.pkg, "show", f"{view}:harness/scripts/probe_other.py", check=False))
    check("Б: вид пакета равен тому, что положил перенос", s.sha("HEAD^{tree}", s.pkg), s.sha(f"{view}^{{tree}}", s.pkg))
    check("Б: sha судимого пакета — в итоге и в журнале, расхождения нет", (view, view, []),
          (data.get("пакет_судили"), s.last_data().get("пакет_судили"), data.get("пакет_разошёлся")))
    check("Б: ни одна ссылка пакета на вид не указывает", "",
          mq.git(s.pkg, "for-each-ref", "--contains", view, check=False).strip())
    mq.git(s.pkg, "gc", "-q")
    check("Б: сборка мусора пакета вид не сняла", view, s.sha(f"{view}^{{commit}}", s.pkg))
    check("Б: вид пакета убран после ворот", False,
          bool(row.get("HARNESS_STARTER")) and Path(row["HARNESS_STARTER"]).exists())
    check("Б: во временном каталоге ничего не осталось", [], sorted(p.name for p in tmpdir.iterdir()))

    branch2, wt2 = s.tree("b2")
    s.change(wt2, "scripts/probe_other.py", "import sys\nsys.exit(1)\n")
    code, data, out = s.queue(branch2, "--json", TMPDIR=str(tmpdir))
    check("Б: красная через судью — код 3, имя красной из вывода судьи", (3, ["проба-вторая"]),
          (code, data.get("красные")))
    row = env_lines(s)[-1] if env_lines(s) else {}
    check("Б: красная судилась в дереве очереди", True, "/mq-" in row.get("PROJECT_DIR", ""))


def case_l_queue_new_door(tmp: Path) -> None:
    # Поломка: ворота судят пакет до слияния — сломанная веткой дверь укладки зелёная.
    print("К) ветка ломает дверь, которую проверка берёт из пакета: ворота видят новую")
    s = queue_stand(tmp, "К")
    door = "scripts/layout-door.py"
    s.change(s.proj, door, "целая\n")
    s.change(s.pkg, f"harness/{door}", "целая\n")
    reads_door = ("import os, sys\n"
                  f"text = open(os.environ['HARNESS_STARTER'] + '/harness/{door}').read()\n"
                  "sys.exit('сломана' in text)\n")
    s.change(s.proj, "scripts/probe_other.py", reads_door)
    s.change(s.pkg, "harness/scripts/probe_other.py", reads_door)
    branch, wt = s.tree("l1")
    s.change(wt, door, "сломана\n")
    s.change(wt, "scripts/probe_other.py", reads_door + "# правка ветки\n")
    master = s.sha()
    code, data, _ = s.queue(branch, "--json")
    check("К: код 3, красная — читатель двери, master на месте", (3, ["проба-вторая"], master),
          (code, data.get("красные"), s.sha()))
    check("К: на master та же проверка зелёная (там дверь прежняя)", [], data.get("красны_на_master"))
    check("К: отказ называет судимый пакет", True, bool(data.get("пакет_судили")))


def case_m_queue_no_package_files(tmp: Path) -> None:
    # Поломка: вид собирается и тогда, когда ветка в пакет ничего не несёт.
    print("Л) ветка без файлов пакета: судится HEAD пакета, лишних объектов нет")
    s = queue_stand(tmp, "Л")
    s.change(s.proj, "harness/config/release-train.yaml",
             s.read("harness/config/release-train.yaml") + "входы_проб:\n  scripts/probe_other.py: [вход.txt]\n")
    branch, wt = s.tree("m1")
    s.change(wt, "вход.txt", "правка\n")
    head, objects = s.sha(root=s.pkg), mq.git(s.pkg, "count-objects")
    code, data, _ = s.queue(branch, "--json")
    rows = env_lines(s)
    check("Л: код 0, выбор [проба-вторая]", (0, ["проба-вторая"]), (code, data.get("выбор")))
    check("Л: судили HEAD пакета, он же в итоге", (head, head),
          (rows[-1].get("пакет_head") if rows else None, data.get("пакет_судили")))
    check("Л: объектов в пакете не прибавилось", objects, mq.git(s.pkg, "count-objects"))


def case_c_queue_legacy(tmp: Path) -> None:
    # Поломка: ключ отката не действует — при беде судьи очередь нечем вернуть к прежнему.
    print("В) MQ_JUDGE=legacy: прежний вызов — окружение очереди как есть")
    s = queue_stand(tmp, "В")
    mq.set_conf(s, MQ_JUDGE="legacy")
    branch, wt = s.tree("c1")
    s.change(wt, "scripts/probe_other.py", "print('вторая')\n# правка ветки\n")
    code, data, out = s.queue(branch, "--json")
    check("В: код 0, выбор [проба-вторая]", (0, ["проба-вторая"]), (code, data.get("выбор")))
    rows = env_lines(s)
    row = rows[-1] if rows else {}
    check("В: PROJECT_DIR не подменён, HARNESS_STARTER — живой пакет", ("", str(s.pkg)),
          (row.get("PROJECT_DIR"), row.get("HARNESS_STARTER")))


def case_d_queue_heavy_all(tmp: Path) -> None:
    # Поломка: судья среза теряет --всё — тяжёлая выбрана, раздел не открыт, итог «зелёных 0»,
    # ветка влита (слияние 24.11 11:03, «двери согласия»); или ставит --всё лёгкой пачке.
    print("Г) судья очереди: тяжёлая в выборе — --всё, лёгкая — без него")
    s = queue_stand(tmp, "Г")
    train = s.read("harness/config/release-train.yaml")
    s.change(s.proj, "harness/config/release-train.yaml",
             train + "входы_проб:\n  scripts/probe_heavy.py: [scripts/probe_heavy.py]\n",
             "стенд: тяжёлая проба во входах проб")
    args_log = s.logs / "stub-gates-args.log"
    read_args = lambda: args_log.read_text(encoding="utf-8").splitlines() if args_log.exists() else []  # noqa: E731
    branch, wt = s.tree("d1")
    s.change(wt, "scripts/probe_heavy.py", "print('тяжёлая')\n# правка ветки\n")
    code, data, out = s.queue(branch, "--json")
    check("Г: тяжёлая: код 0, выбор [тяжёлая-проба]", (0, ["тяжёлая-проба"]), (code, data.get("выбор")))
    check("Г: тяжёлая: gates.sh получил --всё", ["ключи=--всё"], read_args())
    check("Г: тяжёлая: проба исполнена", True, "проверка=тяжёлая-проба" in s.gates_sh_log())
    rows = env_lines(s)
    check("Г: тяжёлая: судил судья среза (PROJECT_DIR = дерево очереди)", True,
          bool(rows) and "/mq-" in rows[-1].get("PROJECT_DIR", ""))
    args_log.unlink(missing_ok=True)
    branch2, wt2 = s.tree("d2")
    s.change(wt2, "scripts/probe_other.py", "print('вторая')\n# правка ветки\n")
    code, data, out = s.queue(branch2, "--json")
    check("Г: лёгкая: код 0 и gates.sh без --всё", (0, ["ключи="]), (code, read_args()))
    rows = env_lines(s)
    check("Г: лёгкая: судил судья среза", True, bool(rows) and "/mq-" in rows[-1].get("PROJECT_DIR", ""))


def case_f_queue_live_apart(tmp: Path) -> None:
    # Поломка: проверка из `живое:` судит машину и смену; в дереве среза с видом пакета она
    # краснеет ложно (или зеленеет над не тем). Очередь не отделила живые — они ушли судье среза;
    # или отделила и не погнала вовсе — пачка влита без живого суда.
    print("Е) очередь: проверка из живое: — вторым вызовом в живом окружении, прочие — в срезе")
    s = queue_stand(tmp, "Е")
    s.change(s.proj, "harness/config/gates-live.yaml",
             'живое:\n  - проверка: "проба-вторая"\n    почему: стенд\n', "стенд: живая проверка")
    branch, wt = s.tree("f1")
    s.change(wt, "scripts/probe_other.py", "print('вторая')\n# правка ветки\n")
    s.change(wt, "scripts/node_lib.py", s.read("scripts/node_lib.py", wt) + "# правка ветки\n")
    code, data, out = s.queue(branch, "--json")
    check("Е: код 0, в выборе обе", (0, ["проба-вторая", "проба-узла"]), (code, sorted(data.get("выбор") or [])))
    calls = [line.removeprefix("только=") for line in s.gates_sh_log() if line.startswith("только=")]
    rows = env_lines(s)
    by_call = dict(zip(calls, rows)) if len(calls) == len(rows) else {}
    check("Е: два вызова gates.sh — срез и живое", ["проба-вторая", "проба-узла"], sorted(by_call))
    sliced, living = by_call.get("проба-узла", {}), by_call.get("проба-вторая", {})
    check("Е: прочая — судьёй среза (PROJECT_DIR = дерево очереди, вид пакета)", (True, True),
          ("/mq-" in sliced.get("PROJECT_DIR", ""),
           bool(sliced.get("HARNESS_STARTER")) and sliced.get("HARNESS_STARTER") != str(s.pkg)))
    check("Е: живая — в живом окружении (PROJECT_DIR не подменён, пакет живой)", ("", str(s.pkg)),
          (living.get("PROJECT_DIR"), living.get("HARNESS_STARTER")))


def case_e_sample_key() -> None:
    # Поломка: ключ отката читает код, а образца нет — копия не узнает, что очередь можно вернуть.
    print("Д) ключ MQ_JUDGE в образце harness.conf, умолчание — slice")
    # Повтор ключа в образце судит check-sample-config-keys.py (правило 4); здесь — значение.
    check("Д: MQ_JUDGE в образце равен slice", "slice", config.из_файла(str(SAMPLE_CONF)).get("MQ_JUDGE"))
    queue = mq.queue_text()
    check("Д: merge-queue.py читает MQ_JUDGE и зовёт judge-slice.sh", (True, True),
          ("MQ_JUDGE" in queue, "judge-slice.sh" in queue))


# ── поезд на runner: тот же клиент remote-run.py `ворота`, что у очереди (RUNNER_KINDS ∋ ворота) ──
# Поддельный клиент лежит рядом с КОПИЕЙ судьи (SCRIPTS_REAL — каталог судьи): код — из файла
# «runner-код» двора, вывод ступени «выбор» — в --итог-в, красная — файл «runner-красная».
FAKE_CLIENT = r"""import json, os, pathlib, sys
d = pathlib.Path(%r)
a = sys.argv[1:]
with (d / "звали").open("a", encoding="utf-8") as f:
    f.write("runner " + " ".join(a) + "\n")
    f.write("runner-без-соло=" + os.environ.get("HARNESS_GATES_NO_RECHECK", "") + "\n")
rc = int((d / "runner-код").read_text()) if (d / "runner-код").exists() else 0
if rc == 10:
    print("runner недоступен: проба — прогон локально", file=sys.stderr); sys.exit(10)
stages = json.loads(a[a.index("--ступени") + 1])
red = (d / "runner-красная").exists()
out = pathlib.Path(a[a.index("--итог-в") + 1])
names = stages[0]["имена"] if stages else []
text = "".join("  ПЛОХО · %%s (код 1)\n" %% n for n in names if red)
text += "=== итог: зелёных %%d, красных %%d ===\n" %% (0 if red else len(names), len(names) if red else 0)
(out / "вывод-выбор.log").write_text(text, encoding="utf-8")
outcome = "предел" if rc == 11 else "готов"
print(json.dumps({"машина": "runner", "исход": outcome,
                  "ступени": [{"имя": "выбор", "код": 1 if red else 0}]}, ensure_ascii=False))
sys.exit(rc)
"""


def runner_judge(base: Path) -> Path:
    """Копия судьи с поддельным клиентом рядом: дверь мутации — HARNESS_JUDGE_SLICE (копия)."""
    tool = base / "инструмент"
    tool.mkdir(parents=True, exist_ok=True)
    (tool / "judge-slice.sh").write_bytes(JUDGE.read_bytes())
    write(tool / "remote-run.py", FAKE_CLIENT % str(base))
    return tool / "judge-slice.sh"


def run_runner_judge(base: Path, judge: Path, kinds: str, code: int, *args: str) -> tuple[int, str, list]:
    (base / "звали").unlink(missing_ok=True)
    (base / "runner-код").write_text(str(code), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "SCRIPTS_REAL"}
    env.update(PROJECT_DIR=str(base / "живой-проект"), HARNESS_STARTER=str(base / "живой-пакет"),
               LOG_DIR=str(base / "лог"), RUNNER_KINDS=kinds)
    (base / "лог").mkdir(exist_ok=True)
    proc = subprocess.run(["bash", str(judge), *args], capture_output=True, text=True, errors="replace",
                          env=env, cwd=base, timeout=300)
    called = (base / "звали").read_text(encoding="utf-8").splitlines() if (base / "звали").exists() else []
    return proc.returncode, proc.stdout + proc.stderr, called


def case_g_train_on_runner(tmp: Path) -> None:
    # Поломка: поезд гонит полные ворота здесь при RUNNER_KINDS ∋ ворота (14.12: heavy-slot убил
    # их по 7200 с на перегруженной машине) или пишет второй клиент мимо remote-run.py; недоступный
    # runner роняет ход вместо здешнего прогона; потолок runner (11) перегоняется здесь вдвое.
    print("Ж) поезд: выбор среза — на runner тем же клиентом, что у очереди; недоступен — здесь")
    base = tmp / "Ж"
    proj, view, prev, cut = train_stand(base)
    judge = runner_judge(base)
    args = ("--дерево", str(proj), "--пакет", str(view), "--диапазон", f"{prev}..{cut}")
    log = lambda n: ("--журнал", str(base / f"лог/ворота-{n}.log"))  # noqa: E731
    gates = lambda called: [x for x in called if x.startswith("gates ")]  # noqa: E731
    runner = lambda called: [x for x in called if x.startswith("runner ")]  # noqa: E731

    code, out, called = run_runner_judge(base, judge, "ворота мутации", 0, *log(1), *args)
    sent = runner(called)
    check("Ж1: RUNNER_KINDS ∋ ворота — код 0, выбор здесь не гонялся", (0, []), (code, gates(called)))
    check("Ж1: клиент позван один раз видом «ворота» на срезе: основа = предмет = срез, база = прошлый",
          (1, True), (len(sent), bool(sent) and sent[0].startswith(
              f"runner ворота --основа {cut} --предмет {cut} --база {prev} --ступени ")))
    check("Ж1: ступень «выбор» несёт выбранное имя", True,
          bool(sent) and '"имя": "выбор"' in sent[0] and '"правленая"' in sent[0] and "потолок_с" in sent[0])
    check("Ж1: ядро всё равно здесь", True, f"ядро {prev}..{cut}" in called)

    (base / "runner-красная").touch()
    code, out, called = run_runner_judge(base, judge, "ворота", 0, *log(2), *args)
    (base / "runner-красная").unlink()
    check("Ж2: красная на runner — код 1 и имя в выводе судьи", (1, True),
          (code, "  ПЛОХО · правленая (код 1)" in out))

    code, out, called = run_runner_judge(base, judge, "ворота", 10, *log(3), *args)
    check("Ж3: runner недоступен (10) — выбор здесь, код 0, вслух", (0, ["gates --только правленая --всё"], True),
          (code, gates(called), "runner недоступен" in out))

    code, out, called = run_runner_judge(base, judge, "ворота", 11, *log(4), *args)
    check("Ж4: потолок runner (11) — «не дошли» (код 2), здесь не перегоняется", (2, []), (code, gates(called)))

    # 21.12 16:54: красная 6г гасила ворота поезда и убила клиента runner (код 143) — судья прочёл это
    # «runner недоступен» и гнал выбор ЗДЕСЬ 2 ч под нагрузкой 11–16. Здесь — только по коду 10.
    code, out, called = run_runner_judge(base, judge, "ворота", 143, *log(7), *args)
    check("Ж7: клиент runner убит (143) — «не дошли» (код 2), выбор здесь не гонится", (2, []), (code, gates(called)))

    code, out, called = run_runner_judge(base, judge, "мутации пробы", 0, *log(5), *args)
    check("Ж5: без «ворота» в RUNNER_KINDS — клиент не зовётся, выбор здесь", ([], ["gates --только правленая --всё"]),
          (runner(called), gates(called)))

    write(proj / "harness/config/runner.yaml", "здесь:\n  - правленая\n")
    code, out, called = run_runner_judge(base, judge, "ворота", 0, *log(6), *args)
    (proj / "harness/config/runner.yaml").unlink()
    check("Ж6: имя из runner.yaml «здесь» — гонится здесь, на runner нечего слать", (0, [], ["gates --только правленая --всё"]),
          (code, runner(called), gates(called)))


def case_h_quarantine_shard(tmp: Path) -> None:
    # Поломка: имя красной сверяется с карантином как есть — шард «очередь слияния 3/4» под записью
    # «очередь слияния» (карантин назван по проверке, ворота гонят шарды) остаётся новой и держит срез.
    print("З) красный шард под карантином проверки — в карантине, не новый")
    log = tmp / "з-журнал"
    write(log, "  ПЛОХО · очередь слияния 3/4 (код 1) — красная и соло\n"
               "  ПЛОХО · правленая (код 1) — красная и соло\n"
               "=== итог: зелёных 3, красных 2 ===\n"
               "  карантин · очередь слияния — красный, карточка hr.proba, до 2099-01-01\n")
    out = subprocess.run(["bash", "-c", 'source "$1"; judge_parse_output "$2" 1 1; '
                          'printf "%s|%s|%s|%s" "$TRAIN_RED" "$TRAIN_QUARANTINED" "$TRAIN_QUARANTINED_NAMES" "$TRAIN_RED_NAMES"',
                          "_", str(JUDGE), str(log)], capture_output=True, text=True).stdout
    check("З: красных 1 (правленая), в карантине 1 — шард «очередь слияния 3/4»",
          "1|1|очередь слияния 3/4|правленая", out)


def case_i_split_totals(tmp: Path) -> None:
    # Поломка: счёт красных берётся из ПОСЛЕДНЕГО итога, а выбор, расщеплённый runner.yaml, пишет два
    # итога — runner и здесь. 18.12 23:52 замок 1 сказал «красных 0» при красных «двери согласия».
    print("И) выбор на runner и здесь — два итога, счёт красных складывается")
    log = tmp / "и-журнал"
    write(log, "  ПЛОХО · двери согласия (код 1) — красная и соло\n"
               "=== итог: зелёных 44, красных 1, жёлтых 1 (обкатка) ===\n"
               "=== итог: зелёных 1, красных 0 ===\n")
    out = subprocess.run(["bash", "-c", 'source "$1"; judge_parse_output "$2" 1 1; '
                          'printf "%s|%s" "$TRAIN_RED" "$TRAIN_RED_NAMES"',
                          "_", str(JUDGE), str(log)], capture_output=True, text=True).stdout
    check("И: два итога — красных 1 (двери согласия), не последний итог 0", "1|двери согласия", out)


def case_r_here_beside_runner(tmp: Path) -> None:
    # Поломка: «здесь» ждёт конца второго сервера: шесть проверок простояли за ним 64 мин и
    # добавили к воротам ещё 13, из них 8 мин — ключ кэша, который ни разу не совпал.
    print("Р) «здесь» идёт рядом с runner, итог общий")
    base = tmp / "Р"
    tool = base / "инструмент"
    write(tool / "scripts/judge-slice.sh", JUDGE.read_text(encoding="utf-8"))
    write(tool / "harness/config/runner.yaml", "здесь: [местная]\n")
    write(tool / "scripts/gates.sh", f'echo "gates $* автовходы=${{GATES_AUTO_INPUTS:-}}" >> "{base}/звали"\n'
          f'[ ! -e "{base}/долго" ] || sleep 60\n'
          'echo "  ПЛОХО · местная (код 1) — красная и соло"\necho "=== итог: зелёных 0, красных 1 ==="\nexit 1\n')
    write(tool / "scripts/remote-run.py", f"""import pathlib, sys, time
base, out = pathlib.Path({str(base)!r}), pathlib.Path(sys.argv[sys.argv.index("--итог-в") + 1])
until = time.time() + 20
while not (base / "звали").exists() and time.time() < until:
    time.sleep(0.1)
(base / "рядом").write_text("да" if (base / "звали").exists() else "нет")
(out / "вывод-выбор.log").write_text("=== итог: зелёных 1, красных 0 ===\\n")
print('{{"ступени": [{{"имя": "выбор", "код": 0}}]}}')
sys.exit(int((base / "код").read_text()))
""")

    def judged(code: int) -> tuple[str, str, float]:
        for name in ("звали", "рядом"):
            (base / name).unlink(missing_ok=True)
        write(base / "код", str(code))
        write(base / "журнал", "")
        began = time.monotonic()
        script = ('source "$1"; train_selection_on_runner "$2" "$3" "местная|дальняя" 60 > /dev/null; '
                  'echo "код=$? красных=$TRAIN_RED имена=$TRAIN_RED_NAMES"')
        out = subprocess.run(["bash", "-c", script, "_", str(tool / "scripts/judge-slice.sh"), str(tool / "scripts"),
                              str(base / "журнал")], capture_output=True, text=True, timeout=120,
                             env={**os.environ, "TRAIN_SLICE_PROJECT": "b", "TRAIN_PREV_PROJECT": "a"}).stdout.strip()
        return out, (base / "рядом").read_text(encoding="utf-8"), time.monotonic() - began

    out, beside, _ = judged(0)
    check("Р: «здесь» начата, пока runner судит", "да", beside)
    check("Р: красная «здесь» держит срез", "код=1 красных=1 имена=местная", out)
    check("Р: зовётся только своё имя и без ключа по автовходам", "gates --только местная --всё автовходы=0",
          (base / "звали").read_text(encoding="utf-8").strip())
    write(base / "долго", "")
    out, _, seconds = judged(11)
    check("Р: runner не дошёл — код 2, «здесь» снята, её не ждут", (True, True), (out.startswith("код=2 "), seconds < 40))


CASES_PLAIN = (case_a_judge_exists, case_a_publish_delegates, case_e_sample_key)
def case_j_ceiling_signal(tmp: Path) -> None:
    # 20.12: постоянный прогон master дважды «не дошёл» — выбор под nice 19 шёл дольше потолка 120 мин
    # и был оборван, хотя работал. Слово владельца 15.12: превышение срока — сигнал с разбивкой, обрыв —
    # только зависание. JUDGE_CEILING_SIGNAL=1 — вызывающий держит свой предел зависания.
    print("Ж5) JUDGE_CEILING_SIGNAL=1: выбор дольше потолка доходит до итога, строка «превышение срока»")
    base = tmp / "Ж5"
    proj, view, prev, cut = train_stand(base)
    write(proj / "harness/config/release-train.yaml",
          'ядро:\n  - имя: секреты по диапазону\n    команда: "bash scripts/core.sh {прошлый}..{срез}"\n'
          'ядро_потолок_мин: 1\nвыбор: { потолок_мин: 0.02 }\n')
    write(proj / "scripts/a.sh", "sleep 3\nexit 0\n")
    args = ("--дерево", str(proj), "--пакет", str(view), "--диапазон", f"{prev}..{cut}")
    os.environ["JUDGE_CEILING_SIGNAL"] = "1"
    try:
        code, out, _ = run_judge(base, *args, "--журнал", str(base / "лог/ворота.log"))
    finally:
        del os.environ["JUDGE_CEILING_SIGNAL"]
    check("Ж5: дольше потолка — зелёный итог (код 0), не «не дошли»", 0, code)
    overrun = re.search(r"превышение срока: выбор (\d+) с при сроке (\d+) с; ядро (\d+) с", out)
    check("Ж5: строка «превышение срока» с секундами выбора, сроком и ядром", True,
          bool(overrun) and int(overrun.group(1)) >= 3 and overrun.group(2) == "1")
    # Без ключа потолок по-прежнему обрывает (поезд и очередь не тронуты).
    code, out, _ = run_judge(base, *args, "--журнал", str(base / "лог/ворота2.log"))
    check("Ж5: без ключа потолок обрывает — код 2", 2, code)


def case_n_named_on_runner(tmp: Path) -> None:
    # Поломка: названные проверки с диапазоном (ступень тяжёлых прогона master) идут здесь, а не на runner,
    # или их «не дошли» читается красной — список тяжёлых снялся бы непрогнанным.
    print("Н) --имена с --диапазоном: ступень на runner; «не дошли» — код 2; без диапазона — здесь")
    base = tmp / "Н"
    proj, view, prev, cut = train_stand(base)
    judge = runner_judge(base)
    args = ("--дерево", str(proj), "--пакет", str(view), "--имена", "правленая", "--всё")
    log = lambda n: ("--журнал", str(base / f"лог/ворота-{n}.log"))  # noqa: E731
    kinds = lambda called: [x.split(" ")[0] for x in called if x.startswith(("gates ", "runner ", "ядро "))]  # noqa: E731
    span = ("--диапазон", f"{prev}..{cut}")
    code, _, called = run_runner_judge(base, judge, "ворота", 0, *log(1), *args, *span)
    check("Н: с диапазоном — на runner, без ядра", (0, ["runner"]), (code, kinds(called)))
    code, _, called = run_runner_judge(base, judge, "ворота", 11, *log(2), *args, *span)
    check("Н: потолок runner — код 2", (2, ["runner"]), (code, kinds(called)))
    code, _, called = run_runner_judge(base, judge, "ворота", 0, *log(3), *args)
    check("Н: без диапазона (очередь) — здесь", (0, ["gates"]), (code, kinds(called)))


def red_turn_row(base: Path, prev: str, name: str) -> None:
    """Прошлый ход поезда того же прошлого выпуска: выбор красный, «name» красна и соло."""
    gates_log = base / "лог/release-train-gates-прошлый.log"
    write(gates_log, f"  ПЛОХО · {name} (код 1) — красная и соло\n=== итог: зелёных 0, красных 1 ===\n")
    row = {"v": 1, "ts": dt.datetime.now(dt.timezone.utc).isoformat(), "src": "scripts/publish.sh",
           "event": "train.step", "outcome": "refused",
           "data": {"состояние": "красный выбор", "ворота": "красный выбор", "прошлый_sha_проекта": prev,
                    "срез_проекта": "a" * 40, "журнал_ворот": str(gates_log), "красные": name}}
    write(base / "лог" / TRAIN_JOURNAL_NAME, json.dumps(row, ensure_ascii=False) + "\n")


def case_k_known_red_no_solo(tmp: Path) -> None:
    # 21.12: «обновление 1/3, 2/3» красны в каждом ходе поезда, и каждый ход после общего прогона
    # (~1780 с) гнал их соло ещё ~1010 с — 4 хода за день, ~70 мин хода на уже названную красную.
    # Поломка: судья не передаёт воротам красные прошлого хода (соло снова), берёт ход другого
    # прошлого выпуска, имя среды не едет на runner (белый список runner.yaml — HARNESS_*) или
    # меняет паспорт задания (счёт пар тени).
    print("К) красная прошлого хода того же выпуска — без соло, здесь и на runner")
    base = tmp / "К"
    proj, view, prev, cut = train_stand(base)
    write(proj / "harness/config/release-train.yaml",
          'ядро:\n  - имя: секреты по диапазону\n    команда: "bash scripts/core.sh {прошлый}..{срез}"\n'
          'ядро_потолок_мин: 1\nвыбор: { потолок_мин: 2 }\nповтор_зелёных_ч: 24\n')
    args = ("--дерево", str(proj), "--пакет", str(view), "--диапазон", f"{prev}..{cut}")

    code, out, called = run_judge(base, *args, "--журнал", str(base / "лог/ворота-0.log"))
    check("К0: прошлого хода нет — соло у всех (переменная пуста)", True, "без_соло=" in called)

    red_turn_row(base, prev, "правленая")
    code, out, called = run_judge(base, *args, "--журнал", str(base / "лог/ворота-1.log"))
    check("К1: красная прошлого хода — воротам «без соло» названа она", True, "без_соло=правленая" in called)
    check("К1: вслух названо, кому соло не гоняется", True, "без соло: правленая" in out)

    def reds_check(green: str) -> None:
        """Быстрая проверка поезда (release-train.py check_reds) после хода: green — позеленевшие."""
        row = {"v": 1, "ts": dt.datetime.now(dt.timezone.utc).isoformat(), "src": "scripts/release-train.py",
               "event": "train.stage", "outcome": "ok", "data": {"фаза": "конец", "позеленели": green}}
        with open(base / "лог" / TRAIN_JOURNAL_NAME, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    # Поломка: позеленевшая после красного хода остаётся «красной и соло» — её флейк держит выпуск.
    reds_check("правленая")
    code, out, called = run_judge(base, *args, "--журнал", str(base / "лог/ворота-1а.log"))
    check("К1а: после красного хода проверена зелёной — соло снова у неё", True, "без_соло=" in called)
    red_turn_row(base, prev, "правленая")
    reds_check("другая")
    code, out, called = run_judge(base, *args, "--журнал", str(base / "лог/ворота-1б.log"))
    check("К1б: позеленела другая — эта по-прежнему без соло", True, "без_соло=правленая" in called)

    red_turn_row(base, "b" * 40, "правленая")
    code, out, called = run_judge(base, *args, "--журнал", str(base / "лог/ворота-2.log"))
    check("К2: красная хода ДРУГОГО прошлого выпуска не в счёт", True, "без_соло=" in called)

    red_turn_row(base, prev, "правленая")
    judge = runner_judge(base)
    (judge.parent / "lib").symlink_to(SCRIPTS / "lib")
    code, out, called = run_runner_judge(base, judge, "ворота", 0, "--журнал", str(base / "лог/ворота-3.log"), *args)
    check("К3: на runner — клиент получает ту же переменную", True, "runner-без-соло=правленая" in called)

    rules = yaml.safe_load((ROOT / "harness/config/runner.yaml").read_text(encoding="utf-8"))["среда"]
    check("К4: имя проходит белый список среды runner.yaml и не в запрете", True,
          "HARNESS_GATES_NO_RECHECK" not in rules["запрет"]
          and any(fnmatch.fnmatchcase("HARNESS_GATES_NO_RECHECK", p) for p in rules["шаблоны"]))
    check("К4: имя — ключ предмета (паспорт задания от него не меняется)", True,
          "HARNESS_GATES_NO_RECHECK" in rules["предмета"])


HELD_CARD = "hr.proba-karantin"


def held_entry(gate: str, days: int = 3, key: bool = True, card: str = HELD_CARD) -> str:
    today = dt.date.today()
    return (f'  - гейт: "{gate}"\n    карточка: {card}\n    заведено: "{today - dt.timedelta(days=2)}"\n'
            f'    срок: "{today + dt.timedelta(days=days)}"\n' + ("    не_гонять_в_срезе: true\n" if key else ""))


def case_p_quarantine_not_run(tmp: Path) -> None:
    # 26.12: красная под карантином прощена заранее, а очередь и поезд гоняли её 13–17 мин на круг.
    # Поломка: признак действует без годной записи (просроченная, битая, без карточки) или с записью,
    # которую принесла сама ветка; пропуск не назван; пропущенная зачтена зелёной из итога очереди.
    print("П) карантин с признаком «не_гонять_в_срезе»: проверка не гонится и названа")
    base = tmp / "П"
    proj, view, prev, _ = train_stand(base)
    write(proj / "dev-map.yaml", f"version: 1\nlines:\n  - id: core\n    tasks:\n      - id: {HELD_CARD}\n        status: wip\n")
    quarantine = proj / "harness/config/gates-quarantine.yaml"
    count = iter(range(100))

    def commit(text: str) -> str:
        write(quarantine, text)
        subprocess.run(["git", "-C", str(proj), "add", "-A"], check=True)
        subprocess.run([*GIT, "-C", str(proj), "commit", "-qm", "карантин", "--allow-empty"], check=True)
        return subprocess.run(["git", "-C", str(proj), "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()

    def judged(*args: str) -> tuple[int, str, list]:
        code, out, called = run_judge(base, "--дерево", str(proj), "--пакет", str(view),
                                      "--журнал", str(base / f"лог/ворота-{next(count)}.log"), *args)
        return code, out, [line.split(" ")[2:] for line in called if line.startswith("gates ")]

    both, old = ("--имена", "правленая|старая красная"), ("--имена", "старая красная")
    everything = [["правленая|старая", "красная"]]
    due = dt.date.today() + dt.timedelta(days=3)
    named = f"карантин, не прогнана: старая красная, до {due}"

    commit("карантин:\n" + held_entry("старая красная"))
    code, out, ran = judged(*both)
    check("П1: годная с признаком — не прогнана, прочая прогнана, код 0", (0, [["правленая"]]), (code, ran))
    check("П1: пропуск назван именем и сроком", True, named in out)

    code, out, ran = judged(*old)
    check("П2: выбор пуст после пропуска — ворота не зовутся, не красно", (0, []), (code, ran))
    check("П2: сказано, что проверено 0, итога «зелёных» нет", (True, True, False),
          (named in out, "проверено 0 из 1" in out, "=== итог" in out))

    commit("карантин:\n" + held_entry("старая красная", key=False))
    code, out, ran = judged(*both)
    check("П3: без признака — прогнана и судится", (1, everything, False), (code, ran, "не прогнана:" in out))

    for tag, text in (("просрочена", held_entry("старая красная", days=-1)),
                      ("без карточки в карте", held_entry("старая красная", card="hr.net-takoj")),
                      ("дата битая", held_entry("старая красная").replace(str(due), "не-дата")),
                      ("признак не true", held_entry("старая красная").replace("срезе: true", 'срезе: "нет"'))):
        commit("карантин:\n" + text)
        code, out, ran = judged(*both)
        check(f"П4: запись {tag} — прогнана и красна", (1, everything, False), (code, ran, "не прогнана:" in out))
    commit("карантин:\n  - гейт: [\n    не_гонять_в_срезе: true\n")
    code, out, ran = judged(*both)
    check("П4: файл не разобран — прогнана и красна", (1, everything), (code, ran))

    commit("карантин: []\n")
    write(quarantine, "карантин:\n" + held_entry("старая красная"))
    code, out, ran = judged(*both)
    check("П5: записи нет на master (принесла сама ветка) — прогнана и красна", (1, everything), (code, ran))

    for tag, merged, own in (
            ("П8: запись ветки просрочена, а на master годна", held_entry("старая красная"), held_entry("старая красная", days=-1)),
            ("П9: на master запись без признака, его принесла ветка", held_entry("старая красная", key=False), held_entry("старая красная"))):
        commit("карантин:\n" + merged)
        write(quarantine, "карантин:\n" + own)
        code, out, ran = judged(*both)
        check(f"{tag} — прогнана и красна", (1, everything), (code, ran))

    # Путь поезда: выбор считает select-checks.py — под карантином «правленая».
    cut = commit("карантин:\n" + held_entry("правленая"))
    code, out, ran = judged("--диапазон", f"{prev}..{cut}")
    check("П6: поезд — не прогнана, ход не красный", (0, []), (code, ran))
    check("П6: «замок 1» называет её и не числит выбранной", True,
          bool(re.search(r"замок 1 .*выбрано 0, красных 0, карантин, не прогнана: правленая, до ", out)))

    # Запись с признаком на срезе есть, но негодна: имя гонится, что бы ни говорил итог очереди.
    write(proj / "harness/config/release-train.yaml",
          (proj / "harness/config/release-train.yaml").read_text(encoding="utf-8") + "повтор_зелёных_ч: 24\n")
    cut = commit("карантин:\n" + held_entry("правленая", days=-1))
    tree = subprocess.run(["git", "-C", str(proj), "rev-parse", "HEAD^{tree}"], capture_output=True, text=True,
                          check=True).stdout.strip()
    write(base / "лог/merge-queue/итоги/1.json", json.dumps({"отчёт": {
        "итог": "слито", "sha_до": prev, "sha_после": cut, "судили_дерево": tree, "пакет_судили": "",
        "выбор": ["правленая"], "зелёные": ["правленая"]}}))
    code, out, ran = judged("--диапазон", f"{prev}..{cut}")
    check("П7: просроченная с признаком из итога очереди зелёной не зачтена — прогнана",
          [["правленая", "--всё"]], ran)
    cut = commit("карантин: []\n")
    tree = subprocess.run(["git", "-C", str(proj), "rev-parse", "HEAD^{tree}"], capture_output=True, text=True,
                          check=True).stdout.strip()
    write(base / "лог/merge-queue/итоги/1.json", json.dumps({"отчёт": {
        "итог": "слито", "sha_до": prev, "sha_после": cut, "судили_дерево": tree, "пакет_судили": "",
        "выбор": ["правленая"], "зелёные": ["правленая"]}}))
    code, out, ran = judged("--диапазон", f"{prev}..{cut}")
    check("П7: стенд живой — без записи тот же итог очереди зачтён", [], ran)


CASES_TMP = (case_j_ceiling_signal, case_a_train_range, case_a_queue_names, case_b_queue_default_slice,
             case_l_queue_new_door, case_m_queue_no_package_files, case_c_queue_legacy, case_d_queue_heavy_all, case_f_queue_live_apart,
             case_g_train_on_runner, case_h_quarantine_shard, case_i_split_totals,
             case_k_known_red_no_solo, case_n_named_on_runner, case_p_quarantine_not_run,
             case_r_here_beside_runner)


def main() -> int:
    global checked, failed
    only = re.compile(os.environ.get("JUDGE_TEST_ONLY", ""))
    with tempfile.TemporaryDirectory() as raw:
        for case in (*CASES_PLAIN, *CASES_TMP):
            if not only.search(case.__name__):
                continue
            try:
                case() if case in CASES_PLAIN else case(Path(raw))
            except Exception as exc:  # noqa: BLE001 — падение случая = провал, не падение пробы
                checked += 1
                failed += 1
                print(f"  ПЛОХО {case.__name__}: исключение {type(exc).__name__}: {exc}")
    print(f"SELFTEST: {'зелёный' if not failed and checked else 'КРАСНЫЙ'} ({checked} проверок, неудач {failed})")
    return 1 if failed or not checked else 0


if __name__ == "__main__":
    sys.exit(main())
