#!/usr/bin/env python3
"""Проба: предпосылка, добавленная только в список, видна и установщикам, и осмотру машины.

Список — harness/config/prerequisites.txt. Проба берёт его копию, дописывает строку о программе,
которой нет ни на одной машине, и спрашивает каждую сторону:
  - осмотр машины (server_hygiene_check.py) называет её нарушением;
  - установщик без root (install-user.sh) отказывает с её именем;
  - USTANOVIT.sh ставит её пакет шагом 2 и доставляет шагом 12 на повторе, а его проверка красная;
  - гейт стека (check-stack-registry.py) требует решения о её пакете.
Без строки те же стороны о ней молчат. Негодная строка (опечатка в уровне или «где», пустое поле,
имя пакета с командой) — отказ судьи, и установщик её не исполняет. Чем проверяется опрос
(база поясов, curl), USTANOVIT.sh ставит до первого вопроса. Обновление и осмотр машины называют
пакеты недостающего. Пропавшее из того, что ставит шаг 2, он ставит и при --resume; без судьи или
списка установщик не начинает; режим обновлений назван в итоге. Функции USTANOVIT.sh достаются разбором; пустой разбор — провал.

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
import machine_stubs  # noqa: E402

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
               PREREQUISITES_LIST=str(work / "со-строкой"), **conf)
    case("осмотр называет, чем поставить пакет", f"apt-get install -y {PACKAGE}" in done.stdout, done.stdout + done.stderr)
    done = run([sys.executable, "-B", "-c", code, str(HYGIENE), str(judge)],
               PREREQUISITES_LIST=str(work / "без-пакета"), **conf)
    case("осмотр: ставит не apt, а шаг установщика — назван повтор установки",
         PROGRAM in done.stdout and "USTANOVIT.sh --resume" in done.stdout, done.stdout + done.stderr)
    done = run([sys.executable, "-B", "-c", code, str(HYGIENE), str(judge)],
               PREREQUISITES_LIST=str(work / "нет-файла"), **conf)
    case("списка нет — осмотр говорит «не осмотрены», а не молчит", "не осмотрены" in done.stdout,
         done.stdout + done.stderr)


def update_side(work: Path, conf: dict) -> None:
    """Обновление root-части не ставит, но обязано назвать, чего новый список хватился."""
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import update; "
            "update.root_part_gaps = lambda: ['прежний пробел']; print('\\n'.join(update.root_part_left()))")
    for listed, expected in (("со-строкой", True), ("без-строки", False)):
        done = run([sys.executable, "-B", "-c", code, str(HERE)], PREREQUISITES_LIST=str(work / listed), **conf)
        case(f"обновление, список {listed}: пробел root-части с пакетом", done.returncode == 0
             and "прежний пробел" in done.stdout and (PACKAGE in done.stdout) == expected, done.stdout + done.stderr)
    done = run([sys.executable, "-B", "-c", code, str(HERE)], PREREQUISITES_LIST=str(work / "нет-файла"), **conf)
    case("обновление: список не прочитан — пробел, а не тишина", "не осмотрены" in done.stdout, done.stdout + done.stderr)
    wired = (HERE / "lib" / "updater_install.py").read_text(encoding="utf-8")
    case("постановка сверяет корень этой же функцией", "сверить_корень or root_part_left" in wired, "вызова нет")


def judge_side(work: Path, conf: dict, judge: Path) -> None:
    """Латинская «o» на месте русской глазом не видна: судья обязан назвать строку, а не пропустить её."""
    healthy = run(["bash", str(judge)], PREREQUISITES_LIST=str(work / "без-строки"), **conf)
    case("список проекта годен: судья осмотрел его", healthy.returncode == 0, healthy.stdout + healthy.stderr)
    # Модули судит python3, а на минимальной системе его самого нет.
    programs = work / "без-python3"
    programs.mkdir()
    for path in Path("/usr/bin").iterdir():
        if not path.name.startswith("python"):
            (programs / path.name).symlink_to(path)
    done = run([shutil.which("bash"), str(judge)],
               **{**conf, "PREREQUISITES_LIST": str(work / "без-строки"), "PATH": str(programs)})
    case("нет самого python3 — судья называет его и модули, а не отказывает",
         done.returncode == 0 and "«python3»" in done.stdout and "«yaml»" in done.stdout,
         f"код {done.returncode}: {done.stdout}{done.stderr}")
    for title, row, word in (
            ("опечатка в уровне", ROW.replace("обязательное", "oбязательное"), "неизвестный уровень"),
            ("опечатка в «где»", ROW.replace("| все |", "| rооt |"), "неизвестное «где»"),
            ("пустое поле пакетов", ROW.replace(f"| {PACKAGE} |", "|  |"), "поле 6 пустое"),
            ("имя пакета с командой", ROW.replace(PACKAGE, "paket; true"), "негодное имя пакета"),
            ("имя пакета — ключ apt", ROW.replace(PACKAGE, "-oDPkg::Pre-Invoke::=true"), "негодное имя пакета")):
        listed = work / "негодный"
        listed.write_text((work / "без-строки").read_text(encoding="utf-8") + row, encoding="utf-8")
        done = run(["bash", str(judge)], PREREQUISITES_LIST=str(listed), **conf)
        case(f"{title} — отказ кодом 2 со словами", done.returncode == 2 and word in done.stderr,
             f"код {done.returncode}: {done.stdout}{done.stderr}")


def copy_layout_parts(lib: Path) -> None:
    """Обе двери установки читают части раскладчика до первого действия: без них отказ был бы о неполном пакете."""
    for part in (HERE / "lib").glob("layout_*.sh"):
        shutil.copy(part, lib)


def user_installer_side(work: Path, judge: Path) -> None:
    """Стенд — копия двери с судьёй рядом: до отказа она ничего не ставит."""
    stand = work / "без-root" / "scripts"
    (stand / "lib").mkdir(parents=True)
    shutil.copy(HERE / "install-user.sh", stand)
    shutil.copy(judge, stand / "lib")
    shutil.copy(HERE / "lib" / "schedule_guard.py", stand / "lib")
    copy_layout_parts(stand / "lib")
    # Дом подставной, а расписание и службы живут по пользователю: с живыми командами дверь откажет раньше предпосылок.
    stubs = machine_stubs.place(work / "машина")
    done = run(["bash", str(stand / "install-user.sh")], PREREQUISITES_LIST=str(work / "со-строкой"),
               HOME=str(work / "дом"), HARNESS_HOME=str(work / "дом" / ".harness"),
               PATH=f"{stubs}:{os.environ['PATH']}")
    case("установка без root отказывает и называет строку", done.returncode == 1
         and "ОТКАЗ: нет нужного на машине" in done.stderr and PROGRAM in done.stderr, done.stdout + done.stderr)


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
    # Здесь команда apt исполняется, как у установщика: сама установка подменена.
    trace = work / "исполнено"
    (work / "с-командой").write_text((work / "без-строки").read_text(encoding="utf-8")
                                     + ROW.replace(PACKAGE, f"paket; touch {trace}"), encoding="utf-8")
    live = 'apt_поставить() { :; }; делай() { case "$1" in *apt_поставить*) eval "$1" ;; esac; }; APT_UPDATE=true\n'
    for step in ("шаг_2", "шаг_12"):
        run(["bash", "-c", stand + live + step], PREREQUISITES_LIST=str(work / "с-командой"), **conf)
        case(f"{step}: команда в имени пакета не исполнена", not trace.exists(), "файл создан")
        trace.unlink(missing_ok=True)
    interview_side(work, conf, stand, text)
    resume_side(work, conf, stand, text)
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
        # Шаг целиком: службы, права и порт подставные, итог недостающего — настоящий.
        whole = """package_check_ids() { echo служба; }; свои_юниты() { echo юнит; }; проверка() { :; }
