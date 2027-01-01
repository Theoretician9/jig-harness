#!/usr/bin/env python3
"""remote-run.py — клиент runner прогонов на втором сервере: дверь, проверка готовности, падение на локальный.

Спека runner прогонов на втором сервере: §3.1 п. 1, 3–11; §4.2–4.4; §5.1; §6.1, §6.2.

Вся клиентская логика runner живёт здесь: очередь, приёмка и пул тяжёлых прогонов только зовут
клиент и читают его итог. Ключи REMOTE_RUNNER, RUNNER_* берутся в режиме двери — из паспорта
машины (config.корень_двери): окружение назвало бы клиенту чужой адрес и чужой ключ хоста, а
клиент отправляет туда код проекта.

    remote-run.py готов
        0 — runner готов, ответ входа (JSON) в stdout;
        10 — дверь закрыта (тихо) или runner недоступен (строка «runner недоступен: <причина> —
             прогон локально» в stderr и событие runner.fallback в журнале runner).

    remote-run.py ворота --основа <sha> --предмет <sha> --база <sha> --ступени <json> --итог-в <каталог>
    remote-run.py ворота --тень --основа <sha> --предмет <sha> --база <sha>
        Тень (спека §3.1 п. 2): задание уходит на runner, итог НЕ ждётся. Со stdin — две строки JSON:
        ступени задания (раньше: версии уходят, пока здешние ворота считают; пусто — отправлять нечего),
        затем здешний вердикт; клиент кладёт пару в $STATE_DIR/runner/тень/<id>.json, пустой вердикт —
        задание снято.
    remote-run.py тень-сверить [--до <время>]
        Судит законченные пары (§9.2): совпало — runner.shadow; разный итог имени — соло-задание на
        runner и `gates.sh --только <имя>` здесь, затем runner.flake (соло совпали) или runner.diverge.
        Незаконченная пара остаётся; повторный вызов судит дальше. 0 — всегда, кроме недоступного входа (10).
    remote-run.py тень-итог
        Критерий выхода тени (§9.2) по счёту пар: JSON {ключ, пар, расхождений_в_последних, чистая_серия,
        готово, порог}. Порог — runner.yaml тень.пар_для_выхода, окно — последние «порог» пар; готово —
        пар не меньше порога и расхождений в окне нет. Код 0, ssh не зовётся (10 — дверь закрыта).
    remote-run.py пробы|мутации --дерево <каталог> --ступени <json> --итог-в <каталог>
    TERM, INT и HUP клиенту снимают его задание на runner; код 128 + номер сигнала.
    remote-run.py сироты
        Снять прогоны, чей клиент здесь умер. 0 — таких не осталось; 3 — остались (прогон ещё ждёт
        места, и снимать на runner нечего, или вход не ответил): повторить позже; 10 — дверь закрыта.

        Ступень — {"имя", "потолок_с", …}: потолок клиент переносит в задание.потолки_с.
        0 — итог получен и сверен, в stdout JSON {"машина": "runner", "исход", "ступени"}, итог
            распакован в --итог-в; 10 — как у `готов` (вызывающий идёт локально); 11 — потолок
            вышел («не дошли», исход «предел»): локально НЕ перегонять, это удвоило бы потолок.
        «пробы» и «мутации» берут снимок дерева (основа = HEAD дерева, предмет = снимок отслеживаемых
        файлов); «база» им не нужна — runner-job требует sha, шлём основу.
        Их в работе не больше runner.yaml пробы_разом: рядом с воротами на runner или ходом поезда
        (занят замок хода) — меньше, без них — больше. Места нет за RUNNER_WAIT_SEC — 10, как при
        занятых местах runner (--ждать-места 0 — не ждать: сразу код 12, молча, без события); при ходе строка в stderr называет, когда повторить. Ворота и типовая
        не ограничены и пробам видны до отправки версий. Место берёт пришедший раньше; --вне-очереди
        <причина> — раньше всех проб, причина идёт в журнал. Спрашивающий с --ждать-места 0 называет себя
        --билет <приход, нс>-<pid>. Ожидание — событие runner.place (кто, ждал_с). --знак-места <файл>: слово «место», как только место занято. Команда ступени идёт
        под nice 19: коробки делят процессор одного среза, и ворота берут его раньше.

    паспорт.sha — sha256 канонического JSON (sort_keys, ensure_ascii=False) объекта
    {"паспорт": {"install.conf": текст, "harness.conf": текст}, "среда": {…}} задания.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import fnmatch
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path, PurePosixPath
from typing import NamedTuple

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import cards  # noqa: E402
import config  # noqa: E402
import events  # noqa: E402
import gate_seconds  # noqa: E402
import git_redirect  # noqa: E402
import layout_lock  # noqa: E402
import outgoing_secrets  # noqa: E402

SRC = "scripts/remote-run.py"
UNAVAILABLE = 10
ORPHANS_LEFT = 3
LIMIT = 11
NO_PLACE = 12
RUNNER_DIR = "harness/runner"
ENTRY = f"{RUNNER_DIR}/runner-entry"


class Door(NamedTuple):
    address: str
    key: str
    known_hosts: str
    project: Path
    package: Path
    state_dir: Path
    values: dict


class Unavailable(Exception):
    """Причина, по которой прогон уходит локально."""
    advice = "прогон локально"


class ForeignVersion(Exception):
    """Версии, которую велено отправить, нет там, откуда клиент её шлёт: ошибка вызывающего (ход поезда
    в самотесте на двери машины с sha своего двора), а не недоступность runner. Runner не зовётся, и
    fallback в журнал runner не пишется: журнал мерит, сколько работы ушло с runner, а не ошибки вызова."""


class TrainRunning(Unavailable):
    """Места пробе нет, пока едет поезд: набор, прогнанный здесь, отнял бы машину у того же поезда."""
    advice = "повтори после хода: последним в release-train.jsonl станет train.day"


class PlaceBusy(Unavailable):
    """Места нет, а ждать не велено (--ждать-места 0): вызывающий ждёт сам и спросит снова."""


class Cancelled(Exception):
    """Клиенту пришёл сигнал: его задание на runner больше никому не нужно."""


class StaleEntry(Unavailable):
    """Вход runner старше master: чинит только установка от root, сам он не обновится."""


def passport() -> tuple[str, dict]:
    root = config.корень_двери(__file__)
    return root, {**config.из_файла(f"{root}/install.conf"), **config.из_файла(f"{root}/harness.conf")}


def door() -> Door | None:
    """Дверь из паспорта машины; None — закрыта: адреса нет или ключ хоста не закреплён."""
    root, values = passport()
    address = values.get("REMOTE_RUNNER", "")
    known_hosts = values.get("RUNNER_KNOWN_HOSTS", "")
    if not address or not known_hosts or not Path(known_hosts).is_file():
        return None
    home = Path(os.environ.get("HOME") or "/root")
    agent = values.get("AGENT_USER") or "agent"
    return Door(address=address,
                key=values.get("RUNNER_SSH_KEY") or str(home / ".ssh" / "runner_ed25519"),
                known_hosts=known_hosts,
                project=Path(values.get("PROJECT_DIR", "")),
                package=Path(values.get("STARTER_DIR") or f"/home/{agent}/starter/STARTER-PACKAGE"),
                state_dir=Path(config._места(root, values.get("STATE_DIR", ""))["STATE_DIR"]),
                values=values)


def ssh_options(d: Door) -> list[str]:
    """Доводы ssh без адреса и команды: их же берёт GIT_SSH_COMMAND, чтобы push шёл тем же закреплённым путём.

    Одно держимое соединение на все вызовы прогона: новое рукопожатие под нагрузкой стоит 3,6 с.
    """
    sockets = d.state_dir / "runner" / "cm"
    sockets.mkdir(parents=True, exist_ok=True)
    sockets.chmod(0o700)
    return ["ssh", "-F", "/dev/null", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", f"UserKnownHostsFile={d.known_hosts}", "-o", "IdentitiesOnly=yes", "-i", d.key,
            "-o", "ControlMaster=auto", "-o", "ControlPersist=600", "-o", f"ControlPath={sockets}/%C"]


def ssh_argv(d: Door, *command: str) -> list[str]:
    """ssh без чужого конфига и агента: ключ хоста только закреплённый, ключ входа только свой."""
    return [*ssh_options(d), d.address, *command]


def fallback(reason: str, advice: str = Unavailable.advice) -> int:
    """Отказать НЕ молча: строка вызывающему с советом, что делать, и событие в журнал runner."""
    print(f"runner недоступен: {reason} — {advice}", file=sys.stderr)
    events.emit(SRC, "runner.fallback", "skipped", journal="runner", data={"причина": reason})
    return UNAVAILABLE


def entry_module():
    """Вход runner — по пути файла, не копией: одна реализация хеша и списков якоря и груза на клиент и runner."""
    path = config.корень_дерева(__file__) / ENTRY
    if not path.is_file():
        raise Unavailable(f"вход не найден: {path}")
    loader = importlib.machinery.SourceFileLoader("runner_entry", str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("runner_entry", loader))
    loader.exec_module(module)
    return module


class MasterEntry(NamedTuple):
    commit: str      # коммит master, по которому посчитаны оба хеша
    anchor_sha: str  # хеш якоря: его root ставит на runner
    cargo_sha: str   # хеш груза: он едет с заданием и исполняется в коробке


def master_entry(project: Path, ref: str = "master") -> MasterEntry:
    """Хеши якоря и груза harness/runner/ ЗДЕШНЕГО master (или коммита ref): runner ставится из истории,
    не из рабочего дерева."""
    def git(*args: str) -> bytes:
        done = subprocess.run(["git", "-C", str(project), *args], capture_output=True)
        if done.returncode:
            raise Unavailable(f"git {args[0]} в {project}: код {done.returncode}: "
                              f"{done.stderr.decode(errors='replace').strip()[:200]}")
        return done.stdout
    # Вход хеширует только обычные файлы каталога: подкаталог или ссылка разошлись бы с ним навсегда.
    entry = entry_module()
    commit = git("rev-parse", ref).decode().strip()
    entries = [e.split("\t", 1) for e in git("ls-tree", "-z", commit, f"{RUNNER_DIR}/").decode().split("\0") if e]
    names = [name for meta, name in entries if meta.split()[:2] in (["100644", "blob"], ["100755", "blob"])
             and Path(name).name in (*entry.ANCHOR, *entry.CARGO)]
    files = {Path(name).name: git("show", f"{commit}:{name}") for name in names}
    return MasterEntry(commit, entry.anchor_sha(files), entry.cargo_sha(files))


def refuse_redirects(*repos: Path) -> None:
    for repo in dict.fromkeys(repos):
        if not (repo / ".git").exists():
            continue
        found = git_redirect.redirects(repo)
        if found:
            raise Unavailable(f"в конфиге {repo} заданы {', '.join(found)}")


def ask_ready(d: Door) -> dict:
    timeout = int(d.values.get("RUNNER_SSH_TIMEOUT_SEC") or 10)
    try:
        done = subprocess.run(ssh_argv(d, "готов"), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise Unavailable(f"ssh не ответил за {timeout} с") from None
    if done.returncode:
        last = (done.stderr.strip().splitlines() or ["?"])[-1][:200]
        raise Unavailable(f"ssh код {done.returncode}: {last}")
    try:
        answer = json.loads(done.stdout)
    except ValueError:
        raise Unavailable(f"ответ «готов» не JSON: {done.stdout[:80]!r}") from None
    if not isinstance(answer, dict):
        raise Unavailable(f"ответ «готов» не объект: {done.stdout[:80]!r}")
    return answer


def judge_ready(answer: dict, d: Door, expected_sha: str) -> None:
    versions = answer.get("версии") or {}
    for tool in ("git", "python3"):
        if not versions.get(tool):
            raise Unavailable(f"нет {tool}")
    # Нет ключа читалось бы как 0 и при пороге 0 проходило: договор ключей судим явно.
    free = answer.get("свободно_гб")
    if isinstance(free, bool) or not isinstance(free, (int, float)):
        raise Unavailable(f"нет числа свободно_гб в ответе: {free!r}")
    floor = float(d.values.get("RUNNER_MIN_FREE_GB") or 20)
    if free < floor:
        raise Unavailable(f"свободно {free:g} ГБ < RUNNER_MIN_FREE_GB {floor:g}")
    if answer.get("sha_якоря") != expected_sha:
        raise StaleEntry(f"вход устарел: sha_якоря {str(answer.get('sha_якоря'))[:12]} ≠ master {expected_sha[:12]}")


STALE_KEY = "runner-entry:stale"


def alert(*args: str) -> None:
    """Тревога через писатель задач; его отказ не должен менять исход «готов»."""
    writer = os.environ.get("RUNNER_ENTRY_ALERT_TASK") or str(HERE / "alert-task.py")
    try:
        subprocess.run([sys.executable, writer, *args], stdin=subprocess.DEVNULL,
                       capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        pass


ASK_CONSENT = "scripts/ask-consent.py"


def ask_update_button(d: Door, commit: str) -> None:
    """Кнопка «обновление-runner» владельцу; отказ просителя исход «готов» не меняет."""
    asker = os.environ.get("RUNNER_ENTRY_ASK") or str(config.корень_дерева(__file__) / ASK_CONSENT)
    try:
        subprocess.run([sys.executable, asker, "--вид", "обновление-runner", "--предмет-двери", commit,
                        "--репо", str(d.project), "--почему", "вход runner устарел: sha_якоря ≠ master"],
                       stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        pass


def alarm_stale(d: Door, why: StaleEntry, expected: str) -> None:
    # Вход ставит на runner служба панели после «Да» владельца (S-01): владельцу — кнопка, не root-команда.
    commit = master_entry(d.project).commit
    ask_update_button(d, commit)
    alert("--key", STALE_KEY, "--watcher", "runner-entry",
          "--title", "Вход runner устарел: ждёт кнопки владельца",
          "--text", f"{why}. Ждёт хеш master {expected[:12]}. Кнопка „обновление-runner“ на якорь "
                    f"{expected[:12]} (коммит {commit[:12]}) ушла владельцу; после „Да“ обновит панель. "
                    "После этого «remote-run.py готов» отдаёт этот sha_якоря; тревога снимется сама.")


def stale_alarm_open() -> bool:
    """Тревога заведена или ждёт доноса. Читается файлом: писатель — процесс на каждый «готов»,
    а из сессии он ещё и пишет строку отказа в журнал тревог."""
    log = Path(config.log_dir())
    def lines(name: str) -> list[str]:
        try:
            return (log / name).read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
    queued = any(row.get("key") == STALE_KEY for row in cards.parse_journal(lines(cards.QUEUE_NAME)))
    return queued or cards.key_state(lines(cards.JOURNAL_NAME), STALE_KEY) == "открыта"


def ready(d: Door, master: MasterEntry | None = None) -> dict:
    """Ответ входа runner, если по нему можно гнать прогон; иначе Unavailable с причиной."""
    refuse_redirects(d.project, d.package)
    expected = (master or master_entry(d.project)).anchor_sha
    answer = ask_ready(d)
    try:
        judge_ready(answer, d, expected)
    except StaleEntry as why:
        alarm_stale(d, why, expected)
        raise
    if stale_alarm_open():
        alert("--resolve", STALE_KEY)
    return answer


def cmd_ready() -> int:
    d = door()
    if d is None:
        return UNAVAILABLE
    try:
        answer = ready(d)
    except (Unavailable, OSError) as why:
        return fallback(str(why))
    print(json.dumps(answer, ensure_ascii=False))
    return 0


# ---- прогон: снимок, отправка, задание, опрос, итог (спека §3.1 п. 5–11, §4.2, §4.3, §5.1, §6) ----

PUSH_TIMEOUT_SEC = 300
RESULT_READ_TIMEOUT_SEC = 300
SNAPSHOT_IDENTITY = {"GIT_AUTHOR_NAME": "runner-snapshot", "GIT_AUTHOR_EMAIL": "runner-snapshot@localhost",
                     "GIT_COMMITTER_NAME": "runner-snapshot", "GIT_COMMITTER_EMAIL": "runner-snapshot@localhost"}


class Place(NamedTuple):
    """Как проба ждёт места на runner."""
    wait: int | None = None  # None — RUNNER_WAIT_SEC паспорта; 0 — спросить один раз
    came: int = 0            # время прихода, нс: спрашивающий снова и снова стоит по первому разу
    pid: int = 0             # кто ждёт: умер — его билет никого не держит
    first: str = ""          # причина идти вне очереди


class Request(NamedTuple):
    kind: str
    tree: Path | None  # None — дерево проекта из паспорта (ворота)
    base_commit: str
    subject: str       # "" — взять снимок дерева
    range_base: str
    stages: list
    out_dir: Path | None  # None — итог не распаковывается (тень, соло-перегон)
    package: str = ""     # sha пакета: вид после слияния (очередь), свой срез (поезд); "" — HEAD
    place: Place = Place()
    place_mark: Path | None = None
    attached: tuple[Path, ...] = ()  # файлы вне дерева: в снимок ложатся в корень под своим именем
    background: bool = False  # ворота, которые уступают всем: недельный полный прогон


def number(values: dict, key: str, default: int) -> int:
    return int(values.get(key) or default)


def clean_git_env(**extra: str) -> dict:
    """Окружение git без GIT_* вызывающего (индекс и каталог хука очереди) и без глобального конфига:
    глобальный url.X.insteadOf увёл бы push на чужой адрес, а клиент шлёт туда код проекта."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", **extra)
    return env


