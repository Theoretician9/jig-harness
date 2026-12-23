#!/usr/bin/env python3
"""test_runner_update_button.py — обновление runner кнопкой владельца, root-ключ у службы панели (S-01).

Спека: спека-обновление-runner.md в каталоге задачи выноса прогонов на второй сервер (п. в, д).
Случаи (больной первый):
  (1) тревога «вход устарел» (remote-run.alarm_stale) не даёт «ssh root@», а просит кнопку
      «обновление-runner» на sha якоря master через дверь RUNNER_ENTRY_ASK;
  (2) ask-consent знает вид «обновление-runner», предмет считает код (sha якоря), --предмет отвергает;
  (3) исполнитель scripts/runner-update.py tick(): без «Да», с «Да» на другой sha, на другой вид,
      от чужого — ssh не зовётся; с «Да» на текущий sha — ровно один ssh с ключом из каталога
      панели и ровно tar `git archive <коммит> harness/runner harness/config/runner.yaml` на stdin;
      повторный tick тем же «Да» ssh не зовёт (погашено); после трёх сбоев на одно «Да» — «сбой-потолок»
      без ssh, новое «Да» на тот же коммит снова даёт попытку; «Да» на коммит X, master ушёл на X+1 —
      ssh везёт ровно `git archive X`; «Да» на коммит не из master — исход «отказ» без ssh, причина в журнале;
  (4) ключ — только в каталоге панели: ни /home, ни migration_ed25519 в коде и доводах;
  (5) scripts/runner-update-key.sh шлёт ровно ту открытую часть, чей отпечаток судила кнопка «ключ-runner»:
      подмена файла после суда не уезжает на runner, переменная окружения путь не подменяет.

Стенд — свой временный каталог: git-репозиторий с master из копий harness/runner/* и runner.yaml
этого дерева, подставной ssh в PATH (пишет доводы и stdin в файлы, сети нет), журналы кнопок
стенда и носитель owner_word стенда аргументом. Отсутствующий исполнитель — путь ПЛОХО, не падение.

Двери мутаций: HARNESS_REMOTE_RUN, HARNESS_ASK_CONSENT, HARNESS_RUNNER_UPDATE, HARNESS_RUNNER_UPDATE_KEY —
пути файлов под пробой.

    python3 scripts/test_runner_update_button.py
Код возврата: 0 — все случаи ок, 1 — есть ПЛОХО.
"""
from __future__ import annotations

import argparse
import datetime as dt
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
TREE = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS / "lib"))
import events  # noqa: E402
import owner_word  # noqa: E402
from selftest_cases import Cases  # noqa: E402
from stand import git_with  # noqa: E402

KIND = "обновление-runner"
OWNER = "777"
STRANGER = "555"
HOST = "stand.example"
KEY_DIR_LIVE = Path("/var/lib/harness/panel-state/runner-update")
ARCHIVE_PATHS = ("harness/runner", "harness/config/runner.yaml")
GIT_ID = {"GIT_AUTHOR_NAME": "proba", "GIT_AUTHOR_EMAIL": "proba@localhost",
          "GIT_COMMITTER_NAME": "proba", "GIT_COMMITTER_EMAIL": "proba@localhost"}

# Подставной ssh: доводы — строкой JSON в ssh-calls.jsonl, stdin — в ssh-stdin-<n>.bin; метка ssh-fails — код 255.
FAKE_SSH = r'''#!/usr/bin/env python3
import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
calls = os.path.join(here, "ssh-calls.jsonl")
n = sum(1 for _ in open(calls, encoding="utf-8")) if os.path.exists(calls) else 0
with open(os.path.join(here, f"ssh-stdin-{n}.bin"), "wb") as fh:
    fh.write(sys.stdin.buffer.read())
with open(calls, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\n")
if os.path.exists(os.path.join(here, "ssh-fails")):
    sys.exit(255)
print("SELFTEST runner-setup: установлено")
'''
# Подставной проситель кнопки (дверь RUNNER_ENTRY_ASK): доводы — в ask-calls.jsonl рядом с собой.
FAKE_ASK = r'''#!/usr/bin/env python3
import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(here, "ask-calls.jsonl"), "a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\n")
print("[согласие кнопкой] запрос записан; диспетчер пришлёт владельцу кнопки")
'''


