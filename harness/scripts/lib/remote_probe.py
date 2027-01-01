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

Команда строкой (bash -c) и сценарий оболочки вне дерева едут файлом в снимке, если каждая программа в них —
проба дерева или одна из TEXT_PROGRAMS: прочая меняла бы коробку вместо этой машины и вернула бы успех.
Не разобранный текст и код python остаются. Доводы, среду и текст судит на секреты outgoing_secrets.py.
Путь внутри дерева — в доводе, тексте или переменной — переписывается на путь коробки.
Вход пробе не нужен никогда; строка и чужой сценарий остаются, если им есть что прочесть.
"""
from __future__ import annotations

import array
import ctypes
import fcntl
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
import termios
from pathlib import Path
from typing import NamedTuple

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS / "lib"))
import config  # noqa: E402
import outgoing_secrets  # noqa: E402
from roots import project_root  # noqa: E402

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
ATTACHED = ".heavy-slot-command"  # имя строки или чужого сценария в снимке, без расширения
INLINE_FLAG = re.compile(r"-[a-z]*c$")
WORD = r"[^\s\"'`;|&<>(){}\[\],]"
# Слэш после буквы, скобки или точки — часть относительного пути или выражения sed; -C/tmp — путь.
MACHINE_PATH = re.compile(rf"(?:(?<=\s-\w)|(?<![\w.)}}\]/*?\\~-]))/[\w.@+-]{WORD}*")
SYSTEM_PATHS = ("/usr/", "/bin/", "/dev/null", "/dev/stdin", "/dev/stdout", "/dev/stderr", "/dev/fd/")
HOME_PATH = re.compile(r"(?<![\w/])~/|\$\{?HOME\b|expanduser|Path\.home|environ\W+HOME\b")
PARENT_PATH = re.compile(r"(?:^|[\s=:/\"'])\.\.(?:/|$)")
# Ключи запускающих, которые не несут своего кода: env -S, python3 -c, bash -s исполнили бы не файл пробы.
SAFE_FLAGS = {"python3": re.compile(r"-[BuIEsSOWX]+$"), "bash": re.compile(r"-[euxl]+$"), "sh": re.compile(r"-[eux]+$"),
              "env": re.compile(r"-[ui]$"), "timeout": re.compile(r"-"), "nice": re.compile(r"-")}
TEXT_PROGRAMS = {"echo", "printf", "tail", "head", "grep", "wc", "date", "set", "true"}
TEXT_LAUNCHERS = {"env", "timeout", "python3", "bash", "sh"}
TEXT_PROBE = re.compile(r"scripts/(?:hooks/)?test_[^/]+$")
VARIABLE = r"\$(?:\w+|\{\w+\}|[?#@*!$])"
QUOTED = rf"'[^']*'|\"(?:[^\"\\`$]|\\.|{VARIABLE}|\$(?=[\s\"]))*\"|{VARIABLE}"
# Подстановка команд, heredoc, фон, функции и экранирование вне кавычек сюда не входят нарочно: такой текст остаётся.
SHELL_TOKEN = re.compile(rf"(?P<skip>[ \t]+|\\\n|\#[^\n]*)|(?P<redirect>(?:\d*|&)>>?(?:&\d)?|<(?![<(&>]))"
                         rf"|(?P<end>&&|\|\||[\n;|])|(?P<word>(?:{QUOTED}|[^\s'\"\\`$;&|<>()\#])"
                         rf"(?:{QUOTED}|[^\s'\"\\`$;&|<>()])*)", re.S)
LIMIT_CODE = 124  # как у coreutils timeout: им же снимает прогон здешнее место


class Stays(Exception):
    """Команда остаётся на этой машине; текст — причина."""


class Boxed(NamedTuple):
    """Прогон, как его увидит коробка."""
    tree: Path
    command: list[str]
    attached: dict[str, str]  # имя в снимке → текст
    replaced: list[str]       # переменные, чьё значение уже в команде


def runner_conf() -> dict:
    import yaml
    return yaml.safe_load((project_root(SCRIPTS.parent) / "harness/config/runner.yaml").read_text(encoding="utf-8"))


def script_index(argv: list[str]) -> int:
    """Где в команде файл сценария или строка после -c: запускающие (timeout 60, env A=1, python3 -B) пропускаются."""
    i = 0
    while i < len(argv) and argv[i] in LAUNCHERS:
        launcher = argv[i]
        i += 1
        while i < len(argv) and argv[i].startswith("-"):
            if launcher in ("python3", "bash", "sh") and INLINE_FLAG.match(argv[i]):
                if i + 1 >= len(argv):
                    raise Stays("в команде нет файла пробы")
                return i + 1
            if not SAFE_FLAGS[launcher].match(argv[i]):
                raise Stays(f"ключ {launcher} {argv[i][:2]}: файл пробы ли он запускает, не узнать")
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
        return [*conf["здесь"], *sorted(select_checks().live_names(project_root(SCRIPTS.parent), known))]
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
    """Вход строки и чужого сценария. Труба оболочки остаётся и пустой: пишущий мог не успеть. Сокет
    даёт сессия каждой команде, и без данных он ничего не значит."""
    try:
        state = os.fstat(fd)
    except OSError:
        return  # закрыт — читать нечего
    waiting = stat.S_ISFIFO(state.st_mode)
    if stat.S_ISREG(state.st_mode):
        waiting = state.st_size > os.lseek(fd, 0, os.SEEK_CUR)
    elif stat.S_ISSOCK(state.st_mode):
        size = array.array("i", [0])
        fcntl.ioctl(fd, termios.FIONREAD, size)
        waiting = size[0] > 0
    if waiting:
        raise Stays("на входе труба или файл, и команда может их читать: туда они не едут")


def to_box(text: str, tree: Path, box: str) -> str:
    """Пути дерева → пути коробки. Файл, которого нет в снимке, там не нашёлся бы."""
    inside = re.compile(rf"(?<![\w/.-]){re.escape(str(tree))}(?![\w.-])(?P<rest>(?:/(?:(?!:){WORD})*)?)")
    for found in inside.finditer(text):
        path = found["rest"].strip("/")
        if path and "$" not in path and (tree / path).exists() and not git(tree, "ls-files", "--", path).stdout:
            raise Stays(f"{path} не в git и в снимок не попадёт — сделай git add")
    return inside.sub(lambda found: box + found["rest"], text)


def machine_path(text: str, box: str) -> str:
    """Первый путь этой машины в тексте; пусто — нет."""
    return next((path for path in MACHINE_PATH.findall(text)
                 if not path.startswith(SYSTEM_PATHS) and not f"{path}/".startswith(f"{box}/")), "")


def shell_commands(text: str) -> list[list[str]]:
    """Команды текста словами без кавычек; Stays — если текст не разобран или пишет в файл."""
    commands, at, target = [[]], 0, False
    while at < len(text):
        found = SHELL_TOKEN.match(text, at)
        if not found:
            raise Stays("текст не разобран: в нём не только простые команды")
        at = found.end()
        if found["skip"]:
            continue
        if target and found["word"] != "/dev/null":
            raise Stays("текст пишет файл или читает его на вход, а файлы туда и оттуда не едут")
        if found["redirect"]:
            target = not found["redirect"][-1].isdigit()
        elif found["end"]:
            commands.append([])
        elif not target:
            commands[-1].append(re.sub(r"'([^']*)'|\"((?:[^\"\\]|\\.)*)\"", lambda m: m[1] or m[2] or "", found["word"], flags=re.S))
        else:
            target = False
    if target:
        raise Stays("текст не разобран: перенаправление без файла")
    return [words for words in commands if words]


def judge_text(text: str, tree: Path, box: str, here: list[str], gates: str) -> None:
    """Строка или чужой сценарий: каждая программа известна, и хоть одна из них — проба дерева."""
    probes = 0
    for words in shell_commands(text):
        for word in words:
            judge_word(word, box)
        if words[0] == "for" and words[2:3] == ["in"] or words == ["done"]:
            continue
        if words[0] == "do":
            words = words[1:]
        while words and ASSIGNMENT.match(words[0]):
            words = words[1:]
        if not words or words[0] in TEXT_PROGRAMS or words[0] == "cd" and words[1:] == [box]:
            continue
        at = script_index(words)
        if at and (words[0] not in TEXT_LAUNCHERS or "nice" in words[:at]):
            raise Stays("в тексте программа не из перечня разрешённых")
        script = words[at].removeprefix(f"{box}/").removeprefix("./")
        if words[at] in TEXT_PROGRAMS and words[at - 1] not in ("python3", "bash", "sh"):
            continue
        args = words[at + 1:]
        if not TEXT_PROBE.match(script) and "--selftest" not in args:
            raise Stays("в тексте программа не из перечня разрешённых")
        if git(tree, "ls-files", "--error-unmatch", "--", script).returncode:
            raise Stays("в тексте проба, которой нет в git дерева")
        judge_probe(script, args, here, gates)
        probes += 1
    if not probes:
        raise Stays("текст не зовёт ни одной пробы дерева")


def judge_word(word: str, box: str) -> None:
    """Довод команды или слово текста: пути этой машины там нет."""
    foreign = machine_path(f" {word}", box) or (HOME_PATH.search(word) or [""])[0]
    if foreign:
        raise Stays(f"путь этой машины: {foreign}")
    if PARENT_PATH.search(word):
        raise Stays("путь через «..» может выйти из дерева")


def judge_secrets(argv: list[str], text: str, rules: dict) -> None:
    """Раньше прочих проверок: их причины называют пути и слова, а секрет печатать нельзя."""
    env = [f"{name}={value}" for name, value in os.environ.items()
           if not any(fnmatch.fnmatchcase(name, p) for p in [*rules["сессии"], *rules["запрет"]])]
    found = outgoing_secrets.finding([*argv, *text.splitlines()], config.secrets_dir())
    if found:
        raise Stays(f"в команде {found}")
    if outgoing_secrets.finding(env, config.secrets_dir()):
        raise Stays("в среде секрет или путь каталога секретов")


def boxed_environment(tree: Path, conf: dict, text: str) -> dict[str, str]:
    """Переменные с путём дерева, переписанные на коробку: их несёт сама команда. Проба с переменной, которая
    туда не доедет или назовёт там путь этой машины, остаётся. text — строка или сценарий, едущие с пробой."""
    rules, box, carried = conf["среда"], conf["коробка"]["PROJECT_DIR"], {}
    never = [*rules["запрет"], *conf["паспорт"]["вычеркнуть"]]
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
        # Не из шаблонов едет только чистый путь дерева: в прочем значении мог бы лежать секрет.
        own_path = re.fullmatch(rf"{re.escape(str(tree))}(?:/[^\s:]*)?", value) \
            and not any(fnmatch.fnmatchcase(name, p) for p in never)
        if "\n" in value or not (goes or own_path):
            lost.append(name)
            continue
        boxed = to_box(value, tree, box)
        if any(not f"{path}/".startswith(f"{box}/") for path in re.findall(r"(?:^|(?<=[\s:=]))/[^\s:]*", boxed)):
            raise Stays(f"переменная {name} называет путь этой машины")
        if boxed != value:
            carried[name] = boxed
    if not lost:
        return carried
    named = [name for name in lost if re.search(rf"\b{name}\b", text)]
    if named:
        raise Stays(f"переменная {', '.join(named)} туда не едет")
    # Читать переменную может и библиотека пробы, поэтому спрашивается весь код дерева, а не один файл.
    words = [part for name in lost for part in ("-e", name)]
    read = git(tree, "grep", "-howF", *words, "--", "*.py", "*.sh", "scripts", "harness/demons", "harness/runner")
    if read.returncode not in (0, 1):
        raise Stays("не узнать, какие переменные читает код")
    if read.stdout:
        raise Stays(f"переменная {', '.join(sorted(set(read.stdout.split())))} туда не едет")
    return carried


def attach(argv: list[str], at: int, box: str) -> tuple[list[str], str]:
    """Команда, где вместо строки или чужого файла — файл снимка, и его имя."""
    launcher = next((word for word in reversed(argv[:at]) if word in LAUNCHERS), "")
    if launcher not in ("bash", "sh"):
        raise Stays("строка или сценарий вне дерева не для оболочки: что делает код, по тексту не узнать")
    name = f"{ATTACHED}.sh"
    before, after = argv[:at], argv[at + 1:]
    if INLINE_FLAG.match(before[-1]):
        flags = before.pop()[:-1]
        before += [flags] if flags != "-" else []
        after = after[1:]  # первый довод bash -c — имя $0
    return [*before, f"{box}/{name}", *after], name


def boxed_command(argv: list[str], cwd: Path) -> Boxed:
    """Прогон глазами коробки; Stays — если команде нужна эта машина."""
    at = script_index(argv)
    top = git(cwd, "rev-parse", "--show-toplevel")
    if top.returncode:
        raise Stays("команда не из дерева проекта")
    tree = Path(top.stdout.strip()).resolve()
    conf = runner_conf()
    box, here = conf["коробка"]["PROJECT_DIR"], here_names(conf)
    gates = (tree / "scripts/gates.sh").read_text(encoding="utf-8")
    inline = at > 0 and argv[at - 1].startswith("-") and bool(INLINE_FLAG.match(argv[at - 1]))
    script = (cwd / argv[at]).resolve() if not inline else None
    attached = {}
    text = ""
    outer = inline or not script.is_relative_to(tree)
    if outer:
        try:
            text = argv[at] if inline else script.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            raise Stays("сценарий вне дерева не прочитан") from None
    judge_secrets(argv, text, conf["среда"])
    if outer:
        judge_stdin()
        text = to_box(text, tree, box)
        argv, name = attach(argv, at, box)
        judge_text(text, tree, box, here, gates)
        attached[name] = text
    else:
        relative = script.relative_to(tree).as_posix()
        if git(tree, "ls-files", "--error-unmatch", "--", relative).returncode:
            raise Stays(f"{relative} не в git и в снимок не попадёт — сделай git add")
        if relative == "scripts/gates.sh":
            judge_gates(argv[at + 1:], here)
        else:
            judge_probe(relative, argv[at + 1:], here, gates)
    carried = boxed_environment(tree, conf, text)
    boxed = [to_box(word, tree, box) for word in argv]
    outside = [word for word in boxed if re.search(r"(?:^|=)/", word) and not re.search(rf"(?:^|=){re.escape(box)}(?:/|$)", word)]
    if outside:
        raise Stays(f"путь вне дерева: {outside[0]}")
    for word in boxed:
        judge_word(word, box)
    if carried:
        boxed = ["env", *(f"{name}={value}" for name, value in carried.items()), *boxed]
    inside = cwd.resolve().relative_to(tree).as_posix()
    if inside != ".":
        boxed = ["bash", "-c", f"cd {shlex.quote(inside)} && exec \"$@\"", "_", *boxed]
    return Boxed(tree, boxed, attached, list(carried))


def die_with_parent() -> None:
    """Вызывающего убили KILL — прогон там снимает клиент, а не потолок через часы."""
    ctypes.CDLL(None).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG


def stage_result(folder: Path) -> dict:
    """Код и секунды пробы там; пусто — итога нет."""
    path = folder / "ступени.jsonl"
    if not path.is_file():
        return {}
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return next((row for row in rows if row.get("имя") == STAGE), {})


def run(argv: list[str], mark: Path, limit: int, place: list[str]) -> int:
    parent = os.getppid()
    die_with_parent()
    if os.getppid() != parent:
        return 128 + signal.SIGTERM
    boxed = boxed_command(argv, Path.cwd())
    ceiling = min(limit, runner_conf()["потолок_пробы_с"])
    stages = [{"имя": STAGE, "команда": boxed.command, "потолок_с": ceiling}]
    with tempfile.TemporaryDirectory(prefix="harness-run-") as tmp:
        out = Path(tmp) / "итог"
        extra = []
        for name, text in boxed.attached.items():
            (Path(tmp) / name).write_text(text, encoding="utf-8")
            extra += ["--вложить", str(Path(tmp) / name)]
        client = subprocess.Popen(
            [sys.executable, "-I", str(SCRIPTS / "remote-run.py"), "пробы", "--дерево", str(boxed.tree),
             "--ступени", json.dumps(stages, ensure_ascii=False), "--итог-в", str(out),
             "--ждать-места", "0", "--знак-места", str(mark), *place, *extra],
            env={name: value for name, value in os.environ.items() if name not in boxed.replaced},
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
        result = stage_result(out)
        own, seconds = result.get("код"), result.get("секунд", "")
        if code == CLIENT_LIMIT:
            print(f"heavy-slot: проба на runner дольше {ceiling} с — снята", file=sys.stderr)
            own = LIMIT_CODE
            seconds = ceiling
        if own is None:
            return 1  # итог без кода пробы — не итог
        mark.write_text(f"итог {seconds}", encoding="utf-8")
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