def git_out(repo: Path, *args: str, env: dict | None = None) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          env=env or clean_git_env())
    if done.returncode:
        raise Unavailable(f"git {args[0]} в {repo}: код {done.returncode}: {done.stderr.strip()[:200]}")
    return done.stdout.strip()


def take_snapshot(tree: Path, attached: tuple[Path, ...] = ()) -> str:
    """Коммит снимка ОТСЛЕЖИВАЕМЫХ файлов дерева, ни на какой ветке; новый файл после git add — тоже.

    Копия индекса дерева: общий индекс и stash общего дерева помощников не трогаются, а неотслеживаемое
    (.env) в снимок не попадает, даже если не названо в .gitignore."""
    with tempfile.TemporaryDirectory(prefix="mq-runner-index-") as tmp:
        env = clean_git_env(GIT_INDEX_FILE=f"{tmp}/index", **SNAPSHOT_IDENTITY)
        shutil.copy2(tree / git_out(tree, "rev-parse", "--git-path", "index"), f"{tmp}/index")
        git_out(tree, "add", "-u", env=env)
        for path in attached:
            blob = git_out(tree, "hash-object", "-w", "--no-filters", str(path), env=env)
            git_out(tree, "update-index", "--add", "--cacheinfo", f"100644,{blob},{path.name}", env=env)
        written = git_out(tree, "write-tree", env=env)
        return git_out(tree, "commit-tree", written, "-p", "HEAD", "-m", "снимок дерева для runner", env=env)


