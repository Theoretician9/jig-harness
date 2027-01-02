#!/usr/bin/env python3
"""Проба: красная проба выбора поезда повторяется один раз; зелёная при повторе — флейк, ход идёт.

    python3 scripts/test_train_flake_retry.py

План разбора выкатов 12.12, П3: v0.19.0 и v0.19.17 стояли на «красный выбор» по одной пробе
(«события: проба разбора», «события: проба записи»). Повтор красной уже есть в обёртке ворот
(scripts/lib/gates_check.sh, gates_recheck_reds: красная общего прогона — соло один раз,
соло-зелёная — событие gate.flake в gates-timing.jsonl). Поезд судит выбор через судью среза
(scripts/judge-slice.sh, train_judge_slice → judge_run_named → gates.sh --только), и эта проба
судит договор на пути поезда целиком:
  * проба, красная через раз (первый запуск красный, повтор зелёный), ход не останавливает:
    судья 0, ворота «зелёные»; событие gate.flake с её именем; строка хода train.step в
    release-train.jsonl несёт «флейки»: [имя], а строка «замок 1» называет флейк;
  * проба, красная всегда, останавливает ход: судья 1, состояние «красный выбор», имя в красных,
    «флейки» пусты;
  * повторов ровно один: красная и флейк запускаются по 2 раза, зелёная — 1 (не перегоняется).

Стенд — свой временный каталог: дерево среза с заглушками gates.sh (настоящая обёртка проверок
по двери GATES_CHECK_LIB), select-checks.py, self-prompt.py и ядром «true»; train_record берётся
из publish.sh текстом функции, ни ворота, ни поезд вживую не идут.
Двери мутаций: HARNESS_JUDGE_SLICE (судья), HARNESS_PUBLISH (publish.sh), GATES_CHECK_LIB (обёртка).
Код возврата: 0 — все случаи зелёные, 1 — есть красный.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import demon_parts  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent
JUDGE = os.environ.get("HARNESS_JUDGE_SLICE") or str(SCRIPTS / "judge-slice.sh")
PUBLISH = Path(os.environ.get("HARNESS_PUBLISH") or SCRIPTS / "publish.sh")
LIB = os.environ.get("GATES_CHECK_LIB") or str(SCRIPTS / "lib/gates_check.sh")
EVENTS_SH = str(SCRIPTS / "lib/events.sh")

GREEN, FLAKY, RED = "зелёная", "через-раз", "всегда-красная"

# Заглушка ворот: настоящая обёртка проверок, перепрогон включён, как в gates.sh; гонит только
# названные в --только. Каждый запуск проверки — строка в <стенд>/<имя>.runs.
GATES_STUB = r"""set -uo pipefail
ONLY=""; [ "${1:-}" = --только ] && ONLY=$2
LOG_DIR="$STAND/лог"
. "$STAND_LIB"
GATES_RECHECK=1
GATES_JOBS=1
стенд() { case "|$ONLY|" in *"|$1|"*) проверка "$1" bash "$STAND/check.sh" "$1" ;; esac; }
стенд "зелёная"
стенд "через-раз"
стенд "всегда-красная"
gates_wait_all
gates_recheck_reds
echo "=== итог: зелёных $GREEN, красных $RED$(gates_flakes_tail) ==="
[ "$RED" = 0 ]
"""

CHECK = r"""echo x >> "$STAND/$1.runs"
n=$(wc -l < "$STAND/$1.runs")
case "$1" in
    зелёная) echo всё хорошо ;;
    через-раз) [ $((n % 2)) = 0 ] && echo второй раз прошла || { echo упала под нагрузкой; exit 1; } ;;
    *) echo сломано по-настоящему; exit 3 ;;
