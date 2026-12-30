#!/usr/bin/env python3
"""Проба двери ssh: scripts/ssh-door.py — предел соединений и причина обхода служебного API,
scripts/lib/ssh_door_setup.py — постановка.

Стенд — свой sshd на 127.0.0.1 и 127.0.0.2 со своим портом, ключами и настройками; дверь — копия дерева во временном
каталоге. Живые ~/.ssh и /etc/harness не меняются: каталог настроек и корень — доводы двери, а ssh зовётся с -F
(подменить HOME мало: ssh берёт дом из учётной записи). Команда входа — встроенный sftp с пустым вводом: он не зовёт
оболочку, а у исполнителя проверок на втором сервере её нет. Исход судится по ответу команды и по числу соединений в
журнале sshd.

    python3 scripts/test_ssh_door.py [--случай <имя>]
Код: 0 — все случаи ок, 1 — есть ПЛОХО, 77 — не проведена: нет ssh или sshd.
"""
from __future__ import annotations

import argparse
import fcntl
import getpass
import importlib.util
import json
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SSHD = shutil.which("sshd") or shutil.which("sshd", path="/usr/sbin:/usr/local/sbin")
WHY = "выкат: правка настроек веб-сервера"
URGENT = "авария: сервер не отвечает на запросы"

checked = failed = 0


