#!/usr/bin/env python3
"""remote_probe.py — проба пула тяжёлых прогонов на втором сервере: можно ли ей туда и сам прогон.

    remote_probe.py можно -- <команда…>
        код 0 — едет; 1 — остаётся здесь, причина словами в stdout.
    remote_probe.py гнать --знак <файл> --предел <с> --билет <приход, нс>-<pid> [--вне-очереди <причина>] -- <команда…>
        Вывод и код пробы — вызывающему. В <файле> слово: «место» — место там занято, «итог» — код
        возврата принадлежит пробе. Без «итог» проба там не досчитана, и код значит: 12 — места нет,
        прочее — туда нельзя или связь пропала.

Зовёт только scripts/heavy-slot.sh. Место, снимок и опрос — у клиента scripts/remote-run.py.
Едет всякая проба test_* и --selftest из отслеживаемого файла дерева, новая тоже. Проверки, которые
судят эту машину, названы именами ворот там же, где их берёт очередь слияния: runner.yaml «здесь» и
gates-live.yaml «живое»; какой файл за именем, говорит scripts/gates.sh. Проба вне ворот названа в
«здесь» путём файла. check-* вне ворот никем не
разобрана и остаётся. Остаётся и проба с переменной, которую код читает, а клиент не везёт: там она
судила бы не то, что велел вызывающий, и вернула бы ложный зелёный.
"""
from __future__ import annotations

import ctypes
import fnmatch
import functools
import importlib.util
import json
import os
import pwd
import re
import shlex
import signal
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent

PROBE_NAME = re.compile(r"(test_|check-).+\.(py|sh)$")
PROBE_FLAG = re.compile(r"--(selftest|проверить)")
DURATION = re.compile(r"\d+(\.\d+)?[smhd]?$")
ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")
OPTIONS_WITH_VALUE = {"timeout": {"-k", "-s"}, "env": {"-u"}, "nice": {"-n"}, "python3": {"-W", "-X"}}
LAUNCHERS = {"timeout", "env", "nice", "python3", "bash", "sh"}
STAGE = "пробы"
CLIENT_LIMIT = 11  # LIMIT в remote-run.py: потолок вышел, вывод до потолка есть
OWN_PROGRAMS = ("/usr/", "/bin", "/sbin", "/snap/")  # и дом: там программы самой сессии
# Меняют программы пробы, не называясь в её коде: поиск имени по дереву их не найдёт.
UNNAMED = ("BASH_ENV", "LD_PRELOAD", "LD_AUDIT", "GIT_EXEC_PATH", "PYTHONHOME")
LIMIT_CODE = 124  # как у coreutils timeout: им же снимает прогон здешнее место


class Stays(Exception):
    """Команда остаётся на этой машине; текст — причина."""


def runner_conf() -> dict:
    import yaml
    return yaml.safe_load((SCRIPTS.parent / "harness/config/runner.yaml").read_text(encoding="utf-8"))


def script_index(argv: list[str]) -> int:
    """Где в команде файл сценария: запускающие (timeout 60, env A=1, python3 -B) пропускаются."""
    i = 0
    while i < len(argv) and argv[i] in LAUNCHERS:
        launcher = argv[i]
        i += 1
        while i < len(argv) and argv[i].startswith("-"):
            if launcher in ("python3", "bash", "sh") and argv[i] in ("-c", "-m", "-lc"):
                raise Stays("команда строкой, а не файлом пробы")
            i += 2 if argv[i] in OPTIONS_WITH_VALUE.get(launcher, ()) else 1
        if launcher == "timeout" and i < len(argv) and DURATION.match(argv[i]):
            i += 1
        while launcher == "env" and i < len(argv) and ASSIGNMENT.match(argv[i]):
            i += 1
    if i >= len(argv):
        raise Stays("в команде нет файла пробы")
    return i


