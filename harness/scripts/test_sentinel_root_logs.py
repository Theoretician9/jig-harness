#!/usr/bin/env python3
"""Проба: sentinel сам смотрит журналы root:adm и замечает, что fail2ban никого не банит.

Находка копии: около 870 попыток SSH в сутки, ни одного бана за неделю, и никто не видел —
дверь чтения журналов была, а вызывающего у неё не было.

Стенд — SentinelStand доноса (свои паспорт, LOG_DIR, карта, НАСТОЯЩИЙ писатель тревог).
Дверь журналов — копия настоящей двери, пути /var/log/ в ней заменены каталогом стенда:
разбор судится по тому виду строк, какой оставляет её маска. sudo и tg_send.sh подставные,
вести ложатся в файл стенда.

    python3 scripts/test_sentinel_root_logs.py [раздел…]

Двери мутаций: HARNESS_SENTINEL, ROOT_LOGS_UNDER_TEST, ROOT_LOGS_DOOR_UNDER_TEST.
Последняя строка: `sentinel и журналы root: случаев N, падений F`.
"""
from __future__ import annotations

import datetime
import importlib.util
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "lib"))
import test_alert_task as alerts  # noqa: E402
import test_sentinel_drain as drain  # noqa: E402
from selftest_cases import Cases  # noqa: E402

READER = Path(os.environ.get("ROOT_LOGS_UNDER_TEST") or HERE / "root_logs.py")
DOOR_SOURCE = Path(os.environ.get("ROOT_LOGS_DOOR_UNDER_TEST") or HERE / "read-root-logs.py")
IDLE, SLOW = "sentinel:fail2ban-idle", "root-logs:slow-brute"
REFUSED, NO_RIGHT, NO_DOOR = "root-logs:door-refused", "root-logs:no-right", "root-logs:no-door"
ATTACKER, NEIGHBOUR = "203.0.113.7", "198.51.100.9"
LOGIN = "tajna-stenda"

cases = Cases()
check = cases.check

SUDO = """#!/bin/bash
echo "$*" >> "$STAND/sudo.log"
[ "$1" = -n ] || exit 9
shift
if [ "$1" = -l ]; then exit "${SUDO_L_RC:-0}"; fi
exec "$@"
"""
CHANNEL = """#!/bin/bash
echo "$*" >> "$STAND/channel.log"
[ ! -e "$STAND/channel-broken" ] || exit 1
while [ $# -gt 0 ]; do
    case "$1" in
        --task) key=$2; shift ;;
        --вид) shift ;;
        *) text=$1 ;;
    esac
    shift
done
[ -z "$key" ] || python3 "$PROJECT_DIR/scripts/alert-task.py" --key "$key" --title "$text" --text "$text" </dev/null
"""
REFUSING_DOOR = """#!/bin/bash
echo "журнал $1 не прочитан: Permission denied" >&2
exit 4
"""
LEAKING_DOOR = f"""#!/bin/bash
echo "журнал $1 не прочитан: Invalid user {LOGIN} from {ATTACKER} port 1" >&2
exit 4
"""


