"""Постановка двери ssh (scripts/ssh-door.py): файл ~/.ssh/harness-door.conf и его Include первой строкой config.

В ssh побеждает первое значение, поэтому Include стоит первым. Негодная строка или права на запись группе в файле
двери рвут ssh ко ВСЕМ машинам, и git по ssh тоже: готовые файлы сперва судит `ssh -G` во временном каталоге, живое
меняется заменой целиком. `Match final` здесь нельзя: он велит ssh перечитать настройки, и у не названных машин
меняются пользователь, ключ и ProxyJump — поэтому псевдонимы машины перечислены поимённо.
"""
from __future__ import annotations

import glob
import os
import pwd
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import config

ALIVE = "alive"
DOOR_FILE = "harness-door.conf"
BACKUP = "config.before-harness-door"
SYSTEM_CONFIG = "/etc/ssh/ssh_config"
# Звёздочка поставила бы дверь на github, а дефис первым ssh прочёл бы как ключ.
NAME = re.compile(r"[A-Za-z0-9_:][A-Za-z0-9_.:-]*")
KEYWORD = re.compile(r"\s*(host|include)(?:\s*=\s*|\s+)(.*)", re.IGNORECASE)
# С первыми четырьмя машина достижима не прямым соединением, а дверь соединяется прямо. С последней ssh достраивает
# короткое имя доменом, но не при ProxyCommand: дверь получила бы имя, которого нет.
DETOURS = ("proxyjump", "proxycommand", "bindaddress", "bindinterface", "canonicalizehostname")
INCLUDE_DEPTH = 16


class Refusal(Exception):
    """Постановка не начата: живые настройки не тронуты."""


def live_folder() -> Path:
    """Дом из учётной записи, как у самого ssh: HOME он не читает."""
    return Path(pwd.getpwuid(os.getuid()).pw_dir) / ".ssh"


def named_machines() -> list[str]:
    """Машины с API первыми: названная в обоих ключах — под запретом."""
    values = config.из_файла(config.путь_harness_conf())
    names = f"{values.get('SSH_VIA_API_HOSTS', '')} {values.get('SSH_DOOR_HOSTS', '')}".split()
    if bad := [name for name in names if not NAME.fullmatch(name)]:
        raise Refusal(f"имя машины — буквы, цифры, «.», «:», «_», «-»; не годится: {' '.join(bad)}")
    return list(dict.fromkeys(name.lower() for name in names))


def include_line(folder: Path) -> str:
    return f"Include {folder / DOOR_FILE}\n"


def read_text(path: Path) -> str:
    try:
        # Байты, а не read_text: тот меняет CRLF на LF, и запись правила бы чужие строки.
        return path.read_bytes().decode("utf-8", errors="surrogateescape")
    except FileNotFoundError:
        return ""


def own_text(folder: Path) -> str:
    """Настройки пользователя без строки двери, где бы она ни стояла."""
    door = include_line(folder).strip()
    return "".join(line for line in read_text(folder / "config").splitlines(keepends=True) if line.strip() != door)


def installed(folder: Path) -> bool:
    return (folder / DOOR_FILE).exists() or own_text(folder) != read_text(folder / "config")


def nothing_to_do(folder: Path) -> bool:
    """Ключи пусты и двери нет: копия, которая машин не называла, не получает ни одной правки."""
    values = config.из_файла(config.путь_harness_conf())
    named = values.get("SSH_VIA_API_HOSTS", "").split() or values.get("SSH_DOOR_HOSTS", "").split()
    return not named and not installed(folder)


# ───────────────────────── что скажет ssh ─────────────────────────

def ask_ssh(name: str, *settings: str) -> dict:
    """`ssh -G`: ключ → значение; «none» — то же, что не задано."""
    program = shutil.which("ssh")
    if not program:
        raise Refusal("программы ssh нет")
    done = subprocess.run([program, *settings, "-G", "--", name], capture_output=True, text=True, errors="replace",
                          stdin=subprocess.DEVNULL, timeout=20)
    if done.returncode:
        raise Refusal(f"ssh -G {name}: {done.stderr.strip()[-300:]}")
    pairs = (line.partition(" ")[::2] for line in done.stdout.splitlines())
    return {key: value for key, value in pairs if value != "none"}