def check(name: str, want, got, trace: str = "") -> None:
    global checked, failed
    checked += 1
    failed += want != got
    print(f"  ок    {name}" if want == got else f"  ПЛОХО {name}: ждали «{want}», вышло «{got}» {trace.strip()[-400:]}")


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Stand:
    """Две машины на одном sshd: srv2 (127.0.0.1, псевдоним alias2) и other (127.0.0.2)."""

    def __init__(self, root: Path):
        self.root, self.tree, self.ssh = root, root / "tree", root / "ssh"
        self.port = free_port()
        self.logs, self.state, self.machine = root / "log", root / "state", root / "machine"
        for folder in (self.tree / "scripts" / "lib", self.tree / "harness" / "config", self.ssh, self.logs, self.state,
                       self.machine, root / "bin"):
            folder.mkdir(parents=True, mode=0o700)
        for source in [HERE / "ssh-door.py", *(HERE / "lib").glob("*.py")]:
            if source.is_file():
                shutil.copy(source, self.tree / source.relative_to(HERE.parent))
        shutil.copy(HERE.parent / "harness" / "config" / "harness.conf", self.tree / "harness" / "config")
        (self.machine / "install.conf").write_text(
            f'PROJECT_DIR="{self.tree}"\nLOG_DIR="{self.logs}"\nSTATE_DIR="{self.state}"\n', encoding="utf-8")
        self.door = self.tree / "scripts" / "ssh-door.py"
        self.journal = self.logs / "ssh-direct.jsonl"
        self.config = self.ssh / "config"
        self.config.write_text(self.own_config(), encoding="utf-8")
        self.config.chmod(0o600)
        self.keys()
        self.sshd = self.start_sshd()

    def own_config(self) -> str:
        return (f"Host srv2 alias2\n  HostName 127.0.0.1\nHost other\n  HostName 127.0.0.2\n"
                f"Host *\n  Port {self.port}\n  User {getpass.getuser()}\n  IdentityFile {self.root}/client\n"
                "  IdentitiesOnly yes\n  StrictHostKeyChecking no\n  UserKnownHostsFile /dev/null\n"
                "  LogLevel ERROR\n  BatchMode yes\n")

    def start_sshd(self) -> subprocess.Popen:
        for name in ("client", "hostkey"):
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.root / name)], check=True)
        settings = self.root / "sshd_config"
        settings.write_text(
            f"Port {self.port}\nListenAddress 127.0.0.1\nListenAddress 127.0.0.2\nHostKey {self.root}/hostkey\n"
            f"AuthorizedKeysFile {self.root}/client.pub\nStrictModes no\nUsePAM no\nPidFile none\n"
            "MaxStartups 200\nLogLevel VERBOSE\nSubsystem sftp internal-sftp\n", encoding="utf-8")
        process = subprocess.Popen([SSHD, "-D", "-f", str(settings), "-E", str(self.root / "sshd.log")])
        for _ in range(100):
            with socket.socket() as probe:
                if probe.connect_ex(("127.0.0.1", self.port)) == 0:
                    return process
            time.sleep(0.05)
        raise RuntimeError("sshd стенда не поднялся: " + (self.root / "sshd.log").read_text(encoding="utf-8"))

    def stop(self) -> None:
        self.sshd.terminate()
        self.sshd.wait(10)

    def keys(self, door: str = "", api: str = "", limit: str = "", hint: str = "bash scripts/remote-api.sh") -> None:
        (self.machine / "harness.conf").write_text(
            f'SSH_DOOR_HOSTS="{door}"\nSSH_VIA_API_HOSTS="{api}"\nSSH_VIA_API_HINT="{hint}"\n'
            f'SSH_PER_HOST_PER_MIN="{limit}"\n', encoding="utf-8")

    def setup(self, action: str = "--поставить", *more: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(self.door), action, "--корень", str(self.machine),
                               "--каталог-ssh", str(self.ssh), *more], capture_output=True, text=True, timeout=60,
                              env=self.env(agent=False))

    def install(self, *more: str, **keys: str) -> None:
        """Поставить дверь с этими ключами; счёт прошлых соединений случаю не мешает."""
        self.keys(**keys)
        shutil.rmtree(self.state / "ssh-door", ignore_errors=True)
        done = self.setup("--поставить", *more)
        if done.returncode:
            check("дверь стенда поставлена", 0, done.returncode, done.stdout + done.stderr)

    def env(self, agent: bool = True, why: str | None = None) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "SSH_DIRECT_WHY", "SSH_AUTH_SOCK")}
        env["PATH"] = f"{self.root}/bin:{env.get('PATH', os.defpath)}"
        return {**env, **({"CLAUDECODE": "1"} if agent else {}), **({"SSH_DIRECT_WHY": why} if why is not None else {})}

    def start(self, host: str = "srv2", agent: bool = True, why: str | None = None) -> subprocess.Popen:
        return subprocess.Popen(["ssh", "-F", str(self.config), "-s", host, "sftp"],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                env=self.env(agent, why), start_new_session=True)

    def go(self, host: str = "srv2", agent: bool = True, why: str | None = None) -> tuple[int, str, float]:
        """(код, вывод, секунд)."""
        began = time.monotonic()
        process = self.start(host, agent=agent, why=why)
        try:
            out, err = process.communicate(timeout=40)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            return -1, "входа не дождались за 40 с", time.monotonic() - began
        return process.returncode, out + err, time.monotonic() - began

    def enters(self, name: str, want: bool = True, host: str = "srv2", **how) -> float:
        code, text, took = self.go(host, **how)
        check(name, want, code == 0, text)
        return took

    def connections(self) -> int:
        time.sleep(0.2)
        return (self.root / "sshd.log").read_text(encoding="utf-8").count("Connection from")

    def resolved(self, host: str) -> str:
        return subprocess.run(["ssh", "-F", str(self.config), "-G", host], capture_output=True, text=True,
                              env=self.env(agent=False)).stdout

    def guarded(self, host: str) -> bool:
        return "ssh-door.py" in self.resolved(host)

    def rows(self) -> list[dict]:
        if not self.journal.is_file():
            return []
        return [json.loads(line) for line in self.journal.read_text(encoding="utf-8").splitlines()]

    def slots(self, host: str = "srv2") -> int:
        path = self.state / "ssh-door" / f"{host}.json"
        return len(json.loads(path.read_text(encoding="utf-8"))) if path.is_file() else 0


