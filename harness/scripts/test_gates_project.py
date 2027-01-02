#!/usr/bin/env python3
"""Проба: у копии идут проверки её проекта и машины, а пробы самого харнеса — нет.

Имена gates-project.yaml сверяются с разбором gates.sh и gates-hackathon.yaml: имя без проверки
молча не шло бы никогда. Отбор судится на настоящей обёртке gates_check.sh с подставными проверками.

    python3 scripts/test_gates_project.py      # 0 — неудач нет, 1 — есть
"""
import importlib.util
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
LISTED = ROOT / "harness" / "config" / "gates-project.yaml"
LAYER_SPEC = """реестры:
  - имя: gates-project
    разделы:
      - ключ: проверки
        id: имя
"""
OWN = "проверки:\n  - {имя: ассортимент, почему: свой каталог, команда: echo своя-шла}\n"
RUN = r"""
set -uo pipefail
export LC_ALL=C.UTF-8
ROOT="$1"; LOG_DIR="$2"; GATES_JOBS=1; GATES_RECHECK=0
GATES_COPY=$([ "${HARNESS_DEV_GATES:-0}" = 1 ] || echo 1)   # как в gates.sh, сверяет list_cases
. "$ROOT/scripts/lib/gates_check.sh"
проверка "секреты" bash -c 'echo ок'
проверка "проба харнеса" bash -c 'echo ок'
gates_run_project_own
gates_wait_all
gates_internal_skipped_line
echo "СЧЁТ $GREEN $RED"
"""
failed = 0


def case(name: str, expected, got) -> None:
    global failed
    good = expected == got
    failed += not good
    print(f"  ок    {name}" if good else f"  ПЛОХО {name}: ждали {expected!r}, вышло {got!r}")


def declared_checks() -> list:
    spec = importlib.util.spec_from_file_location("select_checks", HERE / "select-checks.py")
    select = importlib.util.module_from_spec(spec)
    sys.modules["select_checks"] = select
    spec.loader.exec_module(select)
    return select.parse_checks((HERE / "gates.sh").read_text(encoding="utf-8"))


def quick_names() -> set:
    """Имена быстрых ворот: там у «схема карты» своя команда, она судит карту проекта."""
    quick = yaml.safe_load((ROOT / "harness/config/gates-hackathon.yaml").read_text(encoding="utf-8"))["checks"]
    return {item["name"] for item in quick}


def declared_names() -> set:
    names = {check.name for check in declared_checks()}
    return names | quick_names()


def list_cases() -> None:
    rows = yaml.safe_load(LISTED.read_text(encoding="utf-8"))["проверки"]
    names, known = [row["имя"] for row in rows], declared_names()
    case("список и ворота прочитаны", (True, True), (len(names) > 10, len(known) > 100))
    case("каждое имя списка есть в воротах", [], sorted(set(names) - known))
    case("имена не повторяются", len(names), len(set(names)))
    probes = {check.name for check in declared_checks() if re.search(r"(^|/)test_|--selftest|--проба", check.text)}
    case("пробы кода харнеса в список копии не взяты", (True, []), (len(probes) > 300, sorted(set(names) & probes - quick_names())))
    main = yaml.safe_load((ROOT / "harness/config/update-rollback.yaml").read_text(encoding="utf-8"))["главные"]
    case("каждая главная проверка отката у копии идёт", [], sorted({row["имя"] for row in main} - set(names)))
    case("gates.sh отбирает проверки копии по ключу HARNESS_DEV_GATES", True,
         'GATES_COPY=$([ "${HARNESS_DEV_GATES:-0}" = 1 ] || echo 1); . ' in (HERE / "gates.sh").read_text(encoding="utf-8"))
    case("у каждой записи названа причина", [], [row["имя"] for row in rows if not row.get("почему")])