def load(name: str, door: str, default: Path):
    """Модуль по пути файла (имена с дефисом import не берёт); нет файла или упал импорт — (None, причина)."""
    path = Path(os.environ.get(door) or default)
    if not path.is_file():
        return None, f"нет файла {path}"
    try:
        loader = importlib.machinery.SourceFileLoader(name, str(path))
        module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
        loader.exec_module(module)
    except Exception as error:  # noqa: BLE001 — любой отказ импорта — путь ПЛОХО, а не падение пробы
        return None, f"импорт {path}: {type(error).__name__}: {error}"
    return module, ""


git = git_with(env=GIT_ID, text=False, strip=False)


def make_repo(root: Path) -> Path:
    """master стенда: копии harness/runner/* и runner.yaml этого дерева, один коммит."""
    repo = root / "project"
    (repo / "harness" / "runner").mkdir(parents=True)
    (repo / "harness" / "config").mkdir(parents=True)
    for f in (TREE / "harness" / "runner").iterdir():
        if f.is_file() and not f.is_symlink():
            shutil.copy2(f, repo / "harness" / "runner" / f.name)
    shutil.copy2(TREE / "harness" / "config" / "runner.yaml", repo / "harness" / "config" / "runner.yaml")
    git(repo, "init", "-q", "-b", "master")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "стенд")
    return repo


def now_iso(shift_s: int = 0) -> str:
    return (dt.datetime.now().astimezone() + dt.timedelta(seconds=shift_s)).isoformat(timespec="seconds")


def envelope(event: str, data: dict, ts: str) -> str:
    return json.dumps({"v": 1, "ts": ts, "event": event, "data": data}, ensure_ascii=False)


def press(log: Path, kind: str, subject: str, who: str, nonce: str, yes_shift_s: int = -30) -> None:
    """Просьба ask-consent и нажатие «Да» — конверты того же вида, что пишут ask-consent и диспетчер."""
    log.mkdir(parents=True, exist_ok=True)
    with open(log / "consent-requests.jsonl", "a", encoding="utf-8") as fh:
        fh.write(envelope("consent.request", {"nonce": nonce, "вид": kind, "цель": subject, "почему": ""},
                          now_iso(yes_shift_s - 30)) + "\n")
    with open(log / "consent-buttons.jsonl", "a", encoding="utf-8") as fh:
        fh.write(envelope("consent.yes", {"nonce": nonce, "вид": kind, "цель": subject, "from_id": who},
                          now_iso(yes_shift_s)) + "\n")


def carrier(log: Path, root: Path):
    log.mkdir(parents=True, exist_ok=True)
    # Судья читает журнал входящих (отзыв словом): без файла он «не прочитан» и дверь закрыта.
    (log / owner_word.ЖУРНАЛ_ВХОДЯЩИХ).touch()
    return owner_word.Носитель(папка=log, uid=None, паспорт={"TG_OWNER_ID": OWNER, "TG_CHAT_ID": OWNER},
                               граница=root, окно_мин=1440, срок_кнопки_мин=None, ручки={})


def ssh_calls(bin_dir: Path) -> list[list[str]]:
    path = bin_dir / "ssh-calls.jsonl"
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x] if path.exists() else []


def value(argv: list[str], flag: str) -> str:
    return argv[argv.index(flag) + 1] if flag in argv[:-1] else ""