def executable(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


class LogsStand(drain.SentinelStand):
    def __init__(self, base: Path):
        super().__init__(base)
        shutil.copy(READER, self.project / "scripts" / "root_logs.py")
        self.logs = base / "var" / "log"
        self.logs.mkdir(parents=True)
        self.door = base / "door"
        self.sudo_rc = 0
        self.clock = datetime.datetime.now() - datetime.timedelta(hours=12)
        self.pid = 1000
        executable(self.bin / "sudo", SUDO)
        executable(self.project / "scripts" / "tg_send.sh", CHANNEL)
        (self.logs / "auth.log").touch()

    def env(self, **extra) -> dict:
        return super().env(STAND=str(self.base), SUDO_L_RC=str(self.sudo_rc),
                           HARNESS_ROOT_LOGS_DOOR=str(self.door),
                           HARNESS_ROOT_LOGS_AUTH=str(self.logs / "auth.log"), **extra)

    def open_door(self) -> None:
        source = DOOR_SOURCE.read_text(encoding="utf-8")
        executable(self.door, source.replace('"/var/log/', f'"{self.logs}/'))

    def moment(self, step: float = 5) -> datetime.datetime:
        self.clock += datetime.timedelta(seconds=step)
        return self.clock

    def rewind(self, **ago) -> None:
        self.clock = datetime.datetime.now() - datetime.timedelta(**ago)

    def rotate(self) -> None:
        """Ротация обоих журналов: прежние строки ушли, fail2ban отметил свою."""
        for name in ("auth.log", "fail2ban.log"):
            (self.logs / name).write_text("", encoding="utf-8")
        self.fail2ban("INFO    rollover performed on /var/log/fail2ban.log")

    def attempts(self, address: str, count: int, iso: bool = True, step: float = 5, login: str = LOGIN) -> None:
        """Попытка — отдельное соединение: две строки одного sshd, как пишет настоящий."""
        with open(self.logs / "auth.log", "a", encoding="utf-8") as log:
            for _ in range(count):
                self.pid += 1
                at = self.moment(step)
                stamp = f"{at:%Y-%m-%dT%H:%M:%S}.123456+05:00" if iso else f"{at:%b} {at.day:2d} {at:%H:%M:%S}"
                head = f"{stamp} host sshd[{self.pid}]:"
                log.write(f"{head} Invalid user {login} from {address} port 4022\n"
                          f"{head} Connection closed by invalid user {login} {address} port 4022 [preauth]\n")

    def mistaken(self, count: int) -> None:
        """Человек ошибся паролем и вошёл тем же соединением."""
        with open(self.logs / "auth.log", "a", encoding="utf-8") as log:
            for _ in range(count):
                self.pid += 1
                head = f"{self.moment():%Y-%m-%dT%H:%M:%S}.123456+05:00 host sshd[{self.pid}]:"
                log.write(f"{head} Failed password for root from {ATTACKER} port 4022 ssh2\n"
                          f"{head} Accepted password for root from {ATTACKER} port 4022 ssh2\n")

    def slow_guest(self) -> None:
        """101 попытка раз в 14 минут: штатный fail2ban (5 отказов за 10 минут) такого не банит."""
        self.rewind(minutes=1430)
        self.fail2ban("INFO    [sshd] Found 192.0.2.1")
        self.attempts(ATTACKER, 101, step=14 * 60)

    def key_robot(self, count: int) -> None:
        """Робот со старым ключом при живом логине: штатный фильтр sshd fail2ban отказом это не считает."""
        with open(self.logs / "auth.log", "a", encoding="utf-8") as log:
            for _ in range(count):
                self.pid += 1
                head = f"{self.moment():%Y-%m-%dT%H:%M:%S}.123456+05:00 host sshd[{self.pid}]:"
                log.write(f"{head} Failed publickey for root from {ATTACKER} port 4022 ssh2: RSA SHA256:{'a' * 43}\n"
                          f"{head} Connection closed by authenticating user root {ATTACKER} port 4022 [preauth]\n")

    def noise(self) -> None:
        """Рост журнала сверх порога осмотра; попыток входа не прибавляет."""
        with open(self.logs / "auth.log", "a", encoding="utf-8") as log:
            for _ in range(700):
                log.write(f"{self.moment():%Y-%m-%dT%H:%M:%S}.123456+05:00 host CRON[77]: "
                          "pam_unix(cron:session): session closed for user root and some padding\n")

    def fail2ban(self, text: str) -> None:
        with open(self.logs / "fail2ban.log", "a", encoding="utf-8") as log:
            log.write(f"{self.moment():%Y-%m-%d %H:%M:%S},123 fail2ban.actions        [8]: {text}\n")

    def lines(self, name: str) -> list:
        path = self.base / name
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def told(self) -> list:
        return [row for row in self.lines("channel.log") if IDLE in row]

    def said(self) -> int:
        log = self.log / "sentinel.log"
        return log.read_text(encoding="utf-8").count("журналы root:") if log.exists() else 0

    def quiet(self) -> tuple:
        """(осмотр дошёл до «чисто» и без карточки медленного, вести владельцу): упавший осмотр — не тишина."""
        clean = "журналы root: чисто" in (self.log / "sentinel.log").read_text(encoding="utf-8")
        return clean and self.state(SLOW) != "КРАСНОЕ", self.lines("channel.log")

    def aged(self, kind: str) -> None:
        """Последняя попытка перебора, по которому стоит тревога, была 25 часов назад."""
        look = self.log / "root-logs-look.json"
        state = json.loads(look.read_text(encoding="utf-8"))
        old = datetime.datetime.now() - datetime.timedelta(hours=25)
        look.write_text(json.dumps({**state, kind: f"{old:%Y-%m-%d %H:%M:%S}"}), encoding="utf-8")

    def state(self, key: str) -> str:
        _, out, _ = self.run("--is-green", key)
        return (out.split() or ["пусто"])[0]


def section_no_door(tmp: Path) -> None:
    print("── двери нет (root-акта ещё не было): одна строка в журнал и тишина ──")
    st = LogsStand(tmp / "no-door")
    st.attempts(ATTACKER, 600)
    first = st.sentinel()
    check("sentinel дошёл до конца, код 0", (0, True), (first["rc"], first["reached_end"]))
    check("первый круг: одна строка в журнале", 1, st.said())
    st.attempts(ATTACKER, 600)
    st.sentinel()
    check("второй круг, журнал вырос: строка не повторена", 1, st.said())
    check("тревоги нет, владельцу ничего, sudo не зван", (False, [], []),
          (st.state(NO_DOOR) == "КРАСНОЕ", st.lines("channel.log"), st.lines("sudo.log")))
    st.open_door()
    st.fail2ban("NOTICE  [sshd] Unban 192.0.2.1")
    st.sentinel()
    check("дверь появилась — осмотр сразу, без роста журнала", True, len(st.lines("sudo.log")) > 0)


def section_refused(tmp: Path) -> None:
    print("── дверь есть и отказала: не молчит; права вернулись — тревога снята ──")
    st = LogsStand(tmp / "refused")
    st.attempts(NEIGHBOUR, 2)
    executable(st.door, REFUSING_DOOR)
    got = st.sentinel()
    check("sentinel дошёл до конца", True, got["reached_end"])
    check("отказ двери — тревога", "КРАСНОЕ", st.state(REFUSED))
    check("отказ назван в журнале sentinel", True, "не прочитан: Permission denied" in got["log"])
    check("владельцу об отказе не пишем: это работа модели", [], st.lines("channel.log"))
    calls = len(st.lines("sudo.log"))
    st.sentinel()
    check("дверь всё ещё отказывает — следующий круг зовёт её снова", True, len(st.lines("sudo.log")) > calls)
    executable(st.door, LEAKING_DOOR)
    got = st.sentinel()
    said = got["log"] + st.map.read_text(encoding="utf-8")
    check("дверь назвала причиной строку журнала — ни логина, ни адреса наружу", (False, False),
          (LOGIN in said, ATTACKER in said))
    st.sudo_rc = 1
    st.sentinel()
    check("правила sudo нет — своя тревога, прежняя снята", ("КРАСНОЕ", "ЗЕЛЁНОЕ"),
          (st.state(NO_RIGHT), st.state(REFUSED)))
    st.sudo_rc = 0
    st.open_door()
    st.fail2ban("NOTICE  [sshd] Unban 192.0.2.1")
    st.sentinel()
    check("дверь починена, журнал не рос — тревога снята", "ЗЕЛЁНОЕ", st.state(NO_RIGHT))
    calls = len(st.lines("sudo.log"))
    st.sentinel()
    check("прочитано и журнал не рос — дверь не зовём", calls, len(st.lines("sudo.log")))


def section_idle(tmp: Path, iso: bool) -> None:
    print(f"── перебор без единого бана: одна весть и карточка; бан — снято (время {'ISO' if iso else 'syslog'}) ──")
    st = LogsStand(tmp / f"idle-{iso}")
    st.open_door()
    st.fail2ban("INFO    [sshd] Found 192.0.2.1")
    st.attempts(ATTACKER, 40, iso)
    st.sentinel()
    check("тревога заведена, карточка есть", ("КРАСНОЕ", 1), (st.state(IDLE), len(st.by_source(IDLE))))
    check("владельцу одна весть, вид — авария", (1, True),
          (len(st.told()), "--вид авария" in "".join(st.told())))
    said = "".join(st.lines("channel.log")) + st.map.read_text(encoding="utf-8")
    check("ни адреса, ни логина из журнала наружу", (False, False), (ATTACKER in said, LOGIN in said))
    st.attempts(ATTACKER, 600, iso)
    st.sentinel()
    check("перебор продолжается, новый осмотр — второй вести нет", 1, len(st.told()))
    check("быстрый перебор медленным не назван", False, st.state(SLOW) == "КРАСНОЕ")
    st.run("--resolve", IDLE)
    st.attempts(ATTACKER, 600, iso)
    st.sentinel()
    check("карточку сняли, перебор идёт — тревога вернулась, весть одна", ("КРАСНОЕ", 1),
          (st.state(IDLE), len(st.told())))
    st.fail2ban(f"NOTICE  [sshd] Ban {ATTACKER}")
    st.noise()
    st.sentinel()
    check("fail2ban забанил — тревога снята", "ЗЕЛЁНОЕ", st.state(IDLE))
    check("о снятии владельцу не пишем", 1, len(st.lines("channel.log")))
    st.attempts(ATTACKER, 600, iso)
    st.sentinel()
    check("банить перестал снова, перерыв вести не вышел: карточка есть, второй вести нет", ("КРАСНОЕ", 1),
          (st.state(IDLE), len(st.told())))


def section_rotation(tmp: Path) -> None:
    print("── ротация не гасит тревогу; гасит бан или сутки без перебора ──")
    st = LogsStand(tmp / "rotation")
    st.open_door()
    st.fail2ban("INFO    [sshd] Found 192.0.2.1")
    st.attempts(ATTACKER, 700)
    st.sentinel()
    st.rotate()
    st.attempts(ATTACKER, 3)
    st.noise()
    st.sentinel()
    check("оба журнала сменились, банов не было — тревога держится", "КРАСНОЕ", st.state(IDLE))
    st.attempts(ATTACKER, 600)
    st.sentinel()
    check("перебор виден снова — весть по-прежнему одна", ("КРАСНОЕ", 1), (st.state(IDLE), len(st.told())))
    st.rotate()
    st.noise()
    st.sentinel()
    st.aged("idle")
    st.sentinel()
    check("сутки без перебора — тревога снята и без роста журнала", "ЗЕЛЁНОЕ", st.state(IDLE))


def section_caught(tmp: Path) -> None:
    print("── аномалия, которую легко принять за здоровье ──")
    broken = {
        "логин каждый раз с новым адресом": lambda st: [
            st.attempts(ATTACKER, 1, login=f"x from 192.0.2.{n} port 1") for n in range(1, 41)],
        "банит другой jail, не sshd": lambda st: (
            st.attempts(ATTACKER, 40), st.fail2ban(f"NOTICE  [nginx-http-auth] Ban {ATTACKER}")),
        "бан был до перебора": lambda st: (
            st.fail2ban(f"NOTICE  [sshd] Ban {NEIGHBOUR}"), st.moment(120), st.attempts(ATTACKER, 40)),
        "после перезапуска вернулся старый бан": lambda st: (
            st.attempts(ATTACKER, 40), st.fail2ban(f"NOTICE  [sshd] Restore Ban {NEIGHBOUR}")),
        "бан записан, но не держит": lambda st: (
            st.attempts(ATTACKER, 10), st.fail2ban(f"NOTICE  [sshd] Ban {ATTACKER}"), st.attempts(ATTACKER, 400),
            st.fail2ban(f"NOTICE  [sshd] {ATTACKER} already banned")),
    }
    for number, (name, fill) in enumerate(broken.items()):
        st = LogsStand(tmp / f"caught-{number}")
        st.open_door()
        st.fail2ban("INFO    [sshd] Found 192.0.2.1")
        fill(st)
        st.sentinel()
        check(f"{name}: тревога и одна весть", ("КРАСНОЕ", 1), (st.state(IDLE), len(st.told())))


def section_slow(tmp: Path) -> None:
    print("── медленный перебор: карточка модели под своим ключом, владельцу ничего ──")
    st = LogsStand(tmp / "slow")
    st.open_door()
    st.slow_guest()

    def seen() -> tuple:
        return st.state(SLOW), st.state(IDLE) == "КРАСНОЕ", st.lines("channel.log")

    st.sentinel()
    check("гость раз в 14 минут: карточка модели, вести нет", ("КРАСНОЕ", False, []), seen())
    said = st.map.read_text(encoding="utf-8")
    check("карточка медленного перебора: ни адреса, ни логина", (False, False), (ATTACKER in said, LOGIN in said))
    st.run("--resolve", SLOW)
    st.noise()
    st.sentinel()
    check("карточку сняли, гость ходит — карточка вернулась", ("КРАСНОЕ", False, []), seen())
    st.rewind(minutes=5)
    st.fail2ban(f"NOTICE  [sshd] Ban {NEIGHBOUR}")
    st.aged("slow")
    st.sentinel()
    check("чужой бан карточку не гасит: гость всё ходит", ("КРАСНОЕ", False, []), seen())
    st.rotate()
    st.noise()
    st.sentinel()
    check("ротация карточку не гасит", ("КРАСНОЕ", False, []), seen())
    st.aged("slow")
    st.sentinel()
    check("сутки без гостя — карточка снята", ("ЗЕЛЁНОЕ", False, []), seen())
    st = LogsStand(tmp / "slow-many")
    st.open_door()
    st.fail2ban("INFO    [sshd] Found 192.0.2.1")
    for number in range(130):
        st.attempts(f"203.0.113.{number % 10}", 1, step=100)
    st.sentinel()
    check("десять адресов, 870 попыток в сутки: карточка модели, вести нет", ("КРАСНОЕ", False, []), seen())
    st = LogsStand(tmp / "slow-healthy")
    st.open_door()
    st.slow_guest()
    st.rewind(hours=3)
    st.fail2ban(f"NOTICE  [sshd] Ban {NEIGHBOUR}")
    st.sentinel()
    check("гость тот же, но fail2ban за эти сутки банил: карточки нет", (False, True, []),
          (st.state(SLOW) == "КРАСНОЕ", *st.quiet()))


def load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def section_address(tmp: Path) -> None:
    print("── судимый адрес — тот, что поставил sshd, а не логин ──")
    reader, door = load(READER, "reader_under_test"), load(DOOR_SOURCE, "door_under_test")
    logins = {
        "обычный логин": "root",
        "чужой адрес и порт": f"x from {NEIGHBOUR} port 1",
        "чужой адрес и rhost=": f"x rhost={NEIGHBOUR} from {NEIGHBOUR} port 1 ssh2",
        "rhost= в конце логина": f"x rhost={NEIGHBOUR}",
        "текст чужого отказа": f"x from {NEIGHBOUR} not allowed because not listed in AllowUsers",
        "целая строка sshd": f"x sshd[1]: Invalid user y from {NEIGHBOUR} port 1 [preauth]",
    }
    counted = (
        "Invalid user {login} from {address} port 4022",
        "Failed password for invalid user {login} from {address} port 4022 ssh2",
        "Failed keyboard-interactive/pam for {login} from {address} port 4022 ssh2",
        "User {login} from {address} not allowed because not listed in AllowUsers",
        "error: maximum authentication attempts exceeded for {login} from {address} port 4022 ssh2 [preauth]",
    )
    ignored = (
        "Failed publickey for {login} from {address} port 4022 ssh2",
        "pam_unix(sshd:auth): authentication failure; logname= uid=0 euid=0 tty=ssh ruser= rhost={address}  user={login}",
        "Connection closed by authenticating user {login} {address} port 4022 [preauth]",
        "Received disconnect from {address} port 4022:11: {login} [preauth]",
    )

    def judged(form: str, login: str) -> list:
        line = "Dec 24 12:00:00 host sshd[7]: " + form.format(login=login, address=ATTACKER)
        masked = door.mask("auth", line.encode()).decode()
        return sorted(reader.attempts(masked, datetime.datetime.min, datetime.datetime.max))

    for name, login in logins.items():
        check(f"{name}: во всех видах отказа адрес настоящий", [[ATTACKER]] * len(counted),
              [judged(form, login) for form in counted])
        check(f"{name}: чего не считает фильтр fail2ban, не считаем и мы", [[]] * len(ignored),
              [judged(form, login) for form in ignored])


def section_undelivered(tmp: Path) -> None:
    print("── весть не ушла: повтор на следующем круге ──")
    st = LogsStand(tmp / "undelivered")
    st.open_door()
    st.fail2ban("INFO    [sshd] Found 192.0.2.1")
    (st.base / "channel-broken").touch()
    st.attempts(ATTACKER, 40)
    st.sentinel()
    check("весть не ушла — карточка модели уже есть", "КРАСНОЕ", st.state(IDLE))
    (st.base / "channel-broken").unlink()
    st.sentinel()
    check("канал ожил, журнал не рос — весть дошла", (2, "КРАСНОЕ"), (len(st.told()), st.state(IDLE)))
    st.sentinel()
    check("дошедшая весть не повторена", 2, len(st.told()))
    st = LogsStand(tmp / "undelivered-rotated")
    st.open_door()
    st.fail2ban("INFO    [sshd] Found 192.0.2.1")
    (st.base / "channel-broken").touch()
    st.attempts(ATTACKER, 40)
    st.sentinel()
    st.rotate()
    st.noise()
    st.sentinel()
    check("весть не ушла, оба журнала сменились — тревога держится", "КРАСНОЕ", st.state(IDLE))
    (st.base / "channel-broken").unlink()
    before = len(st.told())
    st.sentinel()
    st.sentinel()
    check("канал ожил после ротации — весть дошла, и одна", 1, len(st.told()) - before)


def section_quiet(tmp: Path) -> None:
    print("── не аномалия: тишина ──")
    healthy = {
        "попытки с разных адресов, по одной": lambda st: [st.attempts(f"203.0.113.{n}", 1) for n in range(1, 120)],
        "адрес перебора забанен": lambda st: (st.attempts(ATTACKER, 40), st.fail2ban(f"NOTICE  [sshd] Ban {ATTACKER}")),
        "банит один адрес, медленный сосед не забанен": lambda st: (
            st.attempts(ATTACKER, 40), st.attempts(NEIGHBOUR, 40), st.fail2ban(f"NOTICE  [sshd] Ban {ATTACKER}")),
        "19 быстрых попыток": lambda st: st.attempts(ATTACKER, 19),
        "ошибки пароля, затем удачный вход": lambda st: st.mistaken(40),
        "пачка соединений дописалась сразу после бана": lambda st: (
            st.fail2ban(f"NOTICE  [sshd] Ban {ATTACKER}"), st.attempts(ATTACKER, 40, step=0.2),
            st.fail2ban(f"NOTICE  [sshd] {ATTACKER} already banned")),
        "адрес из ignoreip": lambda st: (
            st.attempts(ATTACKER, 40), st.fail2ban(f"INFO    [sshd] Ignore {ATTACKER} by ip")),
    }
    for number, (name, fill) in enumerate(healthy.items()):
        st = LogsStand(tmp / f"quiet-{number}")
        st.open_door()
        st.fail2ban("INFO    [sshd] Found 192.0.2.1")
        fill(st)
        st.sentinel()
        check(f"{name}: осмотр был, вести нет", (True, []), st.quiet())
    st = LogsStand(tmp / "quiet-slow")
    st.open_door()
    st.rewind(days=5, hours=2)
    st.fail2ban("INFO    [sshd] Found 192.0.2.1")
    st.attempts(ATTACKER, 20, step=6 * 3600)
    st.sentinel()
    check("медленный гость, 20 попыток за 5 суток: осмотр был, вести нет", (True, []), st.quiet())
    st = LogsStand(tmp / "quiet-robot")
    st.open_door()
    st.fail2ban("INFO    [sshd] Found 192.0.2.1")
    st.key_robot(200)
    st.sentinel()
    check("робот со старым ключом, 200 обрывов: осмотр был, вести нет", (True, []), st.quiet())
    st = LogsStand(tmp / "quiet-fresh")
    st.open_door()
    st.fail2ban("INFO    [sshd] Found 192.0.2.1")
    st.rewind(seconds=20)
    st.attempts(ATTACKER, 40, step=0.2)
    st.sentinel()
    check("перебор начался секунды назад, fail2ban ещё не успел: вести нет", (True, []), st.quiet())
    st = LogsStand(tmp / "quiet-rotated")
    st.open_door()
    st.attempts(ATTACKER, 40)
    st.fail2ban("INFO    rollover performed on /var/log/fail2ban.log")
    st.sentinel()
    check("перебор был до ротации fail2ban.log, баны остались в старом файле: вести нет", (True, []),
          st.quiet())
    st = LogsStand(tmp / "quiet-absent")
    st.open_door()
    st.attempts(ATTACKER, 40)
    st.sentinel()
    check("fail2ban на машине нет: вести нет, строка в журнале есть", ([], 1), (st.lines("channel.log"), st.said()))


SECTIONS = (("нет двери", section_no_door), ("дверь отказала", section_refused),
            ("перебор, ISO", lambda tmp: section_idle(tmp, True)),
            ("перебор, syslog", lambda tmp: section_idle(tmp, False)),
            ("весть не ушла", section_undelivered), ("ротация", section_rotation),
            ("похоже на здоровье", section_caught), ("медленный перебор", section_slow), ("адрес", section_address), ("не аномалия", section_quiet))


def main() -> int:
    only = sys.argv[1:]  # имена разделов; без доводов — все
    live_before = alerts.sha1(alerts.LIVE_MAP)
    with tempfile.TemporaryDirectory(prefix="sentinel-root-logs-") as tmp:
        for name, section in SECTIONS:
            if only and name not in only:
                continue
            try:
                section(Path(tmp))
            except Exception as error:  # упавший раздел — падение, а не тишина
                check(f"раздел «{name}» дошёл до конца", "дошёл", f"упал: {type(error).__name__}: {error}")
    check("боевая карта не тронута", live_before, alerts.sha1(alerts.LIVE_MAP))
    print(f"sentinel и журналы root: случаев {cases.paths}, падений {cases.failures}")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    drain.off_session()
    sys.exit(main())