def with_system(text: str) -> str:
    """`ssh -F` системный файл не читает, а живой ssh читает его вторым."""
    return f"{text}\nMatch all\nInclude {SYSTEM_CONFIG}\n"


def write_draft(folder: Path, name: str, text: str) -> Path:
    path = folder / name
    path.write_text(text, encoding="utf-8", errors="surrogateescape")
    path.chmod(0o600)
    return path


def words(text: str) -> list[str]:
    try:
        return shlex.split(text, comments=True)
    except ValueError:
        return text.split()


def host_names(text: str, folder: Path, depth: int = 0) -> list[str]:
    """Имена из строк Host, со вложенными Include; образцы со звёздочкой именами не считаются."""
    found: list[str] = []
    for line in text.splitlines():
        match = KEYWORD.match(line)
        if not match:
            continue
        listed = words(match[2])
        if match[1].lower() == "host":
            found += [name for name in listed if not set(name) & set("*?!")]
        elif depth < INCLUDE_DEPTH:
            for pattern in listed:
                for path in sorted(glob.glob(str(folder / os.path.expanduser(pattern)))):
                    if os.path.isfile(path):
                        found += host_names(read_text(Path(path)), folder, depth + 1)
    return list(dict.fromkeys(found))


# ───────────────────────── план ─────────────────────────

class Plan:
    """Блоки двери и машины, которым она не ставится. commands: имя → ProxyCommand, который обязан ему достаться."""

    def __init__(self, door: Path, folder: Path, args, drafts: Path):
        self.commands: dict[str, str] = {}
        self.skipped: list[str] = []
        self.blocks: list[str] = []
        text = with_system(own_text(folder))
        self.settings = ("-F", str(write_draft(drafts, "own", text)))
        self.known = dict(self.answers(host_names(text, folder)))
        api = config.из_файла(config.путь_harness_conf()).get("SSH_VIA_API_HOSTS", "").lower().split()
        for machine in named_machines():
            self.add(machine, machine in api, door, args)
        self.text = "# Пишет scripts/ssh-door.py --поставить, снимает --снять; правка руками пропадёт.\n" + "".join(self.blocks)

    def answers(self, names: list[str]):
        """Имя, которое не принимает сам ssh, соединения не откроет — двери оно не нужно."""
        for name in names:
            try:
                yield name, ask_ssh(name, *self.settings)
            except Refusal:
                continue

    def add(self, machine: str, api: bool, door: Path, args) -> None:
        own = ask_ssh(machine, *self.settings)
        address = own["hostname"].lower()
        if not self.reachable(machine, own):
            return
        aliases = [name.lower() for name, found in self.known.items()
                   if found["hostname"].lower() in (machine, address) and self.reachable(name, found)]
        names = [name for name in dict.fromkeys([machine, address, *aliases]) if name not in self.commands]
        if not names:
            return   # та же машина уже названа другим именем: счёт у неё один
        call = f"{quoted(sys.executable)} -I {quoted(door)}"
        root = [f"--корень {quoted(args.root)}"] if args.root else []
        command = " ".join([call, f"--машина {machine} %h %p", *root, *args.pace])
        self.commands.update(dict.fromkeys(names, command))
        self.blocks.append(
            f'Match host {",".join(names)} exec "timeout 5 {call} --жива | grep -qx {ALIVE}"\n'
            f"  ProxyCommand {command}\n  ProxyUseFdpass yes\n"
            # Чужое `Host * ControlMaster auto` пустило бы вторую команду без причины по готовому соединению.
            + ("  ControlMaster no\n  ControlPath none\n" if api else ""))

    def reachable(self, name: str, found: dict) -> bool:
        reason = next((key for key in DETOURS if found.get(key, "false") != "false"), "")
        if not reason and not (NAME.fullmatch(name) and NAME.fullmatch(found["hostname"])):
            reason = "имя с особыми знаками"
        if reason and not any(line.startswith(f"{name}: ") for line in self.skipped):
            self.skipped.append(f"{name}: свой {reason}, дверь не ставится" if reason in DETOURS else f"{name}: {reason}")
        return not reason


