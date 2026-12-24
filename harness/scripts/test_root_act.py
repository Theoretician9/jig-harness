#!/usr/bin/env python3
"""Проба root-акта из подписанного выпуска (scripts/root-act.py, находка S3/F2 С1).

Стенд свой: пакет-репозиторий, ключ и подпись — из стенда test_release_signature.py; место
root — временный каталог (Place), установщик выпуска — заглушка, которая пишет, откуда и с
чем её позвали. Дверь зовётся отдельным процессом под -I, как на машине; root не нужен.

Установщик живёт в пакете: судится копия; пока правки в пакете нет, к копии прикладывается
заплата задачи. Двери: ROOT_ACT_UNDER_TEST, USTANOVIT_UNDER_TEST, ROOT_ACT_PATCH (пусто — без
заплаты, случаи установщика красные).

    python3 scripts/test_root_act.py
"""
from __future__ import annotations

import os
import pwd
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from test_release_signature import Stand  # noqa: E402

DOOR = Path(os.environ.get("ROOT_ACT_UNDER_TEST") or HERE / "root-act.py")
INSTALLER = """#!/bin/bash
here=$(cd "$(dirname "$0")" && pwd)
{ echo "args=$*"; echo "act=${HARNESS_ROOT_ACT:-}"; echo "leak=${LEAK:-}"; echo "here=$here"
  echo "door=$(cat "$here/harness/scripts/a.py")"; [ -e "$here/.git" ] && echo "git=yes"; } > "@SEEN@"
exit @CODE@
"""
CALL = """
import importlib.util, sys
from importlib.machinery import SourceFileLoader
from pathlib import Path
door, root, package, tag, mode, owner = sys.argv[1:7]
spec = importlib.util.spec_from_loader("root_act", SourceFileLoader("root_act", door))
m = importlib.util.module_from_spec(spec); sys.modules["root_act"] = m; spec.loader.exec_module(m)
m.clean_environment()
root = Path(root)
known = {"passport": root / "etc/install.conf"} if "passport" in m.Place.__dataclass_fields__ else {}
place = m.Place(signers=root / "etc/release-signers", base=root / "lib", top=root, owner=int(owner), **known)
sys.exit(m.act(Path(package), tag, mode == "check", place))
"""
failures, cases = [], 0


def check(name: str, good: bool, seen: str = "") -> None:
    global cases
    cases += 1
    print(f"  {'ok   ' if good else 'FAIL '} {name}" + ("" if good else f": {seen[-500:]}"))
    if not good:
        failures.append(name)


class Machine(Stand):
    """Пакет агента с подписанным выпуском v1.0.1 и root-место рядом."""

    def __init__(self, root: Path):
        super().__init__(root)
        self.place = root / "machine-root"
        (self.place / "etc").mkdir(parents=True)
        (self.place / "lib").mkdir()
        for folder in (self.place, self.place / "etc", self.place / "lib"):
            folder.chmod(0o755)
        self.pinned = self.place / "etc/release-signers"
        self.pinned.write_text(self.signers_line(self.key))
        self.pinned.chmod(0o644)
        self.agent(pwd.getpwuid(os.getuid()).pw_name)
        self.seen = root / "seen"
        self.release("1.0.1")

    def release(self, version: str, key: Path | None = None, code: int = 0) -> None:
        self.write("VERSION", version + "\n")
        self.write("USTANOVIT.sh", INSTALLER.replace("@SEEN@", str(self.seen)).replace("@CODE@", str(code)))
        self.write("harness/scripts/a.py", f"print('{version}')\n")
        self.tag(f"v{version}", self.commit_all(f"выпуск {version}"), key=key or self.key)

    def agent(self, name: str) -> None:
        """Паспорт машины: от чьего имени дверь читает пакет агента."""
        passport = self.place / "etc/install.conf"
        passport.write_text(f'PROJECT_NAME="stand"\nAGENT_USER="{name}"   # пользователь агента\n')
        passport.chmod(0o644)

    def act(self, tag: str, mode: str = "run", owner: int | None = None):
        self.seen.unlink(missing_ok=True)
        done = subprocess.run(
            [sys.executable, "-I", "-c", CALL, str(DOOR), str(self.place), str(self.repo), tag, mode,
             str(os.getuid() if owner is None else owner)],
            env={**self.env, "LEAK": "yes"}, capture_output=True, text=True, timeout=120,
            stdin=subprocess.DEVNULL)
        return done.returncode, done.stdout + done.stderr

    def report(self) -> str:
        return self.seen.read_text() if self.seen.exists() else ""

    def refused(self, name: str, word: str, tag: str = "v1.0.1", **kw) -> None:
        code, said = self.act(tag, **kw)
        check(f"{name} — отказ, установщик не запущен",
              code == 1 and word in said and "Traceback" not in said and not self.seen.exists(),
              f"код {code} {said}")


