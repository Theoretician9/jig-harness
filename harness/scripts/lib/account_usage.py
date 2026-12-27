"""Замер окон 5ч/7д каждого профиля командой /usage самого Claude Code.

Зачем. Окна виджета видны только у аккаунта, на котором идёт работа; владелец
22.12.2026 просил актуальное состояние всех одинаково.

Как. /usage с окнами рисует только интерактивный режим (`-p` печатает расход
сессии), поэтому CLI поднимается в своём tmux (-L), в пустом каталоге, со своим
CLAUDE_CONFIG_DIR и ключом самого профиля; вход смены не участвует.

Цена. У ключа setup-token область только user:inference, и окна на экран приходят
из заголовков ответа на quota_check — его CLI шлёт сам при каждом запуске: haiku,
max_tokens 1, сообщение «quota» (замер 22.12.2026, Claude Code 2.1.354). Это запрос
к модели, и он может запустить 5-часовое окно аккаунта, поэтому в пакете замер
выключен (ACCOUNT_USAGE_MEASURE=0): включает его владелец копии.

Срок. Аккаунт, на котором идёт смена, меряется чаще остальных (владелец 22.12.2026:
«Замер каждый час на остальных На действующем аккаунте чаще через /usage»).

Не оплачен. Экран «No usage limits to show» одинаков у неоплаченного профиля, у
негодного ключа и при сетевом сбое, а `claude auth status` у оплаченного и
неоплаченного совпадает (снято 22.12.2026, 2.1.354). Журнал CLI (--debug-file) даёт
код: 401 — ключ не принят, 403 — лишь подозрение: так же отвечают прокси и блок
региона, а ответа на quota_check и организации в журнале нет. Поэтому при 403 тот же
CLI зовётся с -p, и судит его поле error: oauth_org_not_allowed — подписка отказала
самой организации, authentication_failed — 403 пришёл не от имени аккаунта. Отказ
сервера токенов не тратит. 403 двоим сразу или действующему — сеть; весть — после
UNPAID_PASSES доказанных отказов подряд.

Неузнанный экран — «нет замера», не ноль. Ключ живёт только в окружении процесса.
"""
import datetime as dt
import fcntl
import itertools
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import accounts  # noqa: E402
import config  # noqa: E402

SCRIPTS = Path(accounts.__file__).resolve().parent.parent
STORE_NAME = "usage-measures.json"
DEFAULT_PERIOD_MIN = 60
DEFAULT_ACTIVE_PERIOD_MIN = 15
SECTIONS = {"Current session": "five_hour", "Current week (all models)": "seven_day"}
WINDOW_S = {"five_hour": 5 * 3600, "seven_day": 7 * 86400}
EXIT_S = 8                         # timeout добивает claude через 5 с
SLACK_S = 600                      # экран округляет время сброса
READY = re.compile(r"^\s*❯(?!\s*\d\.)", re.MULTILINE)    # строка ввода, а не пункт меню
TYPED = re.compile(r"^\s*❯.*/usage", re.MULTILINE)      # команда стоит в строке ввода
USED = re.compile(r"(?<![\d.,])(\d+(?:[.,]\d+)?)% used\s*$")
PERCENT = re.compile(r"\d\s*(?:%|percent\b)|[█▌]")        # доля, записанная не так, как ждёт USED
LIMIT = re.compile(r"[█▌]|% used\s*$|^Resets ")            # такая строка бывает только в разделе лимита
TABS = re.compile(r"Settings\s+Status\s+Config\s+Usage\b")    # верх панели: выше срезанного не видно
OTHER_WEEK = re.compile(r"Current week \(")               # неделя одной модели: не наша, но узнана
RESETS = re.compile(r"^Resets (?:([A-Z][a-z]{2}) (\d{1,2}), (?:(\d{4}), )?)?(\d{1,2})(?::(\d{2}))?(am|pm) \(([\w/+-]+)\)")
NO_LIMITS = "No usage limits to show for this sign-in"
REFUSED = re.compile(r"Policy limits: fetch failed \(auth (401|403)\)")
UNPAID = "cli_auth_403"
LOGIN_REFUSED = "cli_auth_401"
UNPAID_PASSES = 2
ACCOUNT_REFUSED = "oauth_org_not_allowed"
FOREIGN_403 = "сервер ответил 403, но не от имени аккаунта: сеть или прокси"
SHARED_403 = "403 получили сразу несколько аккаунтов или действующий: похоже на сеть"
PREFIX = "harness-usage-"
OWN_NAME = re.compile(re.escape(PREFIX) + r"[a-z0-9_]{8}")
LEFTOVER_S = 900                   # замер одного профиля короче: 120 с экран и 60 с уточнение
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