def quoted(path) -> str:
    text = str(path)
    if set(text) & set('"\\\n'):
        raise Refusal(f"путь с кавычкой или обратной чертой в настройки ssh не вписать: {text}")
    return shlex.quote(text).replace("%", "%%")


def uncovered(plan: Plan, *settings: str) -> list[str]:
    return [name for name, command in plan.commands.items() if ask_ssh(name, *settings).get("proxycommand") != command]


# ───────────────────────── живые файлы ─────────────────────────

def replace(path: Path, text: str, mode: int, was: str | None = None) -> None:
    """Замена целиком. Ссылка остаётся ссылкой: меняется её цель. was — что в файле прочли перед правкой."""
    target = Path(os.path.realpath(path))
    fd, draft = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.")
    try:
        with open(fd, "w", encoding="utf-8", errors="surrogateescape", newline="") as opened:
            opened.write(text)
            os.fchmod(opened.fileno(), mode)
            opened.flush()
            os.fsync(opened.fileno())
        if was is not None and read_text(target) != was:
            raise Refusal(f"{target} меняет кто-то ещё, повтори")
        os.replace(draft, target)
    except BaseException:
        os.unlink(draft)
        raise


def place_config(folder: Path, text: str) -> None:
    path = folder / "config"
    was = read_text(path)
    if text == was:
        return
    backup = folder / BACKUP
    if path.exists() and not backup.exists() and own_text(folder) == was:   # копия — настройки до двери, а не с ней
        replace(backup, was, 0o600)
    replace(path, text, stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600, was)


def place(plan: Plan, folder: Path, drafts: Path) -> None:
    draft = write_draft(drafts, "door", plan.text)
    text = with_system(f"Include {draft}\n{own_text(folder)}")
    if missed := uncovered(plan, "-F", str(write_draft(drafts, "ready", text))):
        raise Refusal(f"на готовых файлах дверь не действует для: {', '.join(missed)}")
    folder.mkdir(mode=0o700, exist_ok=True)
    path = folder / DOOR_FILE
    if not path.is_file() or read_text(path) != plan.text or stat.S_IMODE(path.stat().st_mode) != 0o600:
        replace(path, plan.text, 0o600)
    place_config(folder, include_line(folder) + own_text(folder))


def remove(folder: Path) -> None:
    """Сперва строка, потом файл: Include пропавшего файла ssh терпит, но так нет и мига с чужой строкой."""
    if (folder / "config").exists():
        place_config(folder, own_text(folder))
    (folder / DOOR_FILE).unlink(missing_ok=True)


def run(args, door: Path, folder: Path) -> int:
    project = config.из_файла(config.путь_install_conf()).get("PROJECT_DIR", "")
    if not project or door != Path(os.path.realpath(project)) / "scripts" / "ssh-door.py":
        raise Refusal(f"дверь ставит только проект этой машины ({project or 'PROJECT_DIR не назван'}), а позвана {door}")
    if args.action == "снять" or args.action == "поставить" and not named_machines():
        remove(folder)
        print("ssh-дверь: снята")
        return 0
    with tempfile.TemporaryDirectory(prefix="ssh-door-setup-") as drafts:
        plan = Plan(door, folder, args, Path(drafts))
        troubles = list(plan.skipped)
        if args.action == "поставить":
            place(plan, folder, Path(drafts))
        else:
            if installed(folder) and not plan.commands:
                troubles.append("ключи пусты, а дверь стоит")
            live = () if folder == live_folder() else ("-F", str(folder / "config"))
            troubles += [f"{name}: дверь не действует" for name in uncovered(plan, *live)]
    print(f"ssh-дверь: имён под дверью {len(plan.commands)}")
    for trouble in troubles:
        print(f"ssh-дверь: {trouble}", file=sys.stderr)
    return 1 if troubles else 0
