#!/usr/bin/env python3
"""Чтение журналов root:adm root-дверью установщика (read-root-logs), без группы adm.

    root_logs.py <имя> [строк]       журнал или строка «видно меньше: …»; код 0 всегда
    root_logs.py --осмотр            перебор SSH без банов fail2ban; зовёт sentinel каждый круг

Без двери или права работа не падает: вызывающий (панель, отчёт) показывает «видно
меньше», а причина уходит писателю тревог одним из трёх ключей — у каждой своя починка:
  root-logs:no-door        двери нет на машине — нужен root-акт установщика (--resume);
  root-logs:no-right       дверь есть, sudo -n -l её не пускает — правило sudoers не стоит;
  root-logs:door-refused   дверь запущена и отказала — код и разобранная причина в тексте.
Удачное чтение снимает все три.

Осмотр читает журналы, когда auth.log вырос на LOOK_GROWTH_BYTES, дверь только что появилась
или прошлое чтение не удалось. Коды: 0 судить нечего · 10 перебор быстрее порога fail2ban идёт, а
банов нет · 11 чисто. После кода 10 «чисто» значит новый бан sshd или CALM без перебора: ротация,
унёсшая строки перебора, — не выздоровление. В вывод идут счётчики: адреса и имена из журнала
остаются за дверью. Копия без двери — норма до root-акта: одна строка при первом круге, тревоги нет.

Медленный перебор исправный fail2ban не ловит, поэтому кода у него нет: карточка модели
root-logs:slow-brute, снимает её CALM без такого перебора.
Предел: судятся последние LOOK_LINES строк; перебор, вытесненный из них чужими, не виден.

Двери стенда: HARNESS_ROOT_LOGS_DOOR (путь двери), HARNESS_ALERT_TASK (писатель тревог),
HARNESS_ROOT_LOGS_AUTH (журнал, по росту которого идёт осмотр).
"""
from __future__ import annotations

import datetime
import errno
import json
import os
import re
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

DOOR = "/usr/local/lib/harness/read-root-logs"
NO_DOOR, NO_RIGHT, REFUSED = "root-logs:no-door", "root-logs:no-right", "root-logs:door-refused"
KEYS = (NO_DOOR, NO_RIGHT, REFUSED)
SLOW_BRUTE = "root-logs:slow-brute"
DOOR_MISSING_LOG = 3  # код двери «журнала нет на машине» — это не отказ двери
# Причину дверь пишет сама; чужой текст в ней мог бы нести строку журнала с логином (И-3).
DOOR_REASON = re.compile(r"^журнал [\w-]+ не прочитан: (.+)$", re.M)
KNOWN_REASONS = {os.strerror(code) for code in errno.errorcode} | {"не обычный файл"}

AUTH_LOG = "/var/log/auth.log"
# Чтение через sudo само пишет в auth.log около 2 КиБ: порог роста держит эту долю малой.
LOOK_GROWTH_BYTES = 64 << 10
LOOK_LINES = "5000"
# Быстрый перебор: вчетверо выше обычного порога fail2ban (5 отказов за 10 минут).
FAST_CONNECTIONS, FAST_PERIOD = 20, datetime.timedelta(minutes=10)
# Медленный: сумма за сутки по адресам, вернувшимся не меньше STUBBORN раз; разовые гости не в счёт.
SLOW_CONNECTIONS, SLOW_PERIOD, STUBBORN = 100, datetime.timedelta(days=1), 5
# fail2ban банит не мгновенно: ни самые свежие попытки, ни начатые сразу после бана ещё не улика.
SETTLE = datetime.timedelta(minutes=1)
CALM = datetime.timedelta(days=1)
NOTHING_TO_JUDGE, IDLE, CLEAN = 0, 10, 11
SSHD = re.compile(r"(?:\w{3} [ \d]\d [\d:]{8}|\d{4}-\S+) \S+ sshd(?:-session)?\[(\d+)\]: (.*)")
# Отказы, которые считает штатный фильтр sshd fail2ban (mode normal); обрыв, publickey и pam он
# отказом не считает. Логин пишет посторонний, поэтому адрес — последний «from» перед концом строки.
FAILURE = re.compile(
    r"(?:error: )?(?:[Ii]nvalid user|Failed (?!publickey )\S+ for|User|maximum authentication attempts exceeded for)"
    r" (?:.* )?from ([0-9a-f.:]+)(?: port \d+)?(?: ssh2)?(?: \[preauth\]| not allowed because .*)?$")
# «already banned» — не бан, а признак, что прежний не держит.
BAN = re.compile(r"\[[\w-]*ssh[\w-]*\] (?:Increase )?Ban ")
IGNORED = re.compile(r"\[[\w-]*ssh[\w-]*\] Ignore ([0-9a-f.:]+)")
TIME = "%Y-%m-%d %H:%M:%S"


@dataclass
class Seen:
    text: str
    alarm: str | None = None
    reason: str = ""