esac
"""

SELECT_STUB = """import sys
корень = sys.argv[sys.argv.index("--корень") + 1]
print(open(корень + "/выбор.txt", encoding="utf-8").read().strip())
"""

TRAIN_CONF = "ядро:\n  - имя: ядро стенда\n    команда: \"true\"\nядро_потолок_мин: 1\nвыбор: { потолок_мин: 2 }\n"

DRIVER = r"""
. "$EVENTS_SH"
. "$JUDGE"
. "$STAND/record.sh"
PACKAGE_VIEW="$STAND/пакет" TRAIN_PREV_PROJECT=прошлый TRAIN_SLICE_PROJECT=срез
train_judge_slice "$STAND/проект" "$STAND/лог/ворота.log"; rc=$?
echo "ИТОГ rc=$rc состояние=$TRAIN_STATE ворота=$TRAIN_GATES красные=$TRAIN_RED_NAMES"
TRAIN_SLICE_PACKAGE=пакет TRAIN_PREV_TAG=v0 TRAIN_PREV_LINK=запись RELEASE_TAG="" TRAIN_STARTED=0
TRAIN_GATES_LOG="$STAND/лог/ворота.log"
train_record "$STAND/лог" "$rc"
"""

failed: list[str] = []
passed: list[str] = []


def case(name: str, ok: bool, detail: str = "") -> None:
    (passed if ok else failed).append(name)
    print(f"  {'ок' if ok else 'ПЛОХО'} · {name}" + ("" if ok else f" — {detail}"))


def train_record_text() -> str:
    """Функция train_record из publish.sh — текстом: publish.sh целиком не подключается."""
    match = re.search(r"^train_record\(\) \{.*?^\}$", demon_parts.text_at(PUBLISH), re.M | re.S)
    if not match:
        raise SystemExit(f"train_record не найдена в {PUBLISH}")
    return match.group(0) + "\n"


def stand(tmp: Path, names: list[str]) -> Path:
    tree = tmp / "проект"
    (tree / "scripts").mkdir(parents=True)
    (tree / "harness/config").mkdir(parents=True)
    (tmp / "лог").mkdir()
    (tmp / "пакет").mkdir()
    (tree / "scripts/gates.sh").write_text(GATES_STUB, encoding="utf-8")
    (tree / "scripts/select-checks.py").write_text(SELECT_STUB, encoding="utf-8")
    (tree / "scripts/self-prompt.py").write_text('print("карточки стенда")\n', encoding="utf-8")
    (tree / "harness/config/release-train.yaml").write_text(TRAIN_CONF, encoding="utf-8")
    (tree / "выбор.txt").write_text("|".join(names), encoding="utf-8")
    (tmp / "check.sh").write_text(CHECK, encoding="utf-8")
    (tmp / "record.sh").write_text(train_record_text(), encoding="utf-8")
    return tmp


def run(tmp: Path) -> str:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("HARNESS_LOG_DIR", "GATES_", "TRAIN_", "PROJECT_DIR", "HARNESS_STARTER"))}
    env.update(STAND=str(tmp), STAND_LIB=LIB, EVENTS_SH=EVENTS_SH, JUDGE=JUDGE, LC_ALL="C.UTF-8")
    proc = subprocess.run(["bash", "-c", DRIVER], capture_output=True, text=True, timeout=300, env=env)
    return proc.stdout + proc.stderr


def runs(tmp: Path, name: str) -> int:
    path = tmp / f"{name}.runs"
    return len(path.read_text(encoding="utf-8").splitlines()) if path.is_file() else 0


def rows(path: Path, event: str) -> list[dict]:
    if not path.is_file():
        return []
    found = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [r for r in found if r.get("event") == event]


def verdict(out: str) -> str:
    return next((line for line in out.splitlines() if line.startswith("ИТОГ ")), "")


def step(tmp: Path) -> dict:
    found = rows(tmp / "лог/release-train.jsonl", "train.step")
    return (found[-1].get("data") or {}) if found else {}


def flake_names(tmp: Path) -> list:
    return [(r.get("data") or {}).get("name") for r in rows(tmp / "лог/gates-timing.jsonl", "gate.flake")]


def judge(label: str, names: list[str], stops: bool, flakes: list[str], reds: list[str]) -> None:
    with tempfile.TemporaryDirectory(prefix="train-flake-retry-") as raw:
        tmp = stand(Path(raw), names)
        out = run(tmp)
        line, data, tail = verdict(out), step(tmp), out[-900:]
        if stops:
            case(f"{label}: ход остановлен — судья 1, «красный выбор»",
                 "rc=1 состояние=красный выбор" in line, tail)
        else:
            case(f"{label}: ход не остановлен — судья 0, ворота «зелёные»",
                 "rc=0 " in line and "ворота=зелёные" in line, tail)
        case(f"{label}: красные хода — {reds or 'нет'}",
             sorted(n for n in line.partition("красные=")[2].split(", ") if n) == sorted(reds), line or tail)
        for name in names:
            want = 2 if name in (FLAKY, RED) else 1
            case(f"{label}: «{name}» запущена {want} раз(а) — повтор ровно один, зелёные не перегоняются",
                 runs(tmp, name) == want, f"запусков {runs(tmp, name)}")
        case(f"{label}: событие gate.flake — {flakes or 'нет'}", flake_names(tmp) == flakes,
             f"события: {flake_names(tmp)}")
        case(f"{label}: строка хода train.step — «флейки»: {flakes}", data.get("флейки") == flakes,
             f"запись: {data}\n{tail}")
        lock = next((x for x in out.splitlines() if x.startswith("замок 1 · ворота поезда")), "")
        case(f"{label}: строка «замок 1» называет флейки",
             bool(lock) and all(f in lock for f in flakes) and (("флейк" in lock) == bool(flakes)), f"строка: «{lock}»")


def main() -> int:
    print("П3: повтор красной пробы выбора поезда")
    judge("красная через раз", [GREEN, FLAKY], stops=False, flakes=[FLAKY], reds=[])
    judge("красная всегда", [GREEN, RED], stops=True, flakes=[], reds=[RED])
    judge("флейк и красная вместе", [GREEN, FLAKY, RED], stops=True, flakes=[FLAKY], reds=[RED])
    print(f"=== итог: случаев {len(passed) + len(failed)}, неудач {len(failed)} ===")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