@functools.cache
def select_checks():
    """Разбор ворот и живых проверок — тот же модуль, что у очереди слияния."""
    spec = importlib.util.spec_from_file_location("select_checks_lib", SCRIPTS / "select-checks.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass и NamedTuple ищут свой модуль по имени
    spec.loader.exec_module(module)
    return module


def gate_files(gates: str) -> dict[str, str]:
    """Имя ворот → файл проверки. Часть имён gates.sh берёт из имени файла в цикле самотестов."""
    code = re.sub(r"^\s*#.*$", "", gates, flags=re.M)
    files = {Path(path).stem: path for path in re.findall(r"(?:scripts|harness)/[\w./-]+\.(?:sh|py)", code)}
    for check in select_checks().parse_checks(gates):
        found = re.search(r"(?:scripts|harness)/[\w./-]+\.(?:sh|py)", check.text)
        if found:
            files[check.name] = found[0]
    return files


def here_names(conf: dict) -> list[str]:
    """Проверки этой машины: тот же состав, что runner_here_names очереди слияния."""
    gates = (SCRIPTS / "gates.sh").read_text(encoding="utf-8")
    known = {check.name for check in select_checks().parse_checks(gates)}
    try:
        return [*conf["здесь"], *sorted(select_checks().live_names(SCRIPTS.parent, known))]
    except LookupError as why:
        raise Stays(f"список живых проверок не прочитан: {why}")


def git(tree: Path, *args: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(["git", "-C", str(tree), *args], capture_output=True, text=True, env=env)


def judge_gates(args: list[str], here: list[str]) -> None:
    if "--только" not in args[:-1]:
        raise Stays("ворота целиком: среди них есть проверки этой машины")
    local = set(args[args.index("--только") + 1].split("|")) & set(here)
    if local:
        raise Stays(f"судит эту машину: {', '.join(sorted(local))}")


def judge_probe(script: str, args: list[str], here: list[str], gates: str) -> None:
    files = gate_files(gates)
    names = [name for name in here if files.get(name, name) == script]
    if names:
        raise Stays(f"судит эту машину: {names[0]}")
    if Path(script).name.startswith("check-") and script not in files.values():
        raise Stays("проверка не из ворот: может судить эту машину")
    if not PROBE_NAME.match(Path(script).name) and not any(PROBE_FLAG.match(a) for a in args):
        raise Stays("не проба: может писать в дерево, а файлы оттуда не возвращаются")


def judge_stdin(fd: int = 0) -> None:
    try:
        mode = os.fstat(fd).st_mode
    except OSError:
        return  # закрыт — читать нечего
    if not stat.S_ISCHR(mode):
        raise Stays("на входе труба или файл: туда они не едут")


def judge_environment(tree: Path, rules: dict) -> None:
    """Проба с переменной, которая туда не доедет или назовёт там путь этой машины, остаётся."""
    home = pwd.getpwuid(os.getuid()).pw_dir.rstrip("/")
    if os.environ.get("HOME", "").rstrip("/") not in ("", home):
        raise Stays("переменная HOME подменена, а туда не едет")
    for part in os.environ.get("PATH", "").split(":"):
        if not part.startswith((*OWN_PROGRAMS, f"{home}/")) or f"{part}/".startswith(f"{tree}/"):
            raise Stays(f"PATH подменён, а туда не едет: {part or 'текущий каталог'}")
    for name in UNNAMED:
        if os.environ.get(name):
            raise Stays(f"переменная {name} туда не едет")
    for name in os.environ:
        if name.startswith("BASH_FUNC_"):
            raise Stays(f"функция оболочки {name} туда не едет")
    lost = []
    for name, value in sorted(os.environ.items()):
        if any(fnmatch.fnmatchcase(name, p) for p in rules["сессии"]) or not name.isidentifier():
            continue
        goes = name not in rules["запрет"] and any(fnmatch.fnmatchcase(name, p) for p in rules["шаблоны"])
        if goes and re.search(r"(?:^|[\s:=])/", value):
            raise Stays(f"переменная {name} называет путь этой машины")
        if not goes or "\n" in value:
            lost.append(name)
    if not lost:
        return
    # Читать переменную может и библиотека пробы, поэтому спрашивается весь код дерева, а не один файл.
    words = [part for name in lost for part in ("-e", name)]
    read = git(tree, "grep", "-howF", *words, "--", "*.py", "*.sh", "scripts", "harness/demons", "harness/runner")
    if read.returncode not in (0, 1):
        raise Stays("не узнать, какие переменные читает код")
    if read.stdout:
        raise Stays(f"переменная {', '.join(sorted(set(read.stdout.split())))} туда не едет")


def boxed_command(argv: list[str], cwd: Path) -> tuple[Path, list[str]]:
    """Дерево и команда, как её увидит коробка; Stays — если команде нужна эта машина."""
    judge_stdin()
    at = script_index(argv)
    top = git(cwd, "rev-parse", "--show-toplevel")
    if top.returncode:
        raise Stays("команда не из дерева проекта")
    tree = Path(top.stdout.strip()).resolve()
    script = (cwd / argv[at]).resolve()
    if not script.is_relative_to(tree):
        raise Stays("сценарий вне дерева: файла нет в снимке")
    relative = script.relative_to(tree).as_posix()
    if git(tree, "ls-files", "--error-unmatch", "--", relative).returncode:
        raise Stays(f"{relative} не в git и в снимок не попадёт — сделай git add")
    conf, args = runner_conf(), argv[at + 1:]
    judge_environment(tree, conf["среда"])
    if relative == "scripts/gates.sh":
        judge_gates(args, here_names(conf))
    else:
        judge_probe(relative, args, here_names(conf), (tree / "scripts/gates.sh").read_text(encoding="utf-8"))
    box = conf["коробка"]["PROJECT_DIR"]
    boxed = [re.sub(rf"(?<![\w/.-]){re.escape(str(tree))}(?=/|$)", box, word) for word in argv]
    outside = [word for word in boxed if re.search(r"(?:^|=)/", word) and not re.search(rf"(?:^|=){re.escape(box)}(?:/|$)", word)]
    if outside:
        raise Stays(f"путь вне дерева: {outside[0]}")
    inside = cwd.resolve().relative_to(tree).as_posix()
    return tree, boxed if inside == "." else ["bash", "-c", f"cd {shlex.quote(inside)} && exec \"$@\"", "_", *boxed]


def die_with_parent() -> None:
    """Вызывающего убили KILL — прогон там снимает клиент, а не потолок через часы."""
    ctypes.CDLL(None).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG


def stage_code(folder: Path) -> int | None:
    path = folder / "ступени.jsonl"
    if not path.is_file():
        return None
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return next((row["код"] for row in rows if row.get("имя") == STAGE), None)


def run(argv: list[str], mark: Path, limit: int, place: list[str]) -> int:
    parent = os.getppid()
    die_with_parent()
    if os.getppid() != parent:
        return 128 + signal.SIGTERM
    tree, command = boxed_command(argv, Path.cwd())
    ceiling = min(limit, runner_conf()["потолок_пробы_с"])
    stages = [{"имя": STAGE, "команда": command, "потолок_с": ceiling}]
    with tempfile.TemporaryDirectory(prefix="harness-run-") as tmp:
        out = Path(tmp) / "итог"
        client = subprocess.Popen(
            [sys.executable, "-I", str(SCRIPTS / "remote-run.py"), "пробы", "--дерево", str(tree),
             "--ступени", json.dumps(stages, ensure_ascii=False), "--итог-в", str(out),
             "--ждать-места", "0", "--знак-места", str(mark), *place],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, preexec_fn=die_with_parent)
        for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            if signal.getsignal(number) is not signal.SIG_IGN:  # nohup и фон оболочки остаются в силе
                signal.signal(number, lambda got, _frame: client.send_signal(got))
        code = client.wait()
        if code not in (0, CLIENT_LIMIT):
            return code if code > 0 else 128 - code
        log = out / f"вывод-{STAGE}.log"
        if log.is_file():
            sys.stdout.buffer.write(log.read_bytes())
            sys.stdout.buffer.flush()
        own = stage_code(out)
        if code == CLIENT_LIMIT:
            print(f"heavy-slot: проба на runner дольше {ceiling} с — снята", file=sys.stderr)
            own = LIMIT_CODE
        if own is None:
            return 1  # итог без кода пробы — не итог
        mark.write_text("итог", encoding="utf-8")
        return own if own >= 0 else 128 - own


def main(argv: list[str]) -> int:
    if argv[:2] == ["можно", "--"]:
        try:
            boxed_command(argv[2:], Path.cwd())
        except Stays as why:
            print(why)
            return 1
        return 0
    if argv[:1] == ["гнать"] and "--" in argv[:-1]:
        cut = argv.index("--")
        keys = dict(zip(argv[1:cut:2], argv[2:cut:2]))
        mark, limit = keys.pop("--знак"), keys.pop("--предел")
        return run(argv[cut + 1:], Path(mark), int(limit), [word for pair in keys.items() for word in pair])
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
