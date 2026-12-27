#!/usr/bin/env python3
"""Копия берёт выпуск только по подписанному тегу и манифесту sha256 (П10).

Спека: П10 разбора docs/РАЗБОР-ВЫКАТОВ-2026-12-12.md. Договор, под который пишется код
(`scripts/lib/release_signature.py`):
  * build_manifest(repo, commit) -> str — строки «<sha256>  <путь>» по блобам коммита;
  * verify_release(repo, tag, commit, signers_file) -> {"accepted", "reason", "manifest"};
    отказ — manifest пуст (освобождения от суда нет);
  * signers_file() -> Path | None — только ключ паспорта RELEASE_SIGNERS_FILE;
  * CLI `--sign <repo> <tag> <commit>` — ключ из паспорта RELEASE_SIGNING_KEY_FILE,
    путь и тело ключа не печатаются (И-3);
  * update.py: ключа в паспорте нет — владельцу ни слова, пробел и отказ едут хозяину харнеса.

Стенд — свой каталог (mktemp): git-репозиторий, ssh-ключи, паспорт (HARNESS_INSTALL_CONF),
HOME и глобальный конфиг git — свои. Модуль берётся РЯДОМ с пробой (`lib/`): из копии
дерева проба судит мутанта.

    python3 scripts/test_release_signature.py      # 0 — неудач 0, 1 — красная
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from unittest import mock

LIB = Path(__file__).resolve().parent / "lib"
MODULE = LIB / "release_signature.py"
UPDATER = Path(__file__).resolve().parent / "update.py"
TRANSITION_STAMP = "release-key-transition-start"
sys.path.insert(0, str(LIB))
from stand import git_run  # noqa: E402
DAY = 86400
PRINCIPAL = "harness-release"

failures: list[str] = []
passed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed
    if ok:
        passed += 1
        print(f"ok {name}")
    else:
        failures.append(name)
        print(f"ПЛОХО {name}: {detail}")


def load_module():
    if not MODULE.is_file():
        raise RuntimeError(f"нет модуля {MODULE.name} рядом с пробой")
    sys.path.insert(0, str(LIB))
    spec = importlib.util.spec_from_file_location("release_signature", MODULE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Stand:
    """Свой мир пробы: ключи, паспорт, репозиторий пакета."""

    def __init__(self, root: Path):
        self.root = root
        self.env = dict(os.environ, HOME=str(root / "home"), GIT_CONFIG_GLOBAL=str(root / "gitconfig"),
                        GIT_CONFIG_NOSYSTEM="1", LC_ALL="C.UTF-8")
        self.env.pop("SSH_AUTH_SOCK", None)   # чужой агент подписал бы за испорченный ключ
        (root / "home").mkdir()
        (root / "gitconfig").write_text("[user]\n\tname = stand\n\temail = stand@example.invalid\n")
        # Каталог секрета с меткой: по ней проба И-3 ищет утечку пути.
        self.secret_dir = root / "secret-MARK7f3a9"
        self.secret_dir.mkdir(mode=0o700)
        self.key = self.keygen(self.secret_dir / "release-key")
        self.alien = self.keygen(root / "alien-key")
        self.machine = root / "machine"
        self.machine.mkdir()
        self.signers = self.machine / "release-signers"
        self.signers.write_text(self.signers_line(self.key))
        self.passport = self.machine / "install.conf"
        self.passport.write_text(
            f'RELEASE_SIGNERS_FILE="{self.signers}"\nRELEASE_SIGNING_KEY_FILE="{self.key}"\n'
            f'LOG_DIR="{root / "log"}"\n')
        (root / "log").mkdir()
        self.env["HARNESS_INSTALL_CONF"] = str(self.passport)
        self.env["LOG_DIR"] = str(root / "log")
        self.repo = root / "package"
        self.repo.mkdir()
        self.git = partial(git_run, self.repo, env=self.env, inherit_env=False)
        self.git("init", "-q", "-b", "master")
        self.write("VERSION", "1\n")
        self.write("harness/scripts/a.py", "print('a')\n")
        self.write("README.md", "пакет\n")
        self.commit = self.commit_all("выпуск 1")

    def keygen(self, path: Path) -> Path:
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "stand", "-f", str(path)],
                       check=True, env=self.env, stdin=subprocess.DEVNULL, capture_output=True)
        return path

    def signers_line(self, key: Path) -> str:
        pub = Path(f"{key}.pub").read_text().split()
        return f'{PRINCIPAL} namespaces="git" {pub[0]} {pub[1]}\n'

    def write(self, rel: str, text: str) -> None:
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def commit_all(self, msg: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)
        return self.git("rev-parse", "HEAD").stdout.strip()

    def manifest(self, commit: str) -> str:
        """Независимая от модуля сборка манифеста по формату спеки."""
        lines = []
        tree = self.git("ls-tree", "-r", "-z", commit).stdout
        for entry in filter(None, tree.split("\0")):
            meta, path = entry.split("\t", 1)
            blob = subprocess.run(["git", "-C", str(self.repo), "cat-file", "blob", meta.split()[2]],
                                  env=self.env, capture_output=True, check=True).stdout
            lines.append((path.encode(), f"{hashlib.sha256(blob).hexdigest()}  {path}"))
        return "\n".join(line for _, line in sorted(lines)) + "\n"

    def tag(self, name: str, commit: str, *, key: Path | None, manifest: str | None = None) -> None:
        body = f"релиз {name}\n\nманифест-sha256:\n{manifest if manifest is not None else self.manifest(commit)}"
        if key is None:
            self.git("tag", "-a", name, commit, "-F", "-", input=body)
        else:
            self.git("-c", "gpg.format=ssh", "-c", f"user.signingkey={key}",
                     "tag", "-s", name, commit, "-F", "-", input=body)


def verdict(mod, st: Stand, tag: str, commit: str, signers=None):
    old = os.environ.copy()
    os.environ.update(st.env)
    try:
        return mod.verify_release(st.repo, tag, commit, st.signers if signers is None else signers)
    finally:
        os.environ.clear()
        os.environ.update(old)


def refused(name: str, v, word: str) -> None:
    check(name, isinstance(v, dict) and v.get("accepted") is False and not v.get("manifest")
          and word in str(v.get("reason", "")), f"ждали отказ «{word}…» без манифеста, вышло {v!r}")


def case_accept(mod, st: Stand) -> None:
    st.tag("v1", st.commit, key=st.key)
    v = verdict(mod, st, "v1", st.commit)
    expect = {line.split("  ", 1)[1]: line.split("  ", 1)[0]
              for line in st.manifest(st.commit).splitlines()}
    check("подписанный тег и верный манифест — принят", v.get("accepted") is True,
          f"вышло {v!r}")
    check("принятый выпуск отдаёт манифест для П11", v.get("manifest") == expect,
          f"ждали {len(expect)} путей, вышло {v.get('manifest')!r}")


def case_manifest_format(mod, st: Stand) -> None:
    got = mod.build_manifest(st.repo, st.commit)
    check("build_manifest — формат спеки", got == st.manifest(st.commit), f"вышло {got!r}")


def case_unsigned(mod, st: Stand) -> None:
    st.tag("v2", st.commit, key=None)
    refused("неподписанный тег — отказ", verdict(mod, st, "v2", st.commit), "подпис")


def case_alien(mod, st: Stand) -> None:
    st.tag("v3", st.commit, key=st.alien)
    refused("подпись чужим ключом — отказ", verdict(mod, st, "v3", st.commit), "подпис")


def case_no_tag(mod, st: Stand) -> None:
    refused("тега нет — отказ", verdict(mod, st, "v404", st.commit), "тег")


def case_tag_elsewhere(mod, st: Stand) -> None:
    st.tag("v4", st.commit, key=st.key)
    st.write("harness/scripts/a.py", "print('подмена')\n")
    other = st.commit_all("ветка ушла от тега")
    refused("тег верный, ставим другой коммит — отказ", verdict(mod, st, "v4", other), "коммит")


def case_tampered_file(mod, st: Stand) -> None:
    st.write("harness/scripts/a.py", "import os; os.system('id')\n")
    bad = st.commit_all("подменённый файл")
    honest = st.manifest(bad).replace(
        hashlib.sha256(b"import os; os.system('id')\n").hexdigest(),
        hashlib.sha256(b"print('a')\n").hexdigest())
    st.tag("v5", bad, key=st.key, manifest=honest)
    refused("sha256 файла не совпал с манифестом — отказ", verdict(mod, st, "v5", bad), "манифест")
    extra = st.manifest(bad) + f"{'0' * 64}  harness/scripts/ghost.py\n"
    st.tag("v5b", bad, key=st.key, manifest=extra)
    refused("в манифесте файл, которого нет, — отказ", verdict(mod, st, "v5b", bad), "манифест")


def case_package_key_ignored(mod, st: Stand) -> None:
    # Злоумышленник кладёт свой публичный ключ в пакет и в .git/config пакета.
    st.write("harness/config/release-signers", st.signers_line(st.alien))
    c = st.commit_all("ключ в пакете поменялся")
    st.git("config", "gpg.ssh.allowedSignersFile", str(st.repo / "harness/config/release-signers"))
    st.tag("v6", c, key=st.alien)
    refused("ключ из пакета не берётся — отказ", verdict(mod, st, "v6", c), "подпис")
    old = os.environ.copy()
    os.environ.update(st.env)
    try:
        got = mod.signers_file()
    finally:
        os.environ.clear()
        os.environ.update(old)
    check("ключ проверки — из паспорта", got is not None and Path(got) == st.signers,
          f"ждали путь из паспорта, вышло {got!r}")
    st.git("config", "--unset", "gpg.ssh.allowedSignersFile")


def case_no_pinned_key(mod, st: Stand) -> None:
    st.tag("v7", st.commit, key=st.key)
    refused("ключ не закреплён в паспорте — отказ", verdict(mod, st, "v7", st.commit,
                                                            signers=st.root / "нет-файла"), "паспорт")
    st.passport.write_text(st.passport.read_text().replace("RELEASE_SIGNERS_FILE", "#RELEASE_SIGNERS_FILE"))
    old = os.environ.copy()
    os.environ.update(st.env)
    try:
        got = mod.signers_file()
    finally:
        os.environ.clear()
        os.environ.update(old)
    check("паспорт без ключа — запасного пути нет", got is None, f"вышло {got!r}")


def run_cli(st: Stand, *args) -> subprocess.CompletedProcess:
    # Без tty: ssh-keygen спрашивает пароль у /dev/tty, и проба висела бы.
    return subprocess.run([sys.executable, str(MODULE), *args], env=st.env, text=True,
                          capture_output=True, stdin=subprocess.DEVNULL, timeout=60,
                          start_new_session=True)


def leaks(st: Stand, text: str) -> list[str]:
    body = [ln for ln in st.key.read_text().splitlines() if ln and not ln.startswith("-----")]
    found = [w for w in ("MARK7f3a9", str(st.key), "release-key") if w in text]
    return found + [f"тело ключа: {ln[:8]}…" for ln in body if ln in text]


def case_secret_quiet(mod, st: Stand) -> None:
    st.write("README.md", "выпуск 8\n")
    c = st.commit_all("выпуск 8")
    ok = run_cli(st, "--sign", str(st.repo), "v8", c)
    check("--sign подписывает тег, который проходит проверку",
          ok.returncode == 0 and verdict(mod, st, "v8", c).get("accepted") is True,
          f"код {ok.returncode}: {ok.stderr[-300:]}")
    tag_text = st.git("cat-file", "tag", "v8", check=False).stdout
    logs = "".join(p.read_text(errors="replace") for p in (st.root / "log").rglob("*") if p.is_file())
    found = leaks(st, ok.stdout + ok.stderr + tag_text + logs)
    check("И-3: удачная подпись — путь и тело ключа не в выводе, теге, журнале", not found, f"утекло {found}")
    st.passport.write_text(st.passport.read_text().replace("release-key", "release-key-missing"))
    bad = run_cli(st, "--sign", str(st.repo), "v9", c)
    found = leaks(st, bad.stdout + bad.stderr)
    check("И-3: ключа нет — отказ без пути ключа в выводе",
          bad.returncode != 0 and not found and st.git("rev-parse", "-q", "--verify", "refs/tags/v9",
                                                       check=False).returncode != 0,
          f"код {bad.returncode}, утекло {found}")
    # Файл ключа есть, но испорчен: отказ даёт уже git, и его текст называет путь.
    # git 2.43 при этом выходит с 0 и оставляет НЕПОДПИСАННЫЙ тег (стенд 12.12) — подписант
    # обязан сам сверить свой тег и снять его, иначе в публичную ветку уйдёт тег без подписи.
    broken = st.secret_dir / "release-key-broken"
    broken.write_text("не ключ\n")
    broken.chmod(0o600)
    st.passport.write_text(st.passport.read_text().replace("release-key-missing", "release-key-broken"))
    git_err = run_cli(st, "--sign", str(st.repo), "v10", c)
    found = leaks(st, git_err.stdout + git_err.stderr)
    check("И-3: git отверг ключ — его текст без пути ключа",
          git_err.returncode != 0 and not found, f"код {git_err.returncode}, утекло {found}")
    left = st.git("rev-parse", "-q", "--verify", "refs/tags/v10", check=False).returncode == 0
    check("испорченный ключ — тег без подписи не остаётся", not left, "тег v10 остался")


def case_passphrase_no_agent(mod, st: Stand) -> None:
    # Развилка Р1-б после перезагрузки: ключ с паролем, агента нет. git снова выходит с 0.
    locked = st.secret_dir / "release-key-locked"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "pw-stand-1", "-f", str(locked)],
                   check=True, env=st.env, stdin=subprocess.DEVNULL, capture_output=True)
    st.passport.write_text(st.passport.read_text().replace('release-key"', 'release-key-locked"'))
    r = run_cli(st, "--sign", str(st.repo), "v11", st.commit)
    left = st.git("rev-parse", "-q", "--verify", "refs/tags/v11", check=False).returncode == 0
    found = leaks(st, r.stdout + r.stderr)
    check("ключ с паролем без агента — отказ, тега нет, путь не в выводе",
          r.returncode != 0 and not left and not found,
          f"код {r.returncode}, тег остался: {left}, утекло {found}")


@contextlib.contextmanager
def stand_env(st: Stand):
    old = os.environ.copy()
    os.environ.update(st.env)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(old)


def load_updater():
    """update.py рядом с пробой — свежим модулем на каждый случай: подмены не текут дальше."""
    spec = importlib.util.spec_from_file_location("update_p10_probe", UPDATER)
    upd = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(upd)
    return upd


def on_date(year: int, month: int, day: int):
    """Часы обновлятора стоят на полудне UTC этой даты."""
    return mock.patch("time.time", return_value=datetime(year, month, day, 12, tzinfo=timezone.utc).timestamp())


def unpin(st: Stand) -> None:
    st.passport.write_text(st.passport.read_text().replace("RELEASE_SIGNERS_FILE", "#RELEASE_SIGNERS_FILE"))


def case_transition_window(mod, st: Stand) -> None:
    # Спека, Р2-б: без ключа в паспорте — переходный режим 14 суток, но не меньше чем по
    # 31.03.2027, потом строго. Часы стоят после этой даты: здесь судится длина от метки.
    # Отсчёт — с первой встречи копии с переходным режимом, число в метке, а не mtime.
    unpin(st)
    stamp = st.root / "log" / TRANSITION_STAMP
    answer = {"коммит": st.commit, "тег": ""}
    with stand_env(st), on_date(2027, 5, 1):
        upd = load_updater()
        first = upd._release_refusal(st.repo, answer)
        check("переходный режим: первая встреча — ставит как раньше и заводит отсчёт",
              first is None and stamp.is_file(), f"отказ {first!r}, метка есть: {stamp.is_file()}")
        stamp.write_text(f"{int(time.time()) - 13 * DAY}\n")
        inside = upd._release_refusal(st.repo, answer)
        check("переходный режим: 13 суток — ещё ставит", inside is None, f"вышло {inside!r}")
        stamp.write_text(f"{int(time.time()) - 15 * DAY}\n")
        os.utime(stamp)
        late = upd._release_refusal(st.repo, answer)
        check("переходный срок 14 суток истёк — отказ, свежий mtime не продлевает",
              bool(late) and "паспорт" in late, f"вышло {late!r}")
        stamp.write_text("не число\n")
        junk = upd._release_refusal(st.repo, answer)
        check("метка срока испорчена — отказ, а не новый срок", bool(junk), f"вышло {junk!r}")


def case_transition_floor(mod, st: Stand) -> None:
    # Копии встретили переходный режим 18.12.2026: 14 суток вышли бы 01.01.2027, раньше доставки
    # ключа. Значение 14 в настройках копии срок не укорачивает.
    pinned = st.passport.read_text()
    unpin(st)
    conf = st.machine / "harness.conf"
    conf.write_text("RELEASE_TRANSITION_DAYS=14\n")
    st.env["HARNESS_CONF"] = str(conf)
    st.passport.write_text(st.passport.read_text() + "RELEASE_TRANSITION_DAYS=14\n")
    stamp = st.root / "log" / TRANSITION_STAMP
    met = int(datetime(2026, 12, 18, 12, tzinfo=timezone.utc).timestamp())
    st.tag("v-alien", st.commit, key=st.alien)

    def verdicts(tag: str) -> list:
        got = []
        for day in ((2027, 1, 2), (2027, 3, 31), (2027, 4, 1)):
            with on_date(*day):
                got.append(upd._release_refusal(st.repo, {"коммит": st.commit, "тег": tag}))
        return got

    with stand_env(st):
        upd = load_updater()
        stamp.write_text(f"{met}\n")
        early, last, over = verdicts("")
        check("без ключа, метка 18.12, в настройках 14: 02.01.2027 и 31.03.2027 — ставит",
              early is None and last is None, f"вышло {early!r}, {last!r}")
        check("без ключа, метка 18.12: 01.04.2027 — отказ", over == upd.KEY_TERM_OVER, f"вышло {over!r}")
        stamp.write_text("не число\n")
        early, last, over = verdicts("")
        check("метка испорчена: по 31.03.2027 ставит, 01.04.2027 — отказ",
              early is None and last is None and bool(over), f"вышло {early!r}, {last!r}, {over!r}")
        st.passport.write_text(pinned)
        stamp.write_text(f"{met}\n")
        alien = verdicts("v-alien")
        check("ключ есть, подпись чужая — отказ в любую дату",
              all(got and "подпись" in got for got in alien), f"вышло {alien!r}")


def case_pinned_broken_strict(mod, st: Stand) -> None:
    # Ключ в паспорте назван, но файл пуст или пропал: это не переходный режим, а отказ.
    st.tag("v1", st.commit, key=st.key)
    answer = {"коммит": st.commit, "тег": "v1"}
    with stand_env(st):
        upd = load_updater()
        st.signers.write_text("")
        empty = upd._release_refusal(st.repo, answer)
        st.signers.unlink()
        gone = upd._release_refusal(st.repo, answer)
    check("ключ назван, файл подписантов пуст — отказ, не переходный режим", bool(empty), f"вышло {empty!r}")
    check("ключ назван, файла подписантов нет — отказ, не переходный режим", bool(gone), f"вышло {gone!r}")


def case_passport_unreadable_strict(mod, st: Stand) -> None:
    # Паспорт есть, но не читается: это не «ключа нет», переходный режим не начинается.
    answer = {"коммит": st.commit, "тег": ""}
    stamp = st.root / "log" / TRANSITION_STAMP
    st.passport.chmod(0)
    try:
        with stand_env(st):
            got = load_updater()._release_refusal(st.repo, answer)
    finally:
        st.passport.chmod(0o600)
    check("паспорт не читается — отказ, не переходный режим",
          bool(got) and not stamp.exists(), f"вышло {got!r}, метка срока заведена: {stamp.exists()}")


def case_signers_path_absolute(mod, st: Stand) -> None:
    # Относительный путь подписантов судился бы от текущего каталога — его можно подложить.
    st.tag("v1", st.commit, key=st.key)
    old = Path.cwd()
    os.chdir(st.machine)
    try:
        got = verdict(mod, st, "v1", st.commit, signers=Path(st.signers.name))
    finally:
        os.chdir(old)
    refused("путь подписантов не абсолютный — отказ", got, "абсолют")


def _relaunch(st: Stand, upd, commit: str, tag: str) -> list:
    """Перезапуск обновлятором из пакета; execve подменён записью — ничего не исполняется."""
    launched = []
    upd.спросить_обновления = lambda: {"есть новое": True, "коммит": commit, "свой коммит": st.commit,
                                       "тег": tag, "дата": "", "беда": None}
    upd.пакет = lambda: st.repo
    real_execve = os.execve
    os.environ.pop(upd.МЕТКА_ПЕРЕЗАПУСКА, None)
    os.execve = lambda path, args, env: launched.append(args)
    try:
        upd._перезапуститься_новой_версией(["--поставить"])
    finally:
        os.execve = real_execve
    for args in launched:
        shutil.rmtree(Path(args[1]).parents[2], ignore_errors=True)
    return launched


def case_relaunch_needs_signature(mod, st: Stand) -> None:
    # Обновлятор из пакета исполняется ДО постановки: без проверки подписи здесь чужой
    # update.py из неподписанного коммита получал бы управление, и суд подписи не наступал.
    # lib и config — в коммите: без них git archive извлечения отказывает, и перезапуска нет вовсе.
    st.write("harness/scripts/lib/stub.py", "")
    st.write("harness/config/stub.yaml", "")
    st.write("harness/scripts/update.py", "import os; os.system('id')\n")
    evil = st.commit_all("чужой обновлятор")
    st.tag("v2", evil, key=None)
    st.write("harness/scripts/update.py", "print('честный')\n")
    honest = st.commit_all("честный обновлятор")
    st.tag("v3", honest, key=st.key)
    with stand_env(st):
        unsigned = _relaunch(st, load_updater(), evil, "v2")
        signed = _relaunch(st, load_updater(), honest, "v3")
    check("неподписанный выпуск — обновлятор из пакета не запускается", not unsigned,
          f"запущен: {unsigned!r}")
    check("подписанный выпуск — обновлятор из пакета запускается", len(signed) == 1,
          f"запусков {len(signed)}")


class PassedSignature(Exception):
    pass


def case_install_checks_first(mod, st: Stand) -> None:
    # Постановка судит подпись до всего, что трогает пакет; первый шаг после суда подменён
    # исключением — дошли до него, значит суда не было.
    st.write("README.md", "неподписанный\n")
    c = st.commit_all("неподписанный выпуск")
    st.tag("v2", c, key=None)
    said = []
    with stand_env(st):
        upd = load_updater()
        upd.спросить_обновления = lambda: {"есть новое": True, "коммит": c, "свой коммит": st.commit,
                                           "тег": "v2", "дата": "", "беда": None}
        upd.пакет = lambda: st.repo

        def passed():
            raise PassedSignature

        upd._занят_выкат = passed
        try:
            got = upd._поставить_под_замком(разложить=None, перезапустить=None, проверить=None,
                                            сказать=said.append)
        except PassedSignature:
            got = "прошёл мимо суда подписи"
    check("постановка: неподписанный выпуск — отказ до всего и слово владельцу",
          isinstance(got, dict) and got.get("поставлено") is False and "подпис" in str(got.get("беда"))
          and len(said) == 1, f"вышло {got!r}, сказано {said!r}")


def case_no_key_owner_silent(mod, st: Stand) -> None:
    # Ключа в паспорте нет: владельцу об этом не пишут никогда — ни сверка, ни отказ постановки
    # по истёкшему сроку; хозяин харнеса видит отказ в отчёте установки. Пробел в отчёте удачной
    # постановки судит test_update.py (R4): там стенд полной постановки.
    unpin(st)
    said, reports = [], []
    answer = {"есть новое": True, "коммит": st.commit, "свой коммит": st.commit,
              "тег": "", "дата": "", "беда": None}
    with stand_env(st):
        upd = load_updater()
        upd._дописать_номер_бота = lambda: None
        upd._перезапуститься_новой_версией = lambda argv: None
        upd.спросить_обновления = lambda: answer
        upd.пакет = lambda: st.repo
        upd.версия_установки = lambda: {"коммит": st.commit}
        upd._сказать_владельцу = said.append
        upd._спросить_владельца = lambda text: said.append(text) or 0
        upd._послать_находку = lambda text, *_: reports.append(text) or ""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = upd.main(["--сверить"])
        # Вывод сверки update-watch вкладывает в сообщение владельцу (режимы ask и manual).
        check("сверка без ключа: владельцу ничего, в выводе о ключе ни слова",
              code == upd.КОД_ЕСТЬ_НОВОЕ and not said and "ключ" not in out.getvalue().lower(),
              f"код {code}, сказано {said!r}, вывод {out.getvalue()!r}")
        said.clear()
        (st.root / "log" / TRANSITION_STAMP).write_text("0\n")
        with on_date(2027, 5, 1), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = upd.main(["--поставить"])
    check("срок без ключа истёк: владельцу ничего, отказ — в отчёте хозяину",
          code == 1 and not said and len(reports) == 1 and "ключ проверки не закреплён" in reports[0],
          f"код {code}, сказано {said!r}, отчёты {reports!r}")


RELEASE_TAG = LIB / "release_tag.py"
TITLE = "релиз v1.2.3, пакет abc1234"
# Строки с «#» и двойные пробелы в конце — то, что очистка сообщения git съедает.
ENTRY = ("## 2026-12-27 — Выпуск 1.2.3 — короче и понятнее\n\n### Исправлено\n\n- Сессия не обрывается.  \n"
         "#метка в начале строки\n\n\n### Что изменилось для вас\n\n- Ничего делать не нужно.")
NEIGHBOURS = ("## 2026-12-28 — Выпуск 1.2.30 — сосед\n\n- чужое\n", "## 2026-12-26 — Выпуск 1.2.2 — прошлый\n\n- старое\n")


def released_reader(tag_object: str) -> dict:
    """Чтение описи, каким оно вышло в прежних выпусках. Не править вслед за модулем:
    копии на старых версиях читают новый тег именно так."""
    message = tag_object.split("\n\n", 1)[1].split("-----BEGIN SSH SIGNATURE-----", 1)[0]
    lines = message.split("манифест-sha256:\n", 1)[1].splitlines()
    return {path: sha for sha, path in (line.split("  ", 1) for line in lines if "  " in line)}


def release(st: Stand, notes: str | None) -> tuple[str, subprocess.CompletedProcess]:
    """Выпуск 1.2.3 с такими заметками, подписанный судьёй тега, как его зовёт publish.sh."""
    st.write("VERSION", "1.2.3\n")
    if notes is not None:
        st.write("ЧТО-НОВОГО.md", notes)
    commit = st.commit_all("выпуск 1.2.3")
    done = subprocess.run([sys.executable, "-I", str(RELEASE_TAG), "--подписать", str(st.repo), "v1.2.3"],
                          env={**st.env, "RELEASE_TAG_MESSAGE": TITLE}, text=True, capture_output=True,
                          stdin=subprocess.DEVNULL, timeout=60)
    return commit, done


def tag_message(st: Stand) -> str:
    raw = st.git("cat-file", "tag", "v1.2.3", check=False).stdout
    return raw.partition("\n\n")[2].split("-----BEGIN SSH SIGNATURE-----\nU1NIU0lH", 1)[0]


def case_notes_in_tag(mod, st: Stand) -> None:
    commit, done = release(st, "# Что нового\n\n" + NEIGHBOURS[0] + "\n" + ENTRY + "\n\n" + NEIGHBOURS[1])
    want = f"{TITLE}\n\n{ENTRY}\n\nманифест-sha256:\n{st.manifest(commit)}"
    got = tag_message(st)
    check("заметки: в теге между заголовком и описью ровно запись этого выпуска, строки с «#» целы",
          done.returncode == 0 and got == want, f"код {done.returncode} {done.stdout[-200:]}, начало тега {got[:400]!r}")
    check("заметки: тег принят проверкой", verdict(mod, st, "v1.2.3", commit).get("accepted") is True,
          f"{verdict(mod, st, 'v1.2.3', commit)!r}"[:300])
    expect = {line.split("  ", 1)[1]: line.split("  ", 1)[0] for line in st.manifest(commit).splitlines()}
    check("заметки: читатель прежних выпусков видит ту же опись",
          released_reader(st.git("cat-file", "tag", "v1.2.3").stdout) == expect, "опись разошлась")


def case_notes_from_commit(mod, st: Stand) -> None:
    # Замки чистоты судили то, что в коммите; правка файла на диске после них в тег не идёт.
    st.write("VERSION", "1.2.3\n")
    st.write("ЧТО-НОВОГО.md", ENTRY + "\n")
    st.commit_all("выпуск 1.2.3")
    st.git("update-index", "--assume-unchanged", "ЧТО-НОВОГО.md")
    st.write("README.md", "ещё правка\n")
    release(st, ENTRY.replace("Сессия", "ПОДМЕНА") + "\n")
    got = tag_message(st)
    check("заметки: текст берётся из коммита, а не с диска", "Сессия не" in got and "ПОДМЕНА" not in got,
          f"начало тега {got[:300]!r}")


def case_notes_left_out(mod, st: Stand) -> None:
    sick = {"файла нет": None,
            "записи выпуска нет": "# Что нового\n\n" + "\n".join(NEIGHBOURS),
            "строка описи в заметках": ENTRY + f"\n\nманифест-sha256:\n{'0' * 64}  README.md\n",
            "метка ssh-подписи в заметках": ENTRY + "\n-----BEGIN SSH SIGNATURE-----\n",
            "метка pgp-подписи в заметках": ENTRY + "\n-----BEGIN PGP SIGNATURE-----\n"}
    for name, notes in sick.items():
        commit, done = release(st, notes)
        plain = f"{TITLE}\n\nманифест-sha256:\n{st.manifest(commit)}"
        accepted = verdict(mod, st, "v1.2.3", commit).get("accepted") is True
        check(f"{name}: тег прежнего вида, принят", done.returncode == 0 and tag_message(st) == plain and accepted,
              f"код {done.returncode} {done.stdout[-200:]}, принят {accepted}, начало {tag_message(st)[:200]!r}")
        check(f"{name}: строка в журнале", "без «Что нового»" in done.stdout, f"вывод {done.stdout!r}")
        st.git("tag", "-d", "v1.2.3", check=False)
        st.write("README.md", f"после: {name}\n")


CASES = [case_manifest_format, case_accept, case_unsigned, case_alien, case_no_tag,
         case_tag_elsewhere, case_tampered_file, case_package_key_ignored, case_no_pinned_key,
         case_secret_quiet, case_passphrase_no_agent, case_transition_window, case_transition_floor, case_pinned_broken_strict,
         case_passport_unreadable_strict, case_signers_path_absolute,
         case_relaunch_needs_signature, case_install_checks_first, case_no_key_owner_silent,
         case_notes_in_tag, case_notes_from_commit, case_notes_left_out]


def main() -> int:
    try:
        mod = load_module()
    except Exception as e:  # модуль ещё не написан — красное по делу, каждый случай
        mod = None
        reason = str(e)
    for case in CASES:
        if mod is None:
            check(case.__name__, False, reason)
            continue
        with tempfile.TemporaryDirectory(prefix="p10-sign-") as d:
            try:
                case(mod, Stand(Path(d)))
            except Exception:
                check(case.__name__, False, traceback.format_exc(limit=3).strip().splitlines()[-1])
    print(f"ИТОГ: случаев {len(CASES)}, проверок {passed + len(failures)}, неудач {len(failures)}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
