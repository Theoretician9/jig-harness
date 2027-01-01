#!/usr/bin/env python3
"""Проба шардов ворот: долгий набор делится по случаям без потерь и пересечений (Ф4.1).

Зачем. Пробы обновления с настоящим раскладчиком (scripts/test_update_layout_rollback.py,
scripts/test_update_stale_question.py) и «очередь слияния» (scripts/test_merge_queue.py) идут
десятки минут — стена ворот упирается в них. Шарды режут стену,
но шард, потерявший случай, молча сужает ворота, а два шарда с одним случаем — молча
удлиняют. Имя и число шардов — ДАННЫЕ (harness/config/check-shards.yaml), не код.

Договор, который судит проба:
  а, б) набор `--список` печатает имена своих случаев (строка на случай), ничего не гоняя;
        `--шард i/N --список` — свою часть. Части по i = 1…N непусты, не пересекаются,
        в объединении — полный список; два вызова дают одно; `--шард 1/1` = полный список;
        довод вне 1…N или не «i/N» — код 2. Пустой полный список — провал.
  в) выбор (select-checks.py) по файлу набора отдаёт все N имён шардов по образцу из
     данных и не отдаёт целое имя; при `число: 1` — прежнее целое имя (откат).
  г) обёртка ворот (scripts/lib/gates_check.sh): `проверка "<имя>" <команда>` при шардах
     в данных гонит N проверок с именами шардов и командой «<команда> --шард i/N»;
     ONLY_CHECKS с целым именем берёт все шарды, с именем шарда — один.
  д) шард тяжёлой проверки (раздел `--всё`) тоже тяжёлый: очередь слияния зовёт его с --всё.
  е) у пробы коммита каждая функция section_* стоит в списке разделов, узкие и полные вместе — все
     разделы, gates.sh зовёт обе половины, и правка хука выбирает обе.

Двери (мутации КОПИИ): SHARDS_SUITE_UPDATE, SHARDS_SUITE_QUEUE, SHARDS_SUITE_TRAIN,
SHARDS_SUITE_SNAPSHOT, SHARDS_SUITE_HOST — наборы; SHARDS_SELECT — select-checks.py; SHARDS_GATES — gates.sh;
GATES_CHECK_LIB — обёртка ворот; HARNESS_CHECK_SHARDS — путь данных, его читают выбор и обёртка
(проба подставляет свои данные стенда).

    python3 scripts/test_check_shards.py [--набор "<проверка>"]   # один набор, без выбора и обёртки
Код 0 — договор держится; 1 — нет.
"""
from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "harness/config/check-shards.yaml"
ROLLBACK = "обновление: откат укладки"
QUESTION = "обновление: вопрос о прежних файлах"
TRAIN = "поезд выпусков"
CHECKLIST = "чек-лист выпуска"
HACKATHON = "хакатон"
SNAPSHOT = "коммит судит снимок индекса"
SNAPSHOT_FULL = f"{SNAPSHOT}: полный набор"
HOST = "хозяин машины"
SUITES = {
    ROLLBACK: os.environ.get("SHARDS_SUITE_UPDATE") or str(ROOT / "scripts/test_update_layout_rollback.py"),
    QUESTION: str(ROOT / "scripts/test_update_stale_question.py"),
    "очередь слияния": os.environ.get("SHARDS_SUITE_QUEUE") or str(ROOT / "scripts/test_merge_queue.py"),
    TRAIN: os.environ.get("SHARDS_SUITE_TRAIN") or str(ROOT / "scripts/test_release_train.py"),
    CHECKLIST: str(ROOT / "scripts/test_publish_check_list.py"),
    HACKATHON: str(ROOT / "scripts/test_hackathon.py"),
    HOST: os.environ.get("SHARDS_SUITE_HOST") or str(ROOT / "scripts/check-host-independence.py"),
    SNAPSHOT: os.environ.get("SHARDS_SUITE_SNAPSHOT") or str(ROOT / "scripts/test_pre_commit_snapshot.sh"),
}
SUITES[SNAPSHOT_FULL] = SUITES[SNAPSHOT]
# Доводы, с которыми набор зовут ворота (gates.sh): делится то, что под ними, а не весь файл.
SUITE_ARGS = {SNAPSHOT: ("--узкие",), SNAPSHOT_FULL: ("--полные",)}
SELECT = os.environ.get("SHARDS_SELECT") or str(ROOT / "scripts/select-checks.py")
GATES = Path(os.environ.get("SHARDS_GATES") or ROOT / "scripts/gates.sh")
LIB = os.environ.get("GATES_CHECK_LIB") or str(ROOT / "scripts/lib/gates_check.sh")