def case_good(m: Machine) -> None:
    code, said = m.act("v1.0.1")
    seen = m.report()
    check("подписанный выпуск — установщик запущен с --resume", code == 0 and "args=--resume\n" in seen,
          f"код {code} {said}")
    check("установщику передана команда повтора: дверь, пакет и тег",
          f"act=sudo {m.place}/lib/root-act {m.repo} v1.0.1\n" in seen, seen)
    check("окружение вызвавшего до установщика не дошло", "leak=\n" in seen, seen)
    check("установщик шёл из root-каталога, не из пакета агента", f"here={m.place}/lib/" in seen, seen)
    check("в выложенном выпуске нет .git", "git=yes" not in seen and "here=" in seen, seen)
    left = [p.name for p in (m.place / "lib").iterdir()]
    check("временный выпуск убран, осталась отметка версии", left == ["root-act.version"], str(left))


def case_check_only(m: Machine) -> None:
    code, said = m.act("v1.0.1", "check")
    check("--check сверяет и ничего не ставит",
          code == 0 and not m.seen.exists() and not list((m.place / "lib").iterdir()), f"код {code} {said}")


def case_tampered_tree(m: Machine) -> None:
    m.write("harness/scripts/a.py", "print('подмена')\n")
    m.write("USTANOVIT.sh", f"#!/bin/bash\necho подмена > '{m.seen}'\n")
    code, said = m.act("v1.0.1")
    seen = m.report()
    check("подменённые в дереве агента файлы под root не попали",
          code == 0 and "door=print('1.0.1')" in seen and "подмена" not in seen, f"код {code} {said} {seen}")


def case_hostile_config(m: Machine) -> None:
    """.git/config и .git/hooks пишет агент: команда оттуда не должна дойти до root-стороны."""
    marker = m.root / "hostile"
    program = m.root / "program"
    program.write_text(f"#!/bin/sh\ntouch {marker}\n")
    program.chmod(0o755)
    m.git("config", "gpg.ssh.program", str(program))
    m.git("config", "gpg.ssh.allowedSignersFile", "/dev/null")
    m.git("config", "core.fsmonitor", str(program))
    code, said = m.act("v1.0.1")
    check("настройки git агента на суд подписи не влияют", code == 0 and not marker.exists(), f"код {code} {said}")


def case_bad_signature(m: Machine) -> None:
    m.release("1.0.2", key=m.alien)
    m.refused("подпись чужим ключом", "подпись не сошлась", "v1.0.2")
    m.write("VERSION", "1.0.3\n")
    m.tag("v1.0.3", m.commit_all("без подписи"), key=None)
    m.refused("тег без подписи", "нет подписи", "v1.0.3")
    m.write("VERSION", "1.0.4\n")
    m.tag("v1.0.4", m.commit_all("манифест лжёт"), key=m.key, manifest="0" * 64 + "  VERSION\n")
    m.refused("файлы не по манифесту", "не совпал с манифестом", "v1.0.4")
    m.refused("тега нет в пакете", "v9.9.9", "v9.9.9")