def snapshot(folder: Path) -> dict:
    return {str(p.relative_to(folder)): (stat.S_IMODE(p.lstat().st_mode), p.lstat().st_mtime_ns,
                                         p.read_bytes() if p.is_file() else None) for p in sorted(folder.rglob("*"))}


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def case_no_keys(s: Stand) -> None:
    before = snapshot(s.ssh)
    done = s.setup()
    check("ключи пусты: постановка отвечает 0", 0, done.returncode, done.stderr)
    check("ключи пусты: каталог настроек байт в байт прежний", before, snapshot(s.ssh))
    bare = s.root / "no-ssh-folder"
    subprocess.run([sys.executable, str(s.door), "--поставить", "--корень", str(s.machine), "--каталог-ssh", str(bare)],
                   capture_output=True)
    check("ключи пусты: каталога не было — он не заведён", False, bare.exists())
    s.enters("ключи пусты: вход прежний")
    plain = s.resolved("other")
    s.keys(door="srv2")
    check("ключ задан: постановка отвечает 0", 0, s.setup().returncode)
    check("не названная машина: ssh -G одинаков без двери и с ней", (True, plain), (bool(plain), s.resolved("other")))
    check("названная машина: дверь стоит", True, s.guarded("srv2"))

    # Доустановка, позванная из чужой копии дерева, живую дверь не трогает.
    foreign = snapshot(s.ssh)
    (s.machine / "install.conf").write_text('PROJECT_DIR="/nonexistent/project"\n', encoding="utf-8")
    done = s.setup()
    check("дерево не из паспорта машины: отказ и ни одной правки", (True, foreign), (done.returncode != 0, snapshot(s.ssh)))


def case_setup(s: Stand) -> None:
    original = s.config.read_bytes()
    s.keys(door="srv2", api="other")
    done = s.setup()
    door_file = s.ssh / "harness-door.conf"
    check("постановка: код 0", 0, done.returncode, done.stderr)
    first, _, rest = s.config.read_bytes().partition(b"\n")
    check("постановка: Include — первой строкой", f"Include {door_file}", first.decode())
    check("постановка: прочие строки прежние", original, rest)
    check("постановка: права файла двери и настроек", (0o600, 0o600), (mode(door_file), mode(s.config)))
    for name in ("srv2", "SRV2", "alias2", "127.0.0.1", "other", "127.0.0.2"):
        check(f"дверь у имени {name}", True, s.guarded(name))
    done = s.setup("--проверить")
    check("проверка поставленного: 0", 0, done.returncode, done.stdout + done.stderr)

    backup = s.ssh / "config.before-harness-door"
    check("копия прежних настроек снята", original, backup.read_bytes() if backup.is_file() else None)
    before = snapshot(s.ssh)
    s.setup()
    check("повтор ничего не меняет", before, snapshot(s.ssh))
    door_file.chmod(0o666)
    s.setup()
    check("повтор возвращает права файлу двери", 0o600, mode(door_file))

    s.keys(door="srv2")
    s.setup()
    check("машину убрали из ключа: её блока нет", (True, False), (s.guarded("srv2"), s.guarded("other")))
    s.keys()
    check("ключи опустели: 0", 0, s.setup().returncode)
    check("ключи опустели: дверь снята, строки прежние", (False, original), (door_file.exists(), s.config.read_bytes()))
    s.keys(door="srv2")
    s.setup()
    s.setup("--снять")
    check("снятие: дверь снята, строки прежние", (False, original), (door_file.exists(), s.config.read_bytes()))
    windows = original.replace(b"\n", b"\r\n")
    s.config.write_bytes(windows)
    s.setup()
    check("концы строк CRLF: дверь стоит, прочие строки прежние", (True, windows),
          (s.guarded("srv2"), s.config.read_bytes().partition(b"\n")[2]))
    s.setup("--снять")
    check("концы строк CRLF: снятие вернуло файл байт в байт", windows, s.config.read_bytes())
    s.config.write_bytes(original)

    kept = s.ssh / "elsewhere"
    s.config.rename(kept)
    s.config.symlink_to(kept)
    kept.chmod(0o640)
    s.setup()
    check("ссылка осталась ссылкой, цель изменена, права цели прежние", (True, True, 0o640),
          (s.config.is_symlink(), kept.read_bytes().startswith(b"Include "), mode(kept)))
    s.setup("--снять")
    s.config.unlink()
    s.setup()
    check("настроек не было: созданы с правами 600", 0o600, mode(s.config))
    (s.ssh / "config.before-harness-door").unlink()
    s.setup("--снять")
    check("копия с самой дверью не снимается", False, (s.ssh / "config.before-harness-door").exists())


