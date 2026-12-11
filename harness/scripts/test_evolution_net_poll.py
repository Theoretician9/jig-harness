#!/usr/bin/env python3
"""Проба опроса сети копий раз в минуту — написана ДО кода.

Что охраняется. Владелец 24.11: «почему так долго 10-11 минут?» — письмо копии
ждало тика читателя на кроне */15. Спека обмена (.tasks/hr.inter-server-messaging/
spec.md, шаг 0 и таблица «Скорость»): cron раз в минуту, в начале тика случайный
сон 0–12 с, дешёвый `ls-remote`; fetch и суд — только при сдвиге sha ветки; flock —
один тик за раз; p50 доставки ≤ 90 с.

Стенд — стенд пробы сети (test_evolution_net.py: голый file://-«хостинг», ключи
ssh-keygen, свои LOG_DIR, STATE_DIR, состояние, карта). Сеть копий и второй сервер
не участвуют. Вызовы git читателя считает обёртка `git` первой в PATH стенда:
строка «<ppid> <подкоманда>» на вызов; файл slow — ls-remote и fetch спят 4 с.

    python3 scripts/test_evolution_net_poll.py

Двери мутаций: HARNESS_EVOLUTION_NET (evolution-net.py под пробой),
HARNESS_PROCESS_LIBRARY (библиотека процессов), HARNESS_SYSTEM_JOBS (расписание).
Дверь сна: EVOLUTION_POLL_JITTER_MAX_S=0 — стенд не ждёт случайный сон тика.
Последняя строка: `evolution-net --опрос: случаев N, падений F`.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "lib"))
import test_evolution_net as net  # noqa: E402
from selftest_cases import Cases  # noqa: E402

LIBRARY = Path(os.environ.get("HARNESS_PROCESS_LIBRARY") or ROOT / "harness/config/process-library.yaml")
JOBS = Path(os.environ.get("HARNESS_SYSTEM_JOBS") or ROOT / "harness/config/system-jobs.yaml")
JOB = "evolution-net-reader"
EVERY_MINUTE = "* * * * *"
SLOW_S = 4
NETWORK = ("fetch", "ls-remote")

cases = Cases()
check = cases.check


def library_schedule() -> str:
    data = yaml.safe_load(LIBRARY.read_text(encoding="utf-8")) or {}
    procs = data.get("процессы") or data
    job = procs.get(JOB) if isinstance(procs, dict) else None
    return str((job or {}).get("расписание", "задания нет"))


def jobs_schedule() -> str:
    data = yaml.safe_load(JOBS.read_text(encoding="utf-8")) or {}
    found = [j for j in data.get("задания") or [] if j.get("имя") == JOB]
    return str(found[0].get("расписание")) if found else "задания нет"


class GitSpy:
    """Обёртка git первой в PATH стенда: журнал вызовов и замедление сети."""

    def __init__(self, st) -> None:
        self.log = st.root / "git-calls.log"
        self.slow = st.root / "git-slow"
        real = shutil.which("git")
        wrapper = st.root / "bin" / "git"
        wrapper.write_text(
            "#!/bin/bash\n"
            "sub=''; skip=0\n"
            'for a in "$@"; do\n'
            '  if [ "$skip" = 1 ]; then skip=0; continue; fi\n'
            '  case "$a" in -C|-c) skip=1 ;; -*) ;; *) sub="$a"; break ;; esac\n'
            "done\n"
            f'printf \'%s %s\\n\' "$PPID" "$sub" >> "{self.log}"\n'
            f'if [ -e "{self.slow}" ] && {{ [ "$sub" = fetch ] || [ "$sub" = ls-remote ]; }}; then sleep {SLOW_S}; fi\n'
            f'exec "{real}" "$@"\n', encoding="utf-8")
        wrapper.chmod(0o755)

    def reset(self) -> None:
        self.log.unlink(missing_ok=True)

    def calls(self, pid: int | None = None) -> list:
        if not self.log.exists():
            return []
        pairs = [line.split(" ", 1) for line in self.log.read_text(encoding="utf-8").splitlines() if " " in line]
        return [sub for ppid, sub in pairs if pid is None or ppid == str(pid)]

    def count(self, sub: str, pid: int | None = None) -> int:
        return self.calls(pid).count(sub)


def copy_env(copy) -> dict:
    return copy.st.env(copy.conf, HARNESS_INSTALL_CONF=str(copy.install), EVOLUTION_STATE=str(copy.state),
                       LOG_DIR=str(copy.log), STATE_DIR=str(copy.state_dir), HARNESS_DEVMAP=str(copy.map),
                       EVOLUTION_POLL_JITTER_MAX_S="0")


def start_tick(copy) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, str(net.SCRIPT), "--читать"], env=copy_env(copy),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=copy.st.root)


def tick(copy) -> net.Result:
    proc = start_tick(copy)
    out, err = proc.communicate(timeout=300)
    return net.Result(proc.returncode, out, err)


def letter(st, keys, gist: str) -> str:
    return st.add({net.mail_path(net.MAIL_A, net.MAIL_B, gist):
                   net.entry(net.MAIL_A, "вопрос", to=net.MAIL_B, body=net.MAIL_BODY)}, keys.x)


def mark_time(copy) -> float:
    try:
        return (copy.heartbeat / "evolution-net").stat().st_mtime
    except OSError:
        return 0.0


def case_schedule() -> None:
    # P1 — краснеет, пока в библиотеке процессов (источник расписания) */15
    check("P1 библиотека процессов: evolution-net-reader раз в минуту", EVERY_MINUTE, library_schedule())
    # P2 — краснеет, если system-jobs.yaml (его ставит в cron шаг установки) не пересобран
    check("P2 system-jobs.yaml: evolution-net-reader раз в минуту", EVERY_MINUTE, jobs_schedule())


def case_poll(base: Path, keys) -> None:
    st, _a, b = net.mail_stand(base, keys, "poll")
    spy = GitSpy(st)
    first = tick(b)
    check("P0 первый тик копии → код 0 (стенд годен)", (0, True), (first.rc, first.clean))
    spy.reset()
    mark_before = mark_time(b)
    time.sleep(1.1)
    idle = tick(b)
    # P3 — краснеет, пока тик делает fetch без сдвига sha удалённой ветки
    check("P3 без сдвига sha: код 0, fetch 0", (0, 0), (idle.rc, spy.count("fetch")))
    # P4 — краснеет, если тик ничего не спросил у удалённого (вечное «нет сдвига»)
    check("P4 без сдвига sha: ls-remote спрошен", True, spy.count("ls-remote") >= 1)
    # P5 — краснеет, если ранний выход «нет сдвига» не ставит метку пульса: сторож
    # меток назвал бы живой читатель мёртвым
    check("P5 без сдвига sha: метка пульса обновлена", True, mark_time(b) > mark_before)
    spy.reset()
    inbox_before = len(b.inbox())
    letter(st, keys, "poll")
    moved = tick(b)
    # P6 — краснеет, если сдвиг sha не ведёт к fetch и доставке за один заход
    check("P6 сдвиг sha: код 0, fetch 1, письмо во входящих за один тик, last_seen = main",
          (0, 1, inbox_before + 1, st.remote_main()),
          (moved.rc, spy.count("fetch"), len(b.inbox()), b.read_state().get("last_seen")))


def case_lock(base: Path, keys) -> None:
    st, _a, b = net.mail_stand(base, keys, "lock")
    spy = GitSpy(st)
    tick(b)
    inbox_before = len(b.inbox())
    letter(st, keys, "lock")
    spy.reset()
    spy.slow.touch()
    first = start_tick(b)
    deadline = time.time() + 60
    while time.time() < deadline and not any(spy.count(sub, first.pid) for sub in NETWORK):
        time.sleep(0.1)
    check("L0 первый заход дошёл до сети (стенд годен)", True, any(spy.count(sub, first.pid) for sub in NETWORK))
    began = time.time()
    second = start_tick(b)
    out2, err2 = second.communicate(timeout=300)
    took = time.time() - began
    out1, err1 = first.communicate(timeout=300)
    # L1 — краснеет без замка: второй заход тоже идёт в сеть (минутный крон копит процессы)
    check("L1 второй заход при живом первом: в сеть не ходил", 0,
          sum(spy.count(sub, second.pid) for sub in NETWORK))
    # L2 — краснеет, если второй заход ждёт замок, а не уходит сразу
    check(f"L2 второй заход ушёл быстрее {SLOW_S - 1} с", True, took < SLOW_S - 1)
    # L3 — краснеет, если занятый замок — отказ (код не 0) или падение
    check("L3 второй заход: код 0, без трассировки", (0, True),
          (second.returncode, net.Result(second.returncode, out2, err2).clean))
    # L4 — краснеет, если первый заход сломан соседом или письмо легло дважды
    check("L4 первый заход: код 0, письмо доставлено ровно один раз", (0, inbox_before + 1),
          (first.returncode, len(b.inbox())))


def case_first_lock(base: Path, keys) -> None:
    st, _a, b = net.mail_stand(base, keys, "first-lock")
    b.state.parent.rmdir()
    spy = GitSpy(st)
    spy.slow.touch()
    first = start_tick(b)
    deadline = time.time() + 60
    while time.time() < deadline and not any(spy.count(sub, first.pid) for sub in NETWORK):
        time.sleep(0.1)
    second = start_tick(b)
    second.communicate(timeout=300)
    first.communicate(timeout=300)
    # L5 — краснеет, если первый тик установки (каталога состояния ещё нет) идёт без замка:
    # он создаёт каталог, и следующий минутный тик берёт замок рядом с ним и идёт в сеть
    check("L5 первый тик без каталога состояния: второй заход в сеть не ходил", 0,
          sum(spy.count(sub, second.pid) for sub in NETWORK))


def case_tree(base: Path, keys) -> None:
    """Карточка hr.net-clone-sees-origin (11.12): находка sample-34 9051325 судима и принята
    читателем, но в рабочем дереве клона её нет — fetch двигает только
    refs/remotes/origin/main, локальный main и дерево стоят с 28.11, а люди, агенты и
    check-typical-copy.py читают файлы из дерева EVOLUTION_DIR."""
    st = net.Stand(base, keys)
    first = st.tick()
    check("T0 первый тик хозяина → код 0 (стенд годен)", (0, True), (first.rc, first.clean))
    found = "находки/HarnessX/2026-12-11-tree-sees-origin.md"
    body = net.entry("HarnessX", "косяк", "3")
    sha = st.add({found: body}, keys.x)
    moved = st.tick()
    # T1 — краснеет, если свежий подписанный коммит origin не судим и не принят за один проход
    check("T1 один проход: код 0, судимо 1, принято 1, last_seen = main",
          (0, 1, 1, sha), (moved.rc, moved.summary.get("судимо"), moved.summary.get("принято"),
                           st.read_state().get("last_seen")))
    seen = st.clone / found
    # T2 — краснеет, пока принятый файл виден только по ссылке origin/main, а не в дереве клона
    in_tree = "файла в дереве нет" if not seen.is_file() else \
        "те же байты" if seen.read_bytes() == body else "другие байты"
    check("T2 принятая находка видна в рабочем дереве клона", "те же байты", in_tree)
    rogue = "находки/HarnessX/2026-12-11-tree-unsigned.md"
    st.add({rogue: net.entry("HarnessX", "косяк", "3")}, None)
    refused = st.tick()
    # T3 — краснеет, если дерево двигают голым checkout origin/main: отвергнутое легло бы рядом с принятым
    check("T3 отвергнутый (без подписи) коммит: отвергнуто 1, файла в дереве нет",
          (1, False), (refused.summary.get("отвергнуто"), (st.clone / rogue).exists()))
    stale, draft = st.clone / "находки/HarnessX/было-в-main.md", st.clone / "черновик.md"
    for path in (stale, draft):
        path.write_text("не принято\n", encoding="utf-8")
    net.git(st.clone, "add", str(stale.relative_to(st.clone)))   # отслеживался со старого main клона
    laid = seen.stat().st_mtime_ns
    idle = st.tick()
    # T4 — краснеет, если проход без новых коммитов переписывает все файлы дерева (крон раз в минуту:
    # каждую минуту сотни файлов и mtime-шум для всех, кто следит за деревом)
    check("T4 проход без сдвига: код 0, файл принятого не переписан", (0, laid),
          (idle.rc, seen.stat().st_mtime_ns))
    # T5 — краснеет, если отслеживавшийся, но не принятый файл остаётся в дереве, или если
    # выкладка убирает неотслеживаемое (черновик человека в клоне)
    check("T5 отслеживавшийся не принятый убран, неотслеживаемый черновик цел", (False, True),
          (stale.exists(), draft.exists()))
    marker = st.root / "filter-ran"
    net.git(st.clone, "config", "filter.evil.smudge", f"touch {marker}; cat")
    (st.clone / ".git/info/attributes").write_text("* filter=evil\n", encoding="utf-8")
    st.add({"находки/HarnessX/2026-12-11-tree-filter.md": net.entry("HarnessX", "косяк", "3")}, keys.x)
    filtered = st.tick()
    # T6 — краснеет, если filter.* в конфиге клона не отказ: выкладка исполнила бы чужую команду
    check("T6 filter.* в конфиге клона → код 2, фильтр не исполнен", (2, False),
          (filtered.rc, marker.exists()))
    net.git(st.clone, "config", "--unset", "filter.evil.smudge")
    net.git(st.clone, "config", "core.fsmonitor", f"touch {marker}; true")
    watched = st.tick()
    # T6b — краснеет, если core.fsmonitor не отказ: ls-files и read-tree выкладки исполняют его команду
    check("T6b core.fsmonitor в конфиге клона → код 2, команда не исполнена", (2, False),
          (watched.rc, marker.exists()))


def case_copy_tree(base: Path, keys) -> None:
    """Тот же шаг у копии (EVOLUTION_ROLE=copy): её проход кончается в finish_copy_pass."""
    st, _a, b = net.mail_stand(base, keys, "copy-tree")
    tick(b)
    letter(st, keys, "tree")
    moved = tick(b)
    mail = b.clone / net.mail_path(net.MAIL_A, net.MAIL_B, "tree")
    # T7 — краснеет, если проход копии не выкладывает принятое в дерево своего клона
    check("T7 копия: код 0, принятое письмо лежит в дереве клона копии", (0, True), (moved.rc, mail.is_file()))


def main() -> int:
    check(f"скрипт под пробой есть: {net.SCRIPT.name}", True, net.SCRIPT.is_file())
    case_schedule()
    with tempfile.TemporaryDirectory(prefix="evolution-net-poll-") as tmp:
        keys = net.Keys(Path(tmp) / "keys")
        for name, case in (("poll", case_poll), ("lock", case_lock), ("first-lock", case_first_lock),
                           ("tree", case_tree), ("copy-tree", case_copy_tree)):
            try:
                case(Path(tmp) / name, keys)
            except Exception as error:  # падение случая — провал, а не тишина
                check(f"случай {name} дошёл до конца", "дошёл", f"упал: {type(error).__name__}: {str(error)[:160]}")
        live = net.read_bytes(net.LIVE_MAP) or b""
        check("sha коммитов стенда в боевой карте нет", [], [s for s in net.stand_commits() if s.encode() in live])
    print(f"evolution-net --опрос: случаев {cases.paths}, падений {cases.failures}")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