def case_signers_trust(m: Machine) -> None:
    """Файл подписантов, который может переписать не root, ключом доверия не является."""
    m.refused("файл подписантов чужого владельца", "владелец", owner=os.getuid() + 1)
    m.pinned.chmod(0o664)
    m.refused("файл подписантов пишет группа", "права")
    m.pinned.chmod(0o644)
    m.pinned.parent.chmod(0o775)
    m.refused("каталог подписантов пишет группа", "права")
    m.pinned.parent.chmod(0o755)
    real = m.place / "etc/real"
    m.pinned.rename(real)
    m.pinned.symlink_to(real)
    m.refused("файл подписантов — ссылка", "ссылка")
    m.pinned.unlink()
    m.refused("файла подписантов нет", "не закреплён")


def case_agent_identity(m: Machine) -> None:
    """Владелец каталога пакета — не ответ, кто агент: каталог он подменит ссылкой на root-овый."""
    for name, word in (("root", "root"), ("нет-такого", "AGENT_USER"), ("", "AGENT_USER")):
        m.agent(name)
        m.refused(f"AGENT_USER паспорта «{name}»", word)
    m.agent("nobody")
    code, said = m.act("v1.0.1")
    check("git в пакете идёт от пользователя паспорта, а не от владельца каталога",
          code == 1 and not m.seen.exists(), f"код {code} {said}")
    m.agent(pwd.getpwuid(os.getuid()).pw_name)
    (m.place / "etc/install.conf").chmod(0o666)
    m.refused("паспорт пишет не только root", "права")


def case_old_installer(m: Machine) -> None:
    """Выпуск до root-акта подписан верно, но его установщик берёт root-код из дерева агента."""
    m.write("VERSION", "1.0.2\n")
    m.write("USTANOVIT.sh", f"#!/bin/bash\necho старый > '{m.seen}'\n")
    m.tag("v1.0.2", m.commit_all("установщик без root-акта"), key=m.key)
    m.refused("первый акт выпуском со старым установщиком", "не знает root-act", "v1.0.2")


def case_downgrade(m: Machine) -> None:
    m.release("1.0.9")
    m.release("1.0.10")
    code, said = m.act("v1.0.10")
    check("выпуск 1.0.10 встаёт", code == 0 and m.seen.exists(), f"код {code} {said}")
    m.refused("прежний подписанный выпуск 1.0.9", "старше", "v1.0.9")
    code, said = m.act("v1.0.10")
    check("повтор того же выпуска идёт", code == 0 and m.seen.exists(), f"код {code} {said}")
    m.write("VERSION", "1.0.11\n")
    m.tag("v2.0.0", m.commit_all("имя тега не то"), key=m.key)
    m.refused("тег не равен VERSION", "VERSION", "v2.0.0")


def case_arguments(m: Machine) -> None:
    for tag in ("--upload-pack=x", "v1.0.1/../x", "master", ""):
        m.refused(f"довод «{tag}»", "не тег выпуска", tag)


def case_installer_code(m: Machine) -> None:
    m.release("1.0.2", code=7)
    code, said = m.act("v1.0.2")
    check("код установщика доходит до зовущего", code == 7, f"код {code} {said}")