passed: list[str] = []
failed: list[str] = []


def case(name: str, ok: bool, detail: str = "") -> None:
    (passed if ok else failed).append(name)
    print(f"  {'ок' if ok else 'ПЛОХО'} · {name}" + ("" if ok else f" — {detail}"))


def listing(suite: str, *shard: str) -> tuple[int, list[str]]:
    """Имена случаев набора; предел 120 с — список не гоняет случаи (полный прогон идёт 25 мин)."""
    program = "bash" if suite.endswith(".sh") else sys.executable
    try:
        proc = subprocess.run([program, suite, *shard, "--список"], capture_output=True,
                              text=True, timeout=120, cwd=ROOT)
    except subprocess.TimeoutExpired:
        return 124, []
    return proc.returncode, [line for line in proc.stdout.splitlines() if line.strip()]


def shard_names(data: dict, check: str, count: int) -> list[str]:
    return [data["имя"].format(проверка=check, i=i, n=count) for i in range(1, count + 1)]


def judge_suite(check: str, suite: str, count: int) -> None:
    # Набор без договора не знает «--список» и пошёл бы гнать все случаи (25 мин, свой стенд):
    # без обоих доводов в тексте он не зовётся вовсе.
    text = Path(suite).read_text(encoding="utf-8")
    if "--список" not in text or "--шард" not in text:
        case(f"{check}: набор знает --шард и --список", False, f"{suite}: доводов нет")
        return
    args = SUITE_ARGS.get(check, ())
    code, full = listing(suite, *args)
    case(f"{check}: полный список случаев непуст, код 0", code == 0 and bool(full),
         f"код {code}, случаев {len(full)}")
    case(f"{check}: имена случаев не повторяются", len(full) == len(set(full)),
         f"повторов {len(full) - len(set(full))}")
    parts = []
    for i in range(1, count + 1):
        code_i, part = listing(suite, *args, "--шард", f"{i}/{count}")
        case(f"{check}: шард {i}/{count} — код 0, непуст", code_i == 0 and bool(part),
             f"код {code_i}, случаев {len(part)}")
        parts.append(part)
    union = [name for part in parts for name in part]
    case(f"{check}: сумма случаев шардов = полному ({len(full)})",
         bool(full) and len(union) == len(full), f"сумма {len(union)}, полный {len(full)}")
    case(f"{check}: объединение шардов = полный список", bool(full) and set(union) == set(full),
         f"потеряны {sorted(set(full) - set(union))[:5]}, лишние {sorted(set(union) - set(full))[:5]}")
    overlap = {n for a in range(count) for b in range(a + 1, count) for n in set(parts[a]) & set(parts[b])}
    case(f"{check}: шарды не пересекаются", not overlap, f"общие {sorted(overlap)[:5]}")
    again = [listing(suite, *args, "--шард", f"{i}/{count}")[1] for i in range(1, count + 1)]
    case(f"{check}: деление детерминировано (второй вызов тот же)", again == parts, "списки разошлись")
    code_one, one = listing(suite, *args, "--шард", "1/1")
    case(f"{check}: --шард 1/1 = полный список (откат)", code_one == 0 and one == full and bool(full),
         f"код {code_one}, случаев {len(one)} из {len(full)}")
    for bad in ("0/4", "5/4", "4", "x/y"):
        code_bad, _ = listing(suite, *args, "--шард", bad)
        case(f"{check}: --шард {bad} — отказ кодом 2", code_bad == 2, f"код {code_bad}")