def case_alarm(check, rr, rr_why: str, root: Path, repo: Path, anchor: str, commit: str) -> None:
    """(1) тревога «вход устарел»: кнопка вместо root-команды."""
    if rr is None:
        for name in ("(1) текст тревоги без «ssh root@»", "(1) текст тревоги называет кнопку",
                     "(1) ровно одна просьба кнопки «обновление-runner» на sha якоря"):
            check(name, "есть remote-run", rr_why)
        return
    ask_dir = root / "ask"
    ask_dir.mkdir()
    (ask_dir / "ask.py").write_text(FAKE_ASK, encoding="utf-8")
    os.environ["RUNNER_ENTRY_ASK"] = str(ask_dir / "ask.py")
    alerts: list[tuple] = []
    rr.alert = lambda *args: alerts.append(args)
    door = rr.Door(address=f"runner@{HOST}", key="/nonexistent", known_hosts="", project=repo,
                   package=repo, state_dir=root / "state", values={})
    try:
        rr.alarm_stale(door, rr.StaleEntry(f"вход устарел: sha_якоря {'0' * 12} ≠ master {anchor[:12]}"), anchor)
        error = ""
    except Exception as e:  # noqa: BLE001
        error = f"{type(e).__name__}: {e}"
    finally:
        os.environ.pop("RUNNER_ENTRY_ASK", None)
    text = value(list(alerts[0]), "--text") if alerts else ""
    check("(1) тревога заведена без исключения", ("", 1), (error, len(alerts)))
    check("(1) текст тревоги без «ssh root@»", False, "ssh root@" in text)
    check("(1) текст тревоги называет кнопку «обновление-runner», якорь и коммит", (True, True, True),
          (KIND in text, anchor[:12] in text, commit[:12] in text))
    path = ask_dir / "ask-calls.jsonl"
    asks = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x] if path.exists() else []
    check("(1) ровно одна просьба кнопки «обновление-runner» на коммит master, репо — проект",
          [(KIND, commit, str(repo))],
          [(value(a, "--вид"), value(a, "--предмет-двери"), value(a, "--репо")) for a in asks])


def case_ask(check, commit: str, repo: Path) -> None:
    """(2) ask-consent: вид есть, предмет считает код, --предмет от сессии — отказ."""
    ask, why = load("ask_consent", "HARNESS_ASK_CONSENT", SCRIPTS / "ask-consent.py")
    if ask is None:
        check("(2) ask-consent загружен", "", why)
        return
    check("(2) вид «обновление-runner» в ВИДЫ_СОГЛАСИЯ и в БЕЗ_ПРЕДМЕТА", (True, True),
          (KIND in ask.owner_word.ВИДЫ_СОГЛАСИЯ, KIND in getattr(ask, "БЕЗ_ПРЕДМЕТА", ())))
    try:
        subject = ask.ПРЕДМЕТЫ[KIND]("", str(repo), None)[0]
    except Exception as e:  # noqa: BLE001
        subject = f"{type(e).__name__}: {e}"
    check("(2) предмет считает код: полный sha коммита master проекта", commit, subject)
    def parse(subject: str | None) -> str:
        args = argparse.Namespace(цель=None, вид=KIND, предмет=subject, база=None, предмет_двери=None)
        try:
            return repr(ask.вид_и_предмет(args))
        except ask.Отказ as refusal:
            return f"отказ: {refusal}"
    # Отказ на неизвестный вид выглядел бы так же: судим пару — без --предмет вид принят, с ним — отказ.
    check("(2) вид без --предмет принят, с --предмет от сессии — отказ «предмет считает код»",
          (repr((KIND, "")), True), (parse(None), "предмет считает код" in parse("f" * 64)))


def outcomes(log: Path) -> list[str]:
    """Исходы строк журнала глазами lib/events.py; непринятая строка — «битая»."""
    found = []
    for line in (log / "runner-update.jsonl").read_text(encoding="utf-8").splitlines():
        try:
            found.append(events.adapt_row("runner-update", {}, json.loads(line)).outcome)
        except (ValueError, KeyError):
            found.append("битая")
    return found


