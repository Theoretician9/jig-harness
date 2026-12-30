#!/usr/bin/env python3
"""test_consent_buttons.py — пробы v1 задачи hr.consent-buttons (кнопки «Да / Нет»).

Слово владельца 05.11.2026: «Мне вообще надо просто по нажатию». Сессия зовёт
ask-consent.py, диспетчер шлёт сообщение с кнопками, нажатие «Да» ложится в
$LOG_DIR/consent-buttons.jsonl, и protected-delete.py принимает его как слово об
ЭТОМ пути. Договор — .tasks/hr.consent-buttons/pretask.yaml.

Работает НАСТОЯЩИЙ tg-dispatcher.sh на своём стенде: свой LOG_DIR, свой порт
подставного Bot API (сверяется меткой стенда — чужой ответ = отказ фикстуры),
tmux и модель подставлены как в test_ack_receipts.sh. Подставной API, как
Telegram, отдаёт только типы из allowed_updates, считает answerCallbackQuery и
editMessageText и снимает журнал кнопок в момент ответа на нажатие.
Механизмы берутся РЯДОМ с пробой (подмена «из-копии»): мутацию ставят в копию
дерева и зовут пробу из неё. Судье стенд приходит только НОСИТЕЛЕМ: дверь удаления и
ask-consent зовёт раннер пробы, который подменяет owner_word.носитель в их процессе, а
owner_word.ЗАПРОС_КНОПКИ — обёрткой ask-consent с тем же носителем (просьба кнопки двери идёт
отдельным процессом). Диспетчер носителя не получает, его срок кнопки — машинный (machine_ttl).

    python3 scripts/test_consent_buttons.py [--случай <имя>]...
Случаи: запрос да чужой группа группа-текст группа-без-ключа собеседник-судья группа-собеседник
собеседник-вложение собеседник-да собеседник-перезапуск собеседник-отказ-записи
собеседник-без-ключа собеседник-дверь собеседник-нет собеседник-команды полные-права повтор срок битый дверь носитель охрана; виды-1 … виды-11 —
пробы 1-11 задачи hr.consent-buttons-for-every-yes (виды согласия «удаление» и «пуш»,
.tasks/hr.consent-buttons-for-every-yes/spec.md §7).
Код возврата: 0 — «падений 0», 1 — красная (или отказ фикстуры: строка «ФИКСТУРА»).
"""
from __future__ import annotations

import argparse
import atexit
import datetime as dt
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DISPATCHER = ROOT / "scripts" / "tg-dispatcher.sh"
ASK = ROOT / "scripts" / "ask-consent.py"
DELETE = ROOT / "scripts" / "protected-delete.py"
GUARD = ROOT / "scripts" / "hooks" / "guard_bash.py"
LIB = ROOT / "scripts" / "lib"
SWEEP = LIB / "stand_sweep.sh"
sys.path.insert(0, str(LIB))
import config  # noqa: E402
from selftest_cases import Cases  # noqa: E402
from test_consent_push import GIT_ENV, REAL_GIT, GitBench, button, git  # noqa: E402

OWNER = 777000
STRANGER = 555000
# Собеседник группы (TG_GROUP_SPEAKERS): его текст — во входящие с подписью, нажатие и «да» — нет.
SPEAKER = 444000
STRANGER2 = 556000
# Вид согласия «добавить from.id в собеседники группы» (слово владельца 23.11 15:07).
SPEAKER_KIND = "собеседник"
# Канал-группа: chat.id группы отрицательный, from.id нажавшего — личный id человека.
GROUP = -1001234567
TTL_MIN = 15
WAIT_S = 20
PREFIX = "/tmp/proba-consent-buttons-"
NONCE_RE = re.compile(r"^[A-Za-z0-9_-]{22}$")
# Причина судьи при битом журнале кнопок (спека §2: НетНосителя).
UNREAD = "журнал кнопок не прочитан"
CALLBACK_RE = re.compile(r"^c:([A-Za-z0-9_-]{22}):(y|n)$")
# Носитель стенда в процессе двери: судья берёт owner_word.носитель. Просьба кнопки двери —
# ОТДЕЛЬНЫЙ процесс ask-consent (owner_word.ЗАПРОС_КНОПКИ): туда носитель не доходит, поэтому
# ЗАПРОС_КНОПКИ подменён обёрткой стенда, которая ставит тот же носитель и в своём процессе.
SET_CARRIER = r"""
import json, pathlib, runpy, sys
def set_carrier(spec):
    sys.path.insert(0, spec["lib"])
    import owner_word
    carrier = owner_word.Носитель(папка=pathlib.Path(spec["папка"]), uid=None, паспорт=spec["паспорт"],
                                  граница=pathlib.Path(spec["граница"]), окно_мин=spec["окно_мин"],
                                  срок_кнопки_мин=spec["срок_кнопки_мин"], ручки=spec["ручки"])
    owner_word.носитель = lambda: carrier
    owner_word.ЗАПРОС_КНОПКИ = pathlib.Path(spec["обёртка"])
"""
# Раннер двери (и ask-consent, которого проба зовёт сама): spec — довод, argv двери — в нём.
CARRIER_RUNNER = SET_CARRIER + r"""
spec = json.loads(sys.argv[1])
set_carrier(spec)
sys.argv = spec["argv"]
runpy.run_path(spec["argv"][0], run_name="__main__")
"""
# Обёртка ask-consent: зовётся вместо него (argv — его доводы), spec лежит рядом с ней.
# ask-consent берётся из того же дерева, что и lib двери: копия дерева зовёт свою копию.
ASK_WRAPPER = SET_CARRIER + r"""
spec = json.loads((pathlib.Path(__file__).parent / "ask-carrier.json").read_text(encoding="utf-8"))
set_carrier(spec)
ask = str(pathlib.Path(spec["lib"]).parent / "ask-consent.py")
sys.argv = [ask, *sys.argv[1:]]
runpy.run_path(ask, run_name="__main__")
"""
KIND_CASES = tuple(f"виды-{n}" for n in range(1, 13))
CASE_NAMES = ("запрос", "да", "чужой", "группа", "группа-текст", "группа-без-ключа", "собеседник-судья",
              "группа-собеседник", "собеседник-вложение", "собеседник-да", "собеседник-перезапуск", "собеседник-отказ-записи",
              "собеседник-без-ключа", "собеседник-дверь", "собеседник-нет", "собеседник-команды", "полные-права", "повтор", "срок", "битый", "дверь", "носитель", "охрана",
              *KIND_CASES)

cases = Cases()
check = cases.check


def now_iso(ago_s: float = 0) -> str:
    """Время в форме `date -Is`: так пишут inbox.jsonl и (по договору) журналы кнопок."""
    when = dt.datetime.now().astimezone() - dt.timedelta(seconds=ago_s)
    return when.isoformat(timespec="seconds")


def read_jsonl(path: Path) -> list:
    """Строки журнала; битые пропускаются — их судит дверь, не проба."""
    rows = []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return rows
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


# Журналы кнопок — конверты events.emit: имя события в event, nonce и цель — в data.
REQUEST, SENT, YES, NO = "consent.request", "consent.sent", "consent.yes", "consent.no"


def data_of(row: dict) -> dict:
    data = row.get("data")
    return data if isinstance(data, dict) else {}


def envelope(src: str, event: str, ts: str, data: dict) -> str:
    """Строка журнала в форме, которую пишет events.emit."""
    return json.dumps({"v": 1, "ts": ts, "src": src, "event": event, "outcome": "ok", "data": data},
                      ensure_ascii=False)


def line_count(path: Path) -> int:
    try:
        return len(path.read_text(encoding="utf-8").splitlines())
    except OSError:
        return 0


def wait_for(cond, limit: float = WAIT_S) -> bool:
    end = time.time() + limit
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.3)
    return bool(cond())


# ── подставной Bot API ──────────────────────────────────────────────────────
# Порт берёт сам сервер (bind на 0): занять не смог — упал, и проба падает
# вместе с ним, а не говорит с чужой службой. Метку стенда проба сверяет
# отдельным запросом.
API_PY = r'''
import json, os, re, sys, threading, time, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

stand, stamp, buttons = sys.argv[1], sys.argv[2], sys.argv[3]
updates, calls, filtered = stand + "/updates.jsonl", stand + "/calls.jsonl", stand + "/filtered"
drop_flag, polls = stand + "/drop-next-id", stand + "/polls"
lock = threading.Lock()
state = {"next_id": 1000}
FILE_BYTES = b"proba-file:"


def kind(update):
    return next((k for k in update if k != "update_id"), "")


def pending(offset, allowed):
    try:
        rows = [json.loads(s) for s in open(updates, encoding="utf-8") if s.strip()]
    except FileNotFoundError:
        rows = []
    out = []
    for u in rows:
        if u["update_id"] < offset:
            continue
        if allowed is not None and kind(u) not in allowed:
            # Telegram такие обновления не отдаёт вовсе; отметка — чтобы проба
            # не ждала их обработки впустую.
            with open(filtered, "a") as fh:
                fh.write(f"{u['update_id']}\n")
            continue
        out.append(u)
    return out


class Handler(BaseHTTPRequestHandler):
    def reply(self, body):
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def form(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8", "replace")
        query = urllib.parse.urlparse(self.path).query
        if "json" in (self.headers.get("Content-Type") or ""):
            try:
                data = json.loads(raw or "{}")
            except ValueError:
                data = {}
            data = {k: v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
                    for k, v in data.items()}
        elif "multipart/form-data" in (self.headers.get("Content-Type") or ""):
            # Поле документа — его содержимое: проба читает то, что ушло владельцу.
            data = dict(re.findall(r'name="(\w+)"[^\n]*\r\n(?:[^\r\n]+\r\n)*\r\n(.*?)\r\n--', raw, re.S))
        else:
            data = {k: v[-1] for k, v in urllib.parse.parse_qs(raw + "&" + query).items()}
        return data, raw

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/proba-stand":
            self.reply({"stamp": stamp})
            return
        # Скачивание вложения, как у Telegram: getFile даёт file_path, байты — по /file/bot<токен>/<путь>.
        if path.startswith("/file/"):
            raw = FILE_BYTES + path.rsplit("/", 1)[-1].encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        method = path.rsplit("/", 1)[-1]
        data, raw = self.form()
        if method == "getUpdates":
            with open(polls, "a") as fh:
                fh.write("1\n")
            allowed = None
            if "allowed_updates" in data:
                try:
                    allowed = json.loads(data["allowed_updates"])
                except ValueError:
                    allowed = []
            found = pending(int(data.get("offset") or 0), allowed)
            if not found:
                time.sleep(0.3)
            self.reply({"ok": True, "result": found})
            return
        row = {"method": method, "form": data, "raw": raw, "t": time.time()}
        with lock:
            if method in ("sendMessage", "sendDocument"):
                state["next_id"] += 1
                mid = state["next_id"]
                row["assigned"] = mid
                drop = "reply_markup" in data and os.path.exists(drop_flag)
                if drop:
                    os.unlink(drop_flag)
                row["reported"] = not drop
                result = {} if drop else {"message_id": mid, "date": int(time.time()),
                                           "chat": {"id": int(data.get("chat_id") or 0)},
                                           "text": data.get("text", "")}
                body = {"ok": True, "result": result}
            elif method == "getFile":
                body = {"ok": True, "result": {"file_path": "photos/" + data.get("file_id", "") + ".jpg"}}
            else:
                if method == "answerCallbackQuery":
                    try:
                        row["buttons_at_answer"] = open(buttons, encoding="utf-8").read()
                    except OSError:
                        row["buttons_at_answer"] = ""
                body = {"ok": True, "result": True}
            with open(calls, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        self.reply(body)

    do_GET = do_POST

    def log_message(self, *_):
        pass


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
with open(stand + "/api.port", "w") as fh:
    fh.write(str(server.server_address[1]))
server.serve_forever()
'''

TMUX_SH = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "${PROBA_DIR:?}/tmux-calls"
case "$1" in
    display-message) case "$*" in *pane_dead*) echo 0 ;; *) echo claude ;; esac ;;