def check_secrets(*args: str, cwd: Path | None = None) -> bool:
    checker = config.корень_дерева(__file__) / "scripts" / "check-secrets.sh"
    return subprocess.run(["bash", str(checker), *args], capture_output=True, cwd=cwd,
                          env=clean_git_env()).returncode == 0


def package_head(d: Door, sha: str = "") -> str:
    """Названный коммит пакета, без имени — HEAD; без проверки чистоты: судится коммит, а грязь
    в пакете — чужие неслитые правки, которые по порядку работы лежат там всегда (sync_package пишет
    пакет, не коммитя): отказ по грязи не пускал бы на runner почти никогда."""
    if not (d.package / ".git").exists():
        raise Unavailable(f"пакет не найден: {d.package}")
    require_commits(d.package, {"пакет": sha})
    return git_out(d.package, "rev-parse", "--verify", f"{sha or 'HEAD'}^{{commit}}")


def require_commits(repo: Path, shas: dict[str, str]) -> None:
    """Каждый названный sha — коммит в repo, откуда его отправят; пустой — снимок или HEAD, они здесь."""
    for name, sha in shas.items():
        if sha and subprocess.run(["git", "-C", str(repo), "cat-file", "-e", f"{sha}^{{commit}}"],
                                  capture_output=True, env=clean_git_env()).returncode:
            raise ForeignVersion(f"{name} {sha[:12]} нет в {repo}")


def push_refs(d: Door, repo: Path, name: str, refs: dict[str, str]) -> None:
    """push по АДРЕСУ паспорта (не по имени удалённого), хуки выключены; refs: имя ссылки → sha."""
    url = f"ssh://{d.address}/srv/runner/repo/{name}.git"
    env = clean_git_env(GIT_SSH_COMMAND=shlex.join(ssh_options(d)))
    argv = ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", "push", "-q", url,
            *(f"{sha}:{ref}" for ref, sha in refs.items())]
    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env, timeout=PUSH_TIMEOUT_SEC)
    except subprocess.TimeoutExpired:
        raise Unavailable(f"отправка версии в {name}: не уложилась в {PUSH_TIMEOUT_SEC} с") from None
    if done.returncode:
        # Последняя строка git push — всегда «failed to push some refs»: причина (какая ссылка,
        # чем отказано) — в строках выше, без них fallback в журнале runner немой.
        why = " | ".join(line.strip() for line in done.stderr.strip().splitlines()) or "?"
        raise Unavailable(f"отправка версии в {name}: код {done.returncode}: {why[:600]}")


def new_run_id() -> str:
    host = re.sub(r"[^A-Za-z0-9]+", "-", socket.gethostname()).strip("-") or "host"
    return f"{host}-{os.getpid()}-{time.time_ns()}"


def runner_conf() -> dict:
    import yaml
    path = config.корень_дерева(__file__) / "harness" / "config" / "runner.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def passport_texts() -> dict:
    """Паспорт задания: наши install.conf и harness.conf без вычеркнутых ключей и с путями коробки."""
    root, _ = passport()
    conf = runner_conf()
    strike, boxed = conf["паспорт"]["вычеркнуть"], conf["коробка"]
    texts = {}
    for name in ("install.conf", "harness.conf"):
        values = config.из_файла(f"{root}/{name}")
        kept = {k: v for k, v in values.items() if not any(fnmatch.fnmatchcase(k, p) for p in strike)}
        if name == "harness.conf":
            kept["REMOTE_RUNNER"] = ""
        else:
            # Только install.conf: pre-commit-gate.sh читает ключ из паспорта, не из окружения.
            kept["PRE_COMMIT_HERE_ONLY"] = " ".join(conf["здесь_pre_commit"])
        kept = {k: boxed.get(k, v) for k, v in kept.items()}
        texts[name] = "".join(f'{k}="{v}"\n' for k, v in kept.items())
    present = {k for text in texts.values() for k in config.из_текста(text)}
    texts["install.conf"] += "".join(f'{k}="{v}"\n' for k, v in boxed.items() if k not in present)
    return texts


# Правила паспорта — то, что решает, с чем коробка идёт: вычеркнутое, пути коробки, белый список среды.
# Значения harness.conf и список «здесь» сюда не входят: посторонний ключ конфига и имя, ушедшее
# здесь, — не повод начинать тень заново (§9.2).
PASSPORT_RULES = ("паспорт", "коробка", "среда")