выдать_sudoers() { :; }; корневые_копии_панели() { :; }; закрыть_ssh_из_docker() { :; }; делай() { :; }
шаг_12; printf 'НЕ СДЕЛАНО: %s\\n' "${FAILED_LIST[@]}"
"""
        done = run(["bash", "-c", stand + whole], PREREQUISITES_LIST=str(work / listed), TMPDIR=str(work),
                   PROJECT_DIR=str(work), **conf)
        failed = [line for line in done.stdout.splitlines() if line.startswith("НЕ СДЕЛАНО") and PROGRAM in line]
        case(f"шаг 12, список {listed}: недостающее {'названо' if expected else 'не выдумано'} в итоге установки",
             done.returncode == 0 and bool(failed) == expected, done.stdout + done.stderr)


def resume_side(work: Path, conf: dict, stand: str, text: str) -> None:
    resumed = stand + "уже_сделан() { return 0; }\nшаг_2"
    git_row = "git | обязательное | все | программа | git | git | история\n"
    for title, rows, expected in (("пропало то, что ставит сам шаг", git_row + ROW.replace(PACKAGE, "-"), True),
                                  ("всё на месте", git_row, False)):
        (work / "повтор").write_text(rows, encoding="utf-8")
        done = run(["bash", "-c", resumed], PREREQUISITES_LIST=str(work / "повтор"), **conf)
        case(f"--resume, {title}: шаг 2 {'идёт снова' if expected else 'пропущен'}",
             done.returncode == 0 and ("install-deps" in done.stdout) == expected, done.stdout + done.stderr)

    # Строки самого списка: node и библиотеки браузера стоят у машины пробы, поэтому ответы о них подставные.
    own = [line for line in LIST.read_text(encoding="utf-8").splitlines()
           if line.split("|")[0].strip() in ("node", "libatk", "libgbm")]
    case("node и библиотеки браузера есть в списке проекта", len(own) == 3, str(own))
    (work / "повтор").write_text("\n".join(own) + "\n", encoding="utf-8")
    libraries = "libatk-bridge-2.0.so.0 libgbm.so.1"
    for title, version, present, expected in (("node 18 вместо 20", "v18.19.1", libraries, True),
                                              ("нет библиотеки браузера", "v20.1.0", "libgbm.so.1", True),
                                              ("node 20 и библиотеки на месте", "v20.1.0", libraries, False)):
        stubs = machine_stubs.place(work / "машина-повтора")
        for name, answer in (("node", version), ("ldconfig", present)):
            (stubs / name).write_text(f"#!/bin/sh\necho '{answer}'\n", encoding="utf-8")
            (stubs / name).chmod(0o755)
        done = run(["bash", "-c", resumed], PREREQUISITES_LIST=str(work / "повтор"), **conf,
                   PATH=f"{stubs}:{os.environ['PATH']}")
        case(f"--resume, {title}: node и браузер {'ставятся снова' if expected else 'не трогаются'}",
             done.returncode == 0 and ("deb.nodesource.com" in done.stdout and "install-deps" in done.stdout) == expected,
             done.stdout + done.stderr)

    # Весь установщик вхолостую: пакет без судьи, с негодным списком и целый.
    stubs = machine_stubs.place(work / "машина-установщика", "curl", "apt-get", "npx", "npm")
    schedule = machine_stubs.live_crontab()
    good = LIST.read_text(encoding="utf-8")
    for title, listed, refused in (("судьи нет", None, True), ("список негодный", good + "обрывок\n", True),
                                   ("пакет целый", good, False)):
        package = Path(tempfile.mkdtemp(prefix="пакет-", dir=work))
        lib, config_dir = package / "harness/scripts/lib", package / "harness/config"
        lib.mkdir(parents=True), config_dir.mkdir(), (package / "UNIFIED").mkdir()
        (package / "USTANOVIT.sh").write_text(text, encoding="utf-8")
        (package / "harness/razlozhit-harnes.sh").write_text("exit 0\n", encoding="utf-8")
        copy_layout_parts(lib)
        if listed:
            shutil.copy(JUDGE_UNDER_TEST, lib / "prerequisites.sh")
            (config_dir / "prerequisites.txt").write_text(listed, encoding="utf-8")
        done = run(["bash", str(package / "USTANOVIT.sh"), "--dry-run"], HARNESS_INSTALL_CONF=str(package / "нет.conf"),
                   PATH=f"{stubs}:{os.environ['PATH']}")
        said = done.stdout + done.stderr
        case(f"{title}: установка {'не начинается' if refused else 'идёт к опросу'}",
             (done.returncode == 1 and "предпосылок" in said and "ОПРОС" not in said) if refused else "ОПРОС" in said, said)
    case("живое расписание прогоном установщика не тронуто", machine_stubs.live_crontab() == schedule, "crontab изменился")

    summary = stand + "CHECKED_LIST=() AGENT_USER=агент PROJECT_DIR=/проект HARNESS_ROOT=" + str(work / "корень") + "\n" \
        + "скажи() { printf '%s\\n' \"$*\"; }\n" + function(text, "сводка") + "\nсводка"
    (work / "корень").mkdir()
    for written, mode in (("", "auto"), ('UPDATE_MODE="ask"\n', "ask")):
        (work / "корень" / "harness.conf").write_text(written, encoding="utf-8")
        said = run(["bash", "-c", summary], **conf).stdout
        lines = [line for line in said.splitlines() if "UPDATE_MODE" in line]
        case(f"итог называет режим обновлений {mode} и команду смены одной строкой",
             len(lines) == 1 and f"режим {mode} " in lines[0] and "write-key.py UPDATE_MODE" in lines[0], said)


def interview_side(work: Path, conf: dict, stand: str, text: str) -> None:
    """Минимальная система: нет базы поясов и программ опроса, а пояс владельца ещё не назван."""
    step = stand + function(text, "поставить_для_опроса") + "\nпоставить_для_опроса"
    bare = re.sub(r"^((?:curl|python3|sudo)\s*\|.*?\|.*?\|.*?\|\s*)\S+", r"\g<1>net-takoj-programmy",
                  (work / "без-строки").read_text(encoding="utf-8"), flags=re.M)
    bare = bare.replace("/usr/share/zoneinfo/$OWNER_TZ", str(work / "нет-поясов") + "/$OWNER_TZ")
    (work / "минимальная").write_text(bare, encoding="utf-8")
    env = {**conf, "OWNER_TZ": ""}
    out = run(["bash", "-c", step], PREREQUISITES_LIST=str(work / "минимальная"), **env).stdout
    case("до опроса ставятся база поясов, curl, python3 и sudo",
         {"tzdata", "curl", "python3", "sudo"} <= set(out.split()), out)
    done = run(["bash", "-c", step], PREREQUISITES_LIST=str(work / "со-строкой"), **env)
    case("всё для опроса есть — до него apt не зовётся", done.returncode == 0 and "+" not in done.stdout,
         done.stdout + done.stderr)
    calls = re.findall(r"^(поставить_для_опроса|опрос)$", text, re.M)
    case("прогон ставит пакеты раньше опроса", calls == ["поставить_для_опроса", "опрос"], str(calls))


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
        (work / "без-пакета").write_text(text + ROW.replace(PACKAGE, "-"), encoding="utf-8")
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
        judge_side(work, conf, judge)
        hygiene_side(work, conf, judge)
        update_side(work, conf)
        user_installer_side(work, judge)
        root_installer_side(work, {**conf, "PREREQUISITES_WHERE": "root"}, judge)
        stack_side(work)
    print(f"ПРЕДПОСЫЛКИ: {'КРАСНЫЙ, провалов ' + str(len(bad)) if bad else 'все стороны судят по одному списку'}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
