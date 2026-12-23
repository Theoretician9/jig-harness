#!/usr/bin/env -S python3 -I
"""runner-update.py — обновление входа runner (второй сервер) по кнопке владельца; ключ у службы панели.

Зачем. Root-ключ runner не должен лежать у агента: вход обновляет служба панели (User=harness-panel),
а владелец нажимает кнопку «обновление-runner» на коммит master (спека-обновление-runner.md, S-01).
Нить службы раз в минуту зовёт run_once(). Едет коммит, на который нажато «Да», а не вершина master:
master уходит вперёд за минуты, и «Да» на вершину почти никогда не совпало бы с ней к тику.
Суд кнопки (owner_word.судить_кнопкой) закрыт на все нажатые коммиты — выход без ssh; открыт на
коммит-предок master — ровно один ssh с ключом из каталога службы и tar `git archive <этот коммит>
harness/runner harness/config/runner.yaml` на stdin; открыт на коммит не из master — «отказ» с причиной
в журнале, без ssh. Исполняет кнопку один раз: запись «обновлено» в runner-update.jsonl гасит «Да»
(owner_word._погашено_обновлением), «Да», нажатое раньше последнего обновления, не откатывает runner назад.
Сбой не гасит, но на одно «Да» — не больше MAX_ATTEMPTS попыток: дальше «сбой-потолок» до нового «Да».

Ключ ищется только в key_dir() (PANEL_STATE_DIR паспорта); служба сама создаёт его при отсутствии, открытая часть ложится рядом
(runner-update.pub) — её на runner ставит scripts/runner-update-key.sh по кнопке «ключ-runner».

    python3 scripts/runner-update.py            # один тик (как нить службы)
    python3 scripts/runner-update.py --ключ-открыт SHA256:…   # суд кнопки «ключ-runner» для runner-update-key.sh
Код возврата: 0 — тик отработал (исход в выводе), 1 — тик упал.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import importlib.machinery
import importlib.util
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import config  # noqa: E402
import owner_word  # noqa: E402

KIND = "обновление-runner"
KEY_KIND = "ключ-runner"
KEY_SUBDIR = "runner-update"
ARCHIVE_PATHS = ("harness/runner", "harness/config/runner.yaml")
SSH_TIMEOUT_SEC = 300
TAIL_BYTES = 2048
# Упавшее обновление той же кнопки повторяется не чаще: иначе нить била бы в недоступный runner раз в минуту.
RETRY_AFTER_FAILURE_SEC = 600
# Runner, который падает трижды подряд, сам не поднимется: дальше решает владелец новой кнопкой.
MAX_ATTEMPTS = 3
JOURNAL = owner_word.ЖУРНАЛ_ОБНОВЛЕНИЙ_RUNNER


def load_remote_run():
    """Клиент runner по пути файла (дефис в имени): хеши якоря и груза считает он, одна реализация."""
    path = HERE / "remote-run.py"
    loader = importlib.machinery.SourceFileLoader("remote_run", str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("remote_run", loader))
    loader.exec_module(module)
    return module


def ensure_key(key_dir: Path) -> None:
    """Каталог 700, ключ и закреплённый ключ хоста — создать, чего нет; существующее не трогать."""
    key_dir.mkdir(parents=True, exist_ok=True)
    key_dir.chmod(0o700)
    state_dir = key_dir.parent
    key = key_dir / "id_ed25519"
    if not key.exists():
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C",
                        f"runner-update@{socket.gethostname()}", "-f", str(key)],
                       check=True, capture_output=True, timeout=30)
        pub = state_dir / "runner-update.pub"
        pub.write_text((key_dir / "id_ed25519.pub").read_text(encoding="utf-8"), encoding="utf-8")
        pub.chmod(0o640)
        print(f"[runner-update] создан ключ обновления: {fingerprint(pub)}", file=sys.stderr)
    known = key_dir / "known_hosts"
    source = state_dir / "runner-known_hosts"
    if not known.exists() and source.is_file():
        known.write_bytes(source.read_bytes())
        known.chmod(0o600)


def fingerprint(pub: Path) -> str:
    done = subprocess.run(["ssh-keygen", "-lf", str(pub)], capture_output=True, text=True, timeout=30)
    return done.stdout.split()[1] if done.returncode == 0 and done.stdout.split()[1:] else "?"


def journal_rows(folder: Path) -> list[dict]:
    path = folder / JOURNAL
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# Исход формата событий: без него lib/events.py считает строку битой, и сводка обновлений не видит.
OUTCOMES = {"сбой": "error", "отказ": "refused"}


def record(folder: Path, state: str, data: dict) -> None:
    row = {"v": 1, "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "src": "scripts/runner-update.py",
           "event": "runner.update", "outcome": OUTCOMES.get(state, "ok"), "data": {"состояние": state, **data}}
    with open(folder / JOURNAL, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def failures_since(folder: Path, commit: str, pressed_at: float) -> list[float]:
    """Времена сбоев этого коммита не раньше нажатия «Да» — попытки, потраченные на эту кнопку."""
    times = (dt.datetime.fromisoformat(r["ts"]).timestamp() for r in journal_rows(folder)
             if r.get("data", {}).get("цель") == commit and r["data"].get("состояние") == "сбой")
    return [t for t in times if t >= pressed_at]


def git_archive(project: Path, commit: str) -> bytes:
    done = subprocess.run(["git", "-c", f"safe.directory={project}", "-C", str(project), "archive", commit,
                           *ARCHIVE_PATHS], capture_output=True, timeout=60)
    if done.returncode:
        raise RuntimeError(f"git archive {commit[:12]}: код {done.returncode}: "
                           f"{done.stderr.decode(errors='replace').strip()[:200]}")
    return done.stdout


def master_entry(remote_run, project: Path, ref: str):
    """Хеши якоря и груза коммита ref; git служба зовёт от чужого владельца дерева — safe.directory из окружения."""
    saved = {k: os.environ.get(k) for k in ("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0")}
    os.environ.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="safe.directory", GIT_CONFIG_VALUE_0=str(project))
    try:
        return remote_run.master_entry(project, ref)
    finally:
        for key, old in saved.items():
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old


def in_master(project: Path, commit: str) -> bool:
    done = subprocess.run(["git", "-c", f"safe.directory={project}", "-C", str(project), "merge-base",
                           "--is-ancestor", commit, "master"], capture_output=True, timeout=60)
    return done.returncode == 0


def last_update(folder: Path) -> float:
    times = [dt.datetime.fromisoformat(r["ts"]).timestamp() for r in journal_rows(folder)
             if r.get("data", {}).get("состояние") == "обновлено"]
    return max(times, default=0.0)


def pressed_commits(project: Path, carrier) -> tuple[tuple[str, float] | None, list[tuple[str, float]]]:
    """Самое свежее открытое «Да» на коммит из master и открытые «Да» на коммиты мимо master.

    «Да», нажатое раньше последнего обновления, уже перекрыто им: исполнить его — откатить runner назад."""
    superseded_before = last_update(carrier.папка)
    refused = []
    for commit in owner_word.цели_да(KIND, носитель=carrier):
        if not owner_word.судить_кнопкой(KIND, commit, носитель=carrier)[0]:
            continue
        pressed_at = owner_word.последнее_решение(KIND, commit, носитель=carrier)["когда"]
        if pressed_at < superseded_before:
            continue
        if in_master(project, commit):
            return (commit, pressed_at), refused
        refused.append((commit, pressed_at))
    return None, refused


def refuse(folder: Path, refused: list[tuple[str, float]]) -> str:
    """Записать отказ каждому «Да» мимо master — один раз на нажатие; сообщение владельцу — о новых отказах."""
    rows = journal_rows(folder)
    fresh = []
    for commit, pressed_at in refused:
        if any(r.get("data", {}).get("состояние") == "отказ" and r["data"].get("цель") == commit
               and dt.datetime.fromisoformat(r["ts"]).timestamp() >= pressed_at for r in rows):
            continue
        record(folder, "отказ", {"цель": commit, "причина": "коммит не предок master"})
        fresh.append(commit[:12])
    if not fresh:
        return ""
    return f"Кнопка «{KIND}» на {', '.join(fresh)}: коммит не из master, runner не обновлён"


def ssh_argv(key_dir: Path, address: str) -> list[str]:
    host = address.split("@")[-1]
    return ["ssh", "-F", "/dev/null", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", f"UserKnownHostsFile={key_dir / 'known_hosts'}", "-o", "IdentitiesOnly=yes",
            "-i", str(key_dir / "id_ed25519"), f"root@{host}"]


def tail(text: bytes) -> str:
    return text[-TAIL_BYTES:].decode(errors="replace")


def push(project: Path, key_dir: Path, values: dict, commit: str) -> subprocess.CompletedProcess:
    payload = git_archive(project, commit)
    return subprocess.run(ssh_argv(key_dir, values["REMOTE_RUNNER"]), input=payload,
                          capture_output=True, timeout=SSH_TIMEOUT_SEC)


def tick(project: Path, key_dir: Path, values: dict, carrier) -> dict:
    """Один тик. Исход: «нет-кнопки» | «обновлено» | «сбой» | «сбой-потолок» | «отказ» | «занято»;
    «сообщение» — что сказать владельцу."""
    ensure_key(key_dir)
    with open(key_dir / "lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"исход": "занято"}
        return locked_tick(project, key_dir, values, carrier)


def locked_tick(project: Path, key_dir: Path, values: dict, carrier) -> dict:
    try:
        target, refused = pressed_commits(project, carrier)
    except owner_word.НетНосителя:
        return {"исход": "нет-кнопки"}
    refusal = refuse(carrier.папка, refused)
    if target is None:
        return {"исход": "отказ", "сообщение": refusal} if refused else {"исход": "нет-кнопки"}
    commit, pressed_at = target
    entry = master_entry(load_remote_run(), project, commit)
    failures = failures_since(carrier.папка, entry.commit, pressed_at)
    if len(failures) >= MAX_ATTEMPTS:
        return {"исход": "сбой-потолок"}
    if failures and time.time() - failures[-1] < RETRY_AFTER_FAILURE_SEC:
        return {"исход": "нет-кнопки"}
    note = {"цель": entry.commit, "anchor": entry.anchor_sha, "commit": entry.commit}
    record(carrier.папка, "начато", note)
    try:
        done = push(project, key_dir, values, entry.commit)
        code, output = done.returncode, tail(done.stdout + done.stderr)
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        code, output = 255, f"{type(error).__name__}: {error}"[-TAIL_BYTES:]
    state = "обновлено" if code == 0 else "сбой"
    record(carrier.папка, state, {**note, "код": code, "вывод": output})
    return {"исход": state, "сообщение": outcome_message(code, output, len(failures) + 1, entry.anchor_sha)}


def outcome_message(code: int, output: str, attempt: int, anchor: str) -> str:
    """Владельцу — успех, первый сбой на кнопку и упор в потолок; промежуточные повторы молчат."""
    last_line = (output.strip().splitlines() or ["?"])[-1][:200]
    if code == 0:
        return f"Runner обновлён до {anchor[:12]}, код 0"
    if attempt == 1:
        return f"Обновление runner упало: код {code}, {last_line}"
    if attempt == MAX_ATTEMPTS:
        return (f"Обновление runner упало {MAX_ATTEMPTS} раза подряд (код {code}, {last_line}): "
                f"повторы остановлены до новой кнопки «{KIND}»")
    return ""


def key_dir(values: dict, root: str) -> Path:
    """Каталог ключа: PANEL_STATE_DIR паспорта двери, без ключа — место от его STATE_DIR.
    Окружению не верим: каталог задаёт паспорт машины, как и адрес runner."""
    panel = values.get("PANEL_STATE_DIR") or config._места(root, values.get("STATE_DIR", ""))["PANEL_STATE_DIR"]
    return Path(panel) / KEY_SUBDIR


def run_once() -> dict:
    """Тик нити службы: паспорт машины, носитель машины, ключ из key_dir()."""
    root = config.корень_двери(__file__)
    values = {**config.из_файла(f"{root}/install.conf"), **config.из_файла(f"{root}/harness.conf")}
    if not values.get("REMOTE_RUNNER") or not values.get("PROJECT_DIR"):
        return {"исход": "нет-кнопки"}
    return tick(Path(values["PROJECT_DIR"]), key_dir(values, root), values, owner_word.носитель())


def key_button_open(fingerprint_: str) -> int:
    """Суд кнопки «ключ-runner» для scripts/runner-update-key.sh: 0 — открыта, 3 — закрыта (причина в stderr)."""
    open_, why = owner_word.судить_кнопкой(KEY_KIND, fingerprint_)
    if not open_:
        print(f"кнопка «{KEY_KIND}» на {fingerprint_} закрыта: {why}", file=sys.stderr)
    return 0 if open_ else 3


def main() -> int:
    if sys.argv[1:2] == ["--ключ-открыт"] and len(sys.argv) == 3:
        return key_button_open(sys.argv[2])
    print(json.dumps(run_once(), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