def case_setup_refusals(s: Stand) -> None:
    original = s.config.read_bytes()
    for name in ("*", "!srv2", "srv?", "srv2,github.com", "-oProxyCommand=x", "'srv2'"):
        s.keys(door=name)
        before = snapshot(s.ssh)
        done = s.setup()
        check(f"имя «{name}»: отказ и ни одной правки", (True, before), (done.returncode != 0, snapshot(s.ssh)))

    s.config.write_bytes(original + b"NoSuchOption yes\n")
    before = snapshot(s.ssh)
    s.keys(door="srv2")
    done = s.setup()
    check("ssh -G на готовых файлах с ошибкой: живое не тронуто", (True, before), (done.returncode != 0, snapshot(s.ssh)))

    # Свой ProxyJump: дверь соединилась бы напрямую и до машины могла не дойти.
    s.config.write_bytes(b"Host far\n  HostName 127.0.0.3\n  ProxyJump other\n" + original)
    s.keys(door="far srv2")
    for turn in ("первый раз", "повтор"):
        done = s.setup()
        words = done.stdout + done.stderr
        check(f"свой ProxyJump, {turn}: назван, код не 0, остальные стоят", (True, True, False, True),
              (done.returncode != 0, "far" in words, s.guarded("far"), s.guarded("srv2")), words)

    # С ProxyCommand ssh не достраивает короткое имя доменом: дверь искала бы адрес, которого нет.
    s.config.write_bytes(b"Host short\n  CanonicalizeHostname yes\n  CanonicalDomains localhost\n" + original)
    s.keys(door="short srv2")
    done = s.setup()
    check("имя достраивает CanonicalizeHostname: названо, код не 0, остальные стоят", (True, True, False, True),
          (done.returncode != 0, "short" in done.stderr, s.guarded("short"), s.guarded("srv2")), done.stderr)

    # У адреса псевдонима есть чужой блок Host: Match final менял бы ему пользователя и ключ.
    s.config.write_bytes(b"Host web\n  HostName 127.0.0.3\nHost 127.0.0.3\n  User stranger\n  ProxyJump other\n" + original)
    plain = s.resolved("web")
    s.keys(door="srv2")
    s.setup()
    check("не названная машина со своим блоком у адреса: ssh -G прежний", (True, plain), (bool(plain), s.resolved("web")))


def case_setup_check(s: Stand) -> None:
    original = s.config.read_bytes()
    nested = s.ssh / "nested"
    nested.write_text("Host fromfile\n  HostName 127.0.0.1\n", encoding="utf-8")
    s.config.write_bytes(f"Include {nested}\nHost od$d\n  User nobody\n".encode() + original)   # od$d ssh не примет сам
    s.keys(door="srv2")
    s.setup()
    check("псевдоним из вложенного Include закрыт", True, s.guarded("fromfile"))
    s.config.write_bytes(s.config.read_bytes() + b"Host late\n  HostName 127.0.0.1\n")
    done = s.setup("--проверить")
    check("--проверить: новый псевдоним назван", (True, True), (done.returncode != 0, "late" in done.stdout + done.stderr))

    line = f"Include {s.ssh / 'harness-door.conf'}\n".encode()
    s.config.write_bytes(b"Host unrelated\n" + line + original)
    check("--проверить: Include внутри чужого Host — не 0", True, s.setup("--проверить").returncode != 0)
    s.setup()
    check("повторная постановка ставит Include первым и один раз", (True, 1),
          (s.config.read_bytes().startswith(line), s.config.read_bytes().count(line)))
    check("--проверить: поставленная заново — 0", 0, s.setup("--проверить").returncode)
    source = s.door.read_bytes()
    gone = s.door.with_name("gone.py")
    gone.write_bytes(source)
    s.door.unlink()
    done = subprocess.run([sys.executable, str(gone), "--проверить", "--корень", str(s.machine),
                           "--каталог-ssh", str(s.ssh)], capture_output=True)
    check("дверь пропала: --проверить не 0", True, done.returncode != 0)


