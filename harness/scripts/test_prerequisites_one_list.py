#!/usr/bin/env python3
"""Проба: предпосылка, добавленная только в список, видна и установщикам, и осмотру машины.

Список — harness/config/prerequisites.txt. Проба берёт его копию, дописывает строку о программе,
которой нет ни на одной машине, и спрашивает каждую сторону:
  - осмотр машины (server_hygiene_check.py) называет её нарушением;
  - установщик без root (install-user.sh) отказывает с её именем;
  - USTANOVIT.sh ставит её пакет шагом 2 и доставляет шагом 12 на повторе, а его проверка красная;
  - гейт стека (check-stack-registry.py) требует решения о её пакете.
Без строки те же стороны о ней молчат. Функции USTANOVIT.sh достаются разбором; пустой разбор — провал.

Двери: USTANOVIT_UNDER_TEST — установщик; PREREQUISITES_JUDGE — судья (мутация).
Итог: «ПРЕДПОСЫЛКИ: …», код 0 — все стороны видят одну строку.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import config  # noqa: E402

PROGRAM, PACKAGE = "net-takoj-programmy", "net-takogo-paketa"
ROW = f"выдумка | обязательное | все | программа | {PROGRAM} | {PACKAGE} | случай пробы\n"
ROOT_ROW = ROW.replace("| все |", "| root |")
bad = []


def case(name: str, ok: bool, seen: str = "") -> None:
    print(f"  {'ок   ' if ok else 'ПЛОХО'} {name}{'' if ok else ': ' + seen.strip()[-400:]}")
    if not ok:
        bad.append(name)


def first_file(*paths: Path) -> Path:
    return next((p for p in paths if p.is_file()), paths[0])


ROOT = HERE.parent
LIST = first_file(ROOT / "harness/config/prerequisites.txt", ROOT / "config/prerequisites.txt")
HYGIENE = first_file(ROOT / "harness/demons/server_hygiene_check.py", ROOT / "demons/server_hygiene_check.py")
STACK = first_file(ROOT / "harness/config/stack.yaml", ROOT / "config/stack.yaml")
JUDGE_UNDER_TEST = Path(os.environ.get("PREREQUISITES_JUDGE") or HERE / "lib" / "prerequisites.sh")


def run(argv: list, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run(argv, env={**os.environ, **env}, capture_output=True, text=True, timeout=300,
                          stdin=subprocess.DEVNULL)


def hygiene_side(work: Path, conf: dict, judge: Path) -> None:
    code = ("import runpy, sys; m = runpy.run_path(sys.argv[1]); g = m['проверить_предпосылки'].__globals__; "
            "g['СУДЬЯ_ПРЕДПОСЫЛОК'] = sys.argv[2]; print('\\n'.join(m['проверить_предпосылки']()))")
    for title, listed, expected in (("строка в списке — осмотр машины называет", work / "со-строкой", True),
                                    ("строки нет — осмотр о ней молчит", work / "без-строки", False),
                                    # Корень стенда принадлежит не root: это установка без root.
                                    ("строка только для root — осмотр установки без root молчит",
                                     work / "только-root", False)):
        done = run([sys.executable, "-B", "-c", code, str(HYGIENE), str(judge)], PREREQUISITES_LIST=str(listed), **conf)
        case(title, done.returncode == 0 and (PROGRAM in done.stdout) == expected
             and "не осмотрены" not in done.stdout, done.stdout + done.stderr)
    done = run([sys.executable, "-B", "-c", code, str(HYGIENE), str(judge)],
               PREREQUISITES_LIST=str(work / "нет-файла"), **conf)
    case("списка нет — осмотр говорит «не осмотрены», а не молчит", "не осмотрены" in done.stdout,
         done.stdout + done.stderr)


def user_installer_side(work: Path, judge: Path) -> None:
    """Стенд — копия двери с судьёй рядом: до отказа она ничего не ставит."""
    stand = work / "без-root" / "scripts"
    (stand / "lib").mkdir(parents=True)
    shutil.copy(HERE / "install-user.sh", stand)
    shutil.copy(judge, stand / "lib")
    done = run(["bash", str(stand / "install-user.sh")], PREREQUISITES_LIST=str(work / "со-строкой"),
               HOME=str(work / "дом"), HARNESS_HOME=str(work / "дом" / ".harness"))
    case("установка без root отказывает и называет строку", done.returncode == 1 and PROGRAM in done.stderr,
         done.stdout + done.stderr)


def installer_text() -> str:
    path = Path(os.environ.get("USTANOVIT_UNDER_TEST") or config.katalog_paketa() / "USTANOVIT.sh")
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def function(text: str, name: str) -> str:
    found = re.search(rf"^{name}\(\) \{{.*?^\}}$", text, re.S | re.M)
    if not found:
        case(f"функция {name} есть в установщике", False, "разбор пуст")
        return f"{name}() {{ :; }}"
    return found.group(0)


def root_installer_side(work: Path, conf: dict, judge: Path) -> None:
    text = installer_text()
    if not text:
        print("  пропуск: установщика рядом нет — он живёт в пакете")
        return
    if "apt_поставить git tmux curl" in text:
        print("  пропуск: установщик прежний, пакеты шага 2 в нём текстом — заплата ещё не легла")
        return
    functions = "\n".join(function(text, name) for name in ("предпосылки_на_месте", "шаг_2", "шаг_12"))
    stand = f"""set -Eeuo pipefail