def case_not_root(m: Machine) -> None:
    done = subprocess.run([sys.executable, "-I", str(DOOR), str(m.repo), "v1.0.1"],
                          capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    check("без root — отказ до любых действий", done.returncode == 1 and "нужен root" in done.stderr, done.stderr)
    first = DOOR.read_text(encoding="utf-8").split("\n", 1)[0]
    check("интерпретатор двери под -I", first == "#!/usr/bin/python3 -I", first)


def installer_source() -> Path | None:
    named = os.environ.get("USTANOVIT_UNDER_TEST")
    if named:
        return Path(named)
    beside = HERE.parent.parent / "USTANOVIT.sh"   # проба в пакете: harness/scripts
    if beside.is_file():
        return beside
    sys.path.insert(0, str(HERE / "lib"))
    import config
    try:
        found = Path(config.katalog_paketa()) / "USTANOVIT.sh"
    except (LookupError, OSError):
        return None
    return found if found.is_file() else None


def shell_functions(text: str) -> dict[str, str]:
    return {m[1]: m[0] for m in re.finditer(r"^([^\s#=()]+)\(\) \{(?![^\n]*\}$).*?^\}$", text, re.M | re.S)}


def patched_copy(source: Path, package: Path) -> Path:
    """Копия установщика стенда; пока правки в пакете нет — с заплатой задачи."""
    (package / "harness").mkdir(parents=True)
    copy = package / "USTANOVIT.sh"
    shutil.copy(source, copy)
    patches = sorted(HERE.parent.glob(".tasks/*/USTANOVIT-root-act.patch"))
    patch = os.environ.get("ROOT_ACT_PATCH", str(patches[0]) if patches else "")
    if "/usr/local/lib/harness/root-act" not in copy.read_text(encoding="utf-8") and patch:
        done = subprocess.run(["patch", "-s", "-p1", "-d", str(package), "-i", patch], capture_output=True, text=True)
        check("заплата легла на копию установщика", done.returncode == 0, done.stdout + done.stderr)
    return copy


def installer_cases(source: Path, root: Path) -> None:
    package = root / "pkg"
    copy = patched_copy(source, package)
    (package / "UNIFIED").mkdir()
    (package / "harness/razlozhit-harnes.sh").write_text("")
    text = copy.read_text(encoding="utf-8")
    bodies = shell_functions(text)

    taken = [line.strip() for line in text.splitlines() if "sudo -u" not in line and re.search(
        r"install (-D )?-o root|положить_корневую_копию \"|выдать_sudoers \"|SUDOERS_SHABLON=|делай \"[^\"]*\bbash '", line)]
    alien = [line for line in taken if "$PROJECT_DIR/" in line]
    check("root-копии, sudoers и сборщик юнита берутся из пакета, а не из проекта",
          len(taken) >= 10 and not alien, f"строк {len(taken)}: {alien}")
    # Копия пакета у агента (pkg_dst) — тоже его дерево: root оттуда ничего не читает и не исполняет.
    from_copy = [line.strip() for line in text.splitlines()
                 if "sudo -u" not in line and re.search(r"(cp|bash|python3 -I|chmod \S+|install [^']*) '\$(pkg_dst|rollout)", line)]
    check("root ничего не берёт из копии пакета у агента", not from_copy, str(from_copy))
    writers = [name for name, body in bodies.items() if "журнал_агента \"$LOG_DIR" in body]
    check("свои журналы root пишет в каталог root, журналы шагов ведёт агент", len(writers) == 2
          and "sudo -u $AGENT_USER touch" in bodies.get("журнал_агента", "")
          and "\nROOT_LOG_DIR=/usr/local/lib/harness/log\n" in text
          and 'INSTALL_LOG="$ROOT_LOG_DIR/install.log"' in text and 'MANUAL_FILE="$ROOT_LOG_DIR/' in text, str(writers))
    step = bodies.get("шаг_1б", "")
    check("дверь и суд подписи ставит шаг без штампа", "уже_сделан" not in step
          and re.search(r"install -o root -g root -m 0755 '\$HARNESS_SRC/scripts/root-act\.py' /usr/local/lib/harness/root-act\"", step)
          and re.search(r"-m 0644 '\$HARNESS_SRC/scripts/lib/release_signature\.py' /usr/local/lib/harness/lib/release_signature\.py\"", step)
          is not None, step[:200])
    check("права без пароля на root-act агенту не даётся", not re.search(r"NOPASSWD:.*root-act", text))

    placing = re.search(r'^  if \[\[[^\n]*\n(?:(?!^  fi$).*\n)*?.*положить_пакет.*\n(?:(?!^  fi$).*\n)*  fi$', bodies.get("шаг_7а", ""), re.M)
    for flag, expected in (("1", False), ("", True)):
        done = subprocess.run(["bash", "-uc", 'делай() { echo "ДЕЛАЮ $1"; }; скажи() { :; }; SCRIPT_DIR=/; pkg_dst=/x/pkg; '
                               "starter=/x; UNIFIED_SRC=/u; AGENT_USER=a\n" + (placing[0] if placing else "exit 9")],
                              env={"PATH": "/usr/bin:/bin", "HARNESS_ROOT_ACT": flag}, capture_output=True, text=True)
        check(f"пакет агента {'копируется при обычном запуске' if expected else 'root-акт не перекладывает'}",
              done.returncode == 0 and ("положить_пакет" in done.stdout) == expected, done.stdout + done.stderr)
    agent_file_cases(bodies, root)
    loose = [line.strip()[:120] for line in text.splitlines() if "sudo -u" not in line and re.search(
        r"-exec chown (?!-h)|(?:chown (?!-h)\S+|chmod 600) \\\\?[\"']\$TG_TOKEN_FILE|> \\\\?[\"']\$TG_TOKEN_FILE", line)
        and "запуск_от_агента $AGENT_USER chmod" not in line]
    check("владельца и права файлов агента root не меняет по ссылке", not loose, str(loose))
    version = bodies.get("записать_версию_пакета", "")
    check("git в пакете агента установщик зовёт от агента", "запуск_от_агента \"$1\" git -C \"$2\"" in version
          and not re.search(r"\(git -C", version), version[:300])
    check("совет после сбоя — команда повтора, а не путь временного каталога",
          "sudo bash $SELF --resume" not in text.replace('RESUME_CMD="${HARNESS_ROOT_ACT:-sudo bash $SELF --resume}"', "")
          and "sudo bash %s --resume" not in text and "$RESUME_CMD" in text)


def agent_file_cases(bodies: dict[str, str], root: Path) -> None:
    """Шаг 7-а правит harness.conf агента. Стенд: файл открыт на запись, только пока работает
    подставной sudo, поэтому правка «от root» здесь падает, а правка от агента проходит."""
    step = bodies.get("шаг_7а", "")
    edits = re.findall(r"^  \[\[ -z \"\$PRODUCT_PATH\" \]\] \|\| делай \"[^\n]*(?:aliases|PRODUCT_PATH=|product_path)[^\n]*$", step, re.M)
    account = re.search(r"^  (?:local org uuid=.*?^  fi$|делай \"ORG=[^\n]*$)", step, re.M | re.S)
    helpers = "\n".join(body for name, body in bodies.items() if not name.startswith("шаг_") and name not in ("делай", "скажи"))
    etc, project = root / "conf-etc", root / "project"
    etc.mkdir()
    (project / "scripts").mkdir(parents=True)
    conf, marker = etc / "harness.conf", root / "hostile-root"
    uuid = "0a1b2c3d-1111-2222-3333-444455556666"

    def run(code: str, login: str, root_writes: bool = False) -> subprocess.CompletedProcess:
        (project / "scripts/check-login-expiry.py").write_text(f"print({login!r})\n")
        etc.chmod(0o755)
        conf.unlink(missing_ok=True)
        conf.write_text('PRODUCT_ALIASES=""\nPRODUCT_PATH=""\nLOGIN_EXPECTED_ORG="ffffffff-1111-2222-3333-444455556666"\n')
        lock = ":" if root_writes else f"chmod 444 '{conf}'; chmod 555 '{etc}'"
        subprocess.run(["bash", "-c", lock], check=True)
        body = code.replace("/etc/harness/harness.conf", str(conf))
        script = helpers + f"""
DRY=0; AGENT_USER=stand; PROJECT_DIR='{project}'; PRODUCT_PATH=/srv/shop
скажи() {{ :; }}
делай() {{ eval "$1"; }}
sudo() {{ shift 2; chmod 755 '{etc}'; chmod 644 '{conf}'; "$@"; local rc=$?; {lock}; return $rc; }}
piece() {{
{body}
}}
piece
"""
        return subprocess.run(["bash", "-uc", script], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)

    check("правки harness.conf в шаге найдены", len(edits) == 2 and account is not None, f"{edits} {account}")
    done = run("\n".join(edits), uuid)
    check("имя и путь продукта пишет в harness.conf агент", 'PRODUCT_ALIASES="shop"\nPRODUCT_PATH="/srv/shop"\n' in conf.read_text(),
          conf.read_text() + done.stderr)
    line = account[0] if account else ""
    for hostile in (f'x"|\n1e touch {marker}\n#', f"{uuid} {uuid}", f"{uuid}|w {marker}", "x\n" + uuid):
        before_run = run(line, hostile, root_writes=True)   # настоящему root писать можно всюду
        kept = conf.read_text().endswith('LOGIN_EXPECTED_ORG="ffffffff-1111-2222-3333-444455556666"\n')
        check(f"вывод проверки входа «{hostile[:14]!r}…» не доходит ни до команды, ни до конфига",
              not marker.exists() and kept, conf.read_text() + before_run.stderr)
        marker.unlink(missing_ok=True)
    done = run(line, uuid)
    check("верный uuid дописан к списку агентом",
          f'LOGIN_EXPECTED_ORG="ffffffff-1111-2222-3333-444455556666 {uuid}"' in conf.read_text(), conf.read_text() + done.stderr)
    etc.chmod(0o755)


def command_cases(root: Path) -> None:
    """Акт хозяина в отчёте установки: дверь — когда она, ключ root и номер выпуска есть."""
    sys.path[:0] = [str(HERE), str(HERE / "lib")]
    import update
    real_door = update.ROOT_ACT
    update.ROOT_ACT, update.ROOT_ACT_SIGNERS = root / "root-act", root / "signers"
    old = f"sudo bash {root}/USTANOVIT.sh --resume"
    check("двери нет — прежний акт", update.root_part_command(root) == old)
    update.ROOT_ACT.touch()
    (root / "VERSION").write_text("1.2.3\n")
    check("дверь есть, ключа root нет — прежний акт", update.root_part_command(root) == old)
    update.ROOT_ACT_SIGNERS.touch()
    printed = update.root_part_command(root)
    update.ROOT_ACT = real_door
    etc = root / "etc"
    etc.mkdir()
    door = root / "usr/local/lib/harness/root-act"
    named = lambda: any(str(door) in gap for gap in update.root_part_gaps(etc=etc, enabled=lambda unit: True))  # noqa: E731
    absent = named()
    door.parent.mkdir(parents=True)
    door.touch()
    check("нет двери root-act — пробел root-части назван, есть — нет", absent and not named(), f"{absent}")
    check("дверь и ключ есть — акт с тегом выпуска",
          printed == f"sudo {root / 'root-act'} {root} v1.2.3", printed)


CASES = (case_good, case_check_only, case_tampered_tree, case_agent_identity, case_old_installer, case_hostile_config, case_bad_signature,
         case_signers_trust, case_downgrade, case_arguments, case_installer_code, case_not_root)


def main() -> int:
    if os.getuid() == 0:
        print("SKIP: стенду нужен не-root")
        return 77
    if not DOOR.is_file():
        print(f"FAIL: двери {DOOR} нет\nROOT-ACT: случаев 0, неудач 1")
        return 1
    for case in CASES:
        print(case.__name__)
        with tempfile.TemporaryDirectory(prefix="harness-run-root-act-") as tmp:
            case(Machine(Path(tmp)))
    source = installer_source()
    with tempfile.TemporaryDirectory(prefix="harness-run-root-act-") as tmp:
        print("установщик")
        if source:
            installer_cases(source, Path(tmp))
        else:
            print("  SKIP: установщика нет (пакета на машине нет)")
    with tempfile.TemporaryDirectory(prefix="harness-run-root-act-") as tmp:
        print("акт в отчёте установки")
        command_cases(Path(tmp))
    print(f"ROOT-ACT: случаев {cases}, неудач {len(failures)}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