def passport_rules_sha() -> str:
    conf = runner_conf()
    rules = {name: conf.get(name) for name in PASSPORT_RULES}
    return hashlib.sha256(json.dumps(rules, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def task_environment() -> dict:
    """Из окружения клиента уезжает только белый список runner.yaml; значение с переводом строки — нет."""
    rules = runner_conf()["среда"]
    return {name: value for name, value in sorted(os.environ.items())
            if name not in rules["запрет"] and any(fnmatch.fnmatchcase(name, p) for p in rules["шаблоны"])
            and "\n" not in value and "\0" not in value}


def build_passport(env: dict) -> dict:
    texts = passport_texts()
    with tempfile.TemporaryDirectory(prefix="mq-runner-passport-") as tmp:
        for name, text in texts.items():
            (Path(tmp) / name).write_text(text, encoding="utf-8")
        if not check_secrets(tmp):
            raise Unavailable("паспорт с секретом")
    canonical = json.dumps({"паспорт": texts, "среда": env}, sort_keys=True, ensure_ascii=False)
    return {**texts, "sha": hashlib.sha256(canonical.encode("utf-8")).hexdigest()}


def build_job(d: Door, req: Request, run_id: str, subject: str, package_sha: str, master: MasterEntry) -> dict:
    env = task_environment()
    missing = [step["имя"] for step in req.stages if "потолок_с" not in step]
    if missing:
        raise SystemExit(f"remote-run: у ступеней {missing} нет потолок_с")
    return {"id": run_id, "вид": req.kind, "основа": req.base_commit, "предмет": subject,
            "база": req.range_base, "пакет": package_sha,
            "вход": {"коммит": master.commit, "груз_sha": master.cargo_sha},
            "ступени": [{k: v for k, v in step.items() if k != "потолок_с"} for step in req.stages],
            "потолки_с": {step["имя"]: step["потолок_с"] for step in req.stages},
            "ждать_места_с": number(d.values, "RUNNER_WAIT_SEC", 120),
            "среда": {**env, **gate_seconds.environment(log_root(d), req.stages)}, "семя": {},
            "паспорт": build_passport({k: v for k, v in env.items() if k not in runner_conf()["среда"]["предмета"]})}


def ssh_call(d: Door, *command: str, data: str | None = None, timeout: float):
    """Ответ входа runner или None, если ssh не уложился в предел."""
    try:
        # ssh читает stdin до EOF и съедает строки клиента тени; без данных — /dev/null.
        # input= вместе со stdin= даёт ValueError, поэтому второе — только при data is None.
        stdin = {"input": data} if data is not None else {"stdin": subprocess.DEVNULL}
        return subprocess.run(ssh_argv(d, *command), **stdin, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None


def pending_dir(d: Door) -> Path:
    return d.state_dir / "runner" / "идут"


PROBE, GATES, BACKGROUND = "проба", "ворота", "фон"  # содержимое идут/<id>: чьё задание


def owner_of(req: Request) -> str:
    """Дерево называют только пробы и мутации; типовая поезда — тоже вид «пробы», но без дерева."""
    return PROBE if req.tree else BACKGROUND if req.background else GATES


TRAIN_LOCK = "release-train-day.lock"  # DAY_LOCK в release-train.py


def train_running(d: Door) -> bool:
    """Замок хода занят. Читается /proc/locks, а не взятием: взявший на миг сорвал бы заход поезда."""
    lock = log_root(d) / TRAIN_LOCK
    return lock.exists() and bool(layout_lock.holder_pids(
        Path("/proc/locks").read_text(encoding="utf-8"), layout_lock.lock_key(str(lock))))


def running_jobs(d: Door) -> tuple[int, int]:
    """Задания с живым клиентом: (проб, ворот). Пустой файл пишет клиент из дерева помощника старше
    этой метки — тоже проба. Фон (недельный прогон, одна дорожка) не в счёт: он уступает и мест помощникам не убавляет."""
    owners = []
    for path in pending_dir(d).iterdir():
        if not orphan(path.name):
            with contextlib.suppress(FileNotFoundError):  # прогон закончился между списком и чтением
                owners.append(path.read_text(encoding="utf-8"))
    gates = owners.count(GATES)
    return len(owners) - gates - owners.count(BACKGROUND), gates


TICKET_SILENT_SEC = 90  # вшестеро дольше шага опроса: замолчавший ушёл на здешнее место


TICKET_NAME = re.compile(r"[01]-\d+-\d+", re.ASCII)


def line_ahead(line: Path, ticket: Path) -> int:
    """Сколько живых ждущих стоит раньше билета. Мёртвые и замолчавшие билеты убираются, прочие файлы
    пропускаются: чужое не трогаем, а называет его report_aliens."""
    def order(path: Path) -> tuple[int, int]:
        rank, came, _pid = path.name.split("-")
        return int(rank), int(came)

    ahead = 0
    for path in line.iterdir():
        if path == ticket or not TICKET_NAME.fullmatch(path.name):
            continue
        try:
            silent = time.time() - path.stat().st_mtime
        except FileNotFoundError:
            continue  # ждущий ушёл, пока считали
        if not pid_alive(int(path.name.rsplit("-", 1)[1])) or silent > TICKET_SILENT_SEC:
            path.unlink(missing_ok=True)
            continue
        ahead += order(path) < order(ticket)
    return ahead


def report_aliens(line: Path) -> None:
    """Раз на прогон, а не на вопрос: опрос каждые 15 с засыпал бы журнал."""
    aliens = sorted(path.name for path in line.iterdir() if not TICKET_NAME.fullmatch(path.name))
    if aliens:
        emit_runner("runner.line-alien", "skipped", {"каталог": str(line), "файлы": aliens})


def take_probe_place(d: Door, run_id: str, place: Place = Place()) -> float:
    """Записать идут/<id> пробы, если предел оставляет ей место после пришедших раньше; иначе ждать.
    Возврат — сколько секунд ждала. Счёт и запись — под одним замком: две пробы разом не займут
    последнее место обе. Билет назвавшего себя (--билет) остаётся и после отказа: он спросит снова."""
    limits = runner_conf()["пробы_разом"]
    wait = number(d.values, "RUNNER_WAIT_SEC", 120) if place.wait is None else place.wait
    came = place.came or time.time_ns()
    line = d.state_dir / "runner" / "очередь"
    line.mkdir(parents=True, exist_ok=True)
    ticket = line / f"{0 if place.first else 1}-{came}-{place.pid or os.getpid()}"
    deadline = time.monotonic() + wait
    pending_dir(d).mkdir(parents=True, exist_ok=True)
    while True:
        with open(d.state_dir / "runner" / "пробы.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            probes, gates = running_jobs(d)
            train = train_running(d)
            limit = limits["рядом_с_воротами" if train or gates else "без_ворот"]
            ticket.touch()
            if probes + line_ahead(line, ticket) < limit:
                (pending_dir(d) / run_id).write_text(PROBE, encoding="utf-8")
                ticket.unlink()
                report_aliens(line)
                return (time.time_ns() - came) / 1e9
        left = deadline - time.monotonic()
        if wait == 0:
            if not place.pid:  # назвавший себя спросит снова, прочий ушёл совсем
                ticket.unlink(missing_ok=True)
            raise PlaceBusy(f"проб в работе уже {probes}, предел {limit}")
        if left <= 0:
            ticket.unlink(missing_ok=True)
            report_place("skipped", PROBE, (time.time_ns() - came) / 1e9, place)
            if train:
                raise TrainRunning(f"нет места за {wait} с: едет поезд, проб в работе уже {probes}")
            raise Unavailable(f"нет места за {wait} с: проб в работе уже {probes}, предел {limit}")
        time.sleep(min(left, number(d.values, "RUNNER_POLL_SEC", 15)))
        cancel_orphans(d)  # клиент умер, пока ждём: его задание на runner ещё идёт


def report_place(outcome: str, owner: str, waited: float, place: Place) -> None:
    emit_runner("runner.place", outcome, {"кто": owner, "ждал_с": round(waited, 1), "вне_очереди": place.first})


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def orphan(run_id: str) -> bool:
    """Клиент прогона (pid в id) здесь не жив."""
    parts = run_id.rsplit("-", 2)
    return len(parts) == 3 and parts[1].isdigit() and not pid_alive(int(parts[1]))


def cancel(d: Door, run_id: str) -> None:
    """Снять прогон на runner. Файл идут/<id> снимается, только если прогона там больше нет. Код 1 — нет
    юнита, но задание может ещё ждать места: стёртый файл оставил бы его идти до потолка без хозяина."""
    done = ssh_call(d, f"отменить {run_id}", timeout=number(d.values, "RUNNER_SSH_TIMEOUT_SEC", 10))
    if done is None or done.returncode not in (0, 1):
        return
    if done.returncode == 0 or run_state(d, run_id) in ("готов", "нет такого"):
        (pending_dir(d) / run_id).unlink(missing_ok=True)


def cancel_own(d: Door) -> None:
    where = pending_dir(d)
    for name in os.listdir(where) if where.is_dir() else []:
        if name.split("-")[-2:-1] == [str(os.getpid())]:
            cancel(d, name)


def orphans(d: Door) -> list[str]:
    where = pending_dir(d)
    return [name for name in sorted(os.listdir(where)) if orphan(name)] if where.is_dir() else []


def cancel_orphans(d: Door) -> None:
    """Сироты: id, чей pid здесь не жив, — отменить на runner. Каждый запуск, кроме `готов`."""
    for name in orphans(d):
        cancel(d, name)


def run_state(d: Door, run_id: str) -> str | None:
    """«идёт» / «готов» / «нет такого»; None — вход не ответил."""
    done = ssh_call(d, f"состояние {run_id}", timeout=number(d.values, "RUNNER_SSH_TIMEOUT_SEC", 10))
    return done.stdout.strip() if done is not None and done.returncode == 0 else None


# Потолок ожидания итога: чуть выше самой долгой ступени (типовая — 5400 с) с запасом на очередь
# мест runner. Ключ RUNNER_WAIT_SEC занят иным смыслом (паспорт машины), поэтому свой — из окружения.
RESULT_WAIT_SEC = 7200
OVERRUN_KEY = "runner-entry:overrun"


def report_overrun(run_id: str, seconds: float, ceiling: float) -> None:
    """Превышение срока — сигнал, не обрыв (слово владельца 15.12): строка в журнал runner и тревога,
    чтобы кто-то понял почему. Ключ тревоги один на все прогоны: повтор — строка журнала, не карточка."""
    emit_runner("runner.overrun", "ok", {"id": run_id, "секунд": round(seconds), "потолок_с": ceiling})
    alert("--key", OVERRUN_KEY, "--watcher", "runner-entry",
          "--title", "Прогон на runner идёт дольше потолка ожидания",
          "--text", f"Прогон {run_id} отвечает «идёт» {round(seconds)} с при потолке {ceiling:g} с "
                    "(HARNESS_RUNNER_WAIT_SEC). Работа не снята и ждёт итога: понять, почему долго "
                    "(места runner, поезд, ступень), и решить.")


def wait_for_result(d: Door, run_id: str) -> None:
    """Ждать итог. Снимает прогон только потеря связи: опрос молчит дольше RUNNER_LOST_SEC. «Идёт» за
    потолком HARNESS_RUNNER_WAIT_SEC — превышение: сигнал один раз, ожидание дальше. Признака хода у
    входа нет (состояние — только «идёт»/«готов»/«нет такого»), поэтому зависшее «идёт» не отличить
    от долгой работы — его ловит тревога превышения, а не обрыв."""
    poll = number(d.values, "RUNNER_POLL_SEC", 15)
    lost = number(d.values, "RUNNER_LOST_SEC", 300)
    ceiling = number(os.environ, "HARNESS_RUNNER_WAIT_SEC", RESULT_WAIT_SEC)
    started = time.monotonic()
    silent_since = None
    overrun = False
    while True:
        waited = time.monotonic() - started
        if not overrun and waited > ceiling:
            overrun = True
            report_overrun(run_id, waited, ceiling)
        answer = run_state(d, run_id)
        if answer == "готов":
            return
        if answer == "нет такого":
            raise Unavailable("итог runner битый: прогон исчез на runner")
        if answer == "идёт":
            silent_since = None
        else:
            silent_since = silent_since or time.monotonic()
            if time.monotonic() - silent_since > lost:
                cancel(d, run_id)
                raise Unavailable("связь потеряна на прогоне")
        time.sleep(poll)


def result_limit(d: Door) -> int:
    return number(d.values, "RUNNER_RESULT_MAX_MB", 200) * 2**20


def fetch_result(d: Door, run_id: str) -> bytes:
    limit = result_limit(d)
    proc = subprocess.Popen(ssh_argv(d, f"итог {run_id}"), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    watchdog = threading.Timer(RESULT_READ_TIMEOUT_SEC, proc.kill)
    watchdog.start()
    try:
        data = proc.stdout.read(limit + 1)
        if len(data) > limit:
            proc.kill()
            raise Unavailable(f"итог runner битый: больше {limit // 2**20} МБ")
    finally:
        watchdog.cancel()
        proc.stdout.close()
        proc.wait()
    if proc.returncode:
        raise Unavailable(f"итог runner битый: вход не отдал итог (код {proc.returncode})")
    return data


def refuse_unsafe_members(tar: tarfile.TarFile, limit: int) -> None:
    """Отказ ДО распаковки: filter="data" пропускает ссылки внутрь каталога, а их в итоге быть не должно."""
    total = 0
    for member in tar.getmembers():
        if member.name.startswith("/") or ".." in PurePosixPath(member.name).parts:
            raise Unavailable(f"итог runner битый: путь {member.name!r}")
        if not (member.isfile() or member.isdir()):
            raise Unavailable(f"итог runner битый: запись {member.name!r} — ссылка или не файл")
        total += member.size
    if total > limit:
        raise Unavailable(f"итог runner битый: распакованный размер больше {limit // 2**20} МБ")


def unpack_result(d: Door, data: bytes, dest: Path) -> None:
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
            refuse_unsafe_members(tar, result_limit(d))
            tar.extractall(dest, filter="data")
    except (tarfile.TarError, OSError) as why:
        raise Unavailable(f"итог runner битый: архив не разобран ({why})") from None


def read_summary(folder: Path, sent: dict) -> dict:
    try:
        summary = json.loads((folder / "итог.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise Unavailable("итог runner битый: нет итог.json или он не JSON") from None
    if not isinstance(summary, dict):
        raise Unavailable("итог runner битый: итог.json не объект")
    for key in ("id", "основа", "предмет"):
        if summary.get(key) != sent[key]:
            raise Unavailable(f"итог runner битый: {key} итога не равна отправленной")
    return summary


def receive_result(d: Door, sent: dict, out_dir: Path) -> dict:
    data = fetch_result(d, sent["id"])
    with tempfile.TemporaryDirectory(prefix="mq-runner-") as tmp:
        unpack_result(d, data, Path(tmp))
        summary = read_summary(Path(tmp), sent)
        out_dir.mkdir(parents=True, exist_ok=True)
        shutil.copytree(tmp, out_dir, dirs_exist_ok=True)
    return summary


START_ATTEMPTS = 3
START_PAUSE_SEC = 2
JOB_CRASHED = 1  # runner-job упал или не запустил юнит; 2 — отказ по существу, 3 — нет места: их не повторяют


def start_run(d: Door, job: dict, owner: str) -> None:
    """«прогнать» после записи идут/<id>; временный отказ — до START_ATTEMPTS попыток с тем же id.

    После обрыва ssh прогон мог стартовать: повтору предшествует «состояние», и свой прогон там —
    удача, а не второе задание. Не ясно и после попыток — файл идут/<id> остаётся сироте.
    Новая попытка — только в пределах срока первой: ssh, молчавший весь срок ожидания места, уже
    отстоял очередь, и второе такое ожидание дольше здешнего прогона."""
    run_id = job["id"]
    pending = pending_dir(d) / run_id
    pending.parent.mkdir(parents=True, exist_ok=True)
    pending.write_text(owner, encoding="utf-8")
    body = json.dumps(job, ensure_ascii=False)
    limit = job["ждать_места_с"] + number(d.values, "RUNNER_SSH_TIMEOUT_SEC", 10)
    deadline = time.monotonic() + limit
    link_lost = False
    state = "нет такого"
    for attempt in range(1, START_ATTEMPTS + 1):
        if state == "нет такого":
            done = ssh_call(d, f"прогнать {run_id}", data=body, timeout=limit)
            if done is not None and done.returncode == 0:
                return
            if done is None or done.returncode == 255:
                link_lost = True
                why = "прогнать: ssh не ответил"
            else:
                last = (done.stderr.strip().splitlines() or ["?"])[-1][:200]
                why = f"прогнать: код {done.returncode}: {last}"
                # После обрыва отказ «прогон уже был» значит «поставлен»: судит состояние ниже.
                if done.returncode != JOB_CRASHED and not (link_lost and "уже был" in last):
                    break
        if link_lost:
            time.sleep(START_PAUSE_SEC)
            state = run_state(d, run_id)
            if state in ("идёт", "готов"):
                return
        elif attempt < START_ATTEMPTS:
            time.sleep(START_PAUSE_SEC)
        if time.monotonic() >= deadline:
            break
    if not link_lost:
        pending.unlink(missing_ok=True)
    raise Unavailable(why)


def submit_job(d: Door, req: Request, late_stages=None, extras=None) -> tuple[dict, dict] | None:
    """Версия → задание: всё до запуска на runner. Возврат — задание и ответ готовности входа.
    late_stages — ступени, которых пока нет (тень): версии уходят раньше, ступени берутся перед
    заданием; пустые — отправлять нечего, None. extras(run_id) — свои ссылки прогона (вид «типовая»)."""
    tree = req.tree or d.project
    # Версии сверяются до «готов»: чужой sha не должен стоить ssh на runner и события fallback.
    require_commits(tree, {"основа": req.base_commit, "предмет": req.subject, "база": req.range_base})
    package_sha = package_head(d, req.package)
    run_id = new_run_id()
    # Место — раньше ssh и снимка: занятому пулу отказ ничего не стоит, и спрашивать его можно часто.
    waited = 0.0
    if owner_of(req) == PROBE:
        waited = take_probe_place(d, run_id, req.place)
        if req.place_mark:
            req.place_mark.write_text("место", encoding="utf-8")
    else:
        # До отправки, а не при постановке: пока версии ворот едут, пробы не занимают места рядом с ними.
        pending_dir(d).mkdir(parents=True, exist_ok=True)
        (pending_dir(d) / run_id).write_text(owner_of(req), encoding="utf-8")
    try:
        job, answer = send_versions(d, req, run_id, package_sha, late_stages, extras)
    except BaseException:
        (pending_dir(d) / run_id).unlink(missing_ok=True)  # на runner ещё ничего не поставлено
        raise
    if job is None:
        (pending_dir(d) / run_id).unlink(missing_ok=True)
        return None
    began = time.monotonic()
    start_run(d, job, owner_of(req))  # «прогнать» отвечает, когда место на runner взято
    report_place("ok", owner_of(req), waited + time.monotonic() - began, req.place)
    return job, answer


def refuse_secrets(req: Request) -> None:
    """Мимо снимка едут слова ступеней и среда, а путь каталога секретов в приложенном файле снимок не судит."""
    root, values = passport()
    folder = values.get("SECRETS_DIR") or config._места(root, values.get("STATE_DIR", ""))["SECRETS_DIR"]
    words = [str(word) for step in req.stages for word in step.get("команда") or []]
    words += [f"{name}={value}" for name, value in task_environment().items()]
    found = outgoing_secrets.finding(words, folder)
    if found:
        raise Unavailable(f"в команде или среде {found}")
    for path in req.attached:
        if outgoing_secrets.finding([path.read_text(encoding="utf-8")], folder):
            raise Unavailable("снимок с секретом")


def send_versions(d: Door, req: Request, run_id: str, package_sha: str, late_stages, extras) -> tuple:
    """Готовность входа, снимок и версии на runner. Возврат — задание (None — отправлять нечего) и ответ входа."""
    tree = req.tree or d.project
    refuse_secrets(req)
    master = master_entry(d.project)
    answer = ready(d, master)
    subject = req.subject
    if not subject:
        subject = take_snapshot(tree, req.attached)
        if not check_secrets("--range", f"HEAD..{subject}", str(tree), cwd=tree):
            raise Unavailable("снимок с секретом")
    refuse_redirects(tree)
    shas = (("основа", req.base_commit), ("предмет", subject), ("база", req.range_base))
    push_refs(d, tree, "project", {f"refs/runs/{run_id}/{name}": sha for name, sha in shas})
    # Коммит master — из здешнего проекта: у «пробы» tree — снимок, master в нём нет.
    push_refs(d, d.project, "project", {f"refs/runs/{run_id}/вход": master.commit})
    if extras:
        extras(run_id)
    push_refs(d, d.package, "package", {f"refs/runs/{run_id}/пакет": package_sha})
    if late_stages:
        req = req._replace(stages=late_stages())
        if not req.stages:
            return None, answer
        refuse_secrets(req)
    return build_job(d, req, run_id, subject, package_sha, master), answer


def log_root(d: Door) -> Path:
    root, values = passport()
    return Path(values.get("LOG_DIR") or config._места(root)["LOG_DIR"])


def keep_gate_timing(d: Door, folder: Path) -> None:
    """gate.check runner — в журнал gates-timing каталога $LOG_DIR/runner/: читатели длительностей не
    смешают скорости машин (§5.2). Запись — через events.emit; каталог журнала подменяется только
    на время записи, состояние журналов остаётся общим."""
    rows = folder / "gates-timing.jsonl"
    if not rows.is_file():
        return
    saved = {k: os.environ.get(k) for k in ("HARNESS_LOG_DIR", "HARNESS_EVENTS_STATE")}
    target = log_root(d) / "runner"
    target.mkdir(parents=True, exist_ok=True)
    os.environ.update(HARNESS_EVENTS_STATE=events.state_dir(), HARNESS_LOG_DIR=str(target))
    try:
        for line in rows.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
                events.emit(SRC, row["event"], row["outcome"], journal="gates-timing", data=row.get("data"),
                            at=row.get("ts"))
            except (ValueError, KeyError, TypeError):
                continue  # строка коробки без события — не журнал
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def check_gate_stages(req: Request, summary: dict) -> None:
    """Итог «готов» без ступени или без её кода — не зелёный: клиент уйдёт на здешний путь."""
    got = {step.get("имя"): step for step in summary.get("ступени", []) if isinstance(step, dict)}
    for step in req.stages:
        name = step["имя"]
        code = got.get(name, {}).get("код")
        if not isinstance(code, int):
            raise Unavailable(f"итог runner неполный: нет ступени {name} с кодом")
        if code:
            return  # красная ступень останавливает коробку: следующие не шли, и это не дыра


def run(d: Door, req: Request, extras=None, verdict_of=None) -> int:
    """Одна дорога на ворота, мутации, пробы и типовую: версия → задание → опрос → итог."""
    job, _ = submit_job(d, req, extras=extras)
    run_id = job["id"]
    emit_runner("runner.start", "ok", {"id": run_id})
    began, verdict = time.monotonic(), "error"
    try:
        wait_for_result(d, run_id)
        try:
            summary = receive_result(d, job, req.out_dir)
        finally:
            (pending_dir(d) / run_id).unlink(missing_ok=True)
        if summary.get("исход") in ("готов", "предел"):
            verdict = "ok"
    finally:
        emit_runner("runner.end", verdict, {"id": run_id, "секунд": round(time.monotonic() - began, 1),
                                            "исход": summary.get("исход") if verdict == "ok" else "error"})
    if req.kind == "ворота":
        keep_gate_timing(d, req.out_dir)
    outcome = summary.get("исход")
    answer = {"машина": "runner", "исход": outcome, "ступени": summary.get("ступени", [])}
    if outcome == "предел":
        print(json.dumps({**answer, "причина": "не дошли"}, ensure_ascii=False))
        return LIMIT
    if outcome != "готов":
        raise Unavailable(f"итог runner битый: исход {outcome!r}")
    if req.kind == "ворота":
        check_gate_stages(req, summary)
    if verdict_of:
        return verdict_of(summary, req.out_dir)
    print(json.dumps(answer, ensure_ascii=False))
    return 0


STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)


def with_door(action) -> int:
    """Дверь закрыта — тихо 10; иначе сироты, затем действие; недоступность — строка и событие, код 10."""
    d = door()
    if d is None:
        return UNAVAILABLE

    def stop(number, _frame) -> None:
        for other in STOP_SIGNALS:
            signal.signal(other, signal.SIG_IGN)  # второй сигнал не обрывает снятие задания
        raise Cancelled(number)

    for number in STOP_SIGNALS:
        if signal.getsignal(number) is not signal.SIG_IGN:  # nohup вызывающего остаётся в силе
            signal.signal(number, stop)
    try:
        cancel_orphans(d)
        return action(d)
    except Cancelled as why:
        cancel_own(d)
        return 128 + why.args[0]
    except PlaceBusy:
        return NO_PLACE
    except ForeignVersion as why:
        print(f"runner не звался: {why} — прогон локально", file=sys.stderr)
        return UNAVAILABLE
    except Unavailable as why:
        return fallback(str(why), why.advice)
    except OSError as why:
        return fallback(str(why))


def parse_request(kind: str, argv: list[str]) -> tuple[Request, bool]:
    """Запрос и признак тени: тень отправляет задание и не берёт итог, потому --итог-в ей не нужен."""
    parser = argparse.ArgumentParser(prog=f"remote-run.py {kind}")
    parser.add_argument("--ступени")
    if kind == "ворота":
        parser.add_argument("--тень", action="store_true")
        parser.add_argument("--фоном", action="store_true")
        parser.add_argument("--итог-в")
        parser.add_argument("--пакет", default="")
        for name in ("основа", "предмет", "база"):
            parser.add_argument(f"--{name}", required=True)
    else:
        parser.add_argument("--итог-в", required=True)
        parser.add_argument("--дерево", required=True)
        parser.add_argument("--ждать-места", type=int)
        parser.add_argument("--знак-места", type=Path)
        parser.add_argument("--билет", default="0-0")
        parser.add_argument("--вне-очереди")
        parser.add_argument("--вложить", type=Path, action="append", default=[])
    args = vars(parser.parse_args(argv))
    shadow = bool(args.get("тень"))
    if not shadow and not (args["итог_в"] and args["ступени"]):
        parser.error("нужны --ступени и --итог-в (или --тень)")
    stages = json.loads(args["ступени"]) if args["ступени"] else []
    out_dir = Path(args["итог_в"]) if args["итог_в"] else None
    if kind == "ворота":
        return Request(kind, None, args["основа"], args["предмет"], args["база"], stages, out_dir, args["пакет"],
                       background=args["фоном"]), shadow
    if args["вне_очереди"] is not None and not args["вне_очереди"].strip():
        parser.error("--вне-очереди: назови причину, она идёт в журнал")
    came, pid = map(int, args["билет"].split("-"))
    tree = Path(args["дерево"])
    head = git_out(tree, "rev-parse", "HEAD")
    stages = [{**step, "команда": ["nice", "-n", "19", *step["команда"]]} if step.get("команда") else step
              for step in stages]
    return Request(kind, tree, head, "", head, stages, out_dir,
                   place=Place(args["ждать_места"], came, pid, args["вне_очереди"] or ""),
                   place_mark=args["знак_места"], attached=tuple(args["вложить"])), shadow


def cmd_run(kind: str, argv: list[str]) -> int:
    req, shadow = parse_request(kind, argv)

    return with_door(lambda d: start_shadow(d, req) if shadow else run(d, req))


def cmd_settle(argv: list[str]) -> int | None:
    if argv and (len(argv) != 2 or argv[0] != "--до"):
        return None
    until = float(argv[1]) if argv else None
    return with_door(lambda d: settle_pairs(d, until))


# ---- тень: пары, сверка, правило флейка (спека §3.1 п. 2, §9.2) ----

PAIR_MAX_AGE_SEC = 86400  # итоги и ссылки runner живут сутки (§3.2): позже итога не будет


def shadow_dir(d: Door) -> Path:
    return d.state_dir / "runner" / "тень"


def write_json(path: Path, data: dict) -> None:
    """Атомарно: сверку и отправку ведут разные процессы."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}")
    temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    temp.rename(path)


def start_shadow(d: Door, req: Request) -> int:
    """Отправить задание тени и НЕ ждать итога. Со stdin приходят строка ступеней (отправка версий
    начата раньше) и строка здешнего вердикта; пара ложится файлом. Пустой вердикт — пара не нужна,
    задание снимается."""
    def read_line() -> list | dict:
        try:
            return json.loads(sys.stdin.readline() or "null")
        except ValueError:
            return None

    sent = submit_job(d, req, late_stages=lambda: read_line() or [])
    if sent is None:
        return 0
    job, answer = sent
    run_id = job["id"]
    verdict = read_line()
    if isinstance(verdict, dict) and verdict:
        write_json(shadow_dir(d) / f"{run_id}.json",
                   {"задание": job, "локально": verdict, "sha_входа": f"{answer.get('sha_якоря')}:{job['вход']['груз_sha']}",
                    "правила_sha": passport_rules_sha()})
        (pending_dir(d) / run_id).unlink(missing_ok=True)
    else:
        cancel(d, run_id)
    return 0


def selection_names(job: dict) -> list:
    return next((step.get("имена", []) for step in job["ступени"] if step["имя"] == "выбор"), [])


def local_results(local: dict, scope: list, here: list) -> tuple[set, dict | None]:
    """Красные pre-commit здешнего вердикта и {имя: красная?} выбора (None — выбор здесь не шёл).
    Судится то, что гнал runner: гейты here (runner.yaml → здесь_pre_commit) коробка не гонит."""
    reds = set(local.get("красные") or [])
    if local.get("ступень") == "pre-commit":
        return reds - set(here), None
    return set(), {name: name in reds for name in local.get("выбор") or [] if name in scope}


def runner_results(summary: dict, names: list) -> tuple[set, dict | None]:
    """Красные pre-commit итога runner и {имя: красная?} выбора (None — выбор не шёл). names —
    выбор задания: runner-run пишет ступень {имя, код, секунд}, своих имён выбора у неё нет."""
    steps = {step["имя"]: step for step in summary.get("ступени", [])}
    pre = steps.get("pre-commit")
    if pre and pre.get("код"):
        return set(pre.get("красные") or []), None
    selection = steps.get("выбор") or {}
    reds = set(selection.get("красные") or [])
    return set(), {name: name in reds for name in names}


def gate_output_parser():
    """Разбор вывода ворот — у очереди слияния (red_names, read_log): вывод runner судится той же
    грамматикой строк, что очередь читает у своих ворот; копия разошлась бы с ней молча."""
    spec = importlib.util.spec_from_file_location("merge_queue_lib", HERE / "merge-queue.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fetch_summary(d: Door, job: dict) -> dict:
    """Итог runner; красным ступеням — «красные» из вывод-<ступень>.log: в ступени.jsonl их нет."""
    with tempfile.TemporaryDirectory(prefix="mq-runner-") as tmp:
        summary = receive_result(d, job, Path(tmp))
        parser = gate_output_parser()
        for step in summary.get("ступени", []):
            if step.get("код"):
                step["красные"] = parser.red_names(parser.read_log(Path(tmp), step["имя"]))
        return summary


def solo_job_request(job: dict, name: str) -> Request:
    ceiling = (job.get("потолки_с") or {}).get("выбор") or 3600
    return Request("ворота", None, job["основа"], job["предмет"], job["база"],
                   [{"имя": "выбор", "имена": [name], "потолок_с": ceiling}], None)


def start_solo(d: Door, job: dict, name: str) -> str:
    """Новое задание на тот же предмет с одной проверкой; задание переживает клиент."""
    solo, _ = submit_job(d, solo_job_request(job, name))
    (pending_dir(d) / solo["id"]).unlink(missing_ok=True)
    return solo["id"]


SOLO_TAIL_BYTES = 64 * 1024


def solo_log_path(d: Door, job: dict, name: str) -> Path:
    """Файл хвоста здешнего соло: в каталоге журналов, не в дереве соло — оно снимается."""
    safe = re.sub(r"[^\w.-]+", "_", name)
    return log_root(d) / "runner" / f"соло-{job.get('id')}-{safe}.log"


def local_solo(d: Door, job: dict, name: str) -> bool:
    """Красна ли проверка здесь: `gates.sh --только <имя>` в дереве на предмет (HEAD — основа).
    Вывод красного соло — доказательство расхождения: хвост stdout+stderr ложится файлом solo_log_path."""
    where = d.project / ".claude" / "worktrees" / f"shadow-{os.getpid()}-{time.time_ns()}"
    git_out(d.project, "worktree", "add", "--detach", str(where), job["основа"])
    try:
        git_out(where, "read-tree", "--reset", "-u", job["предмет"])
        env = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
               "LOG_DIR": str(log_root(d)), "HARNESS_GATE_RANGE": f"{job['база']}..{job['предмет']}"}
        try:
            # --всё — как у runner-run: соло тяжёлой без него «не прогнано» на обеих сторонах.
            done = subprocess.run(["bash", "scripts/gates.sh", "--только", name, "--всё"], cwd=where, env=env,
                                  capture_output=True, timeout=number(d.values, "GATES_RUN_TIMEOUT_SEC", 5400))
            if done.returncode != 0:
                log = solo_log_path(d, job, name)
                log.parent.mkdir(parents=True, exist_ok=True)
                log.write_bytes((done.stdout + done.stderr)[-SOLO_TAIL_BYTES:])
            return done.returncode != 0
        except subprocess.TimeoutExpired:
            return True
    finally:
        git_out(d.project, "worktree", "remove", "--force", str(where))


def count_pair(d: Door, pair: dict, outcome: str = "ok") -> int:
    """Пар с обнуления; правка кода стороны runner (sha_входа) или правил паспорта обнуляет счёт (§9.2).
    Пара чужого ключа, отправленная раньше обнуления, — 0: её итог приходит позже новых (сверка
    идёт по имени файла, а в нём pid), и она не свидетель ни нового ключа, ни повода его сбросить.
    Исход пары (ok/diverge) ложится в счёт: «последние N» иначе не вычислить."""
    path = d.state_dir / "runner" / "тень-счёт.json"
    key = {"sha_входа": pair.get("sha_входа"), "правила_sha": pair.get("правила_sha")}
    born = int(pair["задание"]["id"].rsplit("-", 1)[-1])  # new_run_id: хвост — time_ns отправки
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    if state.get("ключ") != key:
        if born < state.get("с", 0):
            return 0
        state = {"ключ": key, "пар": 0, "с": born, "исходы": []}
    state["пар"] += 1
    state["исходы"] = [*state.get("исходы", []), outcome]
    write_json(path, state)
    return state["пар"]


def emit_runner(event: str, outcome: str, data: dict) -> None:
    events.emit(SRC, event, outcome, journal="runner", data=data)


def conclude(d: Door, path: Path, pair: dict, flakes: dict, diverged: dict) -> None:
    """Суд над парой: события, счёт, пара снята. flakes/diverged — {имя: данные}."""
    run_id = pair["задание"]["id"]
    count = count_pair(d, pair, "diverge" if diverged else "ok")
    if count == 0:  # пара ключа, обнулённого до неё: ни свидетель, ни повод нового ключа
        emit_runner("runner.old-key", "skipped", {"id": run_id, "причина": "старый ключ"})
        path.unlink(missing_ok=True)
        return
    for name, data in flakes.items():
        emit_runner("runner.flake", "ok", {"имя": name, "id": run_id, "пар": count, **data})
    for name, data in diverged.items():
        emit_runner("runner.diverge", "error", {"имя": name, "id": run_id, "пар": count, **data})
    if not flakes and not diverged:
        emit_runner("runner.shadow", "ok", {"id": run_id, "пар": count})
    path.unlink(missing_ok=True)


def expired(pair: dict) -> bool:
    """Пара старше суток по id (хвост — time_ns отправки): runner снял итог и ссылки (§3.2). Возраст файла
    не годится: пару переписывают при каждом заходе."""
    return time.time_ns() - int(pair["задание"]["id"].rsplit("-", 1)[-1]) > PAIR_MAX_AGE_SEC * 10**9


def candidates_of(pair: dict, summary: dict) -> tuple[list, list]:
    """(имена с разным итогом, из них красные pre-commit). У pre-commit соло нет: его имена —
    не проверки gates.sh, расхождение там сразу расхождение. Выбор сравним, только если он шёл
    на обеих сторонах: за красным pre-commit его нет, и «не шёл» — не «зелёный»."""
    scope = selection_names(pair["задание"])
    pre_mine, mine = local_results(pair["локально"], scope, runner_conf()["здесь_pre_commit"])
    pre_theirs, theirs = runner_results(summary, scope)
    pre = sorted(pre_mine ^ pre_theirs)
    if pre or mine is None or theirs is None:
        return pre, pre
    return sorted(n for n in mine.keys() | theirs.keys() if mine.get(n) != theirs.get(n)), []


def open_pair(d: Door, path: Path, pair: dict, summary: dict) -> None:
    """Первый заход: итог runner получен. Совпало — суд; разное в pre-commit — расхождение;
    разное в выборе — соло-задания на runner, пара ждёт их."""
    differ, pre = candidates_of(pair, summary)
    if not differ:
        conclude(d, path, pair, {}, {})
    elif pre:
        conclude(d, path, pair, {}, {n: {"ступень": "pre-commit"} for n in pre})
    else:
        pair["кандидаты"] = {name: start_solo(d, pair["задание"], name) for name in differ}
        write_json(path, pair)


def finish_pair(d: Door, path: Path, pair: dict) -> None:
    """Второй заход: все соло-задания готовы — перегон здесь и сравнение."""
    job, flakes, diverged = pair["задание"], {}, {}
    for name, solo_id in pair["кандидаты"].items():
        solo = {"id": solo_id, "основа": job["основа"], "предмет": job["предмет"]}
        there = runner_results(fetch_summary(d, solo), [name])[1].get(name)
        here = local_solo(d, job, name)
        data = {"локально": here, "runner": there}
        log = solo_log_path(d, job, name)
        if here and log.is_file():
            data["вывод"] = str(log)
        (flakes if there == here else diverged)[name] = data
    conclude(d, path, pair, flakes, diverged)


def settle_pair(d: Door, path: Path) -> None:
    try:
        pair = json.loads(path.read_text(encoding="utf-8"))
        job, run_id = pair["задание"], pair["задание"]["id"]
        if not isinstance(pair["локально"], dict):
            raise TypeError
    except (OSError, ValueError, KeyError, TypeError):
        path.unlink(missing_ok=True)  # битая пара — судить нечем
        return
    waiting = pair.get("кандидаты")
    ids = list(waiting.values()) if waiting else [run_id]
    states = [run_state(d, i) for i in ids]
    if states != ["готов"] * len(ids) and expired(pair):
        # итога и не могло быть: runner снял его по сроку — это не расхождение и не в счёт
        emit_runner("runner.expired", "skipped", {"id": run_id, "причина": "пара старше суток, итога нет"})
        path.unlink(missing_ok=True)
        return
    if "нет такого" in states:
        conclude(d, path, pair, {}, {"прогон": {"причина": "прогон исчез на runner"}})
        return
    if states != ["готов"] * len(ids):
        return
    try:
        if waiting:
            finish_pair(d, path, pair)
            return
        summary = fetch_summary(d, job)
    except Unavailable:
        if expired(pair):
            conclude(d, path, pair, {}, {"прогон": {"причина": "итог runner не получен за сутки"}})
        return
    if summary.get("исход") != "готов":
        conclude(d, path, pair, {}, {"прогон": {"причина": f"исход runner: {summary.get('исход')}"}})
        return
    open_pair(d, path, pair, summary)


def shadow_total(d: Door) -> dict:
    """Критерий выхода тени (§9.2): не меньше порога пар под текущим ключом и ни одного расхождения в
    последних «порог» парах. Порог — данные runner.yaml; счёт хранит исход каждой пары."""
    try:
        state = json.loads((d.state_dir / "runner" / "тень-счёт.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    limit = runner_conf()["тень"]["пар_для_выхода"]
    outcomes = state.get("исходы", [])
    window = outcomes[-limit:]
    series = len(outcomes) - (max((i for i, o in enumerate(outcomes) if o != "ok"), default=-1) + 1)
    bad = window.count("diverge")
    return {"ключ": state.get("ключ"), "пар": state.get("пар", 0), "расхождений_в_последних": bad,
            "чистая_серия": series, "готово": state.get("пар", 0) >= limit and bad == 0, "порог": limit}


def cmd_total(argv: list[str]) -> int | None:
    if argv:
        return None
    d = door()
    if d is None:
        return UNAVAILABLE
    print(json.dumps(shadow_total(d), ensure_ascii=False))
    return 0


def settle_pairs(d: Door, until: float | None = None) -> int:
    """`тень-сверить`: судить законченные пары; незаконченные остаются. Один судья за раз.
    until — только пары, лёгшие до этого времени: цикл очереди судит пары, что были до него,
    а не ту, что кладёт сам."""
    where = shadow_dir(d)
    if not where.is_dir():
        return 0
    with (where / ".lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        for path in sorted(where.glob("*.json")):
            if until is None or path.stat().st_mtime < until:
                settle_pair(d, path)
    return 0


# ---- вид «типовая»: замок 6г на runner — задание вида «пробы», ступень — тело коробки ----

TYPICAL_STAGE = "пробы"
TYPICAL_BODY = ["python3", "scripts/typical-sandbox.py"]
TYPICAL_CEILING_SEC = 5400
TYPICAL_JUDGE_CODES = (0, 1, 2)
TREES_REPO = "деревья.git"
JUDGED_TREE = re.compile(r"^типовая копия: судится дерево ([0-9a-f]+)$", re.MULTILINE)  # пишет typical-sandbox.py
FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)
HARNESS_VERSION = re.compile(r"^версия_харнеса:[ \t]*(.+)$", re.MULTILINE)


def commit_folder(folder: Path, repo: Path, index: Path) -> str:
    """Коммит файлов каталога (прошлый выпуск, выжимка копий): каталог не репозиторий. Свой индекс на
    каталог — иначе файлы первого попали бы во второй."""
    env = clean_git_env(GIT_DIR=str(repo), GIT_WORK_TREE=str(folder), GIT_INDEX_FILE=str(index), **SNAPSHOT_IDENTITY)
    git_out(folder, "add", "-A", ".", env=env)
    return git_out(folder, "commit-tree", git_out(folder, "write-tree", env=env), "-m", folder.name, env=env)


def copies_digest(pages: Path, dest: Path) -> None:
    """Из страниц копий уезжает только «версия_харнеса»: адреса и заметки копий на runner не нужны (И-3)."""
    dest.mkdir()
    for page in sorted(pages.rglob("*.md")):
        head = FRONTMATTER.match(page.read_text(encoding="utf-8"))
        version = HARNESS_VERSION.search(head.group(1)) if head else None
        if version:
            target = dest / page.relative_to(pages)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(f"---\nверсия_харнеса: {version.group(1).strip()}\n---\n", encoding="utf-8")


def build_env(repo: Path, index: Path) -> dict:
    """Git сборки со своим индексом, а новые объекты — в repo: сборку опубликуют, следов в ней не остаётся."""
    return clean_git_env(GIT_OBJECT_DIRECTORY=str(repo / "objects"), GIT_INDEX_FILE=str(index), **SNAPSHOT_IDENTITY)


def build_tree(build: Path, repo: Path, index: Path) -> str:
    """Дерево git из файлов сборки: их судит судья здесь, а HEAD до публикации — ещё прошлый выпуск.

    Состав — как у коммита публикации (`git add -A` поверх её индекса): игнорируемое не едет."""
    shutil.copy2(build / git_out(build, "rev-parse", "--git-path", "index"), index)
    env = build_env(repo, index)
    git_out(build, "add", "-A", env=env)
    return git_out(build, "write-tree", env=env)


def build_commit(build: Path, repo: Path, index: Path) -> str:
    """HEAD сборки, если её файлы ему равны; иначе — снимок файлов с родителем HEAD."""
    tree = build_tree(build, repo, index)
    if tree == git_out(build, "rev-parse", "HEAD^{tree}"):
        return git_out(build, "rev-parse", "HEAD")
    return git_out(build, "commit-tree", tree, "-p", "HEAD", "-m", "снимок сборки для runner",
                   env=build_env(repo, index))


def build_refs(build: Path, head: str) -> dict[str, str]:
    """head, метки и ветки удалённых сборки → имя ссылки прогона; локальные ветки судье не нужны."""
    refs = {"сборка/head": head}
    for line in git_out(build, "for-each-ref", "--format=%(refname) %(objectname)").splitlines():
        name, sha = line.split()
        for prefix, tail in (("refs/tags/", "сборка/tags/"), ("refs/remotes/", "сборка/remotes/")):
            if name.startswith(prefix):
                refs[tail + name[len(prefix):]] = sha
    return refs


def carrier_commit(repo: Path, versions: dict[str, str]) -> str:
    """Коммит-носитель: родители — все версии прогона, ссылки.json называет их. Приёмник runner берёт пять
    имён ссылок, и своя ссылка на каждую версию отвергалась бы; его правка — root на runner."""
    names = subprocess.run(["git", "--git-dir", str(repo), "hash-object", "-w", "--stdin"], check=True, text=True,
                           input=json.dumps(versions, ensure_ascii=False), capture_output=True, env=clean_git_env())
    tree = subprocess.run(["git", "--git-dir", str(repo), "mktree"], check=True, text=True, capture_output=True,
                          input=f"100644 blob {names.stdout.strip()}\tссылки.json\n", env=clean_git_env())
    parents = [part for sha in dict.fromkeys(versions.values()) for part in ("-p", sha)]
    return git_out(repo, "commit-tree", tree.stdout.strip(), *parents, "-m", "версии прогона",
                   env=clean_git_env(**SNAPSHOT_IDENTITY))


def send_trees(d: Door, args: dict, scratch: Path, run_id: str) -> None:
    refuse_redirects(args["новое"])
    repo = scratch / TREES_REPO
    git_out(scratch, "init", "-q", "--bare", str(repo))
    objects = git_out(args["новое"], "rev-parse", "--path-format=absolute", "--git-path", "objects")
    (repo / "objects" / "info" / "alternates").write_text(f"{objects}\n", encoding="utf-8")
    versions = {"старое": commit_folder(args["старое"], repo, scratch / "индекс-старое")}
    pages = args["копии"] or Path(os.path.expanduser(d.values.get("EVOLUTION_DIR") or "/нет-сети")) / "серверы"
    if pages.is_dir():
        copies_digest(pages, scratch / "копии")
        versions["копии"] = commit_folder(scratch / "копии", repo, scratch / "индекс-копии")
    head = build_commit(args["новое"], repo, scratch / "индекс-сборка")
    versions |= {name: git_out(repo, "rev-parse", f"{sha}^{{commit}}")
                 for name, sha in build_refs(args["новое"], head).items()}
    # «база» виду «пробы» не нужна: на её имя, уже занятое HEAD, носитель ложится заменой («+»).
    push_refs(d, repo, "project", {f"refs/runs/{run_id}/база": f"+{carrier_commit(repo, versions)}"})


def typical_verdict(summary: dict, out_dir: Path, build: Path, scratch: Path) -> int:
    """Код ступени — код судьи, вывод судьи — в stdout. Код вне 0/1/2 или суд не над файлами сборки —
    итог неполный: судить здесь."""
    step = next((s for s in summary.get("ступени", []) if s.get("имя") == TYPICAL_STAGE), {})
    if step.get("код") not in TYPICAL_JUDGE_CODES:
        raise Unavailable(f"итог runner неполный: код ступени {TYPICAL_STAGE} {step.get('код')!r}")
    log = out_dir / f"вывод-{TYPICAL_STAGE}.log"
    said = log.read_text(encoding="utf-8") if log.is_file() else ""
    judged = JUDGED_TREE.search(said)
    expected = build_tree(build, scratch / TREES_REPO, scratch / "индекс-сверка")
    if not judged or judged.group(1) != expected:
        raise Unavailable(f"итог runner неполный: судилось дерево {judged.group(1)[:12] if judged else 'без имени'}, "
                          f"а в сборке {expected[:12]}")
    sys.stdout.write(said)
    return step["код"]


def cmd_typical(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="remote-run.py типовая")
    parser.add_argument("--старое", required=True, type=Path)
    parser.add_argument("--новое", required=True, type=Path)
    parser.add_argument("--копии", type=Path)
    parser.add_argument("--потолок-с", type=int, default=TYPICAL_CEILING_SEC)
    args = vars(parser.parse_args(argv))

    def action(d: Door) -> int:
        with tempfile.TemporaryDirectory(prefix="mq-runner-typical-") as tmp:
            scratch = Path(tmp)
            head = git_out(d.project, "rev-parse", "HEAD")
            stage = {"имя": TYPICAL_STAGE, "команда": TYPICAL_BODY, "потолок_с": args["потолок_с"]}
            req = Request("пробы", None, head, "", head, [stage], scratch / "итог")
            return run(d, req, lambda run_id: send_trees(d, args, scratch, run_id),
                       lambda summary, out_dir: typical_verdict(summary, out_dir, args["новое"], scratch))

    return with_door(action)


COMMANDS = {"готов": lambda argv: cmd_ready() if not argv else None,
            "тень-сверить": lambda argv: cmd_settle(argv),
            "тень-итог": lambda argv: cmd_total(argv),
            "ворота": lambda argv: cmd_run("ворота", argv),
            "мутации": lambda argv: cmd_run("мутации", argv),
            "пробы": lambda argv: cmd_run("пробы", argv),
            "типовая": lambda argv: cmd_typical(argv),
            "сироты": lambda argv: with_door(lambda d: ORPHANS_LEFT if orphans(d) else 0)}


def main(argv: list[str]) -> int:
    handler = COMMANDS.get(argv[0]) if argv else None
    result = handler(argv[1:]) if handler else None
    if result is None:
        print(__doc__, file=sys.stderr)
        return 2
    return result


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