. '{judge}'
{functions}
заголовок() {{ :; }}; скажи() {{ :; }}; уже_сделан() {{ return 1; }}; отметить() {{ :; }}
поставить_рисование() {{ :; }}; делай() {{ echo "+ $1"; }}
проверка() {{ if eval "$3"; then echo 'проверка зелёная'; else echo 'проверка красная'; fi; }}
стоп() {{ echo "СТОП: $2"; exit 9; }}; package_check_ids() {{ return 1; }}
APT_UPDATE=apt-update DRY=0 HARNESS_SRC=/нет SCRIPT_DIR=/нет DONE_LIST=() MANUAL_LIST=() FAILED_LIST=()
"""
    for listed, expected in (("со-строкой", True), ("без-строки", False)):
        out = run(["bash", "-c", stand + "шаг_2"], PREREQUISITES_LIST=str(work / listed), **conf).stdout
        apt = " ".join(line for line in out.splitlines() if "apt_поставить" in line)
        case(f"шаг 2, список {listed}: пакеты списка в команде apt",
             " git " in apt and (PACKAGE in apt) == expected, out)
        case(f"шаг 2, список {listed}: проверка судит строку", (PROGRAM in out) == expected
             and ("проверка красная" in out or not expected), out)
        # Дальше доставки шаг 12 в стенде не идёт: списка служб нет, и он встаёт на «СТОП».
        out = run(["bash", "-c", stand + "шаг_12"], PREREQUISITES_LIST=str(work / listed), **conf).stdout
        case(f"шаг 12, список {listed}: на повторе доставляет недостающее",
             "СТОП" in out and (PACKAGE in out) == expected, out)


def stack_side(work: Path) -> None:
    package = work / "пакет"
    (package / "harness" / "config").mkdir(parents=True)
    (package / "USTANOVIT.sh").write_text("true\n", encoding="utf-8")
    shutil.copy(work / "со-строкой", package / "harness" / "config" / "prerequisites.txt")
    done = run([sys.executable, "-B", str(HERE / "check-stack-registry.py")],
               HARNESS_STACK_INSTALLER=str(package), HARNESS_STACK_REGISTRY=str(STACK))
    case("гейт стека требует решения о новом пакете", f"пакет установщика {PACKAGE} без решения" in done.stdout,
         done.stdout + done.stderr)


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="proba-prerequisites-") as name:
        work = Path(name)
        text = LIST.read_text(encoding="utf-8")
        (work / "без-строки").write_text(text, encoding="utf-8")
        (work / "со-строкой").write_text(text + ROW, encoding="utf-8")
        (work / "только-root").write_text(text + ROOT_ROW, encoding="utf-8")
        (work / "журналы").mkdir()
        (work / "install.conf").write_text(f'PROJECT_DIR="{work}"\nLOG_DIR="{work}/журналы"\n', encoding="utf-8")
        (work / "harness.conf").write_text("", encoding="utf-8")
        conf = {"HARNESS_HOME": str(work), "HARNESS_INSTALL_CONF": str(work / "install.conf"),
                "HARNESS_CONF": str(work / "harness.conf"), "AGENT_USER": os.environ.get("USER") or "agent"}
        # Судья берёт config.sh рядом с собой, а мутированная копия лежит одна.
        judge = work / "lib" / "prerequisites.sh"
        judge.parent.mkdir()
        shutil.copy(JUDGE_UNDER_TEST, judge)
        shutil.copy(HERE / "lib" / "config.sh", judge.parent)
        hygiene_side(work, conf, judge)
        user_installer_side(work, judge)
        root_installer_side(work, {**conf, "PREREQUISITES_WHERE": "root"}, judge)
        stack_side(work)
    print(f"ПРЕДПОСЫЛКИ: {'КРАСНЫЙ, провалов ' + str(len(bad)) if bad else 'все стороны судят по одному списку'}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