class Copy:
    """Проект копии: обёртка ворот настоящая, список и слой — свои."""

    def __init__(self, base: Path) -> None:
        self.root, self.log, self.layer = base / "project", base / "log", base / "layer"
        config = self.root / "harness" / "config"
        for folder in (config, self.log, self.layer):
            folder.mkdir(parents=True)
        (self.root / "scripts").symlink_to(HERE)
        self.listed = config / "gates-project.yaml"
        self.listed.write_text("проверки:\n  - {имя: секреты, почему: файлы проекта}\n", encoding="utf-8")
        self.calm = base / "loadavg"
        self.calm.write_text("0.00 0.00 0.00 1/1 1\n")

    def gates(self, dev: str = "0", only: str = "", judge_all: str = "") -> tuple:
        """(строки итога, прочий вывод)."""
        env = {key: value for key, value in os.environ.items() if not key.startswith("GATES_")}
        env.update(HARNESS_DEV_GATES=dev, GATES_JUDGE_ALL=judge_all, ONLY_CHECKS=only, GATES_AUTO_INPUTS="0", GATES_NO_CACHE="1",
                   GATES_LOADAVG_FILE=str(self.calm), HARNESS_COPY_LAYER_DIR=str(self.layer))
        done = subprocess.run(["bash", "-c", RUN, "stand", str(self.root), str(self.log)],
                              capture_output=True, text=True, env=env, timeout=120)
        output = done.stdout + done.stderr
        return next((line[5:] for line in output.splitlines() if line.startswith("СЧЁТ ")), "нет счёта"), output


def gate_cases(base: Path) -> None:
    copy = Copy(base)
    count, output = copy.gates()
    case("копия: проба харнеса не идёт и сосчитана", ("1 0", True),
         (count, "не идут: пробы самого харнеса (1)" in output))
    case("там, где харнес пишут, идут все", "2 0", copy.gates(dev="1")[0])
    case("строитель судит раскладку копии на стенде — идут все", "2 0", copy.gates(judge_all="1")[0])
    count, output = copy.gates(only="проба харнеса")
    case("выборка обновления назвала пробу харнеса — не идёт и не «не прогнано»", ("0 0", False),
         (count, "не прогнано" in output))
    listed = copy.listed.read_text(encoding="utf-8")
    copy.listed.write_text("проверки: []\n", encoding="utf-8")
    count, output = copy.gates()
    case("список пуст — идут все, и это названо", ("2 0", True), (count, "не прочитан — идут все" in output))
    copy.listed.write_text(listed, encoding="utf-8")


def layer_rows(base: Path, layer: str, spec: bool = True) -> list:
    """Последняя строка gates_project.py; spec — своё объявление слоя, иначе настоящее copy-layer.yaml."""
    base.mkdir()
    (base / "gates-project.local.yaml").write_text(layer, encoding="utf-8")
    (base / "spec.yaml").write_text(LAYER_SPEC, encoding="utf-8")
    own_spec = "copy_layer.spec_path = lambda: Path(sys.argv[2]); " if spec else ""
    code = ("import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); import copy_layer, gates_project; "
            f"{own_spec}print(gates_project.rows(Path(sys.argv[3]))[-1])")
    done = subprocess.run([sys.executable, "-c", code, str(HERE / "lib"), str(base / "spec.yaml"), str(LISTED)],
                          capture_output=True, text=True, env={**os.environ, "HARNESS_COPY_LAYER_DIR": str(base)})
    return done.stdout.strip() or done.stderr[-300:]


def layer_cases(base: Path) -> None:
    case("своя проверка копии взята из слоя", "('ассортимент', 'echo своя-шла')", layer_rows(base / "own", OWN))
    case("настоящий copy-layer.yaml объявляет проверки копии", "('ассортимент', 'echo своя-шла')",
         layer_rows(base / "declared", OWN, spec=False))
    for name, layer in (("слой не разобран", "проверки: [\n"),
                        ("имя занято харнесом", "проверки:\n  - {имя: секреты, команда: echo x}\n"),
                        ("своя проверка без команды", "проверки:\n  - {имя: пусто}\n")):
        row = layer_rows(base / name.replace(" ", "-"), layer)
        case(f"{name} — красная с причиной, а не тишина", (True, True),
             (row.startswith("('слой проверок проекта'"), "exit 1" in row))


def main() -> int:
    list_cases()
    with tempfile.TemporaryDirectory(prefix="harness-run-gates-project-") as scratch:
        gate_cases(Path(scratch) / "gates")
        layer_cases(Path(scratch))
    print(f"неудач {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