# ── экран ───────────────────────────────────────────────────────────────────

def section(title):
    return next((key for name, key in SECTIONS.items() if title.startswith(name)), None)


def reset_time(match, now):
    """Ближайший к now будущий момент, названный экраном. Год CLI пишет, только если
    сброс в другом году; названный год не подгоняется — прошедший момент не узнан (None)."""
    month, day, year, hour, minute, half, zone = match.groups()
    try:
        today = dt.datetime.fromtimestamp(now, ZoneInfo(zone))
        moment = today.replace(hour=int(hour) % 12 + 12 * (half == "pm"), minute=int(minute or 0),
                               second=0, microsecond=0)
        if month:
            moment = moment.replace(year=int(year or today.year), month=MONTHS.index(month) + 1, day=int(day))
        if moment.timestamp() < now - SLACK_S:
            if year:
                return None
            moment = moment.replace(year=moment.year + 1) if month else moment + dt.timedelta(days=1)
    except (ValueError, ZoneInfoNotFoundError):
        return None
    return int(moment.timestamp())


def read_section(lines, now):
    """[процент, сброс] раздела известного окна; None — в разделе есть неузнанное."""
    shares = [line for line in lines if PERCENT.search(line)]
    used = USED.search(shares[0]) if len(shares) == 1 else None
    resets = next(filter(None, map(RESETS.match, lines)), None)
    reset = reset_time(resets, now) if resets else None
    if not used or not reset or reset - now > WINDOW_S[section(lines[0])] + SLACK_S:
        return None
    share = float(used.group(1).replace(",", "."))
    return [int(share) if share.is_integer() else share, reset]


def parse_screen(text, now):
    """({окно: [процент, сброс]}, беда). Беда — экран разобран не целиком: верить можно только
    найденному, а отсутствие окна ничего не значит (CLI мог переписать строку).

    Разделы на экране разделены пустой строкой. Судятся только разделы лимитов: проценты
    есть и в расходе сессии (доля кэша)."""
    lines = [line.strip() for line in text.splitlines()]
    top = next((i for i, line in enumerate(lines) if TABS.match(line)), None)
    if top is None:
        return {}, "экран /usage не открылся"
    found, trouble = {}, ""
    for filled, group in itertools.groupby(lines[top + 1:], bool):
        block = list(group)
        title, key = block[0], section(block[0])
        if not filled or OTHER_WEEK.match(title) and not key:
            continue
        if key:
            window = read_section(block, now)
            if window:
                found[key] = window
            else:
                trouble = trouble or f"раздел «{title}» без понятного процента или сброса"
        elif title.startswith("Current ") or any(map(LIMIT.search, block)):
            trouble = trouble or f"раздел «{title[:40]}» не узнан"
    if "seven_day" not in found:
        trouble = trouble or "на экране /usage недели нет"
    return found, trouble


def refusal(screen, log):
    """"403", "401" или "": код отказа судится только вместе с экраном без лимитов."""
    found = REFUSED.findall(log) if NO_LIMITS in screen else []
    return found[-1] if found else ""


def account_refused(stream):
    """Назвал ли CLI в ответе на /v1/messages отказ самой организации (stream-json)."""
    for line in stream.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("error") == ACCOUNT_REFUSED and event.get("api_error_status") == 403:
            return True
    return False


# ── запуск CLI ──────────────────────────────────────────────────────────────