def case_executor(check, root: Path, repo: Path, anchor: str, commit: str) -> None:
    """(3, 4) исполнитель обновления: суд кнопки, ключ панели, ровно tar на stdin, погашение."""
    mod, why = load("runner_update", "HARNESS_RUNNER_UPDATE", SCRIPTS / "runner-update.py")
    names = ("(3а) нет «Да» — ssh не звался", "(3б) «Да» на sha не из master — отказ, ssh не звался",
             "(3в) «Да» на другой вид — ssh не звался", "(3г) «Да» не от владельца — ssh не звался",
             "(3д) «Да» на текущий sha — один ssh, исход «обновлено»",
             "(3д) ключ и known_hosts — из каталога панели, адрес root@<хост runner>",
             "(3д) stdin ssh — ровно git archive <коммит> harness/runner harness/config/runner.yaml",
             "(3д) журнал runner-update.jsonl записан", "(3е) повторный tick тем же «Да» — ssh не звался",
             "(3ж) ssh упал — исход «сбой»",
             "(3з) три сбоя на одно «Да» — четвёртый тик «сбой-потолок» без ssh",
             "(3з) новое «Да» на тот же коммит после потолка — снова один ssh",
             "(4) каталог ключа — PANEL_STATE_DIR паспорта, без ключа panel-state/runner-update от STATE_DIR",
             "(4) код исполнителя не знает /home и migration_ed25519",
             "(3и) «Да» на X, master = X+1 — один ssh, исход «обновлено»",
             "(3и) stdin ssh — ровно git archive X, не master",
             "(3к) «Да» на коммит не из master — исход «отказ», ssh не звался",
             "(3к) отказ записан в журнал с целью и причиной, повторный тик ssh не зовёт")
    if mod is None or not hasattr(mod, "tick"):
        for name in names:
            check(name, "исполнитель с tick()", why or "нет функции tick")
        return
    bin_dir = root / "bin"
    bin_dir.mkdir()
    (bin_dir / "ssh").write_text(FAKE_SSH, encoding="utf-8")
    (bin_dir / "ssh").chmod(0o755)
    os.environ["PATH"] = f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}"
    key_dir = root / "panel-state" / "runner-update"
    key_dir.mkdir(parents=True)
    (key_dir / "id_ed25519").write_text("стенд: не ключ\n", encoding="utf-8")
    (key_dir / "known_hosts").write_text(f"{HOST} ssh-ed25519 AAAAstand\n", encoding="utf-8")
    values = {"REMOTE_RUNNER": f"runner@{HOST}"}

    def tick(log: Path) -> str:
        try:
            return str(mod.tick(repo, key_dir, values, carrier(log, root)).get("исход"))
        except Exception as e:  # noqa: BLE001
            return f"{type(e).__name__}: {e}"

    def calls_after(log: Path) -> tuple:
        before = len(ssh_calls(bin_dir))
        outcome = tick(log)
        return outcome, len(ssh_calls(bin_dir)) - before

    check(names[0], ("нет-кнопки", 0), calls_after(root / "log-a"))
    press(root / "log-b", KIND, "e" * 64, OWNER, "b" * 22)
    check(names[1], ("отказ", 0), calls_after(root / "log-b"))
    press(root / "log-c", "выкат", commit, OWNER, "c" * 22)
    check(names[2], ("нет-кнопки", 0), calls_after(root / "log-c"))
    press(root / "log-d", KIND, commit, STRANGER, "d" * 22)
    check(names[3], ("нет-кнопки", 0), calls_after(root / "log-d"))

    log = root / "log-e"
    press(log, KIND, commit, OWNER, "e" * 22)
    n0 = len(ssh_calls(bin_dir))
    check(names[4], ("обновлено", 1), calls_after(log))
    calls = ssh_calls(bin_dir)
    argv = calls[n0] if len(calls) > n0 else []
    check(names[5], (str(key_dir / "id_ed25519"), True, True, True),
          (value(argv, "-i"), f"UserKnownHostsFile={key_dir / 'known_hosts'}" in argv,
           "StrictHostKeyChecking=yes" in argv, f"root@{HOST}" in argv))
    sent = bin_dir / f"ssh-stdin-{n0}.bin"
    want = git(repo, "archive", commit, *ARCHIVE_PATHS)
    check(names[6], True, sent.exists() and sent.read_bytes() == want)
    check(names[7], True, (log / "runner-update.jsonl").is_file()
          and anchor in (log / "runner-update.jsonl").read_text(encoding="utf-8"))
    check("(3д) строки журнала читает общая читалка событий: исход ok", ["ok", "ok"], outcomes(log))
    check(names[8], 0, calls_after(log)[1])

    log = root / "log-f"
    press(log, KIND, commit, OWNER, "f" * 22)
    (bin_dir / "ssh-fails").touch()
    check(names[9], ("сбой", 1), calls_after(log))
    check("(3ж) сбой в журнале — исход error", ["ok", "error"], outcomes(log))
    # Пауза между повторами снята: судится только потолок попыток на одно «Да».
    mod.RETRY_AFTER_FAILURE_SEC = 0
    tries = [calls_after(log) for _ in range(3)]
    check(names[10], [("сбой", 1), ("сбой", 1), ("сбой-потолок", 0)], tries)
    time.sleep(1.1)  # ts журналов — до секунды: новое «Да» строго позже последнего сбоя
    press(log, KIND, commit, OWNER, "g" * 22, yes_shift_s=0)
    check(names[11], ("сбой", 1), calls_after(log))
    (bin_dir / "ssh-fails").unlink()

    # Каталог — от паспорта: без PANEL_STATE_DIR место выводится из STATE_DIR нашей машины.
    named = getattr(mod, "key_dir", None)
    check(names[12], (KEY_DIR_LIVE, Path("/стенд/панель/runner-update")),
          (named({"STATE_DIR": "/var/lib/harness"}, "/etc/harness"),
           named({"PANEL_STATE_DIR": "/стенд/панель", "STATE_DIR": "/var/lib/harness"}, "/etc/harness"))
          if named else None)
    source = Path(mod.__file__).read_text(encoding="utf-8")
    check(names[13], (False, False, False), ("/home" in source, "migration_ed25519" in source,
                                             any("/home" in a or ".ssh/" in a for a in argv)))
    case_pressed_commit(check, root, repo, commit, names[14:], calls_after, bin_dir)