@dataclass
class Brute:
    start: datetime.datetime
    last: datetime.datetime
    counts: list  # соединений с отказом у каждого адреса

    def __str__(self) -> str:
        return (f"адресов {len(self.counts)}, соединений с отказом {sum(self.counts)}, "
                f"с одного до {max(self.counts)}")


def door() -> str:
    return os.environ.get("HARNESS_ROOT_LOGS_DOOR") or DOOR


def door_reason(stderr: str) -> str:
    said = DOOR_REASON.search(stderr)
    if said and said[1] in KNOWN_REASONS:
        return said[0]
    return "причину дверь не назвала известными словами"


def read(name: str, lines: str = "200") -> Seen:
    path = door()
    if not os.access(path, os.X_OK):
        return Seen("", NO_DOOR, f"двери {path} нет на машине")
    command = [path, name, lines]
    try:
        allowed = subprocess.run(["sudo", "-n", "-l", *command], capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as error:
        return Seen("", NO_RIGHT, f"sudo -n -l не запущен: {error}")
    if allowed.returncode:
        return Seen("", NO_RIGHT, f"sudo -n -l не пускает {path} (код {allowed.returncode})")
    try:
        done = subprocess.run(["sudo", "-n", *command], capture_output=True, timeout=120,
                              encoding="utf-8", errors="replace")  # журнал — не UTF-8 по договору
    except (OSError, subprocess.SubprocessError) as error:
        return Seen("", REFUSED, f"дверь не запущена: {error}")
    if done.returncode == DOOR_MISSING_LOG:
        return Seen("", None, f"журнала {name} нет на машине")
    if done.returncode:
        return Seen("", REFUSED, f"код {done.returncode}: {door_reason(done.stderr)}")
    return Seen(done.stdout)


def _alert(args: list) -> None:
    writer = os.environ.get("HARNESS_ALERT_TASK") or str(Path(__file__).resolve().parent / "alert-task.py")
    command = [writer] if os.environ.get("HARNESS_ALERT_TASK") else [sys.executable, writer]
    try:
        subprocess.run(command + args, capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        pass  # тревога — побочный сигнал; чтение журнала от неё не зависит


def report(seen: Seen, name: str) -> None:
    """Исход — писателю тревог: поднять свой ключ, снять прочие (причина сменилась или ушла)."""
    if seen.alarm:
        _alert(["--key", seen.alarm, "--watcher", "root-logs",
                "--title", f"Журнал {name} не прочитан root-дверью ({seen.alarm.split(':')[1]})",
                "--text", f"{seen.reason}. Агент видит меньше: журналы root:adm закрыты без двери {door()}."])
    for key in KEYS:
        if key != seen.alarm:
            _alert(["--resolve", key])


def moment(line: str) -> datetime.datetime | None:
    """Время строки журнала: ISO, fail2ban или syslog, у которого года нет."""
    now = datetime.datetime.now()
    try:
        if line[:4].isdigit():
            return datetime.datetime.strptime(line[:19].replace("T", " "), TIME)
        at = datetime.datetime.strptime(f"{now.year} {line[:15]}", "%Y %b %d %H:%M:%S")
    except ValueError:
        return None
    return at.replace(year=now.year - 1) if at > now + datetime.timedelta(days=1) else at


def attempts(auth: str, since: datetime.datetime, until: datetime.datetime) -> dict:
    """{адрес: времена соединений с отказом по порядку}; соединение, кончившееся входом, не в счёт."""
    failed, accepted = {}, set()
    for line in auth.splitlines():
        entry = SSHD.match(line)
        at = moment(line) if entry else None
        if at is None or not since <= at <= until:
            continue
        pid, text = entry.groups()
        if text.startswith("Accepted "):
            accepted.add(pid)
        failure = FAILURE.match(text)
        if failure:
            failed.setdefault((failure[1], pid), at)
    times = defaultdict(list)
    for (address, pid), at in failed.items():
        if pid not in accepted:
            times[address].append(at)
    return {address: sorted(at) for address, at in times.items()}


def fast_windows(times: dict) -> dict:
    """{адрес: (начало, конец)} — самое позднее окно быстрее порога fail2ban у каждого адреса."""
    windows = {address: [(first, last) for first, last in zip(at, at[FAST_CONNECTIONS - 1:])
                         if last - first <= FAST_PERIOD] for address, at in times.items()}
    return {address: found[-1] for address, found in windows.items() if found}


def slow_brute(times: dict, now: datetime.datetime) -> Brute | None:
    recent = [[one for one in at if now - one <= SLOW_PERIOD] for at in times.values()]
    stubborn = [at for at in recent if len(at) >= STUBBORN]
    if sum(map(len, stubborn)) < SLOW_CONNECTIONS:
        return None
    return Brute(min(at[0] for at in stubborn), max(at[-1] for at in stubborn), list(map(len, stubborn)))


def judge_fast(brute: Brute | None, last_ban: datetime.datetime, held: datetime.datetime | None) -> tuple:
    """(код, строка, время последнего перебора без банов); held — это время с прошлого осмотра."""
    if brute and last_ban < brute.start - SETTLE:
        return IDLE, f"перебор SSH идёт, а fail2ban не банит: {brute}, банов sshd с начала перебора нет", brute.last
    if held and last_ban <= held and datetime.datetime.now() - held < CALM:
        return NOTHING_TO_JUDGE, "перебора в окне нет, но и бана после прошлого не было: тревога держится", held
    return CLEAN, "чисто: перебор был, fail2ban банит" if brute else "чисто: быстрого перебора нет", None


def judge_slow(brute: Brute | None, last_ban: datetime.datetime,
               held: datetime.datetime | None) -> datetime.datetime | None:
    """Карточка медленного перебора; ответ — время его последней попытки, пока карточка стоит.

    Заводится, если за это время банов не было вовсе; стоящую чужой бан не снимает: гость всё ходит.
    """
    if brute and (held or last_ban < brute.start):
        _alert(["--key", SLOW_BRUTE, "--title", "Медленный перебор SSH: fail2ban при своих порогах его не ловит",
                "--text", f"За сутки: {brute}. Пороги fail2ban рассчитаны на частые отказы: о его поломке это не "
                          "говорит. Решить: удлинить findtime, закрыть вход по паролю или оставить как есть."])
        return brute.last
    if held and datetime.datetime.now() - held < CALM:
        return held
    _alert(["--resolve", SLOW_BRUTE])
    return None


def judge(auth: str, bans: str, held: dict) -> tuple:
    """(код, строка, held): held — {вид перебора: время последней попытки, пока тревога стоит}.

    Попытки судятся с начала fail2ban.log: баны до его ротации остались в старом файле.
    """
    now, rows = datetime.datetime.now(), bans.splitlines()
    since = next(filter(None, map(moment, rows)), datetime.datetime.min)
    ignored = set(IGNORED.findall(bans))
    times = {address: at for address, at in attempts(auth, since, now - SETTLE).items() if address not in ignored}
    last_ban = max(filter(None, map(moment, filter(BAN.search, rows))), default=datetime.datetime.min)
    windows = fast_windows(times)
    fast = Brute(*max(windows.values()), [len(times[address]) for address in windows]) if windows else None
    slow = slow_brute({address: at for address, at in times.items() if address not in windows}, now)
    code, text, idle = judge_fast(fast, last_ban, held["idle"])
    return code, text, {"idle": idle, "slow": judge_slow(slow, last_ban, held["slow"])}


def remembered(state_file: Path) -> dict:
    try:
        return json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def auth_size() -> int:
    try:
        return os.stat(os.environ.get("HARNESS_ROOT_LOGS_AUTH") or AUTH_LOG).st_size
    except OSError:
        return 0


def due(before: dict, has_door: bool, size: int, held: dict) -> bool:
    if before.get("door") != has_door:
        return True
    last = before.get("size", 0)
    grown = size - last if size >= last else size  # меньше прежнего — журнал сменила ротация
    calm = any(at and datetime.datetime.now() - at >= CALM for at in held.values())
    return has_door and (grown >= LOOK_GROWTH_BYTES or calm)


def look(held: dict) -> tuple:
    """(прочитано ли, код, строка, held) — отказавшее чтение повторит следующий круг."""
    logs = {name: read(name, LOOK_LINES) for name in ("auth", "fail2ban")}
    name = next((name for name, seen in logs.items() if seen.alarm), "auth")
    report(logs[name], name)
    unseen = next((seen.reason for seen in logs.values() if seen.reason), "")
    if unseen:
        return not logs[name].alarm, NOTHING_TO_JUDGE, f"видно меньше: {unseen}", held
    return True, *judge(logs["auth"].text, logs["fail2ban"].text, held)


def watch() -> int:
    state_file = Path(os.environ["LOG_DIR"]) / "root-logs-look.json"
    before = remembered(state_file)
    held = {kind: moment(before.get(kind) or "") for kind in ("idle", "slow")}
    has_door, size = os.access(door(), os.X_OK), auth_size()
    if not due(before, has_door, size, held):
        return NOTHING_TO_JUDGE
    if has_door:
        done, code, text, held = look(held)
    else:
        done, code, text = True, NOTHING_TO_JUDGE, f"видно меньше: двери {door()} нет, её ставит root-акт установщика"
    if done:
        state = {"door": has_door, "size": size,
                 **{kind: at.strftime(TIME) if at else "" for kind, at in held.items()}}
        state_file.write_text(json.dumps(state), encoding="utf-8")
    print(text)
    return code


def main(argv: list) -> int:
    if argv == ["--осмотр"]:
        return watch()
    if not 1 <= len(argv) <= 2:
        print(__doc__, file=sys.stderr)
        return 2
    name = argv[0]
    seen = read(name, *argv[1:])
    report(seen, name)
    if seen.text:
        sys.stdout.write(seen.text)
    else:
        print(f"видно меньше: {name} — {seen.reason}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