def cli_env(key, home):
    """Окружение CLI с ключом профиля; ANTHROPIC_* запуска увели бы замер на чужой ключ или адрес."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("TMUX", "TMUX_PANE") and not k.startswith("ANTHROPIC_")}
    return {**env, "CLAUDE_CODE_OAUTH_TOKEN": key, "CLAUDE_CONFIG_DIR": str(home), "DISABLE_AUTOUPDATER": "1",
            "LC_ALL": "C.UTF-8"}


def ask_server(key, folder):
    """Поток ответа CLI на короткий запрос этим ключом; каталоги — от погашенного Terminal."""
    return subprocess.run(["timeout", "-k", "5", "60", "bash", str(SCRIPTS / "claude-run.sh"), "--класс", "прибор",
                           "-p", "--strict-mcp-config", "--model", "haiku", "--tools", "",
                           "--output-format", "stream-json", "--verbose", "1"],
                          env=cli_env(key, Path(folder, "config")), cwd=Path(folder, "empty"),
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=75).stdout


def tmux_folder():
    return Path(os.environ.get("TMUX_TMPDIR") or "/tmp", f"tmux-{os.getuid()}")


def sweep_leftovers():
    """Сколько каталогов и сокетов убитых проходов убрано: SIGKILL не доходит до finally.

    Живой экран виден по /proc: имя каталога стоит в доводах и tmux, и claude. У уточнения
    с -p его в доводах нет, его каталог бережёт только порог LEFTOVER_S."""
    running = ""
    for path in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            running += path.read_text(errors="replace")
        except OSError:
            continue
    removed = 0
    for path in [*Path(tempfile.gettempdir()).glob(f"{PREFIX}*"), *tmux_folder().glob(f"{PREFIX}*")]:
        try:
            info = path.lstat()
            if (not OWN_NAME.fullmatch(path.name) or info.st_uid != os.getuid() or path.name in running
                    or time.time() - info.st_mtime < LEFTOVER_S):
                continue
            if stat.S_ISDIR(info.st_mode):
                shutil.rmtree(path)
            elif stat.S_ISSOCK(info.st_mode):
                path.unlink()
            else:
                continue
        except OSError:
            continue
        removed += 1
    return removed


class Terminal:
    """claude в отдельном tmux-сервере; сокет агента не участвует."""

    def __init__(self, key, folder):
        self.name = Path(folder).name        # свой сокет на каждый профиль
        self.socket = tmux_folder() / self.name
        self.shown = ""
        self.log = Path(folder, "debug.log")
        home, work = Path(folder, "config"), Path(folder, "empty")
        home.mkdir()
        work.mkdir()
        # Без этих отметок CLI спросит тему и доверие к каталогу раньше строки ввода.
        (home / ".claude.json").write_text(json.dumps({"hasCompletedOnboarding": True, "theme": "dark", "projects": {
            str(work): {"hasTrustDialogAccepted": True, "hasCompletedProjectOnboarding": True}}}))
        self.tmux("-f", "/dev/null", "new-session", "-d", "-s", self.name, "-x", "140", "-y", "50", "-c", str(work),
                  "timeout", "-k", "5", "120", "bash", str(SCRIPTS / "claude-run.sh"), "--класс", "прибор",
                  "--strict-mcp-config", "--debug-file", str(self.log), env=cli_env(key, home), check=True)

    def tmux(self, *args, **kw):
        return subprocess.run(["tmux", "-u", "-L", self.name, *args], capture_output=True, text=True,
                              timeout=15, **kw)

    def screen(self):
        self.shown = self.tmux("capture-pane", "-p", "-t", self.name).stdout
        return self.shown

    def refusal(self):
        try:
            return refusal(self.shown, self.log.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            return ""

    def ask_usage(self):
        self.tmux("send-keys", "-t", self.name, "Escape")
        time.sleep(0.5)
        self.tmux("send-keys", "-t", self.name, "-l", "/usage")
        time.sleep(1.5)            # меню команд обязано отобрать /usage раньше Enter
        if TYPED.search(self.screen()):    # иначе на экране вопрос CLI, и Enter на него ответил бы
            self.tmux("send-keys", "-t", self.name, "Enter")

    def close(self):
        """Погасить и дождаться выхода: живой claude досоздаёт файлы, и каталог замера остаётся в /tmp."""
        try:
            pid = self.tmux("list-panes", "-F", "#{pane_pid}").stdout.strip()
            self.tmux("kill-server")
        except (OSError, subprocess.SubprocessError):
            return                 # claude гасит timeout -k, а проход идёт к следующему профилю
        deadline = time.time() + EXIT_S
        while pid and os.path.exists(f"/proc/{pid}") and time.time() < deadline:
            time.sleep(0.1)
        self.socket.unlink(missing_ok=True)    # сервер погашен, а файл сокета tmux оставляет


def read_windows(terminal, wait):
    """(окна, беда, код отказа): /usage повторяется до срока — ответ quota_check приходит не сразу,
    и отказ, увиденный раньше него, ещё не приговор. Срок wait — свой у строки ввода и у окон:
    медленный запуск не отнимает время у ответа."""
    deadline = time.time() + wait
    while not READY.search(terminal.screen()):
        if time.time() > deadline:
            return {}, "строка ввода не появилась", ""
        time.sleep(0.5)
    trouble, refused, deadline = "на экране /usage окон нет", "", time.time() + wait
    while time.time() < deadline:
        terminal.ask_usage()
        shown = min(time.time() + 6, deadline)
        while time.time() < shown:
            time.sleep(0.5)
            windows, trouble = parse_screen(terminal.screen(), time.time())
            if not trouble:
                return windows, "", ""
            refused = terminal.refusal() or refused
    return {}, trouble, refused


def measure(profile, show=None):
    """{ts, windows, error, refused, denied} одного профиля; ключа нет — не зовём: носитель взял бы ключ запуска.

    refused — доказанный отказ, denied — сервер ответил 403, чей бы он ни был (судит settle).
    show получает последний экран: по нему видно, почему окна не узнаны."""
    path, trouble = accounts.файл_ключа(profile)
    if trouble:
        return {"ts": None, "windows": {}, "error": trouble}
    terminal, code, refused = None, "", ""
    with tempfile.TemporaryDirectory(prefix=PREFIX, ignore_cleanup_errors=True) as folder:
        try:
            terminal = Terminal(accounts.ключ(path), folder)
            windows, trouble, code = read_windows(
                terminal, float(os.environ.get("ACCOUNT_USAGE_WAIT_S") or 45))
        except (OSError, subprocess.SubprocessError) as err:
            windows, trouble = {}, f"tmux не отвечает: {type(err).__name__}"
        finally:
            if terminal:
                terminal.close()
                if show:
                    show(terminal.shown)
        if code == "401":
            trouble, refused = "", LOGIN_REFUSED
        elif code == "403":
            try:
                proven = account_refused(ask_server(accounts.ключ(path), folder))
            except (OSError, subprocess.SubprocessError):
                proven = False
            trouble, refused = ("", UNPAID) if proven else (FOREIGN_403, "")
    return {"ts": time.time() if windows or refused else None, "windows": windows, "error": trouble,
            "refused": refused, "denied": code == "403"}


# ── срок и хранение ─────────────────────────────────────────────────────────

def settings():
    """(включён, период остальных, период действующего) из harness.conf; периоды в секундах."""
    values = config.из_файла(config.путь_harness_conf())

    def seconds(key, default):
        text = values.get(key) or ""
        return 60 * (int(text) if text.isdigit() and int(text) else default)
    return (values.get("ACCOUNT_USAGE_MEASURE") == "1",
            seconds("ACCOUNT_USAGE_PERIOD_MIN", DEFAULT_PERIOD_MIN),
            seconds("ACCOUNT_USAGE_ACTIVE_PERIOD_MIN", DEFAULT_ACTIVE_PERIOD_MIN))


def acting_account(sessions, state):
    """Аккаунт, на котором идёт смена: по ключу её процесса, а не узнан — по записи «идёт»."""
    return next((s["account"] for s in sessions if s["role"] == "смена" and s["account"]), None) or state.get("идёт")


def fresh_seconds():
    """Замер свеж два периода остальных: один сорванный замер не делает аккаунт неизвестным.

    None — замер выключен: свежести взяться неоткуда, и статус по ней не судится."""
    enabled, period, _ = settings()
    return 2 * period if enabled else None


def store_path():
    return Path(accounts.каталог(), STORE_NAME)


def load_measures():
    """{имя: {ts, windows, error, refused, unpaid_passes, paid, tried_at}}; файла нет или он битый — замеров нет."""
    try:
        data = json.loads(store_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def tell_unpaid(profile):
    """Одна весть владельцу; False — не доставлена, повторит следующий замер."""
    label = profile.get("подпись") or profile["имя"]
    text = (f"Аккаунт {label} больше не оплачен: сервер отказывает ему в доступе. "
            "Работу на него не переведу. Оплати подписку — отметка снимется сама в течение часа.")
    door = os.environ.get("TG_SEND") or str(SCRIPTS / "tg_send.sh")
    try:
        return subprocess.run(["bash", door, "--вид", "авария", text], stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, timeout=60,
                              env={**os.environ, "HARNESS_SENDER": "scripts/lib/account_usage.py"}).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def write_store(data):
    tmp = store_path().with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, store_path())


def mark_tried(name):
    """До замера: сорвись он или запись итога, живая карта иначе звала бы модель каждую минуту."""
    data = load_measures()
    data[name] = {**(data.get(name) or {"ts": None, "windows": {}}), "tried_at": time.time()}
    write_store(data)


def save_measure(profile, result):
    """Неудача прежний ответ не стирает: он стареет сам. Отказ в доступе — ответ, и цифры он стирает.

    unpaid_passes — доказанных отказов подряд, сорванный замер счёт обрывает.
    paid — аккаунт видели оплаченным, и об обратном владелец ещё не знает: весть одна на переход."""
    data, name = load_measures(), profile["имя"]
    before = data.get(name) or {"ts": None, "windows": {}}
    kept = result if result["windows"] or result.get("refused") else {**before, "error": result["error"]}
    paid = bool(result["windows"]) or bool(before.get("paid"))
    passes = before.get("unpaid_passes", 0) + 1 if result.get("refused") == UNPAID else 0
    if paid and passes >= UNPAID_PASSES:
        paid = not tell_unpaid(profile)
    data[name] = {**kept, "paid": paid, "unpaid_passes": passes, "tried_at": before.get("tried_at")}
    write_store(data)


def acting_in(summary):
    sessions = [{"role": s["role"], "account": row["name"]} for row in summary["accounts"] for s in row["sessions"]]
    return acting_account(sessions, accounts.состояние() or {})


def due_profiles(summary, now):
    """Имена, чья последняя попытка /usage старше их периода; неудачная тоже ждёт период."""
    enabled, period, acting_period = settings()
    if not enabled:
        return []
    tried = {name: m.get("tried_at") or 0 for name, m in load_measures().items()}
    names = [row["name"] for row in summary["accounts"]]
    acting = acting_in(summary)
    return [name for name in names
            if now - tried.get(name, 0) >= (acting_period if name == acting else period)]


def settle(denied, acting):
    """Итоги тех, кому в этом проходе ответили 403: общий отказ — сеть, а не неоплата.

    Уже известный неоплаченный о сети не говорит: иначе он навсегда прятал бы следующего."""
    known = {name for name, row in load_measures().items() if row.get("refused") == UNPAID}
    shared = len(denied.keys() - known) > 1
    return {name: {**result, "ts": None, "refused": "", "error": SHARED_403}
            if name == acting or (shared and name not in known) else result
            for name, result in denied.items()}


def finish(name, result):
    save_measure(accounts.профиль(name), result)
    print(f"{dt.datetime.now().isoformat(timespec='seconds')} {name}: "
          f"{result['error'] or result.get('refused') or result['windows']}", flush=True)


def measure_due(collect):
    """Замерить по очереди всех, кому пора; второй одновременный проход не нужен."""
    if not settings()[0]:
        print("замер выключен: ACCOUNT_USAGE_MEASURE не 1")
        return
    with open(store_path().with_suffix(".lock"), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return
        removed = sweep_leftovers()
        if removed:
            print(f"остатков прежних проходов убрано: {removed}", flush=True)
        summary, denied = collect(), {}
        for name in due_profiles(summary, time.time()):
            mark_tried(name)
            result = measure(accounts.профиль(name))
            if result.pop("denied", False):
                denied[name] = result          # судится, когда виден весь проход
            else:
                finish(name, result)
        for name, result in settle(denied, acting_in(summary)).items():
            finish(name, result)


def start_if_due(summary):
    """Из минутного сборщика: замер идёт десятки секунд, карта его не ждёт."""
    if not due_profiles(summary, time.time()):
        return
    with open(os.path.join(config.log_dir(), "account-usage.log"), "a") as log:
        subprocess.Popen([sys.executable, str(SCRIPTS / "account-status.py"), "--замерить"],
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