def case_installer(s: Stand) -> None:
    """Доустановка обновления зовёт дверь: беда постановки названа и обновление не роняет."""
    spec = importlib.util.spec_from_file_location("install_new_stand", HERE / "install-new.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    calls = []

    def answers(code: int, text: str):
        def run(command, **_):
            calls.append(command)
            return subprocess.CompletedProcess(command, code, "", text)
        return run

    def hung(command, **_):
        raise subprocess.TimeoutExpired(command, 1)

    check("доустановка: дверь в порядке — слов нет", "", module.place_ssh_door(s.tree, run=answers(0, "")))
    check("доустановка: зовёт дверь проекта", [str(s.door), "--поставить"], calls[0][-2:])
    check("доустановка: беда названа", True, "far" in module.place_ssh_door(s.tree, run=answers(1, "far: свой ProxyJump")))
    check("доустановка: зависшая постановка — слова, а не падение", True, bool(module.place_ssh_door(s.tree, run=hung)))
    source = (HERE / "install-new.py").read_text(encoding="utf-8")
    check("доустановка зовёт place_ssh_door", True, "place_ssh_door(Path(проект))" in source)


def with_door(s: Stand, name: str, text: str) -> None:
    """Вход при испорченной двери есть и агенту, и человеку, и не дольше срока."""
    kept = s.door.read_text(encoding="utf-8")
    s.door.write_text(text, encoding="utf-8")
    for agent, who in ((True, "агенту"), (False, "человеку")):
        took = s.enters(f"{name}: вход {who} есть", agent=agent)
        check(f"{name}: вход {who} за срок", True, took < 15, f"{took:.1f} с")
    s.door.write_text(kept, encoding="utf-8")


def case_broken(s: Stand) -> None:
    s.install(api="srv2", limit="100")
    s.enters("дверь цела: без причины отказ", want=False)
    source = s.door.read_text(encoding="utf-8")
    head = "def judge("
    check("место порчи двери найдено", 1, source.count(head))
    at = source.index(":\n", source.index(head)) + 2

    def inside(code: str) -> str:
        return source[:at] + f"    {code}\n" + source[at:]

    with_door(s, "код не читается", "это не python(\n")
    with_door(s, "ошибка внутри суда", inside("raise RuntimeError('порча')"))
    with_door(s, "суд вышел сам", inside("raise SystemExit(3)"))
    with_door(s, "суд завис", inside("time.sleep(600)"))
    with_door(s, "дверь зависла до суда", "import time\ntime.sleep(600)\n")
    with_door(s, "файл двери пуст", "")

    gone = s.door.rename(s.door.with_name("gone.py"))
    s.enters("файла двери нет: вход агенту есть")
    s.enters("файла двери нет: вход человеку есть", agent=False)
    gone.rename(s.door)

    library = s.tree / "scripts" / "lib" / "config.py"
    kept = library.read_text(encoding="utf-8")
    library.write_text("битый модуль(\n", encoding="utf-8")
    s.enters("битая часть двери: вход есть")
    library.write_text(kept, encoding="utf-8")

    settings = s.ssh / "harness-door.conf"
    kept = settings.read_text(encoding="utf-8")
    settings.write_text(kept.replace(sys.executable, "/nonexistent/python3"), encoding="utf-8")
    s.enters("python пропал: вход есть")
    settings.write_text(kept, encoding="utf-8")

    away = (s.machine / "harness.conf").rename(s.machine / "away")
    s.enters("настройки пропали: вход есть")
    away.rename(s.machine / "harness.conf")

    s.journal.unlink(missing_ok=True)
    s.journal.mkdir()
    s.enters("журнал не пишется: вход с причиной есть", why=WHY)
    s.journal.rmdir()
    os.mkfifo(s.journal)
    took = s.enters("журнал держит запись: вход с причиной есть", why=WHY)
    check("журнал держит запись: вход за срок", True, took < 15, f"{took:.1f} с")


def case_forms(s: Stand) -> None:
    for name in ("sshpass", "autossh"):
        stub = s.root / "bin" / name
        stub.write_text('#!/bin/sh\nwhile [ "$1" != ssh ]; do shift; done\nexec "$@"\n', encoding="utf-8")
        stub.chmod(0o755)
    s.install(api="srv2", limit="100")
    ssh = f"ssh -F {s.config}"
    forms = {
        "обычная": f"{ssh} -s srv2 sftp", "имя другим регистром": f"{ssh} -s SRV2 sftp", "псевдоним": f"{ssh} -s alias2 sftp",
        "адрес": f"{ssh} -s 127.0.0.1 sftp", "через неё: -J": f"{ssh} -J srv2 -s other sftp",
        "sshpass": f"sshpass -p x {ssh} -s srv2 sftp", "autossh": f"autossh -M 0 {ssh} -s srv2 sftp",
        "-o HostName именем": f"{ssh} -o HostName=srv2 -s any sftp",
        "-o HostName адресом": f"{ssh} -o HostName=127.0.0.1 -s any sftp",
        "имя в переменной": f"H=srv2; {ssh} -s $H sftp",
        "полный путь": f"{shutil.which('ssh')} -F {s.config} -s srv2 sftp",
        "из программы": f"{sys.executable} -c \"import subprocess,sys; sys.exit(subprocess.call("
                        f"['ssh','-F','{s.config}','-s','srv2','sftp']))\"",
        "scp": f"scp -F {s.config} {s.root}/client.pub srv2:{s.root}/copied",
    }
    if shutil.which("rsync"):
        forms["rsync"] = f"rsync -e '{ssh}' {s.root}/client.pub srv2:{s.root}/copied"
    for name, command in forms.items():
        before = s.connections()
        done = subprocess.run(["bash", "-c", command], capture_output=True, text=True, timeout=60, env=s.env(),
                              stdin=subprocess.DEVNULL)
        check(f"форма «{name}»: отказ двери, соединений 0", (True, True, 0),
              (done.returncode != 0, "SSH_DIRECT_WHY" in done.stderr, s.connections() - before), done.stderr)
    s.enters("не названная машина: вход без причины", host="other")


def case_reason(s: Stand) -> None:
    # Чужое общее соединение: без запрета в блоке двери вторая команда шла бы мимо неё.
    with s.config.open("a", encoding="utf-8") as own:
        own.write(f"  ControlMaster auto\n  ControlPersist 20\n  ControlPath {s.root}/cm-%C\n")
    s.install("--ждать", "1", api="srv2", limit="2")
    code, text, _ = s.go()
    check("без причины: отказ с подсказкой и образцом", (True, True, True),
          (code != 0, "remote-api.sh" in text, "SSH_DIRECT_WHY" in text), text)
    for bad in ("надо", "авария:", "авария: да", "просто: захотелось зайти руками", ""):
        s.enters(f"причина «{bad}»: отказ", want=False, why=bad)
    s.enters("годная причина: вход", why=WHY)
    passed = [row for row in s.rows() if row.get("outcome") == "ok"]
    check("годная причина: одна строка журнала с машиной и причиной", [("srv2", WHY)],
          [(row["data"]["машина"], row["data"]["причина"]) for row in passed])
    check("строка журнала несёт время", True, bool(passed and passed[0].get("ts")))
    s.enters("вторая команда без причины: отказ", want=False)
    s.enters("место кончается", why=WHY)
    s.enters("мест нет: агенту с причиной отказ", want=False, why=WHY)
    took = s.enters("мест нет: человеку вход", agent=False)
    check("мест нет: человек не ждёт", True, took < 3, f"{took:.1f} с")
    check("человек сочтён", 3, s.slots())


def case_limit(s: Stand) -> None:
    s.install("--ждать", "20", "--окно", "8", door="srv2 other", limit="3")
    for turn in (1, 2, 3):
        s.enters(f"место {turn} из 3")
    before = s.connections()
    code, text, took = s.go()
    check("четвёртое ждёт место и проходит", (0, True, True), (code, took > 1, "3" in text and "srv2" in text), text)
    check("четвёртое: соединение одно", 1, s.connections() - before)

    s.install("--ждать", "1", door="srv2 other", limit="3")
    crowd = [s.start("alias2" if n % 2 else "srv2") for n in range(10)]
    for process in crowd:
        process.communicate(timeout=60)
    check("10 разом именем и псевдонимом: прошли ровно 3", 3, [p.returncode for p in crowd].count(0))
    before = s.connections()
    code, text, _ = s.go()
    check("срок вышел: отказ с советом, соединений 0", (True, True, 0),
          (code != 0, "одну команду" in text, s.connections() - before), text)
    took = s.enters("другая машина не ждёт", host="other")
    check("другая машина: сразу", True, took < 3, f"{took:.1f} с")
    urgent = [s.go(why=URGENT)[0] for _ in range(6)]
    check("авария: пять без ожидания, шестая в общем порядке", ([0] * 5, True), (urgent[:5], urgent[5] != 0))

    s.install("--ждать", "20", "--окно", "4", door="srv2", limit="1")
    s.enters("место занято")
    before = s.connections()
    waiting = s.start()
    waiting.stderr.readline()
    waiting.send_signal(signal.SIGKILL)
    waiting.wait(10)
    time.sleep(6)
    check("ssh убит во время ожидания: ни места, ни соединения", (1, 0), (s.slots(), s.connections() - before))


def case_count_broken(s: Stand) -> None:
    s.install("--ждать", "20", door="srv2", limit="1")
    slots = s.state / "ssh-door" / "srv2.json"
    s.enters("счёт цел")

    # Отметка из будущего — часы перевели назад: она держала бы место дольше окна.
    slots.write_text(json.dumps([[time.time() + 9999, 0]]), encoding="utf-8")
    took = s.enters("отметка из будущего места не держит")
    check("отметка из будущего: без ожидания", True, took < 6, f"{took:.1f} с")

    def passes(name: str) -> None:
        s.journal.unlink(missing_ok=True)
        took = s.enters(f"{name}: вход есть")
        check(f"{name}: без ожидания места", True, took < 6, f"{took:.1f} с")
        check(f"{name}: запись в журнале", True, any(row.get("outcome") == "error" for row in s.rows()))

    slots.write_text("не json", encoding="utf-8")
    passes("файл счёта битый")
    with slots.open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        passes("замок счёта занят")
    slots.unlink()
    slots.mkdir()
    passes("файл счёта не открыть")
    s.keys(api="srv2", limit="1")
    s.enters("счёт сломан: запрет без причины действует", want=False)


CASES = {"без-ключей": (case_no_keys,), "постановка": (case_setup, case_setup_refusals, case_setup_check, case_installer),
         "сломана": (case_broken,), "формы": (case_forms,), "причина": (case_reason,),
         "предел": (case_limit, case_count_broken)}


def main() -> int:
    parser = argparse.ArgumentParser(description="проба двери ssh")
    parser.add_argument("--случай", action="append", choices=list(CASES), dest="names")
    names = parser.parse_args().names or list(CASES)
    if not SSHD or not shutil.which("ssh") or not shutil.which("ssh-keygen"):
        print("ДВЕРЬ SSH: проба не проведена — нет ssh или sshd")
        return 77
    for name in names:
        for case in CASES[name]:
            print(f"— {name}: {case.__name__}")
            with tempfile.TemporaryDirectory(prefix="ssh-door-") as folder:
                stand = Stand(Path(folder))
                try:
                    case(stand)
                except Exception as trouble:  # noqa: BLE001 — упавший случай красный, прочие идут
                    check(f"{case.__name__} дошёл до конца", "да", f"{type(trouble).__name__}: {trouble}")
                finally:
                    stand.stop()
    print(f"ДВЕРЬ SSH: проверок {checked}, неудач {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