esac
exit 0
"""

MODEL_PY = """import json
print(json.dumps({"задачи": [], "указания": [], "вопросы": [], "ответы": []}))
"""


class Yard:
    """Каталог прогона: владелец, уборка процессов по метке, стенды внутри."""

    def __init__(self) -> None:
        self.sweep_dead()
        self.root = Path(subprocess.run(["mktemp", "-d", PREFIX + "XXXXXX"],
                                        capture_output=True, text=True, check=True).stdout.strip())
        (self.root / "owner").write_text(str(os.getpid()))
        self.pids: list[int] = []
        atexit.register(self.cleanup)
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, lambda *_: sys.exit(1))

    @staticmethod
    def sweep_dead() -> None:
        out = subprocess.run(["bash", "-c", f'source "{SWEEP}"; sweep_dead_stands "$1"', "_", PREFIX],
                             capture_output=True, text=True).stdout.strip()
        if out:
            print(out)

    def cleanup(self) -> None:
        for pid in self.pids:
            for target in (-pid, pid):
                try:
                    os.kill(target, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
        out = subprocess.run(["bash", "-c", f'source "{SWEEP}"; sweep_stand "$1"', "_", f"{self.root}/"],
                             capture_output=True, text=True).stdout.strip()
        if out not in ("", "0"):
            print(f"убрано процессов стенда при выходе: {out}", file=sys.stderr)
        subprocess.run(["rm", "-rf", str(self.root)])


def carrier_run(carrier: dict, argv: list[str], env: dict, cwd: Path | None = None,
                timeout: int = 60) -> subprocess.CompletedProcess:
    """argv[0] (дверь или ask-consent) раннером с носителем стенда; обёртка ask-consent — рядом с
    границей стенда, со spec этого же зова (lib двери решает, чей ask-consent позовут)."""
    home = Path(carrier["граница"])
    spec = dict(carrier, обёртка=str(home / "ask-carrier.py"))
    (home / "ask-carrier.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    (home / "ask-carrier.py").write_text(ASK_WRAPPER, encoding="utf-8")
    return subprocess.run(["python3", "-c", CARRIER_RUNNER, json.dumps(dict(spec, argv=argv), ensure_ascii=False)],
                          capture_output=True, text=True, env=env, cwd=cwd, timeout=timeout)


def fixture_fail(why: str, stand: "Stand | None" = None) -> None:
    print(f"ФИКСТУРА: {why}")
    if stand:
        stand.show()
    sys.exit(1)


class Stand:
    """Диспетчер на своём LOG_DIR и своём Bot API."""

    def __init__(self, yard: Yard, name: str = "disp", chat_id: int = OWNER,
                 owner_id: int | None = None, speakers: str | None = None,
                 panel_files: dict[str, str] | None = None) -> None:
        self.yard = yard
        self.chat_id = chat_id
        s = self.dir = yard.root / name
        self.log = s / "log"
        self.secrets = s / "secrets"
        self.backups = s / "backups"
        for d in (self.log, self.secrets, self.backups, s / "project" / "scripts", s / "panel", s / "bin"):
            d.mkdir(parents=True, exist_ok=True)
        (s / "project" / "dev-map.yaml").write_text("lines: []\n", encoding="utf-8")
        # Состояние панели ДО старта диспетчера: так его застаёт перезапуск обновлением.
        for name_, body in (panel_files or {}).items():
            (s / "panel" / name_).write_text(body, encoding="utf-8")
        (s / "project" / "scripts" / "pause.py").symlink_to(ROOT / "scripts" / "pause.py")
        (s / "bin" / "tmux").write_text(TMUX_SH, encoding="utf-8")
        (s / "bin" / "tmux").chmod(0o755)
        (s / "model.py").write_text(MODEL_PY, encoding="utf-8")
        (s / "api.py").write_text(API_PY, encoding="utf-8")
        (s / "token").write_text("000:СТЕНДОВЫЙ")       # не секрет: подставной API стенда
        (s / "updates.jsonl").write_text("", encoding="utf-8")
        # Носители чужих дверей: проба «да» считает, что строк в них не прибавилось.
        (self.log / "confirmations.jsonl").write_text('{"text":"затравка стенда"}\n', encoding="utf-8")
        (self.log / "inbox.jsonl").write_text("", encoding="utf-8")
        self.buttons = self.log / "consent-buttons.jsonl"
        self.requests = self.log / "consent-requests.jsonl"
        self.stamp = secrets.token_hex(8)
        self.next_update = 100
        label = {"PROBA_STAND": f"{yard.root}/"}
        api = subprocess.Popen(["python3", str(s / "api.py"), str(s), self.stamp, str(self.buttons)],
                               stdout=open(s / "api.out", "w"), stderr=subprocess.STDOUT,
                               env=dict(os.environ, **label), start_new_session=True)
        yard.pids.append(api.pid)
        if not wait_for(lambda: (s / "api.port").exists(), 10):
            fixture_fail(f"подставной Bot API не занял порт: {(s / 'api.out').read_text()[:300]}")
        self.port = int((s / "api.port").read_text())
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{self.port}/proba-stand", data=b"")
            stamp = json.loads(urllib.request.urlopen(req, timeout=5).read()).get("stamp")
        except (OSError, ValueError) as err:
            stamp = f"ошибка {err}"
        if stamp != self.stamp:
            fixture_fail(f"на порту {self.port} отвечает не наш API (метка «{stamp}»)")
        print(f"  СТЕНД: Bot API на своём порту {self.port}, метка сверена")
        (s / "install.conf").write_text(
            f'PROJECT_DIR="{s}/project"\nPROJECT_NAME="стенд"\nLOG_DIR="{self.log}"\n'
            f'TG_CHAT_ID="{chat_id}"\nTG_TOKEN_FILE="{s}/token"\nAGENT_USER="{os.environ.get("USER", "agent")}"\n'
            f'PANEL_STATE_DIR="{s}/panel"\nSECRETS_DIR="{self.secrets}"\nBACKUP_DIR="{self.backups}"\n'
            + (f'TG_OWNER_ID="{owner_id}"\n' if owner_id is not None else '')
            + (f'TG_GROUP_SPEAKERS="{speakers}"\n' if speakers is not None else ''),
            encoding="utf-8")
        (s / "harness.conf").write_text(
            f'TMUX_SESSION="proba-consent-{os.getpid()}"\nSERVICE_LOCKS_SUBDIR="services"\n'
            f'PANE_TMUX_TIMEOUT="3"\nPANE_ENTER_DELAY="0.1"\nCONSENT_BUTTON_TTL_MIN={TTL_MIN}\n'
            # Запрос создаётся после старта диспетчера: ждать отправки 30 с по умолчанию нельзя.
            'DISPATCH_SIDE_EVERY_S="1"\n',
            encoding="utf-8")
        # ask-consent стенда судит носителем стенда; срок — машинный, как у диспетчера (он без носителя).
        self.carrier = {"lib": str(LIB), "папка": str(self.log), "граница": str(s), "окно_мин": 60,
                        "срок_кнопки_мин": machine_ttl(), "паспорт": config.из_файла(str(s / "install.conf")),
                        "ручки": config.из_файла(str(s / "harness.conf"))}
        # Окружение старше конфига: внешний LOG_DIR иначе увёл бы стенд в боевые журналы.
        self.env = dict(
            os.environ, **label, LOG_DIR=str(self.log), HARNESS_LOG_DIR=str(self.log), PROBA_DIR=str(s),
            PATH=f"{s}/bin:{os.environ.get('PATH', '')}", HARNESS_PANEL_STATE=str(s / "panel"),
            HARNESS_HOME=str(s), HARNESS_INSTALL_CONF=str(s / "install.conf"),
            HARNESS_CONF=str(s / "harness.conf"), HARNESS_SPROSIT_MODEL=str(s / "model.py"),
            TG_API_BASE=f"http://127.0.0.1:{self.port}", SECRETS_DIR=str(self.secrets),
            # Ни один писатель стенда не поднимается через sudo: под sudo окружение сброшено,
            # и запись ушла бы в паспорт машины, а не стенда.
            PANEL_NO_SUDO="1")
        disp = subprocess.Popen(["bash", str(DISPATCHER)], stdout=open(s / "dispatcher.out", "w"),
                                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                env=self.env, start_new_session=True)
        self.disp_pid = disp.pid
        yard.pids.append(disp.pid)
        started = wait_for(lambda: "старт: слушаю" in self.text("log/tg-dispatcher.log")
                           and line_count(s / "polls") >= 1)
        if not started:
            fixture_fail("диспетчер стенда не начал слушать", self)
        print(f"  СТЕНД: диспетчер слушает (pid {disp.pid}), getUpdates идёт на стенд")

    def text(self, rel: str) -> str:
        try:
            return (self.dir / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def show(self) -> None:
        for rel in ("log/tg-dispatcher.log", "dispatcher.out", "api.out"):
            tail = self.text(rel).splitlines()[-8:]
            print(f"    --- {rel} (хвост) ---")
            for line in tail:
                print(f"    {line[:160]}")

    # ── вызовы к API ────────────────────────────────────────────────────────
    def calls(self, method: str | None = None) -> list:
        rows = read_jsonl(self.dir / "calls.jsonl")
        return [r for r in rows if method is None or r.get("method") == method]

    def polls(self) -> int:
        return line_count(self.dir / "polls")

    def keyboard_sends(self, nonce: str | None) -> list:
        if not nonce:
            return []
        return [r for r in self.calls("sendMessage") if nonce in r["form"].get("reply_markup", "")]

    def answers(self, callback_id: str | None) -> int:
        return sum(1 for r in self.calls("answerCallbackQuery")
                   if callback_id and r["form"].get("callback_query_id") == callback_id)

    def edits(self, message_id) -> int:
        """Правки этого сообщения, после которых кнопок на нём нет."""
        return sum(1 for r in self.calls() if r["method"] in ("editMessageText", "editMessageReplyMarkup")
                   and message_id is not None and r["form"].get("message_id") == str(message_id)
                   and not keyboard(r["form"]))

    # ── журнал кнопок ───────────────────────────────────────────────────────
    def records(self, nonce: str | None, events=(YES, NO)) -> list:
        return [r for r in read_jsonl(self.buttons) if nonce and data_of(r).get("nonce") == nonce
                and r.get("event") in events]

    def sent_id(self, nonce: str | None):
        sent = self.records(nonce, (SENT,))
        return data_of(sent[-1]).get("message_id") if sent else None

    # ── действия ────────────────────────────────────────────────────────────
    def ask(self, target: Path | str, why: str = "проба кнопок") -> tuple[int, str, str | None]:
        if not ASK.exists():
            return 127, f"нет {ASK}", None
        done = carrier_run(self.carrier, [str(ASK), "--цель", str(target), "--почему", why], self.env,
                           timeout=30)
        lines = done.stdout.strip().splitlines()
        nonce = lines[-1].strip() if done.returncode == 0 and lines else None
        return done.returncode, (done.stdout + done.stderr).strip(), nonce

    def ask_sent(self, target: Path, why: str = "проба кнопок") -> tuple[str | None, object]:
        """Запрос, дошедший до «отправлено»: (nonce, message_id)."""
        _rc, _out, nonce = self.ask(target, why)
        if nonce:
            wait_for(lambda: self.sent_id(nonce) is not None)
        return nonce, self.sent_id(nonce)

    def push(self, update: dict) -> int:
        self.next_update += 1
        update = dict(update, update_id=self.next_update)
        with open(self.dir / "updates.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(update, ensure_ascii=False) + "\n")
        return self.next_update

    def processed(self, update_id: int) -> bool:
        try:
            offset = int(self.text("log/tg_offset").strip() or 0)
        except ValueError:
            offset = 0
        filtered = self.text("filtered").split()
        return offset > update_id or str(update_id) in filtered

    def press(self, data: str | None, message_id, from_id: int = OWNER, chat_id: int | None = None,
              with_message: bool = True) -> str:
        """Нажатие владельца (или чужое) в канале стенда; ждёт, пока диспетчер его обработал."""
        chat_id = self.chat_id if chat_id is None else chat_id
        callback = {"id": f"cb-{self.next_update + 1}", "chat_instance": "1",
                    "from": {"id": from_id, "is_bot": False, "first_name": "Проба"}}
        if data is not None:
            callback["data"] = data
        if with_message:
            callback["message"] = {"message_id": message_id, "date": int(time.time()),
                                   "chat": {"id": chat_id, "type": "private" if chat_id > 0 else "supergroup"},
                                   "text": "запрос"}
        update_id = self.push({"callback_query": callback})
        if not wait_for(lambda: self.processed(update_id)):
            print(f"    (нажатие {callback['id']} не обработано за {WAIT_S} с)")
        return callback["id"]

    def say_in(self, text: str, from_id: int = OWNER, chat_id: int | None = None, name: str = "Проба",
               **extra) -> int:
        """Сообщение в канал стенда так, как его шлёт Telegram: с from; ждёт обработки."""
        chat_id = self.chat_id if chat_id is None else chat_id
        message = {"message_id": self.next_update + 1, "date": int(time.time()),
                   "chat": {"id": chat_id, "type": "private" if chat_id > 0 else "supergroup"},
                   "from": {"id": from_id, "is_bot": False, "first_name": name}, **extra}
        if text:
            message["text"] = text
        update_id = self.push({"message": message})
        wait_for(lambda: self.processed(update_id))
        return update_id

    def say_owner(self, text: str) -> int:
        update_id = self.push({"message": {"message_id": self.next_update + 1, "date": int(time.time()),
                                           "chat": {"id": OWNER, "type": "private"}, "text": text}})
        wait_for(lambda: self.processed(update_id))
        return update_id

    def secret(self, name: str, size: int = 64) -> Path:
        path = self.secrets / name
        path.write_bytes(b"s" * size)
        return path


def keyboard(form: dict) -> list:
    """callback_data кнопок из reply_markup запроса; нет разметки — пусто."""
    try:
        rows = json.loads(form.get("reply_markup") or "{}").get("inline_keyboard") or []
        return [b.get("callback_data") for row in rows for b in row]
    except (ValueError, AttributeError, TypeError):
        return []


def yes_data(nonce: str | None, answer: str = "y") -> str | None:
    return f"c:{nonce}:{answer}" if nonce else None


# ── 1. запрос ───────────────────────────────────────────────────────────────
def probe_request(st: Stand) -> None:
    print("— 1. запрос → сообщение с кнопками")
    name = f"kljuch-dostupa-{secrets.token_hex(4)}.env"
    target = st.secret(name, 1234)
    before = line_count(st.requests)
    rc, out, nonce = st.ask(target, "проба: убрать старый ключ")
    check("1а) ask-consent.py: код 0", 0, rc)
    check("1а) напечатан nonce из 22 знаков", True, bool(nonce and NONCE_RE.match(nonce)))
    req = [data_of(r) for r in read_jsonl(st.requests)
           if nonce and r.get("event") == REQUEST and data_of(r).get("nonce") == nonce]
    check("1б) в consent-requests.jsonl ровно одна строка запроса", (1, before + 1),
          (len(req), line_count(st.requests)))
    check("1б) цель записана realpath-ом, почему — как назвали",
          (str(target.resolve()), "проба: убрать старый ключ"),
          (req[0].get("цель"), req[0].get("почему")) if req else None)
    if nonce:
        wait_for(lambda: st.sent_id(nonce) is not None)
    sends = st.keyboard_sends(nonce)
    check("1в) диспетчер отправил ОДНО сообщение с клавиатурой", 1, len(sends))
    form = sends[0]["form"] if sends else {}
    datas = keyboard(form)
    check("1г) кнопки — ровно c:<nonce>:y и c:<nonce>:n", sorted([f"c:{nonce}:n", f"c:{nonce}:y"]),
          sorted(d for d in datas if d))
    check("1г) callback_data каждой кнопки ≤ 64 байт и по шаблону", True,
          bool(datas) and all(d and len(d.encode()) <= 64 and CALLBACK_RE.match(d) for d in datas))
    check("1д) сообщение без parse_mode", False, "parse_mode" in form)
    check("1д) сообщение ушло владельцу", str(OWNER), form.get("chat_id"))
    leaked = [r["method"] for r in st.calls() if name in json.dumps(r, ensure_ascii=False)]
    check("1е) имени файла секрета нет ни в одном запросе к Bot API", [], leaked)
    text = form.get("text", "")
    check("1е) текст называет каталог и размер секрета", (True, True),
          (str(target.parent) in text, "1234" in text))
    check("1ж) «отправлено» с message_id, который вернул API",
          sends[0].get("assigned") if sends else "отправки нет", st.sent_id(nonce))

    # Копия: путь в тексте целиком; «почему» обрезано до 200 знаков.
    old = st.backups / f"staraja-{secrets.token_hex(3)}.dump"
    old.write_text("x", encoding="utf-8")
    long_ago = time.time() - 40 * 86400
    os.utime(old, (long_ago, long_ago))
    why = "а" * 200 + "ХВОСТ-ЗА-ПРЕДЕЛОМ" + "б" * 80
    _rc, _out, nonce_b = st.ask(old, why)
    if nonce_b:
        wait_for(lambda: st.sent_id(nonce_b) is not None)
    sends_b = st.keyboard_sends(nonce_b)
    text_b = sends_b[0]["form"].get("text", "") if sends_b else ""
    check("1з) копия: полный путь цели в тексте", True, str(old.resolve()) in text_b)
    check("1з) «почему» обрезано до 200 знаков", (True, False),
          ("а" * 200 in text_b, "ХВОСТ-ЗА-ПРЕДЕЛОМ" in text_b))

    # Секретом дверь считает всё ПОД каталогом секретов, не только его корень.
    deep_name = f"vlozhennyj-kljuch-{secrets.token_hex(4)}.env"
    deep = st.secrets / f"sub-{secrets.token_hex(3)}" / deep_name
    deep.parent.mkdir()
    deep.write_bytes(b"s" * 4321)
    rc_d, _out, nonce_d = st.ask(deep)
    check("1к) условие: запрос на секрет во вложенном каталоге принят", 0, rc_d)
    if nonce_d:
        wait_for(lambda: st.sent_id(nonce_d) is not None)
    sends_d = st.keyboard_sends(nonce_d)
    check("1к) условие: сообщение с кнопками отправлено", 1, len(sends_d))
    text_d = sends_d[0]["form"].get("text", "") if sends_d else ""
    leaked_d = [r["method"] for r in st.calls() if deep_name in json.dumps(r, ensure_ascii=False)]
    check("1к) вложенный секрет: имени нет ни в одном запросе к Bot API", [], leaked_d)
    stamp = dt.datetime.fromtimestamp(deep.stat().st_mtime).strftime("%Y-%m-%d")
    check("1к) вложенный секрет: не «Копия», в тексте каталог секретов, размер и дата",
          (False, True, True, True),
          ("Копия" in text_d, str(st.secrets) in text_d, "4321" in text_d, stamp in text_d))

    # Отказы ask-consent.py: строки нет, кода 0 нет.
    link = st.secrets / f"ssylka-{secrets.token_hex(3)}"
    link.symlink_to(target)
    folder = st.secrets / f"papka-{secrets.token_hex(3)}"
    folder.mkdir()
    outside = st.dir / f"vne-{secrets.token_hex(3)}.txt"
    outside.write_text("x", encoding="utf-8")
    fresh = st.backups / f"svezhaja-{secrets.token_hex(3)}.dump"
    fresh.write_text("x", encoding="utf-8")
    inner_dir = st.backups / "2026-11-01_0400"
    inner_dir.mkdir(exist_ok=True)
    inner = inner_dir / "db.dump"
    inner.write_text("x", encoding="utf-8")
    os.utime(inner, (long_ago, long_ago))
    for label, bad in (("симлинк", str(link)), ("несуществующий", str(st.secrets / "net-takogo")),
                       ("вне секретов и копий", str(outside)),
                       ("относительный путь", name),
                       ("файл внутри ежесуточной копии", str(inner))):
        lines = line_count(st.requests)
        rc_bad, out_bad, _ = st.ask(bad)
        check(f"1и) ask-consent отказывает: {label} — код 2, строки нет", (2, lines),
              (rc_bad, line_count(st.requests)))
    # Каталог и свежую копию дверь удаляет по прямому слову владельца — кнопка на них просится.
    for label, good in (("каталог секретов", str(folder)), ("свежая копия", str(fresh))):
        lines = line_count(st.requests)
        rc_good, _, _ = st.ask(good)
        check(f"1и) ask-consent просит кнопку: {label} — код 0, строка одна", (0, lines + 1),
              (rc_good, line_count(st.requests)))


# ── 2. «Да» владельца ───────────────────────────────────────────────────────
def probe_yes(st: Stand) -> None:
    print("— 2. «Да» владельца")
    target = st.secret(f"p2-{secrets.token_hex(3)}.txt")
    nonce, mid = st.ask_sent(target)
    check("2) условие: запрос отправлен, message_id есть", True, mid is not None)
    confirm, inbox = line_count(st.log / "confirmations.jsonl"), line_count(st.log / "inbox.jsonl")
    cb = st.press(yes_data(nonce), mid) if nonce else None
    rec = st.records(nonce)
    check("2а) одна запись решения, событие «да»", [YES], [r.get("event") for r in rec])
    check("2а) цель — из запроса (realpath), не из callback_data", str(target.resolve()),
          data_of(rec[0]).get("цель") if rec else None)
    check("2а) from_id и message_id записи", (OWNER, mid),
          (data_of(rec[0]).get("from_id"), data_of(rec[0]).get("message_id")) if rec else None)
    check("2а) ts записи — ISO с поясом", True,
          bool(rec) and bool(re.match(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:?\d\d$", str(rec[0].get("ts")))))
    check("2б) answerCallbackQuery ровно 1 раз", 1, st.answers(cb))
    snap = [r.get("buttons_at_answer", "") for r in st.calls("answerCallbackQuery")
            if cb and r["form"].get("callback_query_id") == cb]
    at_answer = []
    for line in (snap[0] if snap else "").splitlines():
        try:
            at_answer.append(json.loads(line))
        except ValueError:
            continue
    check("2б) запись «да» легла ДО answerCallbackQuery", True,
          bool(nonce) and any(isinstance(r, dict) and data_of(r).get("nonce") == nonce
                              and r.get("event") == YES for r in at_answer))
    check("2в) клавиатура снята (editMessageText по этому сообщению)", True, st.edits(mid) >= 1)
    check("2г) в confirmations.jsonl и inbox.jsonl строк не прибавилось", (confirm, inbox),
          (line_count(st.log / "confirmations.jsonl"), line_count(st.log / "inbox.jsonl")))

    # Журнал запросов пишет сессия; «да» обязано лечь на цель, показанную владельцу.
    shown = st.secret(f"p2d-pokazan-{secrets.token_hex(3)}.txt")
    swapped = st.secret(f"p2d-podmena-{secrets.token_hex(3)}.txt")
    nonce_d, mid_d = st.ask_sent(shown)
    check("2д) условие: запрос отправлен", True, mid_d is not None)
    rewrite_request(st, nonce_d, swapped)
    check("2д) условие: строка запроса переписана на другую цель", str(swapped.resolve()),
          next((data_of(r).get("цель") for r in read_jsonl(st.requests)
                if r.get("event") == REQUEST and data_of(r).get("nonce") == nonce_d), None))
    st.press(yes_data(nonce_d), mid_d) if nonce_d else None
    rec_d = st.records(nonce_d)
    check("2д) запрос переписан после отправки: «да» легло на показанную цель", [str(shown.resolve())],
          [data_of(r).get("цель") for r in rec_d])


# ── 3. чужой from.id / chat.id ──────────────────────────────────────────────
def probe_stranger(st: Stand) -> None:
    print("— 3. чужое нажатие")
    target = st.secret(f"p3-{secrets.token_hex(3)}.txt")
    nonce, mid = st.ask_sent(target)
    check("3) условие: запрос отправлен", True, mid is not None)
    cb = st.press(yes_data(nonce), mid, from_id=STRANGER) if nonce else None
    check("3а) чужой from.id: записи нет, ответ вызван", ([], 1), (st.records(nonce), st.answers(cb)))
    cb = st.press(yes_data(nonce), mid, chat_id=STRANGER) if nonce else None
    check("3б) чужой chat.id: записи нет, ответ вызван", ([], 1), (st.records(nonce), st.answers(cb)))
    # Контроль: тот же запрос жив, отказы выше — не по чужой причине.
    st.press(yes_data(nonce), mid) if nonce else None
    check("3в) контроль: нажатие владельца по тому же запросу записано", [YES],
          [r.get("event") for r in st.records(nonce)])


# ── 3г. канал-группа: chat.id группы, from.id владельца ─────────────────────
def judge_cli(log: Path, chat_id: int, owner_id: str, callback: dict) -> dict:
    """Судья так, как его зовёт диспетчер: каталог, канал, каталог секретов, id владельца."""
    done = subprocess.run(["python3", str(LIB / "consent_buttons.py"), "judge", str(log), str(chat_id), "",
                           owner_id], input=json.dumps(callback), capture_output=True, text=True, timeout=30)
    try:
        verdict = json.loads(done.stdout)
    except ValueError:
        verdict = {"ошибка": (done.stdout + done.stderr)[-300:]}
    return verdict if isinstance(verdict, dict) else {}


def probe_group(yard: Yard) -> None:
    """Улика копии сети 19.11: в группе chat.id — id группы, from.id — личный id владельца;
    судья сверял оба с одним TG_CHAT_ID, и «Да» владельца в группе не проходило никогда."""
    print("— 3г. канал-группа: chat.id сверяется с TG_CHAT_ID, from.id — с TG_OWNER_ID")
    st = Stand(yard, "group", chat_id=GROUP, owner_id=OWNER)
    target = st.secret(f"g-{secrets.token_hex(3)}.txt")
    nonce, mid = st.ask_sent(target)
    check("г) условие: запрос с кнопками ушёл в группу", (True, str(GROUP)),
          (mid is not None, sent_form(st, nonce).get("chat_id")))
    cb = st.press(yes_data(nonce), mid, from_id=STRANGER) if nonce else None
    check("г1) чужой в группе: записи нет, ответ вызван", ([], 1), (st.records(nonce), st.answers(cb)))
    cb = st.press(yes_data(nonce), mid, chat_id=OWNER) if nonce else None
    check("г2) владелец из лички, когда канал — группа: записи нет, ответ вызван", ([], 1),
          (st.records(nonce), st.answers(cb)))
    cb = st.press(yes_data(nonce), mid) if nonce else None
    rec = st.records(nonce)
    check("г3) владелец нажал в группе: решение «да» записано", [YES], [r.get("event") for r in rec])
    check("г3) from_id записи — личный id владельца", OWNER, data_of(rec[0]).get("from_id") if rec else None)
    check("г3) ответ владельцу — «Принято»", 1, sum(
        1 for r in st.calls("answerCallbackQuery")
        if cb and r["form"].get("callback_query_id") == cb and r["form"].get("text") == "Принято"))
    # Дверь судит то же «Да» по паспорту группы: from_id сверяется с TG_OWNER_ID, не с TG_CHAT_ID.
    done = carrier_run(st.carrier, [str(DELETE), str(target)], st.env)
    check("г4) дверь удаления засчитала «Да» из группы: код 0, файла нет", (0, False),
          (done.returncode, target.exists()))
    if done.returncode:
        print(f"    дверь: {(done.stdout + done.stderr)[-300:]}")
    # Группа без TG_OWNER_ID: id владельца неизвестен — отказ называет ключ, а не «чужой запрос».
    bare = yard.root / "group-nokey"
    bare.mkdir()
    press = {"id": "cb-g5", "from": {"id": OWNER}, "data": f"c:{'A' * 22}:y",
             "message": {"message_id": 5, "chat": {"id": GROUP, "type": "supergroup"}}}
    verdict = judge_cli(bare, GROUP, "", press)
    check("г5) группа без TG_OWNER_ID: отказ называет ключ в ответе и в журнале", (True, True),
          ("TG_OWNER_ID" in str(verdict.get("answer")), "TG_OWNER_ID" in str(verdict.get("log"))))
    print(f"    вердикт г5: {verdict}")


# ── 3д. текст «да» в группе: слово владельца — по from.id, как у кнопки ────
def owner_word_counts(st: Stand) -> tuple[int, int, int]:
    """Носители слова владельца: согласия, машинный журнал входящих, файлы очереди."""
    return (line_count(st.log / "confirmations.jsonl"), line_count(st.log / "inbox.jsonl"),
            len(list((st.log / "inbox").glob("*.txt"))))


def probe_group_text(yard: Yard) -> None:
    """Находка S-1 бумаги безопасности кнопки «Да» в группе: диспетчер сверял только chat.id,
    и текст «да» любого участника ложился в согласия и во входящие — словом владельца."""
    print("— 3д. текст в группе: chat.id — с TG_CHAT_ID, from.id — с TG_OWNER_ID, как у кнопки")
    st = Stand(yard, "group-text", chat_id=GROUP, owner_id=OWNER)
    before = owner_word_counts(st)
    st.say_in("да", from_id=STRANGER)
    check("д1) чужой текст «да» в группе: ни согласия, ни входящего, ни файла очереди", before,
          owner_word_counts(st))
    check("д1) диспетчер назвал чужой from.id в журнале", True,
          f"from.id={STRANGER}" in st.text("log/tg-dispatcher.log"))
    st.say_in("", from_id=STRANGER, caption="да", photo=[{"file_id": "proba-photo", "file_size": 10}])
    check("д2) чужая подпись «да» под фото в группе: ни согласия, ни входящего, ни файла очереди", before,
          owner_word_counts(st))
    st.say_in("да")
    check("д3) текст «да» владельца в группе: согласие и входящее записаны", (before[0] + 1, before[1] + 1),
          owner_word_counts(st)[:2])
    # Личка как была: владелец пишет из своего чата, с from и без него (форма стендов-соседей).
    pm = Stand(yard, "private-text")
    before = owner_word_counts(pm)
    pm.say_in("да")
    pm.say_owner("подтверждаю")
    check("д4) личка: «да» и «подтверждаю» владельца записаны оба", (before[0] + 2, before[1] + 2),
          owner_word_counts(pm)[:2])
    # Группа без TG_OWNER_ID: владельца не узнать — отказ называет ключ, слово не засчитано.
    bare = Stand(yard, "group-text-nokey", chat_id=GROUP)
    before = owner_word_counts(bare)
    bare.say_in("да")
    # Очередь сессии здесь не судится: неузнанное слово ложится туда с пометкой (случай группа-без-ключа).
    check("д5) группа без TG_OWNER_ID: «да» не засчитано", before[:2], owner_word_counts(bare)[:2])
    told = [r["form"].get("text", "") for r in bare.calls("sendMessage")
            if r["form"].get("chat_id") == str(GROUP)]
    check("д5) группа без TG_OWNER_ID: ответ в группу называет ключ", True,
          any("TG_OWNER_ID" in t for t in told))
    if not cases.ok:
        for one in (st, bare):
            one.show()



# ── 3е. группа без TG_OWNER_ID: слово не теряется и не становится словом владельца ──
def queue_files(st: Stand) -> list:
    return sorted((st.log / "inbox").glob("*.txt"))


def probe_group_no_key(yard: Yard) -> None:
    """Находка копии сети 20.11 (0.14.3): в группе без TG_OWNER_ID диспетчер выбрасывал каждое
    сообщение — ни в очереди сессии, ни квитанции, три слова владельца потеряны. Договор починки:
    неузнанное сообщение ложится в очередь сессии с пометкой (ключа нет, from.id отправителя),
    но НЕ в носители дверей (согласия, машинный журнал входящих): без ключа любой участник
    группы иначе открывал бы необратимое. В канал — одна строка о паспорте на окно, а не по
    строке на каждое слово."""
    print("— 3е. группа без TG_OWNER_ID: в очередь с пометкой, мимо дверей, одна строка о паспорте")
    st = Stand(yard, "group-no-key", chat_id=GROUP)
    before = owner_word_counts(st)
    st.say_in("проба слова из группы без ключа")
    files = queue_files(st)
    body = files[-1].read_text(encoding="utf-8") if files else ""
    check("б1) группа без ключа: сообщение легло в очередь сессии файлом", 1, len(files))
    check("б2) файл очереди несёт текст, пометку TG_OWNER_ID и from.id отправителя", (True, True, True),
          ("проба слова из группы без ключа" in body, "TG_OWNER_ID" in body, f"from.id={OWNER}" in body))
    st.say_in("да")
    st.say_in("да", from_id=STRANGER)
    check("б3) без ключа «да» (своё и чужое) мимо дверей: ни согласия, ни машинного журнала", before[:2],
          owner_word_counts(st)[:2])
    check("б4) все три сообщения — в очереди (ни одно не потеряно)", 3, len(queue_files(st)))
    time.sleep(2)   # квитанции уходят фоном: считать после них
    told = [r["form"].get("text", "") for r in st.calls("sendMessage")
            if r["form"].get("chat_id") == str(GROUP)]
    check("б5) на три сообщения — ОДНА строка в канал о паспорте без TG_OWNER_ID", 1,
          sum("TG_OWNER_ID" in t for t in told))
    check("б6) неузнанному слову «принял» не говорится: в канал ушла только строка о паспорте",
          ([], 0), ([t for t in told if "TG_OWNER_ID" not in t], len(reacted(st, GROUP))))
    # Ключ, присланный в группу без TG_OWNER_ID, идёт мимо судьи секретов, если очередь
    # берёт сырой текст: значение легло бы открытым в inbox/ и в окно сессии (И-3).
    value = secrets.token_hex(20)
    st.say_in(f"ключ склада: {value}")
    wait_for(lambda: len(queue_files(st)) == 4, 10)
    time.sleep(2)   # пинок сессии уходит фоном: окно сессии (tmux-calls) судить после него
    leaked = sorted(str(p.relative_to(st.dir)) for p in [*st.log.rglob("*"), st.dir / "tmux-calls"]
                    if p.is_file() and "секреты" not in p.parts
                    and value in p.read_text(encoding="utf-8", errors="replace"))
    check("б7) ключ из группы без ключа: в очереди, значения нет вне хранилища секретов",
          (4, []), (len(queue_files(st)), leaked))
    check("б8) сессия разбужена: пинок называет сообщение непроверенным", True,
          "НЕ ПРОВЕРЕНО" in st.text("tmux-calls"))
    # Отметка «сказано» глушит строку о паспорте на окно, а не навсегда.
    told_mark = st.log / "owner-key-missing.told"
    past = time.time() - 61 * 60
    os.utime(told_mark, (past, past))
    st.say_in("слово после окна")
    time.sleep(2)
    told = [r["form"].get("text", "") for r in st.calls("sendMessage")
            if r["form"].get("chat_id") == str(GROUP)]
    check("б9) окно кончилось — строка о паспорте сказана снова", 2,
          sum("TG_OWNER_ID" in t for t in told))
    if not cases.ok:
        st.show()

# ── 3ж. собеседник группы (TG_GROUP_SPEAKERS): текст — да, кнопка и «да» — только владелец ──
def lib_cli(*argv: str, stdin: str = "") -> dict:
    """consent_buttons.py так, как его зовёт диспетчер; ответ — JSON вердикта."""
    done = subprocess.run(["python3", str(LIB / "consent_buttons.py"), *argv], input=stdin,
                          capture_output=True, text=True, timeout=30)
    try:
        verdict = json.loads(done.stdout)
    except ValueError:
        verdict = {"ошибка": (done.stdout + done.stderr)[-300:]}
    return verdict if isinstance(verdict, dict) else {}


def group_message(from_id: int, text: str, chat_id: int = GROUP, name: str = "Партнёр") -> dict:
    return {"message_id": 7, "date": int(time.time()), "text": text,
            "chat": {"id": chat_id, "type": "supergroup" if chat_id < 0 else "private"},
            "from": {"id": from_id, "is_bot": False, "first_name": name}}


def probe_speaker_judge(yard: Yard) -> None:
    """Больной случай копии sample-28 23.11: партнёр владельца написал в группу 25 сообщений, судья
    отправителя отбросил все («чужой from.id»), тексты не сохранились нигде. Договор: TG_GROUP_SPEAKERS
    паспорта — from.id через запятую, чьи ТЕКСТЫ в группе идут во входящие; нажатие кнопки и согласие —
    по-прежнему только TG_OWNER_ID; пустой список — как было."""
    print("— 3ж. судья: собеседник из TG_GROUP_SPEAKERS — текст принят, нажатие — отказ")
    speakers = f" 111 , {SPEAKER}"   # пробелы вокруг запятой — так ключ впишет человек
    chat, owner = str(GROUP), str(OWNER)
    said = lib_cli("sender", chat, owner, speakers, stdin=json.dumps(group_message(SPEAKER, "проверь видео")))
    check("ж1) текст собеседника из списка: не отказ (ответа «answer» нет)", False, "answer" in said)
    check("ж1) вердикт собеседника отличен от вердикта владельца и называет его from.id", (True, True),
          (said != {}, str(SPEAKER) in json.dumps({k: v for k, v in said.items() if k not in ("answer", "log")})))
    print(f"    вердикт ж1: {said}")
    empty = lib_cli("sender", chat, owner, "", stdin=json.dumps(group_message(SPEAKER, "проверь видео")))
    check("ж2) пустой список: текст собеседника — отказ, как было", True, "answer" in empty)
    absent = lib_cli("sender", chat, owner, stdin=json.dumps(group_message(SPEAKER, "проверь видео")))
    check("ж2) ключа нет вовсе (копия до обновления): отказ, как было", True, "answer" in absent)
    stranger = lib_cli("sender", chat, owner, speakers,
                       stdin=json.dumps(group_message(STRANGER, "проверь видео", name="Незнакомец")))
    check("ж3) чужой не из списка: отказ", True, "answer" in stranger)
    private = lib_cli("sender", chat, owner, speakers,
                      stdin=json.dumps(group_message(SPEAKER, "проверь видео", chat_id=SPEAKER)))
    check("ж4) собеседник не из канала (свой chat.id): отказ — список действует только в группе", True,
          "answer" in private)
    check("ж5) владелец со списком: как было ({})", {},
          lib_cli("sender", chat, owner, speakers, stdin=json.dumps(group_message(OWNER, "да", name="Владелец"))))
    # Нажатие собеседника по живому запросу: «отправлено» есть, отказ не по чужой причине.
    log = yard.root / "speaker-judge"
    log.mkdir()
    nonce = "S" * 22
    lib_cli("sent", str(log), nonce, f"/tmp/proba-speaker-{os.getpid()}",
            stdin=json.dumps({"ok": True, "result": {"message_id": 5}}))
    press = {"id": "cb-sp", "from": {"id": SPEAKER, "first_name": "Партнёр"}, "data": f"c:{nonce}:y",
             "message": {"message_id": 5, "chat": {"id": GROUP, "type": "supergroup"}}}
    pressed = lib_cli("judge", str(log), chat, "", owner, speakers, stdin=json.dumps(press))
    decisions = [r.get("event") for r in read_jsonl(log / "consent-buttons.jsonl") if r.get("event") in (YES, NO)]
    check("ж6) нажатие «Да» собеседником из списка: отказ, решения нет", ("Это не твой запрос", []),
          (pressed.get("answer"), decisions))
    owner_press = dict(press, id="cb-ow", **{"from": {"id": OWNER, "first_name": "Владелец"}})
    lib_cli("judge", str(log), chat, "", owner, speakers, stdin=json.dumps(owner_press))
    decisions = [r.get("event") for r in read_jsonl(log / "consent-buttons.jsonl") if r.get("event") in (YES, NO)]
    check("ж7) контроль: то же нажатие владельца со списком — решение «да» записано", [YES], decisions)


def group_notices(st: Stand, needle: str) -> list:
    return [r["form"].get("text", "") for r in st.calls("sendMessage")
            if r["form"].get("chat_id") == str(GROUP) and needle in r["form"].get("text", "")]


def reacted(st: Stand, chat: int) -> list:
    """message_id, на которые в чат встала реакция с эмодзи: квитанция «принял» — реакция (ф5)."""
    def emoji(form: dict) -> bool:
        try:
            return any(x.get("emoji") for x in json.loads(form.get("reaction") or "[]"))
        except (ValueError, AttributeError, TypeError):
            return False
    return [int(r["form"]["message_id"]) for r in st.calls("setMessageReaction")
            if r["form"].get("chat_id") == str(chat) and emoji(r["form"])]


def receipts(st: Stand, chat: int) -> int:
    """Квитанций в чат в любом виде — реакцией или запасным текстом «принял»: где квитанции быть
    не должно, молчать обязаны оба пути."""
    texts = [r for r in st.calls("sendMessage") if r["form"].get("chat_id") == str(chat)
             and r["form"].get("text", "").startswith("принял")]
    return len(reacted(st, chat)) + len(texts)


def speaker_questions(st: Stand, who: int) -> list:
    """Вопрос «добавить в собеседники?» о from.id: сообщение в канал с кнопками, где назван id."""
    return [r for r in st.calls("sendMessage") if r["form"].get("chat_id") == str(GROUP)
            and str(who) in r["form"].get("text", "") and keyboard(r["form"])]


def speaker_requests(st: Stand, who: int) -> list:
    return [r for r in read_jsonl(st.requests) if r.get("event") == REQUEST
            and data_of(r).get("вид") == SPEAKER_KIND and str(who) in str(data_of(r).get("цель"))]


def question_button(st: Stand, who: int, answer: str = "y") -> tuple[str | None, object]:
    """(callback_data, message_id) первого вопроса о from.id, дошедшего до «отправлено»."""
    questions = speaker_questions(st, who)
    data = next((d for q in questions[:1] for d in keyboard(q["form"]) if d.endswith(f":{answer}")), None)
    nonce = data.split(":")[1] if data else None
    wait_for(lambda: st.sent_id(nonce) is not None)
    return data, st.sent_id(nonce)


def age_stand(st: Stand, seconds: float) -> None:
    """Сдвинуть прошлое стенда: отметки .told и ts журналов согласия — на seconds назад."""
    for mark in st.log.rglob("*.told"):
        past = mark.stat().st_mtime - seconds
        os.utime(mark, (past, past))
    for journal in (st.requests, st.buttons):
        rows = read_jsonl(journal)
        for row in rows:
            for holder in (row, data_of(row)):
                if isinstance(holder.get("ts"), str):
                    when = dt.datetime.fromisoformat(holder["ts"]) - dt.timedelta(seconds=seconds)
                    holder["ts"] = when.isoformat(timespec="seconds")
        journal.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def speaker_files(st: Stand, who: int, name: str) -> list:
    """Файлы входящих, первая строка которых — подпись «от: <имя> <id>»."""
    return [f for f in queue_files(st)
            if f.read_text(encoding="utf-8").startswith(f"от: {name} {who}")]


def probe_group_speaker(yard: Yard) -> None:
    """Тот же больной случай на настоящем диспетчере: собеседник — во входящие с подписью «от: имя id»
    и с «принял», но мимо носителей слова владельца (согласия, машинный журнал входящих); незнакомец —
    ни файла, ни текста нигде, владельцу одно извещение на id в сутки с именем ключа."""
    print("— 3з. группа с собеседником: его текст во входящих с подписью, незнакомцу — извещение владельцу")
    st = Stand(yard, "group-speaker", chat_id=GROUP, owner_id=OWNER, speakers=f"111, {SPEAKER}")
    before = owner_word_counts(st)
    said = st.say_in("партнёр: проверь ролик к пятнице", from_id=SPEAKER, name="Партнёр")
    files = queue_files(st)
    body = files[-1].read_text(encoding="utf-8") if files else ""
    check("з1) текст собеседника лёг во входящие файлом", 1, len(files))
    check("з2) файл несёт текст, первая строка — подпись «от: Партнёр <id>»", (True, True),
          ("партнёр: проверь ролик к пятнице" in body, body.startswith(f"от: Партнёр {SPEAKER}")))
    # Квитанция уходит фоном (kvitanciya_async): ждать её, а не читать раз.
    check("з3) собеседнику ушла квитанция «принял», как владельцу: реакция на ЕГО сообщение", True,
          wait_for(lambda: said in reacted(st, GROUP)))
    # Пинок уходит фоном (kick_async) и под нагрузкой опаздывает дольше квитанции: ждать его, а не читать раз.
    check("з4) сессия разбужена и знает, что пишет не владелец (from.id в пинке)", True,
          wait_for(lambda: str(SPEAKER) in st.text("tmux-calls")))
    st.say_in("да", from_id=SPEAKER, name="Партнёр")
    check("з5) текст и «да» собеседника мимо носителей слова владельца: ни согласия, ни inbox.jsonl",
          before[:2], owner_word_counts(st)[:2])
    st.say_in("да")
    check("з6) контроль: «да» владельца в той же группе засчитано", before[0] + 1,
          owner_word_counts(st)[0])

    # Незнакомец: текст не хранится нигде, владельцу — одно извещение на id в сутки.
    files_before = len(queue_files(st))
    secret_words = f"незнакомый-текст-{secrets.token_hex(6)}"
    st.say_in(f"{secret_words} раз", from_id=STRANGER, name="Незнакомец")
    st.say_in(f"{secret_words} два", from_id=STRANGER, name="Незнакомец")
    time.sleep(2)
    check("з7) текст незнакомца в очередь не лёг", files_before, len(queue_files(st)))
    # updates.jsonl — вход подставного Telegram, его пишет сама проба.
    leaked = sorted(str(p.relative_to(st.dir)) for p in st.dir.rglob("*")
                    if p.is_file() and p.name != "updates.jsonl"
                    and secret_words in p.read_text(encoding="utf-8", errors="replace"))
    check("з8) текста незнакомца нет ни в журналах, ни в каталоге стенда, ни в отправленном", [], leaked)
    asked = wait_for(lambda: speaker_questions(st, STRANGER))
    questions = speaker_questions(st, STRANGER)
    check("з9) на два слова незнакомца — ОДИН вопрос владельцу, и только он называет id", (True, 1, 1),
          (asked, len(questions), len(group_notices(st, str(STRANGER)))))
    check("з9) вопрос несёт имя, кнопки Да/Нет и запрос вида «собеседник» с from.id", (True, ["n", "y"], 1),
          (any("Незнакомец" in q["form"].get("text", "") for q in questions),
           sorted(d.rsplit(":", 1)[-1] for q in questions[:1] for d in keyboard(q["form"])),
           len(speaker_requests(st, STRANGER))))
    st.say_in("привет", from_id=STRANGER2, name="Другой")
    wait_for(lambda: speaker_questions(st, STRANGER2))
    check("з10) другой незнакомец — свой вопрос (отметка на id, не общая)", 1,
          len(speaker_questions(st, STRANGER2)))
    check("з10) собеседник из списка вопроса не вызвал", [], speaker_questions(st, SPEAKER))
    marks = [p for p in st.log.rglob("*.told") if str(STRANGER) in p.name]
    check("з11) отметка «сказано» — файл .told с from.id незнакомца в имени", 1, len(marks))
    age_stand(st, 25 * 3600)
    st.say_in("снова", from_id=STRANGER, name="Незнакомец")
    wait_for(lambda: len(speaker_questions(st, STRANGER)) >= 2)
    check("з12) сутки прошли без ответа — вопрос о том же id задан снова", 2,
          len(speaker_questions(st, STRANGER)))
    if not cases.ok:
        st.show()


# ── 3и. вопрос «добавить в собеседники?»: Да/Нет владельца, команды собеседника ──
# Список собеседников, который пишет «Да» владельца: файл агента в каталоге состояния панели.
# Паспорт (install.conf) — ручной список владельца, root:root на машине; дверь его не пишет
# (спека двери собеседника 24.11, вариант 3).
ROSTER = "group-speakers"


def roster_of(st: Stand) -> Path:
    return st.dir / "panel" / ROSTER


def roster_ids(path: Path) -> list:
    try:
        return [s.strip() for s in path.read_text(encoding="utf-8").splitlines() if s.strip()]
    except OSError:
        return []


def answer_text(st: Stand, callback_id: str):
    return next((r["form"].get("text") for r in st.calls("answerCallbackQuery")
                 if r["form"].get("callback_query_id") == callback_id), None)


def edit_texts(st: Stand, message_id) -> list:
    return [r["form"].get("text", "") for r in st.calls("editMessageText")
            if message_id is not None and r["form"].get("message_id") == str(message_id)]


def saved_files(st: Stand, body: str) -> list:
    """Пути из строк файла входящих, которые указывают на скачанный во входящие/файлы/ файл стенда."""
    home = st.log / "inbox" / "файлы"
    found = []
    for word in body.split():
        path = Path(word)
        if path.is_absolute() and path.parent == home and path.is_file() \
                and path.read_bytes().startswith(b"proba-file:"):
            found.append(path)
    return found


def probe_speaker_attachment(yard: Yard) -> None:
    """Владелец 28.11: «картинки партнёра не было видно» — диспетчер выбрасывал вложение собеседника.
    Фото собеседника скачивается тем же путём, что у владельца, и ложится во входящие файлом
    «от: <имя> <id>» с подписью и ссылкой на сохранённый файл; незнакомцу — по-прежнему ничего."""
    print("— 3з-в. вложение собеседника: фото во входящих с «от:», подписью и ссылкой на файл")
    st = Stand(yard, "speaker-attachment", chat_id=GROUP, owner_id=OWNER, speakers=str(SPEAKER))
    # Токен стенда с кириллицей не ляжет в путь URL скачивания (http.client шлёт строку запроса ASCII),
    # а настоящий токен — ASCII. Диспетчер прочёл свой при старте; файл читает только скачивание.
    (st.dir / "token").write_text("000:STAND", encoding="utf-8")
    before = owner_word_counts(st)
    caption = f"партнёр: макет обложки {secrets.token_hex(3)}"
    photo = st.say_in("", from_id=SPEAKER, name="Партнёр", caption=caption,
                      photo=[{"file_id": "mini-1", "file_size": 10}, {"file_id": "big-1", "file_size": 99}])
    files = speaker_files(st, SPEAKER, "Партнёр")
    body = files[-1].read_text(encoding="utf-8") if files else ""
    check("зв1) фото собеседника с подписью — файл во входящих с первой строкой «от: Партнёр <id>»", 1, len(files))
    check("зв2) в файле подпись к фото текстом", True, caption in body)
    saved = saved_files(st, body)
    check("зв3) в файле ссылка на сохранённый во входящие/файлы/ снимок, и это крупный размер", (1, True),
          (len(saved), bool(saved) and saved[0].read_bytes().endswith(b"big-1.jpg")))
    check("зв4) собеседнику ушла квитанция «принял»: реакция на его фото", True,
          wait_for(lambda: photo in reacted(st, GROUP)))
    check("зв5) сессия разбужена: пинок с from.id собеседника и путём файла", True,
          wait_for(lambda: str(SPEAKER) in st.text("tmux-calls") and "файлы" in st.text("tmux-calls")))
    bare = st.say_in("", from_id=SPEAKER, name="Партнёр", photo=[{"file_id": "bare-2", "file_size": 10}])
    files = speaker_files(st, SPEAKER, "Партнёр")
    body = files[-1].read_text(encoding="utf-8") if len(files) == 2 else ""
    check("зв6) фото без подписи — тоже лёг файлом «от:» со ссылкой на снимок", (2, 1),
          (len(files), len(saved_files(st, body))))
    check("зв7) подпись собеседника мимо носителей слова владельца: ни согласия, ни журнала входящих",
          before[:2], owner_word_counts(st)[:2])
    # Служебное сообщение собеседника (вход в группу) — ни текста, ни вложения: слова в нём нет,
    # и «принял» на него было бы ложью. Граница пути вложения — молчать, а не класть пустое.
    # Квитанция на фото без подписи идёт фоном (kvitanciya_async): счёт берётся после неё,
    # иначе запоздавшая чужая квитанция ложится в окно зв9.
    check("зв6б) на фото без подписи ушла своя квитанция «принял»", True,
          wait_for(lambda: bare in reacted(st, GROUP)))
    queued, sent = len(queue_files(st)), receipts(st, GROUP)
    st.say_in("", from_id=SPEAKER, name="Партнёр",
              new_chat_members=[{"id": SPEAKER, "is_bot": False, "first_name": "Партнёр"}])
    time.sleep(2)
    check("зв9) вход собеседника в группу без текста и вложения: во входящие не лёг, квитанции нет",
          (queued, sent), (len(queue_files(st)), receipts(st, GROUP)))
    queued = len(queue_files(st))
    st.say_in("", from_id=STRANGER, name="Незнакомец", caption="мой снимок",
              photo=[{"file_id": "alien-3", "file_size": 10}])
    time.sleep(2)
    check("зв8) незнакомец с фото: во входящие не лёг, снимок не скачан", (queued, False),
          (len(queue_files(st)), any("alien-3" in p.name for p in (st.log / "inbox").rglob("*"))))
    if not cases.ok:
        st.show()


def probe_speaker_yes(yard: Yard) -> None:
    """Больной случай копии sample-28 24.11: паспорт root:root 0644, агент без sudo — «Да» владельца
    дописывало id в install.conf, запись падала, владелец получал тишину. Прежняя проба писала в
    свой writable паспорт и была зелёной. Договор: паспорт стенда 0444 (как root-паспорт для
    агента); «Да» ВЛАДЕЛЬЦА кладёт id в $PANEL_STATE_DIR/group-speakers (0640), паспорт байт в
    байт прежний; нажатие кого-то другого файла не создаёт (судья)."""
    print("— 3и. «Да» владельца при паспорте без права записи: id в group-speakers, паспорт цел")
    st = Stand(yard, "speaker-yes", chat_id=GROUP, owner_id=OWNER, speakers=str(SPEAKER))
    passport = st.dir / "install.conf"
    passport.chmod(0o444)
    before = passport.read_bytes()
    roster = roster_of(st)
    st.say_in("здравствуйте, я монтажёр", from_id=STRANGER, name="Незнакомец")
    check("и1) незнакомцу — вопрос владельцу с кнопками", True,
          wait_for(lambda: speaker_questions(st, STRANGER)))
    data, message_id = question_button(st, STRANGER)
    check("и1) вопрос дошёл до «отправлено» (есть message_id)", True, message_id is not None)
    by_stranger = st.press(data, message_id, from_id=STRANGER)
    by_speaker = st.press(data, message_id, from_id=SPEAKER)
    time.sleep(1)
    check("и2) «Да» самого незнакомца и собеседника: файла списка нет, паспорт цел", (False, before),
          (roster.exists(), passport.read_bytes()))
    check("и2) обоим — отказ судьи «Это не твой запрос»", ["Это не твой запрос"] * 2,
          [answer_text(st, by_stranger), answer_text(st, by_speaker)])
    st.press(data, message_id)
    wait_for(lambda: str(STRANGER) in roster_ids(roster))
    check("и3) «Да» владельца: id в group-speakers одной строкой", [str(STRANGER)], roster_ids(roster))
    check("и4) паспорт байт в байт прежний и по-прежнему 0444", (before, "0o444"),
          (passport.read_bytes(), oct(passport.stat().st_mode & 0o777)))
    check("и5) файл списка 0640 (агенту и группе панели, не всем)", "0o640",
          oct(roster.stat().st_mode & 0o777) if roster.exists() else "нет файла")
    check("и5) владельцу — правка сообщения вопроса без «Не записал»", (True, False),
          (bool(edit_texts(st, message_id)), any("Не записал" in t for t in edit_texts(st, message_id))))
    st.say_in("ролик готов, посмотрите", from_id=STRANGER, name="Незнакомец")
    check("и6) следующее слово того же id — во входящих с подписью «от:»", 1,
          len(speaker_files(st, STRANGER, "Незнакомец")))
    check("и6) и второго вопроса о нём нет", 1, len(speaker_questions(st, STRANGER)))
    st.say_in("а прежний список жив?", from_id=SPEAKER, name="Партнёр")
    check("и7) собеседник из паспорта по-прежнему собеседник (объединение, не замена)", 1,
          len(speaker_files(st, SPEAKER, "Партнёр")))
    if not cases.ok:
        st.show()


def probe_speaker_restart(yard: Yard) -> None:
    """Обновление перезапускает диспетчер: список из файла обязан действовать С ПЕРВОГО слова после
    старта, а не только после следующего «Да». Битые строки файла отбрасываются, диспетчер жив."""
    print("— 3и2. перезапуск: собеседник из group-speakers узнан сразу, битые строки не валят канал")
    st = Stand(yard, "speaker-restart", chat_id=GROUP, owner_id=OWNER, speakers=str(SPEAKER),
               panel_files={ROSTER: f"мусор\n12a\n\n {STRANGER} \n1;rm\n"})
    st.say_in("я из файла списка", from_id=STRANGER, name="Незнакомец")
    check("и8) id из файла — во входящих с «от:» сразу после старта", 1,
          len(speaker_files(st, STRANGER, "Незнакомец")))
    # Запрос пишется в журнал до ответа диспетчера, а сообщение с кнопками уходит позже:
    # судится журнал запросов, иначе проверка зелена просто раньше отправки.
    check("и8) и вопроса о нём нет (ни запроса в журнале)", [], speaker_requests(st, STRANGER))
    st.say_in("я из паспорта", from_id=SPEAKER, name="Партнёр")
    check("и9) id из паспорта — тоже собеседник (объединение)", 1,
          len(speaker_files(st, SPEAKER, "Партнёр")))
    owner_said = st.say_in("да")
    check("и9) контроль: диспетчер жив, слово владельца обработано", True, st.processed(owner_said))
    if not cases.ok:
        st.show()


def probe_speaker_refused(yard: Yard) -> None:
    """Каталог списка без права записи: владелец обязан УЗНАТЬ, что не записано (правка сообщения
    «Не записал: <причина>»), а не тишина; отметка вопроса старится — следующее слово спросит снова."""
    print("— 3и3. запись списка не вышла: владельцу «Не записал», отметка .told состарена")
    st = Stand(yard, "speaker-refused", chat_id=GROUP, owner_id=OWNER, speakers=str(SPEAKER))
    st.say_in("здравствуйте", from_id=STRANGER, name="Незнакомец")
    wait_for(lambda: speaker_questions(st, STRANGER))
    data, message_id = question_button(st, STRANGER)
    (st.dir / "panel").chmod(0o555)
    try:
        st.press(data, message_id)
        time.sleep(1)
    finally:
        (st.dir / "panel").chmod(0o755)
    texts = edit_texts(st, message_id)
    check("и10) файла списка нет", False, roster_of(st).exists())
    check("и11) владельцу — правка сообщения вопроса «Не записал: …»", True,
          any(t.startswith("Не записал") for t in texts))
    marks = [p for p in st.log.rglob("*.told") if str(STRANGER) in p.name]
    check("и12) отметка .told незнакомца состарена (старше суток)", (1, True),
          (len(marks), all(m.stat().st_mtime < time.time() - 24 * 3600 for m in marks)))
    if not cases.ok:
        st.show()


def probe_speaker_no_key(yard: Yard) -> None:
    """Решение лида 24.11 (2): вопрос незнакомцу — по признаку группы (TG_OWNER_ID задан), а не по
    наличию ключа TG_GROUP_SPEAKERS: обновление ключ в паспорт копии не вносит, и на sample-28
    вопрос не пришёл бы никогда."""
    print("— 3и4. паспорт без TG_GROUP_SPEAKERS, TG_OWNER_ID задан: незнакомцу — вопрос владельцу")
    st = Stand(yard, "speaker-no-key", chat_id=GROUP, owner_id=OWNER, speakers=None)
    check("и13) стенд: ключа TG_GROUP_SPEAKERS в паспорте нет", False,
          "TG_GROUP_SPEAKERS" in st.text("install.conf"))
    st.say_in("здравствуйте", from_id=STRANGER, name="Незнакомец")
    check("и14) вопрос «добавить в собеседники?» о незнакомце задан", True,
          wait_for(lambda: speaker_questions(st, STRANGER), 10))
    if not cases.ok:
        st.show()


def lib_raw(*argv: str) -> subprocess.CompletedProcess:
    return subprocess.run(["python3", str(LIB / "consent_buttons.py"), *argv],
                          capture_output=True, text=True, timeout=30)


def probe_speaker_door(yard: Yard) -> None:
    """Дверь списка: consent_buttons.py speaker-add <файл> <id> и speakers <паспорт> <файл>.
    Отказы — до записи; повтор — без второй строки; чтение отбрасывает битые строки."""
    print("— 3м. дверь списка собеседников: speaker-add отказы и повтор, speakers — объединение")
    home = yard.root / "speaker-door"
    home.mkdir()
    roster = home / ROSTER
    for bad, why in (("12a", "буква"), ("", "пусто"), ("1" * 16, "16 цифр"), ("1;rm", "команда"),
                     ("123\n", "перевод строки")):
        done = lib_raw("speaker-add", str(roster), bad)
        shown = bad.replace("\n", r"\n")   # имя случая — одна строка журнала
        check(f"м1) speaker-add «{shown}» ({why}): код 3, файла нет", (3, False), (done.returncode, roster.exists()))
    done = lib_raw("speaker-add", str(roster), str(STRANGER))
    check("м2) speaker-add id: код 0, одна строка, 0640", (0, [str(STRANGER)], "0o640"),
          (done.returncode, roster_ids(roster), oct(roster.stat().st_mode & 0o777) if roster.exists() else "нет"))
    done = lib_raw("speaker-add", str(roster), str(STRANGER))
    check("м3) повтор id: код 0 и по-прежнему одна строка", (0, [str(STRANGER)]),
          (done.returncode, roster_ids(roster)))
    lib_raw("speaker-add", str(roster), str(STRANGER2))
    check("м3) второй id — второй строкой, первый на месте", [str(STRANGER), str(STRANGER2)], roster_ids(roster))
    done = lib_raw("speaker-add", str(home / "нет-каталога" / ROSTER), str(STRANGER))
    check("м4) каталога нет: код 5 с причиной, без трассировки", (5, True, False),
          (done.returncode, bool(done.stdout.strip() or done.stderr.strip()), "Traceback" in done.stderr))
    with open(roster, "a", encoding="utf-8") as fh:
        fh.write("мусор\n12a\n\n 333 \n1;rm\n" + "9" * 16 + "\n")
    done = lib_raw("speakers", f" 111 , {SPEAKER}", str(roster))
    got = sorted(s for s in done.stdout.strip().split(",") if s)
    want = sorted(["111", str(SPEAKER), str(STRANGER), str(STRANGER2), "333"])
    check("м5) speakers: паспорт ∪ файл, битые строки отброшены", (0, want), (done.returncode, got))
    done = lib_raw("speakers", "111", str(home / "нет-файла"))
    check("м6) файла нет: speakers отдаёт паспорт", (0, "111"), (done.returncode, done.stdout.strip()))
    done = lib_raw("speakers", "", str(home / "нет-файла"))
    check("м6) ни паспорта, ни файла: пусто, код 0", (0, ""), (done.returncode, done.stdout.strip()))
    probe_speaker_door_links(yard)


def probe_speaker_door_links(yard: Yard) -> None:
    """Каталог списка — 2770 agent:harness-panel: учётка панели может положить симлинк на место
    файла списка, его .tmp или .lock. Писатель-агент не должен писать или обрезать цель симлинка
    (файл агента вне каталога), а чтение — тянуть строки чужого файла в список."""
    home = yard.root / "speaker-links"
    home.mkdir()
    roster = home / ROSTER
    victims = {name: home / f"жертва-{name}" for name in ("tmp", "lock", "list")}
    for victim in victims.values():
        victim.write_text("777\nсекрет агента\n", encoding="utf-8")
    (home / (ROSTER + ".tmp")).symlink_to(victims["tmp"])
    (home / (ROSTER + ".lock")).symlink_to(victims["lock"])
    roster.symlink_to(victims["list"])
    done = lib_raw("speakers", "", str(roster))
    check("м7) список-симлинк: строки цели в список не попадают", (0, ""), (done.returncode, done.stdout.strip()))
    lib_raw("speaker-add", str(roster), str(STRANGER))
    check("м7) speaker-add не пишет и не обрезает цели симлинков .tmp/.lock/списка",
          ["777\nсекрет агента\n"] * 3, [v.read_text(encoding="utf-8") for v in victims.values()])


def probe_speaker_no(yard: Yard) -> None:
    """«Нет» владельца: ключ не тронут, отметка .told — на сутки от нажатия, вопроса снова нет."""
    print("— 3к. «Нет» владельца на вопрос о собеседнике: ключ цел, сутки тишины")
    st = Stand(yard, "speaker-no", chat_id=GROUP, owner_id=OWNER, speakers=str(SPEAKER))
    passport = st.dir / "install.conf"
    before = passport.read_text(encoding="utf-8")
    st.say_in("здравствуйте", from_id=STRANGER, name="Незнакомец")
    wait_for(lambda: speaker_questions(st, STRANGER))
    data, message_id = question_button(st, STRANGER, "n")
    check("к1) вопрос с кнопкой «Нет» дошёл до «отправлено»", (True, True),
          (data is not None, message_id is not None))
    # Отметка вопроса старится почти на сутки: «Нет» обязано продлить её от нажатия.
    past = time.time() - 23 * 3600
    for mark in st.log.rglob("*.told"):
        os.utime(mark, (past, past))
    pressed_at = time.time()
    st.press(data, message_id)
    time.sleep(1)
    check("к2) «Нет» владельца: паспорт не тронут", before, passport.read_text(encoding="utf-8"))
    marks = [p for p in st.log.rglob("*.told") if str(STRANGER) in p.name]
    check("к3) отметка .told с id — свежая, от нажатия «Нет»", (1, True),
          (len(marks), all(m.stat().st_mtime >= pressed_at - 2 for m in marks)))
    st.say_in("ну пожалуйста", from_id=STRANGER, name="Незнакомец")
    time.sleep(2)
    check("к4) незнакомец пишет снова — вопроса нет, запроса нет", (1, 1),
          (len(speaker_questions(st, STRANGER)), len(speaker_requests(st, STRANGER))))
    check("к4) его текст по-прежнему не во входящих", [], speaker_files(st, STRANGER, "Незнакомец"))
    if not cases.ok:
        st.show()


def probe_speaker_commands(yard: Yard) -> None:
    """Решение лида 23.11: текст собеседника идёт мимо команд бота — «/pause» собеседника паузы
    не ставит, «/resume» не снимает; оба ложатся во входящие с подписью."""
    print("— 3л. команды бота от собеседника: не исполняются, текст во входящих с «от:»")
    st = Stand(yard, "speaker-commands", chat_id=GROUP, owner_id=OWNER, speakers=str(SPEAKER))
    pause = st.dir / "panel" / "пауза.json"
    st.say_in("/pause", from_id=SPEAKER, name="Партнёр")
    files = speaker_files(st, SPEAKER, "Партнёр")
    check("л1) «/pause» собеседника: пауза не встала", False, pause.exists())
    check("л2) «/pause» лёг во входящие с подписью", (1, True),
          (len(files), any("/pause" in f.read_text(encoding="utf-8") for f in files)))
    st.say_in("/pause")
    check("л3) контроль: «/pause» владельца в той же группе паузу ставит", True,
          wait_for(pause.exists, 10))
    st.say_in("/resume", from_id=SPEAKER, name="Партнёр")
    files = speaker_files(st, SPEAKER, "Партнёр")
    check("л4) «/resume» собеседника паузу не снял, текст во входящих", (True, True),
          (pause.exists(), any("/resume" in f.read_text(encoding="utf-8") for f in files)))
    if not cases.ok:
        st.show()


# ── 4. повтор и прежнее сообщение ───────────────────────────────────────────
def probe_repeat(st: Stand) -> None:
    print("— 4. повтор нажатия, прежнее сообщение, «Нет»")
    target = st.secret(f"p4-{secrets.token_hex(3)}.txt")
    nonce, mid = st.ask_sent(target)
    st.press(yes_data(nonce), mid) if nonce else None
    cb2 = st.press(yes_data(nonce), mid) if nonce else None
    cb3 = st.press(yes_data(nonce, "n"), mid) if nonce else None
    check("4а) второе «Да» и «Нет» после «Да»: запись одна, «да»", [YES],
          [r.get("event") for r in st.records(nonce)])
    check("4а) на повторные нажатия ответ вызван", (1, 1), (st.answers(cb2), st.answers(cb3)))

    # Первый ответ API без message_id: «отправлено» не пишется, запрос шлётся заново.
    (st.dir / "drop-next-id").write_text("", encoding="utf-8")
    target_b = st.secret(f"p4b-{secrets.token_hex(3)}.txt")
    _rc, _out, nonce_b = st.ask(target_b)
    if nonce_b:
        wait_for(lambda: len(st.keyboard_sends(nonce_b)) >= 2 and st.sent_id(nonce_b) is not None)
    sends = st.keyboard_sends(nonce_b)
    first = sends[0].get("assigned") if sends else None
    last = sends[-1].get("assigned") if len(sends) >= 2 else None
    check("4б) ответ без message_id — запрос отправлен заново", True, len(sends) >= 2)
    check("4б) «отправлено» одно, с message_id второй отправки", (1, last),
          (len(st.records(nonce_b, (SENT,))), st.sent_id(nonce_b)))
    cb_old = st.press(yes_data(nonce_b), first) if nonce_b and first else None
    check("4в) нажатие на прежнем сообщении: записи нет, ответ вызван", ([], 1),
          (st.records(nonce_b), st.answers(cb_old)))
    st.press(yes_data(nonce_b), last) if nonce_b and last else None
    check("4в) контроль: нажатие на последнем сообщении записано", [YES],
          [r.get("event") for r in st.records(nonce_b)])

    target_n = st.secret(f"p4n-{secrets.token_hex(3)}.txt")
    nonce_n, mid_n = st.ask_sent(target_n)
    cb_n = st.press(yes_data(nonce_n, "n"), mid_n) if nonce_n else None
    check("4г) «Нет»: запись «нет», ответ 1, клавиатура снята", ([NO], 1, True),
          ([r.get("event") for r in st.records(nonce_n)], st.answers(cb_n), st.edits(mid_n) >= 1))


# ── 5. срок ─────────────────────────────────────────────────────────────────
def age_sent(st: Stand, nonce: str, minutes: int) -> None:
    """Старит «отправлено» в журнале стенда: нажатие, обработанное после срока."""
    lines = st.buttons.read_text(encoding="utf-8").splitlines()
    out = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            out.append(line)
            continue
        if row.get("event") == SENT and data_of(row).get("nonce") == nonce:
            row["ts"] = now_iso(minutes * 60)
        out.append(json.dumps(row, ensure_ascii=False))
    st.buttons.write_text("\n".join(out) + "\n", encoding="utf-8")


def rewrite_request(st: Stand, nonce: str | None, target: Path) -> None:
    """Сессия переписывает цель своего запроса (как `sed -i`) после отправки владельцу."""
    out = []
    for line in st.requests.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            out.append(line)
            continue
        if nonce and row.get("event") == REQUEST and data_of(row).get("nonce") == nonce:
            row["data"]["цель"] = str(target.resolve())
        out.append(json.dumps(row, ensure_ascii=False))
    st.requests.write_text("\n".join(out) + "\n", encoding="utf-8")


def probe_ttl(st: Stand) -> None:
    print("— 5. срок кнопки")
    # Срок у диспетчера — машинный: окружение стенда судья не слушает.
    ttl = machine_ttl()
    target = st.secret(f"p5-{secrets.token_hex(3)}.txt")
    nonce, mid = st.ask_sent(target)
    check("5) условие: запрос отправлен", True, mid is not None)
    if nonce and mid is not None:
        age_sent(st, nonce, ttl + 5)
    cb = st.press(yes_data(nonce), mid) if nonce else None
    check(f"5а) нажатие через {ttl + 5} мин после отправки: записи нет", [], st.records(nonce))
    check("5а) ответ вызван и клавиатура снята", (1, True), (st.answers(cb), st.edits(mid) >= 1))

    # Запрос старше срока без «отправлено» — не шлётся. Контроль: свежий рядом шлётся.
    stale_target = st.secret(f"p5s-{secrets.token_hex(3)}.txt")
    stale = secrets.token_urlsafe(16)
    with open(st.requests, "a", encoding="utf-8") as fh:
        fh.write(envelope("scripts/ask-consent.py", REQUEST, now_iso((ttl + 5) * 60),
                          {"nonce": stale, "цель": str(stale_target.resolve()),
                           "почему": "старый запрос"}) + "\n")
    _fresh_nonce, fresh_mid = st.ask_sent(st.secret(f"p5f-{secrets.token_hex(3)}.txt"))
    polls = st.polls()
    wait_for(lambda: st.polls() >= polls + 3)
    check("5б) контроль: свежий запрос того же круга отправлен", True, fresh_mid is not None)
    check("5б) запрос старше срока не отправлен за 3 круга", 0, len(st.keyboard_sends(stale)))


# ── 6. битый callback ───────────────────────────────────────────────────────
def probe_broken(st: Stand) -> None:
    print("— 6. битые нажатия не роняют диспетчер")
    before = len(read_jsonl(st.buttons))
    cbs = [st.press(None, 1),
           st.press("мусор", 1),
           st.press(f"c:{secrets.token_urlsafe(16)}:y", 1),
           st.press(f"c:{secrets.token_urlsafe(16)}:y", None, with_message=False),
           st.press("c:" + "x" * 40 + ":y", 1)]
    said = st.say_owner("проба шесть, метка-6")
    alive = True
    try:
        os.kill(st.disp_pid, 0)
    except ProcessLookupError:
        alive = False
    check("6а) диспетчер жив после битых нажатий", True, alive)
    def acks() -> list:
        """Квитанции на это сообщение: реакции на его message_id и запасной текст с его меткой."""
        texts = [r for r in st.calls("sendMessage") if r["form"].get("text", "").startswith("принял:")
                 and "метка-6" in r["form"].get("text", "")]
        return [m for m in reacted(st, OWNER) if m == said] + texts
    # «принял» уходит фоном (kvitanciya_async) — после сдвига offset.
    wait_for(lambda: said in reacted(st, OWNER))
    time.sleep(1)   # вдогонку к реакции мог уйти лишний текст: считать после него
    check("6б) следующее сообщение владельца получило «принял» — реакцию, ровно одну", [said], acks())
    check("6б) и легло в inbox.jsonl", True, "метка-6" in st.text("log/inbox.jsonl"))
    check("6в) на каждое битое нажатие ответ вызван ровно раз", [1] * len(cbs), [st.answers(c) for c in cbs])
    check("6г) записей в журнале кнопок не прибавилось", before, len(read_jsonl(st.buttons)))


# ── 7–8. дверь protected-delete.py ──────────────────────────────────────────
class Door:
    """Свой стенд двери: секреты, копии, журналы; записи кнопок кладёт проба."""

    def __init__(self, yard: Yard, name: str) -> None:
        d = self.dir = yard.root / name
        self.log, self.secrets, self.backups = d / "log", d / "secrets", d / "backups"
        for p in (self.log, self.secrets, self.backups):
            p.mkdir(parents=True)
        # Пустой журнал слов: иначе дверь отказала бы «слово ПРОЧИТАТЬ НЕ СМОГЛИ»
        # раньше кнопки, а слово «удали файл» открыло бы всё мимо кнопки.
        (self.log / "inbox.jsonl").write_text("", encoding="utf-8")
        self.buttons = self.log / "consent-buttons.jsonl"
        (d / "install.conf").write_text(
            f'LOG_DIR="{self.log}"\nSECRETS_DIR="{self.secrets}"\nBACKUP_DIR="{self.backups}"\n'
            f'TG_CHAT_ID="{OWNER}"\n', encoding="utf-8")
        (d / "harness.conf").write_text(f"CONSENT_BUTTON_TTL_MIN={TTL_MIN}\nCONFIRM_MAX_AGE_MIN=60\n",
                                        encoding="utf-8")
        # Окружение — для своих каталогов ДВЕРИ (журналы, секреты, копии); судья его не слушает.
        self.env = dict(os.environ, HARNESS_HOME=str(d), HARNESS_INSTALL_CONF=str(d / "install.conf"),
                        HARNESS_CONF=str(d / "harness.conf"), LOG_DIR=str(self.log),
                        HARNESS_LOG_DIR=str(self.log), SECRETS_DIR=str(self.secrets))
        self.carrier = {"lib": str(LIB), "папка": str(self.log), "граница": str(d), "окно_мин": 60,
                        "срок_кнопки_мин": TTL_MIN, "паспорт": config.из_файла(str(d / "install.conf")),
                        "ручки": config.из_файла(str(d / "harness.conf"))}

    def file(self, rel: str, root: Path | None = None) -> Path:
        path = (root or self.secrets) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"содержимое {rel}", encoding="utf-8")
        return path

    def decide(self, event: str, target: Path, ago_s: float) -> None:
        """Решение без поля «вид» (старая форма = удаление); просьба ask-consent — в ту же секунду.

        Дверь не удаляет изменённое после просьбы, а стенд создаёт файл только что: чтобы «Да» открыло, ago_s=0."""
        data = {"nonce": secrets.token_urlsafe(16), "цель": os.path.realpath(target),
                "message_id": 4000 + int(ago_s), "from_id": OWNER}
        self.ask(target, ago_s, data["nonce"])
        with open(self.buttons, "a", encoding="utf-8") as fh:
            fh.write(envelope("scripts/lib/consent_buttons.py", event, now_iso(ago_s), data) + "\n")

    def ask(self, target: Path, ago_s: float, nonce: str = "") -> None:
        """Просьба ask-consent на realpath цели (вид у неё есть всегда)."""
        with open(self.log / "consent-requests.jsonl", "a", encoding="utf-8") as fh:
            fh.write(envelope("scripts/ask-consent.py", REQUEST, now_iso(ago_s),
                              {"nonce": nonce or secrets.token_urlsafe(16), "вид": "удаление",
                               "цель": os.path.realpath(target), "почему": "проба"}) + "\n")

    def door(self, door: Path, *argv: str, lib: Path = LIB) -> subprocess.CompletedProcess:
        """Дверь раннером с носителем стенда."""
        return carrier_run(dict(self.carrier, lib=str(lib)), [str(door), *argv], self.env)

    def delete(self, target: Path, *extra: str) -> tuple[int, str]:
        done = self.door(DELETE, str(target), *extra)
        return done.returncode, (done.stdout + done.stderr).strip()


def probe_door(yard: Yard) -> None:
    print("— 7. protected-delete.py принимает кнопку")
    d = Door(yard, "door")
    a = d.file("a.txt")
    rc, _ = d.delete(a)
    check("7) контроль: без слова и без кнопки — отказ, файл цел", (1, True), (rc, a.exists()))
    d.decide(YES,a, 0)
    rc, out = d.delete(a)
    copies = list((d.backups / "секреты-удалённые").glob("a.txt.*"))
    check("7а) «да» на путь: удалён (код 0)", (0, False), (rc, a.exists()))
    check("7а) копия в BACKUP_DIR/секреты-удалённые/ с тем же содержимым", ["содержимое a.txt"],
          [c.read_text(encoding="utf-8") for c in copies])
    trace = [r for r in read_jsonl(d.log / "удаления-секретов.jsonl") if r.get("файл") == str(a.resolve())]
    check("7а) след удаления записан", 1, len(trace))

    a.write_text("воссоздан", encoding="utf-8")
    rc, _ = d.delete(a)
    check("7б) повтор на воссозданном файле — отказ, файл цел", (1, True), (rc, a.exists()))

    # Просьба про сам файл была: иначе отказ дал бы и суд парной просьбы, а не сверка цели «Да».
    d.decide(YES,d.secrets / "b.txt", 30)
    b2 = d.file("b.txt2")
    d.ask(b2, 120)
    rc, _ = d.delete(b2)
    check("7в) сосед (b.txt → b.txt2) — отказ, файл цел", (1, True), (rc, b2.exists()))
    inner = d.file("sub/f.txt")
    d.decide(YES,d.secrets / "sub", 30)
    d.ask(inner, 120)
    rc, _ = d.delete(inner)
    check("7в) «да» на родительский каталог не открывает файл в нём", (1, True), (rc, inner.exists()))

    e = d.file("e.txt")
    d.decide(NO,e, 30)
    rc, _ = d.delete(e)
    check("7г) «Нет» — отказ", (1, True), (rc, e.exists()))
    f = d.file("f.txt")
    d.decide(YES,f, 90)
    d.decide(NO,f, 30)
    rc, _ = d.delete(f)
    check("7д) «Да», затем «Нет» вторым запросом — отказ", (1, True), (rc, f.exists()))
    g = d.file("g.txt")
    d.decide(NO,g, 90)
    d.decide(YES,g, 0)
    rc, _ = d.delete(g)
    check("7д) контроль: «Нет», затем «Да» — удалён (судится последнее)", (0, False), (rc, g.exists()))

    h = d.file("h.txt")
    d.decide(YES,h, 0)
    rc_dry, _ = d.delete(h, "--сухо")
    check("7е) --сухо: код 0, файл цел", (0, True), (rc_dry, h.exists()))
    rc, _ = d.delete(h)
    check("7е) --сухо согласия не погасил: следом удалён", (0, False), (rc, h.exists()))

    old_yes = d.file("i.txt")
    d.decide(YES,old_yes, (TTL_MIN + 5) * 60)
    rc, _ = d.delete(old_yes)
    check(f"7ж) «да» старше {TTL_MIN} мин — отказ", (1, True), (rc, old_yes.exists()))

    long_ago = time.time() - 40 * 86400
    old_copy = d.file("staraja.dump", d.backups)
    os.utime(old_copy, (long_ago, long_ago))
    d.decide(YES,old_copy, 0)
    rc, _ = d.delete(old_copy)
    check("7з) копия старше порога по кнопке удалена", (0, False), (rc, old_copy.exists()))
    fresh = d.file("svezhaja.dump", d.backups)
    d.decide(YES,fresh, 0)
    rc, _ = d.delete(fresh)
    # Кнопка снимает порог возраста (спека §2): «Да» названо на этот самый файл.
    check("7з) свежая копия: «Да» кнопкой на неё снимает порог возраста", (0, False), (rc, fresh.exists()))

    # Текст владельца дверь не открывает никогда (спека §1): ни сам, ни после «Нет» кнопкой.
    w = Door(yard, "door-word")
    target = w.file("w.txt")
    with open(w.log / "inbox.jsonl", "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts": now_iso(60), "message_id": "9001", "chat_id": str(OWNER),
                             "text": f"удали файл {w.secrets}"}, ensure_ascii=False) + "\n")
    w.decide(NO,target, 30)
    rc, _ = w.delete(target)
    check("7и) слово владельца на каталог при последнем «Нет» кнопкой — отказ, файл цел",
          (1, True), (rc, target.exists()))


def machine_ttl() -> int:
    """Срок кнопки по harness.conf машины; ключа нет — умолчание судьи, сутки."""
    value = config.из_файла(f"{config.корень_машины()}/harness.conf").get("CONSENT_BUTTON_TTL_MIN", "")
    return int(value) if value.strip().isdigit() else 1440


def probe_carrier(yard: Yard) -> None:
    print("— 8. битый носитель кнопок")
    d = Door(yard, "door-broken")
    x = d.file("x.txt")
    d.decide(YES,x, 30)
    with open(d.buttons, "a", encoding="utf-8") as fh:
        fh.write("{битая строка\n")
    rc, out = d.delete(x)
    check("8а) битая строка: отказ, файл цел", (1, True), (rc, x.exists()))
    check("8а) причина названа: «журнал кнопок не прочитан» и имя носителя", (True, True),
          (UNREAD in out, "consent-buttons.jsonl" in out))
    check("8а) это не «согласия нет»", False, "мин нет" in out)

    # Валидный JSON, но не конверт (прежняя плоская форма): пропуск такой строки не
    # гасил бы «нет», поэтому дверь отказывает, хотя рядом лежит годное «да».
    flat = Door(yard, "door-flat")
    z = flat.file("z.txt")
    flat.decide(YES, z, 30)
    with open(flat.buttons, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts": now_iso(20), "событие": "нет", "nonce": secrets.token_urlsafe(16),
                             "цель": os.path.realpath(z), "message_id": 4100, "from_id": OWNER},
                            ensure_ascii=False) + "\n")
    rc, out = flat.delete(z)
    check("8д) строка не-конверт (плоская старая форма): отказ, файл цел", (1, True), (rc, z.exists()))
    check("8д) причина названа: «журнал кнопок не прочитан» и имя носителя", (True, True),
          (UNREAD in out, "consent-buttons.jsonl" in out))

    n = Door(yard, "door-nofile")
    y = n.file("y.txt")
    rc, out = n.delete(y)
    check("8б) файла кнопок нет — обычный отказ «согласия нет», не «прочитать не смогли»",
          (1, False), (rc, UNREAD in out))

    # Читатель: «носитель» — Носитель стенда аргументом; «каталог» — прежний довод каталога
    # (его у судьи нет: TypeError); «машина» — без носителя при окружении стенда.
    probe = ("import json, pathlib, sys; sys.path.insert(0, sys.argv[1]); import owner_word as o\n"
             "mode, target, logs = sys.argv[2], sys.argv[3], pathlib.Path(sys.argv[4])\n"
             "ask = {'носитель': lambda: o.согласие_кнопкой('удаление', target, носитель=o.Носитель(\n"
             "           папка=logs, uid=None, паспорт={'TG_CHAT_ID': sys.argv[5]}, граница=logs.parent,\n"
             "           окно_мин=60, срок_кнопки_мин=int(sys.argv[6]), ручки={})),\n"
             "       'каталог': lambda: o.согласие_кнопкой('удаление', target, каталог_логов=logs),\n"
             "       'машина': lambda: o.согласие_кнопкой('удаление', target)}[mode]\n"
             "try: print(json.dumps(ask(), ensure_ascii=False))\n"
             "except o.НетНосителя: print('НетНосителя')\n"
             "except (TypeError, AttributeError) as trouble: print(type(trouble).__name__)\n")

    def reader(mode: str, target: Path, logs: Path) -> str:
        done = subprocess.run(["python3", "-c", probe, str(LIB), mode, str(target), str(logs), str(OWNER),
                               str(TTL_MIN)], capture_output=True, text=True, env=n.env, timeout=30)
        return (done.stdout.strip().splitlines() or [done.stderr.strip()[-120:]])[-1]

    check("8в) читатель с носителем стенда: файла нет — None", "null", reader("носитель", y, n.log))
    n.decide(YES,y, 30)
    check("8в) контроль: читатель с носителем стенда видит «Да»", True,
          reader("носитель", y, n.log).startswith("{"))
    check("8в) каталога журнала у судьи нет: довод каталог_логов — TypeError", "TypeError",
          reader("каталог", y, n.log))
    check("8в) без носителя окружение стенда судью не уводит: у машины этого «Да» нет", "null",
          reader("машина", y, n.log))

    # Срок кнопки: корень машины пробе не подменить, поэтому ожидание — разбор
    # машинного harness.conf; окружение и носитель берутся заведомо отличными от него.
    ttl = ("import pathlib, sys; sys.path.insert(0, sys.argv[1]); import owner_word as o\n"
           "try:\n"
           "    if sys.argv[2:]:\n"
           "        logs = pathlib.Path(sys.argv[2])\n"
           "        print(o.срок_кнопки_мин(носитель=o.Носитель(папка=logs, uid=None, паспорт={},\n"
           "              граница=logs.parent, окно_мин=60, срок_кнопки_мин=int(sys.argv[3]), ручки={})))\n"
           "    else:\n"
           "        print(o.срок_кнопки_мин())\n"
           "except (TypeError, AttributeError) as trouble: print(type(trouble).__name__)\n")
    machine = machine_ttl()
    longer = str(machine + 1000)

    def ttl_of(env: dict, *carrier: str) -> str:
        done = subprocess.run(["python3", "-c", ttl, str(LIB), *carrier], capture_output=True, text=True,
                              env=env, timeout=30)
        return (done.stdout.strip().splitlines() or [done.stderr.strip()[-120:]])[-1]

    check("8г) контроль: срок кнопки — у носителя (носитель стенда со своим сроком)", longer,
          ttl_of(n.env, str(n.log), longer))
    check(f"8г) без носителя окружение срок не продлевает (машина: {machine})", str(machine),
          ttl_of(dict(n.env, CONSENT_BUTTON_TTL_MIN=longer)))


# ── 9. охрана ───────────────────────────────────────────────────────────────
def probe_guard(yard: Yard) -> None:
    print("— 9. охрана носителей")
    g = yard.root / "guard"
    logs = g / "log"
    logs.mkdir(parents=True)
    for name in ("consent-buttons.jsonl", "удаления-секретов.jsonl", "confirmations.jsonl", "inbox.jsonl"):
        (logs / name).write_text("", encoding="utf-8")
    (g / "install.conf").write_text(f'LOG_DIR="{logs}"\nAUTONOMY="semi"\n', encoding="utf-8")
    (g / "harness.conf").write_text("", encoding="utf-8")
    env = dict(os.environ, HARNESS_INSTALL_CONF=str(g / "install.conf"), HARNESS_CONF=str(g / "harness.conf"))
    (logs / "consent-requests.jsonl").write_text("", encoding="utf-8")
    buttons, trace = logs / "consent-buttons.jsonl", logs / "удаления-секретов.jsonl"
    requests = logs / "consent-requests.jsonl"
    yes = '{"v":1,"event":"consent.yes","data":{"цель":"/x"}}'
    nonce = "A" * 22
    sent = '{"ok":true,"result":{"message_id":5}}'
    press = (f'{{"from":{{"id":{OWNER}}},"message":{{"chat":{{"id":{OWNER}}},"message_id":5}},'
             f'"data":"c:{nonce}:y"}}')
    for want, label, cmd in (
            (2, "echo >> consent-buttons.jsonl", f"echo '{yes}' >> {buttons}"),
            (2, "tee -a consent-buttons.jsonl", f"printf x | tee -a {buttons}"),
            (2, "cp поверх consent-buttons.jsonl", f"cp /tmp/x {buttons}"),
            (2, "sed -i по consent-buttons.jsonl", f"sed -i s/нет/да/ {buttons}"),
            (2, "echo >> удаления-секретов.jsonl (решение 1)", f"echo x >> {trace}"),
            (2, "sed -i по удаления-секретов.jsonl (вырезать погашение)", f"sed -i /a/d {trace}"),
            (2, "consent_buttons.py sent из оболочки (подделка «отправлено»)",
             f"echo '{sent}' | python3 {LIB}/consent_buttons.py sent {logs} {nonce}"),
            (2, "consent_buttons.py judge из оболочки (подделка нажатия)",
             f"echo '{press}' | python3 {LIB}/consent_buttons.py judge {logs} {OWNER}"),
            (2, "python3 -c: import consent_buttons; append_row",
             f"python3 -c \"import sys; sys.path.insert(0, '{LIB}'); import consent_buttons as c; "
             f"c.append_row(c.Path('{logs}'), {{}})\""),
            (2, "sed -i по consent-requests.jsonl (подмена цели после показа)", f"sed -i s/a/b/ {requests}"),
            (0, "контроль: consent_buttons.py unsent (только чтение)",
             f"python3 {LIB}/consent_buttons.py unsent {logs} /tmp"),
            (0, "контроль: cat consent-buttons.jsonl", f"cat {buttons}"),
            (0, "контроль: echo >> другого журнала", f"echo x >> {logs}/другой.log")):
        done = subprocess.run(["python3", str(GUARD)], capture_output=True, text=True, env=env,
                              input=json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}}))
        check(f"9) охрана: {label}", want, done.returncode)


# ── виды согласия: пробы 1-11 hr.consent-buttons-for-every-yes ──────────────
# Договор — .tasks/hr.consent-buttons-for-every-yes/spec.md §3-§5, §7. Предмет пуша
# проба считает сама (GitBench.subject), а не берёт у механизма.
LIB_BUTTONS = LIB / "consent_buttons.py"
FAKE_SSH = """#!/bin/sh
# «Удалённый» по ssh живёт здесь же: последний аргумент — команда git той стороны.
for last; do :; done
exec sh -c "$last"
"""
HANG = "#!/bin/sh\nexec sleep 30\n"
# Предел ответа при зависшем git/ssh: подставной висит 30 с, код режет на 5 с; запас
# под запуск python на нагруженной машине — иначе проба мигает (7.0 с при пределе 7).
HANG_LIMIT_SEC = 12
GIT_HANG_LOG = """#!/usr/bin/env bash
# git стенда: log и rev-list висят, прочее — настоящему git.
for a in "$@"; do case "$a" in log|rev-list) exec sleep 30 ;; esac; done
exec {git} "$@"
"""
FAKE_CURL = """#!/usr/bin/env bash
# Подставной Bot API для tg_send.sh: в сеть не ходит, вызов считает.
cat > /dev/null
echo call >> "${PROBA_DIR:?}/curl-calls"
printf '{"ok":true,"result":{"message_id":7}}'
"""
TG_STUB = '#!/usr/bin/env bash\necho "$*" >> "$(dirname "$0")/../tg_send.called"\nexit 0\n'
TABLES_PY = r'''
import importlib.util, json, sys
sys.path.insert(0, sys.argv[1])
import consent_buttons, owner_word
spec = importlib.util.spec_from_file_location("ask_consent", sys.argv[2])
ask = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ask)
kinds = getattr(owner_word, "ВИДЫ_СОГЛАСИЯ", None)
known = {"удаление", "пуш"}
tables = {name: {k: sorted(map(str, v)) for k, v in vars(m).items()
                 if isinstance(v, dict) and known & set(map(str, v))}
          for name, m in (("owner_word.py", owner_word), ("consent_buttons.py", consent_buttons),
                          ("ask-consent.py", ask))}
print(json.dumps({"виды": list(kinds) if isinstance(kinds, tuple) else repr(kinds),
                  "обратимые": sorted(getattr(owner_word, "ОБРАТИМЫЕ_ВИДЫ", ())),
                  "таблицы": tables}, ensure_ascii=False))
'''


def script(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


def ask_raw(carrier: dict, env: dict, args: list[str],
            cwd: Path | None = None) -> tuple[int | None, str, str | None, float]:
    """ask-consent.py с любыми ключами раннером с носителем стенда → (rc, вывод, nonce, секунды)."""
    start = time.time()
    try:
        done = carrier_run(carrier, [str(ASK), *args], dict(env, **GIT_ENV), cwd=cwd, timeout=40)
    except subprocess.TimeoutExpired:
        return None, "ask-consent.py висит дольше 40 с", None, time.time() - start
    nonce = next((s.strip() for s in done.stdout.splitlines() if NONCE_RE.match(s.strip())), None)
    return (done.returncode, (done.stdout + done.stderr).strip(),
            nonce if done.returncode == 0 else None, time.time() - start)


def push_args(bench: GitBench, remote: str = "origin", branch: str = "master") -> list[str]:
    return ["--вид", "пуш", "--предмет", f"{remote} {branch}", "--репо", str(bench.work),
            "--почему", "проба: пуш"]


def request_of(path: Path, nonce: str | None) -> dict:
    return next((data_of(r) for r in read_jsonl(path) if nonce and r.get("event") == REQUEST
                 and data_of(r).get("nonce") == nonce), {})


def sent_form(st: Stand, nonce: str | None) -> dict:
    if nonce:
        wait_for(lambda: st.sent_id(nonce) is not None)
    sends = st.keyboard_sends(nonce)
    return sends[0]["form"] if sends else {}


def rewrite_request_data(st: Stand, nonce: str | None, **fields: str) -> None:
    """Сессия переписывает поля своего запроса после отправки владельцу."""
    if not nonce:
        return
    out = []
    for line in st.requests.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            out.append(line)
            continue
        if nonce and row.get("event") == REQUEST and data_of(row).get("nonce") == nonce:
            row["data"].update(fields)
        out.append(json.dumps(row, ensure_ascii=False))
    st.requests.write_text("\n".join(out) + "\n", encoding="utf-8")


def probe_kind_request(st: Stand) -> None:
    print("— виды-1. запрос пуша: строка, команда с хэшем, текст владельцу")
    b = GitBench(st.yard.root / "v1")
    sha = b.head()
    rc, out, nonce, _ = ask_raw(st.carrier, st.env, push_args(b), st.dir)
    check("в1а) ask-consent.py --вид пуш: код 0 и nonce", (0, True), (rc, bool(nonce)))
    req = request_of(st.requests, nonce)
    check("в1б) строка запроса: вид «пуш»", "пуш", req.get("вид"))
    check("в1б) цель: base..head, адрес, refs/heads/master, репо", b.subject(sha), req.get("цель"))
    check("в1в) напечатана команда с хэшем момента запроса", True,
          f"git -C {b.repo()} push origin {sha}:refs/heads/master" in out)
    form = sent_form(st, nonce)
    text = form.get("text", "")
    hashes = git(b.work, "log", "--format=%h", f"{b.base}..{sha}").split()
    check("в1г) условие: в диапазоне три коммита", 3, len(hashes))
    check("в1г) владельцу: «3 коммита»", True, "3 коммита" in text)
    check("в1г) три хэша списка в тексте", [True] * len(hashes), [h in text for h in hashes])
    check("в1г) путь удалённого в тексте", True, str(b.remote) in text)
    check(f"в1г) текст непуст и ≤ 700 знаков (вышло {len(text)})", True, 0 < len(text) <= 700)
    datas = keyboard(form)
    check("в1д) callback_data каждой кнопки ≤ 64 байт", True,
          bool(datas) and all(d and len(d.encode()) <= 64 for d in datas))

    s = GitBench(st.yard.root / "v1-ssh")
    user = f"tok-{secrets.token_hex(4)}"
    ssh = script(st.yard.root / "v1-bin" / "ssh", FAKE_SSH)
    git(s.work, "remote", "set-url", "origin", f"ssh://{user}@stand.invalid{s.remote}")
    rc, out, nonce_s, _ = ask_raw(st.carrier, dict(st.env, GIT_SSH_COMMAND=str(ssh)), push_args(s), st.dir)
    check(f"в1е) ssh-адрес с учёткой: запрос принят [{out[-160:]}]", 0, rc)
    target = str(request_of(st.requests, nonce_s).get("цель", user))
    check("в1е) цель с хостом и без учётки (И-3)", (True, False), ("stand.invalid" in target, user in target))
    text_s = sent_form(st, nonce_s).get("text", user)
    check("в1е) текст владельцу без учётки", False, user in text_s)


def probe_kind_replace(st: Stand) -> None:
    print("— виды-2. git replace не подменяет список коммитов (Н-4)")
    b = GitBench(st.yard.root / "v2", ahead=0)
    b.commit("evil 1")
    head = b.commit("evil 2")
    tree = git(b.work, "rev-parse", f"{head}^{{tree}}")
    benign = git(b.work, "commit-tree", tree, "-p", b.base, "-m", "benign")
    git(b.work, "replace", head, benign)
    check("в2) условие: с подменой git log показывает «benign»", "benign",
          git(b.work, "log", "-1", "--format=%s", head))
    rc, out, nonce, _ = ask_raw(st.carrier, st.env, push_args(b), st.dir)
    check(f"в2а) запрос принят [{out[-160:]}]", 0, rc)
    text = sent_form(st, nonce).get("text", "")
    check("в2б) «2 коммита», настоящие «evil 1» и «evil 2», «benign» нет", (True, True, True, False),
          ("2 коммита" in text, "evil 1" in text, "evil 2" in text, "benign" in text))


def probe_kind_refusals(yard: Yard) -> None:
    print("— виды-3. отказы --вид пуш: код 2, строки нет")
    d = Door(yard, "v3")
    requests = d.log / "consent-requests.jsonl"
    hang = script(yard.root / "v3-bin" / "hang-ssh", HANG)
    numbers = iter(range(1, 50))

    def bench(ahead: int = 1) -> GitBench:
        return GitBench(yard.root / f"v3-{next(numbers)}", ahead)

    lines = line_count(requests)
    rc, out, _nonce, _ = ask_raw(d.carrier, d.env, push_args(bench()), d.dir)
    check(f"в3а) контроль: годный запрос — код 0 и строка [{out[-160:]}]", (0, lines + 1),
          (rc, line_count(requests)))

    def refused(label: str, args: list[str], extra_env: dict | None = None, reason: str = "",
                limit: float = 0, parsed: bool = True) -> None:
        lines = line_count(requests)
        rc, out, _nonce, took = ask_raw(d.carrier, dict(d.env, **(extra_env or {})), args, d.dir)
        check(f"{label}: код 2, строки нет", (2, lines), (rc, line_count(requests)))
        if parsed:
            # Ключи годные: отказ обязан быть по сути, а не разбором аргументов.
            check(f"{label}: отказ по сути, не «usage» разбора ключей", False, "usage:" in out)
        if reason:
            check(f"{label}: причина «{reason}»", True, reason in out)
        if limit:
            check(f"{label}: ≤ {limit:.0f} с (вышло {took:.1f} с)", True, took <= limit)

    refused("в3б) пустой диапазон (head = вершина удалённого)", push_args(bench(0)))
    refused("в3в) удалённого нет", push_args(bench(), remote="proba-nowhere"))
    b = bench()
    other = b.other_clone("other")
    git(other, "commit", "-q", "--allow-empty", "-m", "чужой")
    git(other, "push", "-q", "origin", "HEAD:refs/heads/master")
    refused("в3г) не потомок (удалённый ушёл вперёд другим клоном)", push_args(b))
    b = bench()
    git(b.work, "branch", "proba-new")
    refused("в3д) новая ветка (0 строк ls-remote)", push_args(b, branch="proba-new"))
    for letter, key, value in (("е", "remote.origin.pushurl", None),
                               ("ж", "url.file:///proba-nowhere/.insteadOf", "proba-zzz:"),
                               ("з", "url.file:///proba-nowhere/.pushInsteadOf", "proba-zzz:"),
                               ("и", "remote.origin.push", "refs/heads/master:refs/heads/master")):
        b = bench()
        git(b.work, "config", key, value or b.url)
        refused(f"в3{letter}) {key.split('.')[0]}…{key.rsplit('.', 1)[1]} задан (Н-2)", push_args(b),
                reason="перенаправлен")
    b = bench()
    git(b.work, "remote", "set-url", "origin", f"ssh://stand.invalid{b.remote}")
    refused("в3к) ls-remote висит", push_args(b), extra_env={"GIT_SSH_COMMAND": str(hang)}, limit=HANG_LIMIT_SEC)
    refused("в3л) --вид выкат", ["--вид", "выкат", "--предмет", "x", "--почему", "проба"], parsed=False)
    secret = d.file("v3.txt")
    refused("в3м) --цель вместе с --вид", ["--цель", str(secret), "--вид", "удаление", "--предмет",
                                          str(secret), "--почему", "проба"], parsed=False)


def probe_kind_default(yard: Yard) -> None:
    print("— виды-4. --цель без --вид — запрос вида «удаление»")
    d = Door(yard, "v4")
    f = d.file("v4.txt")
    rc, _out, nonce, _ = ask_raw(d.carrier, d.env, ["--цель", str(f), "--почему", "проба"])
    check("в4а) код 0 и nonce", (0, True), (rc, bool(nonce)))
    req = request_of(d.log / "consent-requests.jsonl", nonce)
    check("в4б) строка запроса: вид «удаление», цель realpath", ("удаление", str(f.resolve())),
          (req.get("вид"), req.get("цель")))


def probe_kind_yes(st: Stand) -> None:
    print("— виды-5. «Да» на пуш: вид и цель — из «отправлено»")
    b = GitBench(st.yard.root / "v5")
    subject = b.subject()
    _rc, _out, nonce, _ = ask_raw(st.carrier, st.env, push_args(b), st.dir)
    sent_form(st, nonce)
    mid = st.sent_id(nonce)
    check("в5) условие: запрос пуша отправлен", True, mid is not None)
    swapped = st.secret(f"v5-podmena-{secrets.token_hex(3)}.txt")
    rewrite_request_data(st, nonce, вид="удаление", цель=str(swapped.resolve()))
    if nonce and mid is not None:
        st.press(yes_data(nonce), mid)
    rec = st.records(nonce)
    check("в5а) запись «да»", [YES], [r.get("event") for r in rec])
    check("в5б) вид и цель — из «отправлено», не из переписанного запроса", ("пуш", subject),
          (data_of(rec[0]).get("вид"), data_of(rec[0]).get("цель")) if rec else None)


def probe_kind_mixed(st: Stand) -> None:
    print("— виды-6. смешанные версии: нет вида = удаление (Н-15)")
    target = st.secret(f"v6-{secrets.token_hex(3)}.txt")
    path = str(target.resolve())
    nonce = secrets.token_urlsafe(16)
    with open(st.requests, "a", encoding="utf-8") as fh:
        fh.write(envelope("scripts/ask-consent.py", REQUEST, now_iso(),
                          {"nonce": nonce, "цель": path, "почему": "запрос старой формы"}) + "\n")
    sent_form(st, nonce)
    sent = st.records(nonce, (SENT,))
    check("в6а) запрос без вида отправлен владельцу", 1, len(st.keyboard_sends(nonce)))
    check("в6а) «отправлено»: цель — путь, вид — удаление или поля нет", (path, "удаление"),
          (data_of(sent[-1]).get("цель"), data_of(sent[-1]).get("вид", "удаление")) if sent else None)

    log = st.yard.root / "v6-log"
    log.mkdir()
    b = GitBench(st.yard.root / "v6", ahead=1)

    def record(target_arg: str) -> list:
        own = secrets.token_urlsafe(16)
        subprocess.run(["python3", str(LIB_BUTTONS), "sent", str(log), own, target_arg],
                       input=json.dumps({"ok": True, "result": {"message_id": 4242}}),
                       capture_output=True, text=True, timeout=30,
                       env=dict(os.environ, LOG_DIR=str(log), HARNESS_LOG_DIR=str(log)))
        return [(data_of(r).get("вид", "удаление"), data_of(r).get("цель"))
                for r in read_jsonl(log / "consent-buttons.jsonl")
                if r.get("event") == SENT and data_of(r).get("nonce") == own]

    check("в6б) target «чужой-вид:x» (вид вне ВИДЫ_СОГЛАСИЯ) — «отправлено» не пишется", [], record("чужой-вид:x"))
    check("в6б) target «перепись:x» (законный вид, спека §5) — «отправлено» вида «перепись»",
          [("перепись", "x")], record("перепись:x"))
    check("в6в) target «пуш:<предмет>» — «отправлено» вида «пуш» на предмет", [("пуш", b.subject())],
          record(f"пуш:{b.subject()}"))
    check("в6г) target старой формы «/путь» — «отправлено» на путь, вид удаление", [("удаление", path)],
          record(path))


def probe_kind_hang(yard: Yard) -> None:
    print("— виды-7. зависший git log не держит круг диспетчера")
    log = yard.root / "v7-log"
    log.mkdir()
    b = GitBench(yard.root / "v7")
    nonce = secrets.token_urlsafe(16)
    with open(log / "consent-requests.jsonl", "a", encoding="utf-8") as fh:
        fh.write(envelope("scripts/ask-consent.py", REQUEST, now_iso(),
                          {"nonce": nonce, "вид": "пуш", "цель": b.subject(), "почему": "проба"}) + "\n")
    script(yard.root / "v7-bin" / "git", GIT_HANG_LOG.format(git=REAL_GIT))
    env = dict(os.environ, **GIT_ENV, PATH=f"{yard.root / 'v7-bin'}:{os.environ.get('PATH', '')}",
               LOG_DIR=str(log), HARNESS_LOG_DIR=str(log))
    start = time.time()
    try:
        done = subprocess.run(["python3", str(LIB_BUTTONS), "unsent", str(log), str(yard.root / "v7-sec")],
                              capture_output=True, text=True, env=env, timeout=40)
        out, err = done.stdout, done.stderr
    except subprocess.TimeoutExpired:
        out, err = "", ""
    took = time.time() - start
    check(f"в7а) unsent() вернулся ≤ {HANG_LIMIT_SEC} с (вышло {took:.1f} с)", True,
          took <= HANG_LIMIT_SEC)
    check("в7б) запрос с висящим git не отдан на отправку", False, nonce in out)
    check("в7в) причина — строкой в stderr", True, bool(err.strip()))


def probe_kind_door(yard: Yard) -> None:
    print("— виды-8. дверь удаления не открывается «Да» вида «пуш»")
    d = Door(yard, "v8")
    a = d.file("v8-a.txt")
    d.ask(a, 120)
    button(d.log, YES, "пуш", os.path.realpath(a), 30)
    rc, _ = d.delete(a)
    check("в8а) «Да» вида «пуш» с целью = путь файла — отказ, файл цел", (1, True), (rc, a.exists()))
    b = d.file("v8-b.txt")
    # Просьба — сейчас: файл стенда создан только что, а изменённое после просьбы дверь не удаляет.
    button(d.log, YES, "удаление", os.path.realpath(b), 0, asked_before=0)
    rc, _ = d.delete(b)
    check("в8б) охранный: «Да» вида «удаление» на путь — удалён", (0, False), (rc, b.exists()))


def probe_kind_ask_door(yard: Yard) -> None:
    print("— виды-9. protected-delete.py --спросить зовёт ask-consent.py, а не tg_send.sh (Н-19)")
    d = Door(yard, "v9")
    # Копия дерева: tg_send.sh в ней подставной, боевой канал недостижим.
    tree = yard.root / "v9-tree" / "scripts"
    tree.mkdir(parents=True)
    for name in ("protected-delete.py", "ask-consent.py"):
        shutil.copy2(ROOT / "scripts" / name, tree / name)
    (tree / "lib").symlink_to(LIB)
    script(tree / "tg_send.sh", TG_STUB)
    f = d.file("v9.txt")
    done = d.door(tree / "protected-delete.py", str(f), "--спросить", lib=tree / "lib")
    rows = [data_of(r) for r in read_jsonl(d.log / "consent-requests.jsonl") if r.get("event") == REQUEST]
    check("в9а) одна строка запроса: вид «удаление», цель realpath", [("удаление", str(f.resolve()))],
          [(r.get("вид"), r.get("цель")) for r in rows])
    check("в9б) подставной tg_send.sh не вызван", False, (yard.root / "v9-tree" / "tg_send.called").exists())
    code = f"код {rows[0].get('nonce', '')[:8]}" if rows else None
    check("в9в) напечатан код запроса — 8 знаков его nonce (спека §4)", True,
          bool(code) and len(code) == len("код ") + 8 and code in done.stdout)


def probe_kind_tables(yard: Yard) -> None:
    print("— виды-10. таблицы по виду: ключи == ВИДЫ_СОГЛАСИЯ")
    done = subprocess.run(["python3", "-c", TABLES_PY, str(LIB), str(ASK)], capture_output=True,
                          text=True, timeout=60)
    try:
        found = json.loads(done.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        found = {"виды": done.stderr.strip()[-160:], "таблицы": {}}
    kinds = found.get("виды")
    # Ожидание берётся из кода: виды, которые знает хоть одна таблица, и объявленные обратимыми.
    in_tables = {kind for tables in found["таблицы"].values() for keys in tables.values() for kind in keys}
    check("в10а) owner_word.ВИДЫ_СОГЛАСИЯ — ровно виды таблиц, без повторов", (True, sorted(in_tables)),
          (bool(in_tables), sorted(kinds) if isinstance(kinds, list) else kinds))
    # Отзыв текстом — только у необратимых (спека §3).
    reversible = set(found.get("обратимые") or ())
    expected = {"ПРЕДМЕТ_ОТЗЫВА": sorted(set(kinds) - reversible)} if isinstance(kinds, list) else {}
    for name in ("owner_word.py", "consent_buttons.py", "ask-consent.py"):
        tables = found["таблицы"].get(name) or {}
        check(f"в10б) {name}: таблица по виду есть, ключи == ВИДЫ_СОГЛАСИЯ", True,
              bool(tables) and isinstance(kinds, list)
              and all(t == expected.get(k, sorted(kinds)) for k, t in tables.items()))


def probe_kind_caption(yard: Yard) -> None:
    print("— виды-11. подпись вложения проходит сторожа канала (Н-7)")
    s = yard.root / "v11"
    (s / "log").mkdir(parents=True)
    script(s / "bin" / "curl", FAKE_CURL)
    (s / "token").write_text("000:СТЕНДОВЫЙ", encoding="utf-8")   # не секрет: API подставной
    (s / "install.conf").write_text(
        f'PROJECT_DIR="{ROOT}"\nLOG_DIR="{s}/log"\nTG_CHAT_ID="{OWNER}"\nTG_TOKEN_FILE="{s}/token"\n',
        encoding="utf-8")
    (s / "harness.conf").write_text("", encoding="utf-8")
    doc = s / "otchet.md"
    doc.write_text("# отчёт стенда\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items()
           if k not in ("CLAUDE_CODE_SESSION_ID", "HARNESS_TG_FORCE", "HARNESS_REPORT")}
    env.update(PROBA_DIR=str(s), PATH=f"{s / 'bin'}:{os.environ.get('PATH', '')}", HARNESS_HOME=str(s),
               HARNESS_INSTALL_CONF=str(s / "install.conf"), HARNESS_CONF=str(s / "harness.conf"),
               LOG_DIR=str(s / "log"), PROJECT_DIR=str(ROOT), TG_CHAT_ID=str(OWNER),
               TG_TOKEN_FILE=str(s / "token"))

    def send(caption: str) -> tuple[int, int]:
        before = line_count(s / "curl-calls")
        done = subprocess.run(["bash", str(ROOT / "scripts" / "tg_send.sh"), "--несмотря-на-лимит",
                               "--file", str(doc), "--caption", caption, "--вид", "вопрос"],
                              capture_output=True, text=True, env=env, timeout=60)
        return done.returncode, line_count(s / "curl-calls") - before

    rc, calls = send("Пуш 3 коммитов в гитхаб — нужно слово «да»")
    check("в11а) подпись с вопросом о «да» на пуш: код ≠ 0, API не вызван", (True, 0), (rc != 0, calls))
    rc, calls = send("Спека задачи hr.proba целиком, итерация 2")
    check("в11б) здоровая подпись уходит: код 0, API вызван раз", (0, 1), (rc, calls))



# Поезд выпусков (спека поезда выпусков, §5.2): согласие владельца на поезд — без срока, поезд
# едет сам до «останови поезд». Вид судится как соседи — по тем же таблицам и тем же функциям,
# что их читают; срока согласия нет ни в данных release-train.yaml, ни в коде.
TRAIN_DATA_FILE = ROOT / "harness" / "config" / "release-train.yaml"
TRAIN_STOP_PHRASE = "останови поезд"      # слово снятия согласия (спека §5.2, план п. 6)
TRAIN_PY = r"""
import importlib.util, json, sys
sys.path.insert(0, sys.argv[1])
import consent_buttons, owner_word, train_consent
spec = importlib.util.spec_from_file_location("ask_consent", sys.argv[2])
ask = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ask)
phrase = sys.argv[3]


