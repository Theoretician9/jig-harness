#!/usr/bin/env python3
"""Пробы: суд master на втором сервере — слово «master» в RUNNER_KINDS.

Замер 21.12: ворота поезда и очереди шли на runner, а постоянный прогон master (8 прогонов, 8,3 ч
стены за сутки) и сверка красных на master в очереди (learn_master) — здесь. Контракт:

  * master-gates.sh: слово «master» в RUNNER_KINDS — судья получает в среде признак «ворота», и
    judge-slice.sh шлёт выбор среза клиентом remote-run.py ворота (основа и предмет — sha master);
    клиент недоступен (код 10) — выбор здесь, строка «runner недоступен: …» — в журнал демона;
    слова нет — признака у судьи нет: клиент не зовётся, ни одного ssh;
  * merge-queue.py learn_master: слово «master» и адрес runner — неизвестные master имена вне
    «здесь» уходят клиентом (основа = предмет = база = master), «здесь» — run_in_slot;
    клиент недоступен — всё через run_in_slot со строкой причины; слова нет — клиент не зовётся.

Стенд свой (временный каталог): демона — стенд test_master_gates.py с судьёй, который подключает
НАСТОЯЩИЙ judge-slice.sh и зовёт его train_selection; клиент runner — подставной remote-run.py через
SCRIPTS_REAL судьи и RUNNER_CLIENT очереди. Двери мутаций: MASTER_GATES_UNDER_TEST (демон),
HARNESS_MERGE_QUEUE (очередь).
Прогон: python3 scripts/test_master_gates_runner.py
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_master_gates as mg  # noqa: E402

QUEUE = Path(os.environ.get("HARNESS_MERGE_QUEUE") or HERE / "merge-queue.py")
CONF = mg.CONF

failures = 0


def check(name: str, expected, actual) -> None:
    global failures
    if expected == actual:
        print(f"  ок    {name}")
    else:
        failures += 1
        print(f"  ПЛОХО {name}: ждали «{expected}», вышло «{actual}»")


# Подставной клиент: доводы — строкой JSON в клиент.log; код — из «код-клиента» (умолчание 0);
# на 10 — строка недоступности в stderr, как у настоящего; на 0 — итог ступени «выбор», красные —
# имена из «красные-на-master».
FAKE_CLIENT = r'''import json, os, sys
stand = os.environ["STAND"]
args = sys.argv[1:]
with open(os.path.join(stand, "клиент.log"), "a", encoding="utf-8") as f:
    f.write(json.dumps(args, ensure_ascii=False) + "\n")
try:
    code = int(open(os.path.join(stand, "код-клиента")).read())
except OSError:
    code = 0
if code == 10:
    print("runner недоступен: ssh не ответил за 10 с — прогон локально", file=sys.stderr)
    sys.exit(10)
try:
    reds = open(os.path.join(stand, "красные-на-master"), encoding="utf-8").read().split()
except OSError:
    reds = []
stage = json.loads(args[args.index("--ступени") + 1])[0]
lines = [f"  ПЛОХО · {n} (код 1)" if n in reds else f"  ок · {n}" for n in stage["имена"]]
red = sum(n in reds for n in stage["имена"])
lines.append(f"=== итог: зелёных {len(stage['имена']) - red}, красных {red}")
with open(os.path.join(args[args.index("--итог-в") + 1], "вывод-выбор.log"), "w", encoding="utf-8") as f:
    f.write("\n".join(lines) + "\n")
print(json.dumps({"машина": "runner", "исход": "готов", "ступени": [{"имя": "выбор", "код": int(red > 0)}]}))
'''

# Судья стенда: среда (RUNNER_KINDS) — в признак.log; затем НАСТОЯЩИЙ train_selection judge-slice.sh
# с подставными select-checks.py и клиентом; здешний прогон выбора — в здесь.log.
RUNNER_JUDGE = r'''#!/usr/bin/env bash
S="$STAND"
printf '%s\n' "${RUNNER_KINDS-<нет>}" >> "$S/признак.log"
LOG=""; RANGE=""
a=("$@")
for ((i = 0; i < ${#a[@]}; i++)); do
    case "${a[$i]}" in
        --журнал) LOG="${a[$((i + 1))]}" ;;
        --диапазон) RANGE="${a[$((i + 1))]}" ;;
    esac
done
: >> "$LOG"
SCRIPTS_REAL="$S/клиент"
source "$JUDGE_REAL"
judge_run_named() {
    printf '%s\n' "$3" >> "$S/здесь.log"
    printf '=== итог: зелёных 2, красных 0\n' >> "$2"
    TRAIN_RED=0
}
TRAIN_PREV_PROJECT=${RANGE%%..*} TRAIN_SLICE_PROJECT=${RANGE##*..}
train_selection "$S/срез/scripts" "$LOG"
'''


def lines(path: Path) -> list:
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def client_calls(stand: Path) -> list:
    return [json.loads(x) for x in lines(stand / "клиент.log")]


def arg(args: list, flag: str) -> str:
    return args[args.index(flag) + 1] if flag in args else "нет довода"


def daemon_stand(tmp: Path, name: str, kinds: str) -> mg.Stand:
    st = mg.Stand(tmp / name)
    mg.write(st.base / "stub/judge-slice.sh", RUNNER_JUDGE, 0o755)
    mg.write(st.base / "клиент/remote-run.py", FAKE_CLIENT)
    mg.write(st.base / "срез/scripts/select-checks.py", 'print("альфа|бета")\n')
    mg.write(st.base / "срез/harness/config/release-train.yaml", "выбор: { потолок_мин: 2 }\n")
    with (st.base / "harness.conf").open("a", encoding="utf-8") as f:
        f.write(f'RUNNER_KINDS="{kinds}"\n')
    return st


def run_daemon(st: mg.Stand) -> tuple[int, str]:
    env = st.env()
    env.pop("RUNNER_KINDS", None)
    code, out, _ = st.run(env)
    return code, out


def case_daemon_on(tmp: Path) -> None:
    print("М1) слово master — выбор среза уходит клиентом runner, основа и предмет — sha master")
    st = daemon_stand(tmp, "М1", "ворота мутации пробы master")
    tip = st.commit("scripts/a.sh")
    code, out = run_daemon(st)
    calls = client_calls(st.base)
    check("М1: код демона 0", 0, code)
    check("М1: судья получил признак ворот", True, "ворота" in " ".join(lines(st.base / "признак.log")).split())
    check("М1: клиент позван один раз видом «ворота»", ["ворота"], [c[0] for c in calls])
    check("М1: основа и предмет — sha master", (tip, tip),
          (arg(calls[0], "--основа"), arg(calls[0], "--предмет")) if calls else None)
    check("М1: здесь выбор не шёл", [], lines(st.base / "здесь.log"))
    check("М1: в журнале демона — суд на runner", True, "выбор среза — на runner" in out)


def case_daemon_unavailable(tmp: Path) -> None:
    print("М2) слово master, runner недоступен (10) — выбор здесь, строка причины в журнале демона")
    st = daemon_stand(tmp, "М2", "ворота master")
    mg.write(st.base / "код-клиента", "10")
    st.commit("scripts/a.sh")
    code, out = run_daemon(st)
    check("М2: код демона 0", 0, code)
    check("М2: клиент позван", 1, len(client_calls(st.base)))
    check("М2: выбор прогнан здесь", ["альфа|бета"], lines(st.base / "здесь.log"))
    check("М2: строка причины — в журнале демона", True,
          "runner недоступен: ssh не ответил за 10 с — прогон локально" in out)


def case_daemon_off(tmp: Path) -> None:
    print("М3) слова master нет (ворота есть) — судья без признака, клиент не зовётся")
    st = daemon_stand(tmp, "М3", "ворота мутации пробы")
    st.commit("scripts/a.sh")
    code, out = run_daemon(st)
    check("М3: код демона 0", 0, code)
    check("М3: судья без признака ворот", False, "ворота" in " ".join(lines(st.base / "признак.log")).split())
    check("М3: клиент не позван", [], client_calls(st.base))
    check("М3: выбор прогнан здесь", ["альфа|бета"], lines(st.base / "здесь.log"))


def load_queue(stand: Path):
    spec = importlib.util.spec_from_file_location(f"mq_{stand.name}", QUEUE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    mg.write(stand / "клиент/remote-run.py", FAKE_CLIENT)
    module.RUNNER_CLIENT = stand / "клиент/remote-run.py"
    module.OUT = io.StringIO()
    local = []

    def run_in_slot(where, names, env, project, heartbeat=lambda: None, yield_now=lambda: False, package=None):
        local.append(list(names))
        reds = (stand / "красные-на-master").read_text(encoding="utf-8").split()
        return 0, "".join(f"  ПЛОХО · {n} (код 1)\n" for n in names if n in reds), 0.0

    module.run_in_slot = run_in_slot
    return module, local


def queue_stand(tmp: Path, name: str, kinds: list, client_code: int = 0, here: tuple = ()):
    stand = tmp / name
    repo = stand / "дерево"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "master", str(repo)], check=True)
    mg.write(repo / "f", "x\n")
    mg.write(repo / "harness/config/release-train.yaml", "выбор: { потолок_мин: 2 }\n")
    mg.git(repo, "add", "-A")
    mg.git(repo, "commit", "-qm", "master")
    mg.write(stand / "красные-на-master", "альфа\n")
    mg.write(stand / "код-клиента", str(client_code))
    module, local = load_queue(stand)
    module.runner_here_names = lambda: list(here)
    ctx = SimpleNamespace(runner_address="runner@стенд", runner_kinds=kinds, project=repo, slot_package=None,
                          log_dir=stand / "лог", queue_dir=stand / "очередь", runner_jobs_in_release="")
    ctx.log_dir.mkdir()
    report = SimpleNamespace(fields={"красные": ["альфа", "бета"], "выбор": ["альфа", "бета"]})
    os.environ["STAND"] = str(stand)
    reds = module.learn_master(ctx, repo, dict(os.environ), report, {})
    return stand, mg.git(repo, "rev-parse", "master"), reds, local, module.OUT.getvalue()


def case_queue_on(tmp: Path) -> None:
    print("О1) очередь, слово master — сверка красных на master уходит клиентом runner")
    stand, master, reds, local, _ = queue_stand(tmp, "О1", ["ворота", "master"])
    calls = client_calls(stand)
    check("О1: клиент позван видом «ворота»", ["ворота"], [c[0] for c in calls])
    check("О1: основа, предмет и база — master", (master, master, master),
          tuple(arg(calls[0], f) for f in ("--основа", "--предмет", "--база")) if calls else None)
    names = json.loads(arg(calls[0], "--ступени"))[0].get("имена") if calls else None
    check("О1: на runner — оба неизвестных имени", ["альфа", "бета"], names)
    check("О1: здесь не гонялось", [], local)
    check("О1: красна на master — альфа", ["альфа"], reds)


def case_queue_here_split(tmp: Path) -> None:
    print("О2) очередь, слово master — имя из «здесь» идёт здесь, остальное — на runner")
    stand, _, reds, local, _ = queue_stand(tmp, "О2", ["ворота", "master"], here=("бета",))
    calls = client_calls(stand)
    names = json.loads(arg(calls[0], "--ступени"))[0].get("имена") if calls else None
    check("О2: на runner — альфа", ["альфа"], names)
    check("О2: здесь — бета", [["бета"]], local)
    check("О2: красна на master — альфа", ["альфа"], reds)


def case_queue_unavailable(tmp: Path) -> None:
    print("О3) очередь, runner недоступен (10) — всё здесь, строка причины")
    stand, _, reds, local, out = queue_stand(tmp, "О3", ["ворота", "master"], client_code=10)
    check("О3: клиент позван", 1, len(client_calls(stand)))
    check("О3: здесь — оба имени", [["альфа", "бета"]], local)
    check("О3: строка причины", True, "runner недоступен: ssh не ответил за 10 с — прогон локально" in out)
    check("О3: красна на master — альфа", ["альфа"], reds)


def case_queue_off(tmp: Path) -> None:
    print("О4) очередь без слова master (ворота есть) — клиент не зовётся")
    stand, _, reds, local, _ = queue_stand(tmp, "О4", ["ворота", "мутации", "пробы"])
    check("О4: клиент не позван", [], client_calls(stand))
    check("О4: здесь — оба имени", [["альфа", "бета"]], local)
    check("О4: красна на master — альфа", ["альфа"], reds)


def case_package_default() -> None:
    print("П1) умолчание пакета: слова master в RUNNER_KINDS нет")
    kinds = mg.config.из_файла(str(CONF)).get("RUNNER_KINDS", "").split()
    check("П1: RUNNER_KINDS пакета без master", False, "master" in kinds)
    check("П1: слово master описано в harness.conf", True, "«master»" in CONF.read_text(encoding="utf-8"))


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="master-gates-runner-") as tmp_s:
        tmp = Path(tmp_s)
        for case in (case_daemon_on, case_daemon_unavailable, case_daemon_off,
                     case_queue_on, case_queue_here_split, case_queue_unavailable, case_queue_off):
            try:
                case(tmp)
            except Exception as error:  # падение случая — красная, а не обрыв остальных
                check(f"{case.__name__}: без исключения", "", f"{type(error).__name__}: {error}")
        case_package_default()
    print(f"ИТОГ test_master_gates_runner: {'зелёный' if not failures else 'КРАСНЫЙ'} (неудач {failures})")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