def case_pressed_commit(check, root: Path, repo: Path, pressed: str, names: tuple, calls_after,
                        bin_dir: Path) -> None:
    """(3и, 3к) тик везёт коммит, на который нажато «Да», а не вершину master; не из master — отказ."""
    log = root / "log-h"
    press(log, KIND, pressed, OWNER, "h" * 22)
    # master уходит вперёд с другим грузом: архив X и архив master различимы.
    yaml_path = repo / "harness" / "config" / "runner.yaml"
    yaml_path.write_text(yaml_path.read_text(encoding="utf-8") + "# master ушёл вперёд\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am", "master +1")
    n0 = len(ssh_calls(bin_dir))
    check(names[0], ("обновлено", 1), calls_after(log))
    sent = bin_dir / f"ssh-stdin-{n0}.bin"
    want = git(repo, "archive", pressed, *ARCHIVE_PATHS)
    check(names[1], True, sent.exists() and sent.read_bytes() == want)

    tree = git(repo, "rev-parse", "master^{tree}").decode().strip()
    side = git(repo, "commit-tree", tree, "-p", pressed, "-m", "ветка мимо master").decode().strip()
    log = root / "log-i"
    press(log, KIND, side, OWNER, "i" * 22)
    check(names[2], ("отказ", 0), calls_after(log))
    journal = log / "runner-update.jsonl"
    rows = [json.loads(x) for x in journal.read_text(encoding="utf-8").splitlines() if x] \
        if journal.is_file() else []
    refused = [r["data"] for r in rows if r.get("data", {}).get("состояние") == "отказ"]
    check(names[3], (1, side, True, 0),
          (len(refused), refused[0].get("цель") if refused else "", bool(refused and refused[0].get("причина")),
           calls_after(log)[1]))


# Подставной суд кнопки для runner-update-key.sh: пишет судимый отпечаток и ПОСЛЕ суда подменяет
# открытую часть (гонка с владельцем каталога панели) — уехать на runner должна судимая.
FAKE_JUDGE = r'''#!/usr/bin/env python3
import os, shutil, sys
here = os.path.dirname(os.path.abspath(__file__))
open(os.path.join(here, "judged.txt"), "w", encoding="utf-8").write(sys.argv[2])
shutil.copyfile(os.environ["PROBA_SWAP_FROM"], os.environ["PROBA_SWAP_TO"])
'''
FAKE_CONFIG = r'''import json, os
def корень_двери(path):
    return "/nonexistent"
def из_файла(path):
    return json.loads(os.environ["PROBA_PASSPORT"]) if path.endswith("install.conf") else {}
'''