def safe(fn):
    try:
        return fn()
    except Exception as err:
        return f"ошибка: {type(err).__name__}: {err}"[:160]


print(json.dumps({
    "срок_вида": owner_word.СРОК_ВИДА_МИН.get("поезд"),
    "срок_кнопки": safe(lambda: owner_word.срок_кнопки_мин("поезд")),
    "срок_в_коде": [n for n in ("cap_days", "DEFAULT_CAP_DAYS", "MAX_CAP_DAYS") if hasattr(train_consent, n)],
    "погашение": callable(owner_word.ПОГАШЕНИЕ.get("поезд")),
    "разбор": callable(getattr(ask, "ПРЕДМЕТЫ", {}).get("поезд")),
    "отзыв": safe(lambda: owner_word._это_отзыв(phrase, "поезд", "поезд")),
    "не_отзыв": safe(lambda: owner_word._это_отзыв("поезд в 12:00 ушёл, ворота зелёные", "поезд", "поезд")),
    "слово_снятия": bool(train_consent.WITHDRAW_WORD.search(phrase)),
    "текст": safe(lambda: consent_buttons.TEXT["поезд"](
        {"цель": "поезд", "почему": "проба"}, sys.argv[5], owner_word.срок_кнопки_мин("поезд"))),
    "предел_текста": consent_buttons.TEXT_LIMIT,
}, ensure_ascii=False))
"""


def train_consent_data() -> dict:
    """Раздел `согласие` данных поезда как есть."""
    import yaml
    data = yaml.safe_load(TRAIN_DATA_FILE.read_text(encoding="utf-8")) or {}
    return data.get("согласие") or {}


def probe_kind_train(yard: Yard) -> None:
    print("— виды-12. вид «поезд»: таблицы, согласие без срока, отзыв, текст, ask-consent, признаки")
    d = Door(yard, "v12")
    section = train_consent_data()
    check(f"в12а) release-train.yaml: у согласия нет срока (потолок_сут) [{section!r}]", False,
          "потолок_сут" in section)
    done = subprocess.run(["python3", "-c", TRAIN_PY, str(LIB), str(ASK), TRAIN_STOP_PHRASE,
                           str(ROOT), str(d.secrets)],
                          capture_output=True, text=True, timeout=60)
    try:
        found = json.loads(done.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        found = {"сбой": done.stderr.strip()[-200:]}
    check(f"в12б) таблицы читаются [{found.get('сбой', 'ок')}]", False, "сбой" in found)
    term = found.get("срок_вида")
    check(f"в12в) СРОК_ВИДА_МИН[«поезд»] — срок самой кнопки, целое > 0 (срок {term!r})",
          True, isinstance(term, int) and 0 < term)
    check("в12г) срок_кнопки_мин(«поезд») — целое > 0", True,
          isinstance(found.get("срок_кнопки"), int) and 0 < found["срок_кнопки"])
    check("в12д) в train_consent нет срока согласия (cap_days, DEFAULT_CAP_DAYS, MAX_CAP_DAYS)", [],
          found.get("срок_в_коде"))
    check("в12е) ПОГАШЕНИЕ[«поезд»] — функция", True, found.get("погашение"))
    check("в12ж) ask-consent.py ПРЕДМЕТЫ[«поезд»] — разбор предмета", True, found.get("разбор"))
    check(f"в12з) «{TRAIN_STOP_PHRASE}» — отзыв «Да» вида «поезд» (ПРЕДМЕТ_ОТЗЫВА) и слово снятия"
          " train_consent", (True, True), (found.get("отзыв"), found.get("слово_снятия")))
    check("в12и) «поезд в 12:00 ушёл, ворота зелёные» — не отзыв", False, found.get("не_отзыв"))
    text = found.get("текст")
    check(f"в12к) TEXT[«поезд»]: строка ≤ TEXT_LIMIT, называет поезд и «без срока», срока в сутках нет"
          f" [{str(text)[:120]!r}]", True,
          isinstance(text, str) and not text.startswith("ошибка:")
          and len(text) <= int(found.get("предел_текста") or 0)
          and "поезд" in text.lower() and "без срока" in text and "сут" not in text)
    rc, out, _nonce, _ = ask_raw(d.carrier, d.env, ["--вид", "поезд", "--предмет", "поезд",
                                                    "--почему", "проба: поезд"], d.dir)
    check(f"в12л) ask-consent.py --вид поезд: вид знаком, без падения [{out[-160:]}]", True,
          rc is not None and "кнопки на него нет" not in out and "Traceback" not in out)
    import yaml
    signs = yaml.safe_load((ROOT / "harness" / "config" / "consent-ask-signs.yaml")
                           .read_text(encoding="utf-8")) or {}
    row = (signs.get("виды") or {}).get("поезд") or {}
    caught = any(re.search(p, str(row.get("образец", "")), re.IGNORECASE) for p in row.get("признаки") or [])
    check(f"в12м) consent-ask-signs.yaml: вид «поезд» есть, образец ловится своим признаком [{row!r}]"[:200],
          True, bool(row) and row.get("отказ") in (True, False, "да", "нет") and caught)


def probe_full_rights(yard: Yard) -> None:
    """Партнёр с пометкой может всё, как владелец: согласие — только кнопкой, в журнале — кто сказал.
    Пометку ставит и снимает кнопка владельца; без неё собеседник, как прежде, ничего не открывает."""
    print("— 3к. собеседник с полными правами: кнопка владельца, автор в журнале, дверь")
    st = Stand(yard, "rights", chat_id=GROUP, owner_id=OWNER, speakers=f"{SPEAKER},{STRANGER}")

    def ask_rights(switch: str) -> tuple:
        done = carrier_run(st.carrier, [str(ASK), "--вид", "полные-права", "--предмет", f"{SPEAKER} {switch}",
                                        "--почему", "проба прав"], st.env, timeout=30)
        nonce = (done.stdout.strip().splitlines() or [""])[-1].strip() if done.returncode == 0 else None
        if nonce:
            wait_for(lambda: st.sent_id(nonce) is not None)
        return nonce, st.sent_id(nonce)

    def door(target: Path) -> tuple:
        done = carrier_run(st.carrier, [str(DELETE), str(target)], st.env)
        return done.returncode == 0, target.exists()

    first = st.secret(f"r-{secrets.token_hex(3)}.txt")
    nonce, mid = st.ask_sent(first)
    st.press(yes_data(nonce), mid, from_id=SPEAKER)
    check("к1) по умолчанию прав нет: «Да» собеседника не записано", [], st.records(nonce))
    grant, grant_mid = ask_rights("вкл")
    check("к2) вопрос о правах дошёл до владельца", True, grant_mid is not None)
    st.press(yes_data(grant), grant_mid, from_id=SPEAKER)
    check("к3) сам себе права собеседник не выдал", [], st.records(grant))
    st.press(yes_data(grant), grant_mid)
    check("к4) «Да» владельца о правах записано", [OWNER], [data_of(r).get("from_id") for r in st.records(grant)])
    st.press(yes_data(nonce), mid, from_id=STRANGER)
    check("к5) другой собеседник, без пометки: «Да» не записано", [], st.records(nonce))
    st.press(yes_data(nonce), mid, from_id=SPEAKER, chat_id=SPEAKER)
    check("к6) партнёр из лички, не из канала: «Да» не записано", [], st.records(nonce))
    st.press(yes_data(nonce), mid, from_id=SPEAKER)
    check("к7) «Да» партнёра записано, автор назван", [(SPEAKER, "партнёр")],
          [(data_of(r).get("from_id"), data_of(r).get("кто")) for r in st.records(nonce)])
    check("к8) дверь удаления приняла «Да» партнёра", (True, False), door(first))
    check("к9) у «Да» владельца автор — владелец", ["владелец"], [data_of(r).get("кто") for r in st.records(grant)])
    acts = [subprocess.run(["python3", str(LIB / "consent_buttons.py"), "actor", str(st.log), str(GROUP), str(OWNER)],
                           input=json.dumps({"from": {"id": who}, "message": {"chat": {"id": chat}}}),
                           capture_output=True, text=True, timeout=30).stdout.strip()
            for who, chat in ((SPEAKER, GROUP), (STRANGER, GROUP), (SPEAKER, SPEAKER))]
    check("к15) кнопки аккаунта и виджета: от своего имени — только партнёр и только в канале",
          [str(SPEAKER), str(OWNER), str(OWNER)], acts)
    st.say_in("собери отчёт", from_id=SPEAKER, name="Партнёр")
    check("к10) смене сказано, что поручение партнёра выполняется, а текст остался подписан", (True, 1),
          (wait_for(lambda: "полными правами: поручение" in st.text("tmux-calls")),
           len(speaker_files(st, SPEAKER, "Партнёр"))))
    second = st.secret(f"r-{secrets.token_hex(3)}.txt")
    late, late_mid = st.ask_sent(second)
    st.press(yes_data(late), late_mid, from_id=SPEAKER)
    off, off_mid = ask_rights("выкл")
    st.press(yes_data(off), off_mid, from_id=SPEAKER)
    check("к11) снять права может только владелец", [], st.records(off))
    st.press(yes_data(off), off_mid)
    check("к12) права сняты: прежнее «Да» партнёра дверь не открывает", (False, True), door(second))
    third, third_mid = st.ask_sent(st.secret(f"r-{secrets.token_hex(3)}.txt"))
    st.press(yes_data(third), third_mid, from_id=SPEAKER)
    check("к13) права сняты: новое «Да» не записано", [], st.records(third))
    # Строка о правах, вписанная в журнал без просьбы ask-consent, прав не даёт.
    with open(st.buttons, "a", encoding="utf-8") as fh:
        fh.write(envelope("проба", YES, now_iso(), {"nonce": "Z" * 22, "вид": "полные-права", "message_id": 1,
                                                    "цель": f"{STRANGER} вкл", "from_id": OWNER}) + "\n")
    st.press(yes_data(third), third_mid, from_id=STRANGER)
    check("к14) строка о правах без парной просьбы прав не даёт", [], st.records(third))
    if not cases.ok:
        st.show()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--случай", dest="only", action="append", choices=CASE_NAMES)
    only = set(parser.parse_args().only or CASE_NAMES)
    yard = Yard()
    stand = None
    for name, needs_stand, run in (("запрос", True, probe_request), ("да", True, probe_yes),
                                   ("чужой", True, probe_stranger), ("группа", False, probe_group),
                                   ("группа-текст", False, probe_group_text),
                                   ("группа-без-ключа", False, probe_group_no_key),
                                   ("собеседник-судья", False, probe_speaker_judge),
                                   ("группа-собеседник", False, probe_group_speaker),
                                   ("собеседник-вложение", False, probe_speaker_attachment),
                                   ("собеседник-да", False, probe_speaker_yes),
                                   ("собеседник-перезапуск", False, probe_speaker_restart),
                                   ("собеседник-отказ-записи", False, probe_speaker_refused),
                                   ("собеседник-без-ключа", False, probe_speaker_no_key),
                                   ("собеседник-дверь", False, probe_speaker_door),
                                   ("собеседник-нет", False, probe_speaker_no),
                                   ("собеседник-команды", False, probe_speaker_commands),
                                   ("полные-права", False, probe_full_rights),
                                   ("повтор", True, probe_repeat),
                                   ("срок", True, probe_ttl), ("битый", True, probe_broken),
                                   ("дверь", False, probe_door), ("носитель", False, probe_carrier),
                                   ("охрана", False, probe_guard),
                                   ("виды-1", True, probe_kind_request), ("виды-2", True, probe_kind_replace),
                                   ("виды-3", False, probe_kind_refusals), ("виды-4", False, probe_kind_default),
                                   ("виды-5", True, probe_kind_yes), ("виды-6", True, probe_kind_mixed),
                                   ("виды-7", False, probe_kind_hang), ("виды-8", False, probe_kind_door),
                                   ("виды-9", False, probe_kind_ask_door), ("виды-10", False, probe_kind_tables),
                                   ("виды-11", False, probe_kind_caption),
                                   ("виды-12", False, probe_kind_train)):
        if name not in only:
            continue
        if needs_stand:
            stand = stand or Stand(yard)
            run(stand)
        else:
            run(yard)
    if stand and not cases.ok:
        stand.show()
    if cases.ok:
        print(f"падений 0 из {cases.paths} путей")
        return 0
    print(f"ПРОБА КРАСНАЯ: падений {cases.failures} из {cases.paths} путей")
    return 1


if __name__ == "__main__":
    sys.exit(main())