def judge_snapshot_halves(suite: str) -> None:
    """Ворота зовут пробу коммита двумя строками: раздел вне обеих не судил бы никто."""
    everything, narrow, full = (listing(suite, *args)[1]
                                for args in ((), SUITE_ARGS[SNAPSHOT], SUITE_ARGS[SNAPSHOT_FULL]))
    case(f"{SNAPSHOT}: узкие и полные вместе — все разделы, без общих ({len(everything)})",
         bool(narrow) and bool(full) and sorted(narrow + full) == sorted(everything),
         f"узких {len(narrow)}, полных {len(full)}, всего {len(everything)}")
    # Списки разделов ведут руками: функцию вне списка и имя без функции не гонит никто, а проба зелёная.
    written = re.findall(r"^section_(\w+)\(\)", Path(suite).read_text(encoding="utf-8"), re.M)
    case(f"{SNAPSHOT}: каждая функция раздела стоит в списке, каждое имя списка — функция ({len(written)})",
         bool(written) and sorted(written) == sorted(everything), f"расходятся {set(written) ^ set(everything)}")
    called = dict(re.findall(r'^\s*проверка "([^"]+)" bash scripts/test_pre_commit_snapshot\.sh (.*)$',
                             GATES.read_text(encoding="utf-8"), re.M))
    want = {check: " ".join(SUITE_ARGS[check]) for check in (SNAPSHOT, SNAPSHOT_FULL)}
    case(f"{SNAPSHOT}: gates.sh зовёт обе половины", called == want, f"зовёт {called}")


def load(name: str, path: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module    # dataclass ищет свой модуль по имени
    spec.loader.exec_module(module)
    return module


def judge_heavy(data: dict) -> None:
    """Шард, не признанный тяжёлым, ушёл бы в gates.sh без --всё: «выбрано, не прогнано» и отказ ветке."""
    sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "scripts/lib")]
    queue = load("merge_queue_under_test", str(ROOT / "scripts/merge-queue.py"))
    queue.select_checks = load("select_checks_under_test", SELECT)
    heavy = {c.name for c in queue.select_checks.parse_checks(GATES.read_text(encoding="utf-8")) if c.heavy}
    for check in (SNAPSHOT, SNAPSHOT_FULL):
        count = next(s["число"] for s in data["шарды"] if s["проверка"] == check)
        shard = shard_names(data, check, count)[0]
        command, _ = queue.slot_command(ROOT, [shard], Path("место"), Path("вывод"), None)
        case(f"очередь: «{shard}» из раздела --всё — gates.sh получает --всё",
             check in heavy and command[-1] == "--всё", f"тяжёлая: {check in heavy}, хвост команды {command[-2:]}")


def select(files: list[str], data_path: Path) -> list[str]:
    env = dict(os.environ, HARNESS_CHECK_SHARDS=str(data_path))
    proc = subprocess.run([sys.executable, SELECT, "--файлы", *files, "--имена"], capture_output=True,
                          text=True, timeout=300, cwd=ROOT, env=env)
    return [n for n in proc.stdout.strip().split("|") if n] if proc.returncode == 0 else []


def write_data(tmp: Path, data: dict, count: int) -> Path:
    path = tmp / f"shards-{count}.yaml"
    stand = {"имя": data["имя"], "шарды": [{"проверка": s["проверка"], "число": count} for s in data["шарды"]]}
    path.write_text(yaml.safe_dump(stand, allow_unicode=True), encoding="utf-8")
    return path


def judge_selection(data: dict, tmp: Path) -> None:
    files = {ROLLBACK: "scripts/test_update_layout_rollback.py", QUESTION: "scripts/test_update_stale_question.py",
             "очередь слияния": "scripts/test_merge_queue.py", TRAIN: "scripts/test_release_train.py",
             CHECKLIST: "scripts/test_publish_check_list.py", HACKATHON: "scripts/test_hackathon.py",
             SNAPSHOT: "scripts/pre-commit-gate.sh", SNAPSHOT_FULL: "scripts/pre-commit-gate.sh"}
    for count in (4, 3):
        data_path = write_data(tmp, data, count)
        for check, path in files.items():
            chosen = select([path], data_path)
            want = shard_names(data, check, count)
            case(f"выбор: {path} при числе {count} — все {count} шарда «{check}», целого имени нет",
                 all(n in chosen for n in want) and check not in chosen, f"выбрано {chosen}")
    one = write_data(tmp, data, 1)
    chosen = select([files[ROLLBACK]], one)
    case(f"выбор: число 1 — прежнее целое имя «{ROLLBACK}» (откат)",
         ROLLBACK in chosen and not any(n.startswith(f"{ROLLBACK} ") and "/" in n for n in chosen),
         f"выбрано {chosen}")


# $1 — LOG_DIR стенда, $2 — обёртка, $3 — заглушка набора; проверка пишет довод в $1/runs.
STAND = r"""
set -uo pipefail
export LC_ALL=C.UTF-8
LOG_DIR="$1"
. "$2"
GATES_JOBS=1
проверка "обновление: откат укладки" python3 "$3" "$1/runs"
проверка "соседняя" python3 "$3" "$1/runs"
gates_wait_all
printf 'СЧЁТ %s %s\n' "$GREEN" "$RED"
"""