def fingerprint(pub: Path) -> str:
    return subprocess.run(["ssh-keygen", "-lf", str(pub)], capture_output=True, text=True).stdout.split()[1]


def case_key_script(check, root: Path, repo: Path) -> None:
    """(5) runner-update-key.sh: отпечаток и отправка — по одной копии открытой части."""
    names = ("(5) runner-update-key.sh: код 0 и ровно один ssh",
             "(5) на runner уехала открытая часть, чей отпечаток судила кнопка, не подменённая и не из окружения")
    script = Path(os.environ.get("HARNESS_RUNNER_UPDATE_KEY") or SCRIPTS / "runner-update-key.sh")
    if not script.is_file():
        for name in names:
            check(name, "есть runner-update-key.sh", f"нет файла {script}")
        return
    stand = root / "key-stand"
    (stand / "scripts" / "lib").mkdir(parents=True)
    shutil.copy2(script, stand / "scripts" / "runner-update-key.sh")
    (stand / "scripts" / "runner-update.py").write_text(FAKE_JUDGE, encoding="utf-8")
    (stand / "scripts" / "lib" / "config.py").write_text(FAKE_CONFIG, encoding="utf-8")
    bin_dir = stand / "bin"
    bin_dir.mkdir()
    (bin_dir / "ssh").write_text(FAKE_SSH, encoding="utf-8")
    (bin_dir / "ssh").chmod(0o755)
    keys = {}
    for name in ("judged", "swapped", "env"):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", name, "-f", str(stand / name)],
                       check=True, capture_output=True)
        keys[name] = (stand / f"{name}.pub").read_bytes()
    pub = stand / "panel.pub"
    pub.write_bytes(keys["judged"])
    known = stand / "known_hosts"
    known.write_text(f"{HOST} ssh-ed25519 AAAAstand\n", encoding="utf-8")
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
           "RUNNER_UPDATE_PUB": str(stand / "env.pub"),
           "PROBA_SWAP_FROM": str(stand / "swapped.pub"), "PROBA_SWAP_TO": str(pub),
           "PROBA_PASSPORT": json.dumps({"REMOTE_RUNNER": f"root@{HOST}", "RUNNER_KNOWN_HOSTS": str(known),
                                         "PROJECT_DIR": str(repo)})}
    done = subprocess.run(["bash", str(stand / "scripts" / "runner-update-key.sh"), "--старый-ключ",
                           str(stand / "judged"), "--открытая-часть", str(pub)],
                          env=env, capture_output=True, text=True, timeout=120)
    check(names[0], (0, 1), (done.returncode, len(ssh_calls(bin_dir))))
    sent = bin_dir / "ssh-stdin-0.bin"
    got = b""
    if sent.exists():
        with tarfile.open(fileobj=io.BytesIO(sent.read_bytes())) as tar:
            member = tar.extractfile("update-key.pub") if "update-key.pub" in tar.getnames() else None
            got = member.read() if member else b""
    judged = (stand / "scripts" / "judged.txt").read_text(encoding="utf-8") \
        if (stand / "scripts" / "judged.txt").exists() else ""
    check(names[1], (keys["judged"], fingerprint(stand / "judged.pub")), (got, judged))


def main() -> int:
    cases = Cases()
    root = Path(tempfile.mkdtemp(prefix="proba-runner-update-"))
    saved_path = os.environ.get("PATH", "")
    try:
        repo = make_repo(root)
        commit = git(repo, "rev-parse", "master").decode().strip()
        rr, rr_why = load("remote_run", "HARNESS_REMOTE_RUN", SCRIPTS / "remote-run.py")
        anchor = rr.master_entry(repo).anchor_sha if rr is not None else "?"
        case_alarm(cases.check, rr, rr_why, root, repo, anchor, commit)
        case_ask(cases.check, commit, repo)
        case_executor(cases.check, root, repo, anchor, commit)
        case_key_script(cases.check, root, repo)
    finally:
        os.environ["PATH"] = saved_path
        shutil.rmtree(root, ignore_errors=True)
    print(f"test_runner_update_button: {'зелёный' if cases.ok else 'КРАСНЫЙ'} ({cases.paths} случаев, "
          f"ПЛОХО {cases.failures})")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
