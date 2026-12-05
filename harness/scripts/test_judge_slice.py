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

import importlib.util
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
JUDGE = Path(os.environ.get("HARNESS_JUDGE_SLICE") or SCRIPTS / "judge-slice.sh")
PUBLISH = Path(os.environ.get("HARNESS_PUBLISH") or SCRIPTS / "publish.sh")
SAMPLE_CONF = ROOT / "harness/config/harness.conf"
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
sys.path.insert(0, str(SCRIPTS / "lib"))
import config  # noqa: E402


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
    text = PUBLISH.read_text(encoding="utf-8")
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
    # Пакет до слияния: после него очередь переносит в пакет файлы ветки, и HEAD уходит.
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
    check("Б: вид пакета стоит на HEAD пакета до слияния", package_head, row.get("пакет_head"))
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
    queue = mq.QUEUE.read_text(encoding="utf-8")
    check("Д: merge-queue.py читает MQ_JUDGE и зовёт judge-slice.sh", (True, True),
          ("MQ_JUDGE" in queue, "judge-slice.sh" in queue))


CASES_PLAIN = (case_a_judge_exists, case_a_publish_delegates, case_e_sample_key)
CASES_TMP = (case_a_train_range, case_a_queue_names, case_b_queue_default_slice,
             case_c_queue_legacy, case_d_queue_heavy_all, case_f_queue_live_apart)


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