STUB = """import sys
args = sys.argv[2:]
with open(sys.argv[1], "a", encoding="utf-8") as log:
    log.write(" ".join(args or ["целиком"]) + "\\n")
"""


def run_gates_stand(tmp: Path, data_path: Path, only: str | None) -> tuple[str, list[str]]:
    log_dir = tmp / f"stand-{abs(hash((str(data_path), only)))}"
    log_dir.mkdir()
    stub = tmp / "stub.py"
    stub.write_text(STUB, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("HARNESS_LOG_DIR", "GATES_", "ONLY_", "EXCEPT_"))}
    env.update(HARNESS_CHECK_SHARDS=str(data_path), GATES_NO_CACHE="1", GATES_AUTO_INPUTS="0")
    if only is not None:
        env["ONLY_CHECKS"] = only
    proc = subprocess.run(["bash", "-c", STAND, "stand", str(log_dir), LIB, str(stub)],
                          capture_output=True, text=True, timeout=120, env=env)
    runs = log_dir / "runs"
    return proc.stdout + proc.stderr, runs.read_text(encoding="utf-8").splitlines() if runs.is_file() else []


def judge_gates(data: dict, tmp: Path) -> None:
    four = write_data(tmp, data, 4)
    out, runs = run_gates_stand(tmp, four, None)
    want = sorted([f"--шард {i}/4" for i in range(1, 5)] + ["целиком"])
    case(f"ворота: «{ROLLBACK}» идёт 4 шардами с --шард i/4, соседняя — целиком",
         sorted(runs) == want, f"запуски {runs}\n{out[-400:]}")
    names = shard_names(data, ROLLBACK, 4)
    case("ворота: в выводе имена всех 4 шардов из данных", all(n in out for n in names), out[-600:])
    case("ворота: счёт — 5 зелёных, 0 красных", "СЧЁТ 5 0" in out, out[-400:])
    _, runs = run_gates_stand(tmp, four, ROLLBACK)
    case("ворота: --только целым именем — все 4 шарда",
         sorted(runs) == sorted(f"--шард {i}/4" for i in range(1, 5)), f"запуски {runs}")
    _, runs = run_gates_stand(tmp, four, names[1])
    case(f"ворота: --только «{names[1]}» — один шард 2/4", runs == ["--шард 2/4"], f"запуски {runs}")
    _, runs = run_gates_stand(tmp, write_data(tmp, data, 1), None)
    case(f"ворота: число 1 — «{ROLLBACK}» целиком, без --шард (откат)", runs == ["целиком", "целиком"],
         f"запуски {runs}")


def main() -> int:
    data = yaml.safe_load(DATA.read_text(encoding="utf-8")) or {}
    entries = {s.get("проверка"): s.get("число") for s in data.get("шарды") or []}
    want = {ROLLBACK: 5, QUESTION: 2, "очередь слияния": 4, TRAIN: 6, CHECKLIST: 4, HACKATHON: 2,
            SNAPSHOT: 3, SNAPSHOT_FULL: 4, HOST: 72}
    case(f"данные: шарды {want}, образец имени есть", entries == want
         and "{i}" in str(data.get("имя", "")) and "{проверка}" in str(data.get("имя", "")),
         f"{DATA}: {data}")
    if failed:
        print(f"ШАРДЫ: данных нет — судить нечем ({len(failed)} провалов)")
        return 1
    # Набор с числом 1 идёт целиком и договора --шард не обязан знать.
    for check, suite in SUITES.items():
        if entries[check] > 1 and (sys.argv[1:2] != ["--набор"] or check == sys.argv[2]):
            judge_suite(check, suite, entries[check])
    if len(sys.argv) == 3 and sys.argv[1] == "--набор":
        print(f"ШАРДЫ: {'зелёный' if not failed else 'КРАСНЫЙ'} (ок {len(passed)}, провалов {len(failed)})")
        return 1 if failed else 0
    judge_snapshot_halves(SUITES[SNAPSHOT])
    judge_heavy(data)
    with tempfile.TemporaryDirectory(prefix="check-shards-") as raw:
        judge_selection(data, Path(raw))
        judge_gates(data, Path(raw))
    print(f"ШАРДЫ: {'зелёный' if not failed else 'КРАСНЫЙ'} (ок {len(passed)}, провалов {len(failed)})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
