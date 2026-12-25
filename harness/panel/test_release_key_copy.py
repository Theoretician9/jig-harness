#!/usr/bin/env python3
"""Запасная копия ключа выпуска: панель отдаёт её владельцу один раз и только в открытое окно.

Ключ рождается в самой пробе, служба идёт на свободном порту со своими паспортом, секретами и
каталогом состояния; запись зовётся без sudo (PANEL_NO_SUDO), дорога через sudo — подставным sudo.
Дверь канала настоящая, а curl под ней подставной: письмо ложится файлом стенда. Живой панели, боевых
секретов и живого канала проба не касается.

Прогон:
    python3 harness/panel/test_release_key_copy.py
"""
import ctypes
import fcntl
import hashlib
import http.client
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
TOOL = ROOT / "scripts" / "lib" / "release_key_copy.py"
OWNER = "100000001"
MCP_SECRET = "proba-mcp"  # не-секрет: образец для стенда
PAGE = "/key-copy"
# Имя файла ключа — приметное: его ищем во всём, что служба пишет и отвечает.
KEY_NAME = "vypusk-primeta-7391"

WRITER = ROOT / "scripts" / "write-key.py"
CODE = re.compile(r"\b[A-Z2-9]{5}(?:-[A-Z2-9]{5}){4}\b")
# Попыток гонки: код, который читал каталог по имени, отдаёт ключ не реже одного раза на сотню.
RACE_TRIES = 3000
# Подставной curl: письмо — в файл стенда, а доводы всех процессов машины проверяются на код из письма.
CURL = """#!/usr/bin/python3
import glob, os, sys
from pathlib import Path
args = sys.argv[1:]
text = next(a for a in args if a.startswith("text"))
text = open(text[5:]).read() if text.startswith("text@") else text[5:]
code = text.partition("код: ")[2][:29].encode()
seen = 0
for path in glob.glob("/proc/[0-9]*/cmdline"):
    try:
        seen += bool(code) and code in open(path, "rb").read()
    except OSError:
        pass
stand = Path(os.environ["STAND"])
if (stand / "channel-down").exists():
    sys.exit(7)
with open(stand / "letters", "a") as out:
    out.write(text + "\\0")
with open(stand / "argv-leaks", "a") as out:
    out.write("x" * seen)
print('{"ok": true, "result": {"message_id": 1}}')
"""
# Подставной sudo: доводы — в файл стенда; «-l» отвечает, стоит ли правило от агента.
SUDO = """#!/bin/bash
printf '%s\\n' "$*" >> "$STAND/sudo-argv"
if [ "$2" = -l ]; then [ -e "$STAND/agent-rule" ]; exit; fi
[ "$2" = -u ] && shift 2
exec env PANEL_NO_SUDO=1 "${@:2}"
"""
# Стена юнита панели без root: Landlock пускает писать только в названные каталоги, а /home закрыт.
# Доводы: каталог проекта, каталоги для записи, «--», команда. Код 77 — ядро Landlock не умеет.
WALL = """
import ctypes, os, struct, sys
split = sys.argv.index("--")
project, writable, command = sys.argv[1], sys.argv[2:split], sys.argv[split + 1:]
kernel = ctypes.CDLL(None, use_errno=True).syscall
abi = kernel(444, None, 0, 1)
if abi < 1:
    sys.exit(77)
every = (1 << {1: 13, 2: 14}.get(abi, 15)) - 1
rules = kernel(444, struct.pack("Q", every), 8, 0)
def allow(path, rights):
    place = os.open(path, os.O_PATH)
    if kernel(445, rules, 1, struct.pack("=Qi", rights, place), 0):
        sys.exit(f"wall: {path}: {os.strerror(ctypes.get_errno())}")
closed = {"/home", "/root", "/run/user"}
for path in [f"/{name}" for name in os.listdir("/")] + [project]:
    if os.path.isdir(path) and path not in closed:
        allow(path, 1 | 4 | 8)
for path in ["/dev", *writable]:
    allow(path, every)
if kernel(157, 38, 1, 0, 0, 0) or kernel(446, rules, 0):
    sys.exit("wall: not standing")
os.execvp(command[0], command)
"""

sys.path.insert(0, str(HERE))
total = failed = 0


def judge(ok, text: str) -> None:
    global total, failed
    total += 1
    failed += 0 if ok else 1
    print(("ок  · " if ok else "ПЛОХО · ") + text)


class Stand:
    def __init__(self, root: Path):
        self.root = root
        self.logs, self.panel, self.secrets = root / "log", root / "panel", root / "secrets"
        for directory in (self.logs, self.panel, self.secrets):
            directory.mkdir()
        self.key = self.secrets / KEY_NAME
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "proba", "-f", str(self.key)], check=True)
        self.public = Path(f"{self.key}.pub").read_text().split()[:2]
        self.finger = subprocess.run(["ssh-keygen", "-lf", f"{self.key}.pub"], capture_output=True, text=True,
                                     check=True).stdout.split()[1]
        (self.secrets / "bot").write_text("ne-token\n")
        tools = root / "bin"
        tools.mkdir()
        # Дверь зовёт помощников и до curl: их доводы пишутся, а работу делает настоящая программа.
        noted = {name: f'#!/bin/bash\nprintf "%s\\n" "$*" >> "$STAND/helpers-argv"\nexec {shutil.which(name)} "$@"\n'
                 for name in ("python3", "jq", "git")}
        for name, body in {"curl": CURL, "sudo": SUDO, **noted}.items():
            (tools / name).write_text(body)
            (tools / name).chmod(0o755)
        for name in ("CLAUDE_CODE_SESSION_ID", "HARNESS_REPORT", "HARNESS_TG_FORCE", "HARNESS_CHANNEL_MUTE",
                     "TG_CHAT_ID", "TG_TOKEN_FILE", "PRODUCT_REPO"):
            os.environ.pop(name, None)
        (root / "install.conf").write_text(
            f'TG_CHAT_ID="{OWNER}"\nPROJECT_DIR="{ROOT}"\nTG_TOKEN_FILE="{self.secrets / "bot"}"\n'
            f'TMUX_SESSION="proba"\nAGENT_START_CMD="true"\n'
            f'LOG_DIR="{self.logs}"\nSECRETS_DIR="{self.secrets}"\n'
            f'PANEL_STATE_DIR="{self.panel}"\nAGENT_USER="{pwd.getpwuid(os.getuid()).pw_name}"\n'
            f'RELEASE_SIGNING_KEY_FILE="{self.key}"\n')
        (root / "harness.conf").write_text('PANEL_URL="https://panel.example"\n')
        (self.panel / "account-connector.sha256").write_text(hashlib.sha256(MCP_SECRET.encode()).hexdigest())
        os.environ.update(
            HARNESS_CONF=str(root / "harness.conf"), HARNESS_INSTALL_CONF=str(root / "install.conf"),
            LOG_DIR=str(self.logs), SECRETS_DIR=str(self.secrets), PANEL_STATE_DIR=str(self.panel),
            PANEL_SECRETS_DIR=str(self.panel), PANEL_NO_SUDO="1", PANEL_TG_SEND="",
            PROJECT_DIR=str(ROOT), STAND=str(root), PATH=f"{tools}:{os.environ['PATH']}", TG_API_BASE="http://127.0.0.1:9",
            HARNESS_HOME=str(root), HARNESS_LOG_DIR=str(self.logs), HEARTBEAT_DIR=str(self.logs / "hb"),
            STATE_DIR=str(root / "state"))
        self.state = self.panel / "agent-state" / "release-key-copy.json"
        self.said = ""

    def tool(self, *args) -> int:
        """Команда смены на сервере; всё сказанное копится для поиска утечки."""
        done = subprocess.run([sys.executable, str(TOOL), *args], capture_output=True, text=True)
        self.said += done.stdout + done.stderr
        return done.returncode

    def rewrite(self, **fields) -> None:
        """Время идёт только здесь: проба правит запись, а не ждёт."""
        self.state.write_text(json.dumps({**json.loads(self.state.read_text()), **fields}))

    def letters(self) -> list[str]:
        file = self.root / "letters"
        return file.read_text().split("\0")[:-1] if file.exists() else []

    def code(self) -> str:
        """Код из последнего письма с кодом."""
        return [found[0] for found in map(CODE.search, self.letters()) if found][-1]

    def reopen(self) -> None:
        """Открыть заново с последним кодом: без письма, каждое стоит секунд."""
        self.rewrite(stage="ready", until=int(time.time()) + 3600, misses=0, code_at=int(time.time()),
                     code=hashlib.sha256(self.code().encode()).hexdigest())

    def write_key(self, action, given="", env=None):
        """Писатель в обход страницы: так его зовёт взломанная служба панели."""
        return subprocess.run([sys.executable, str(WRITER), "--release-key-copy", action], input=given.encode(),
                              capture_output=True, env={**os.environ, **(env or {})})

    def start(self) -> None:
        import server
        self.server = server
        service = server.собрать(порт=0)
        self.port = service.server_address[1]
        threading.Thread(target=service.serve_forever, daemon=True).start()
        self.owner = server.вход()._завести_сессию("proba")
        self.spare = server.вход()._завести_сессию("proba", запасная=True)

    def call(self, method, path, session=None, form=None, headers=None):
        """(код, заголовки без даты, тело байтами)."""
        self.server.ЧАСТОТА_ЧТЕНИЯ.следы.clear()
        headers = dict(headers or {})
        if session:
            headers["Cookie"] = f"{self.server.ИМЯ_ПРОПУСКА}={session}"
        body = None
        if form is not None:
            as_json = headers.get("Content-Type") == "application/json"
            body = (json.dumps(form) if as_json else urllib.parse.urlencode(form)).encode()
            headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            conn.request(method, path, body=body, headers=headers)
            answer = conn.getresponse()
            return answer.status, {k: v for k, v in answer.getheaders() if k != "Date"}, answer.read()
        finally:
            conn.close()

    def press(self, action, **extra):
        return self.call("POST", PAGE, self.owner,
                         {"csrf": self.server.знак(self.owner), "action": action, **extra})

    def download(self, **extra):
        return self.press("download", **{"code": self.code(), **extra})

    def missing(self, method="GET", session=None, headers=None) -> bool:
        """Ответ PAGE неотличим от ответа несуществующего адреса."""
        form = {"csrf": self.server.знак(session or ""), "action": "download"} if method == "POST" else None
        here = self.call(method, PAGE, session, form, headers)
        return here[0] == 404 and here == self.call(method, "/net-takoj", session, form, headers)


def closed(stand: Stand) -> bool:
    """Выдачи нет: адрес — 404, а на нажатие владелец получает слова, а не JSON."""
    code, headers, body = stand.press("confirm")
    return (stand.missing(session=stand.owner) and code == 410 and headers["Content-Type"].startswith("text/html")
            and "Напиши мне в чат" in body.decode() and "Скачать" not in body.decode())


def is_key(stand: Stand, answer) -> bool:
    return answer[0] == 200 and answer[2] == stand.key.read_bytes()


def check(stand: Stand) -> None:
    owner = stand.owner
    judge(closed(stand), "выдача не открыта: владельцу страница — 404, нажатие — словами")
    judge(stand.tool("status") == 1, "до выдачи status: копия не подтверждена, код 1")

    judge(stand.tool("open") == 0 and "https://panel.example/key-copy" in stand.said and "сначала войти" in stand.said,
          "open: код возврата 0, названы адрес и порядок: сначала войти")
    letter = stand.letters()[-1] if stand.letters() else ""
    judge(len(stand.letters()) == 1 and CODE.search(letter)
          and -1 < letter.find("войди по ссылке") < letter.find("В том же браузере открой https://panel.example/key-copy"),
          "владельцу одно письмо: войти, потом открыть страницу в том же браузере, код")
    judge(stand.code() not in stand.said, "смене код не печатается")
    judge(stand.missing() and stand.missing("POST"), "открыта, без входа: GET и POST — 404")
    judge(stand.missing(session="chuzhoj.propusk") and stand.missing("POST", "chuzhoj.propusk"),
          "открыта, поддельный пропуск: 404")
    judge(stand.missing(session=stand.spare) and stand.missing("POST", stand.spare),
          "открыта, вход запасным кодом: 404")

    bearer = {"Authorization": f"Bearer {MCP_SECRET}"}
    judge(stand.call("GET", "/mcp", headers=bearer)[0] == 405 and stand.missing(headers=bearer)
          and stand.missing("POST", headers=bearer) and stand.call("GET", "/mcp/key-copy")[0] == 404,
          "ключ коннектора /mcp годен у себя и не пускает сюда")
    inner = {"X-Panel-Key": stand.server.вход().внутренний_ключ()}
    judge(stand.call("POST", "/vnutr/vyjti", form={}, headers=inner)[0] == 403 and stand.missing(headers=inner)
          and stand.missing("POST", headers=inner)
          and stand.call("POST", "/vnutr/key-copy", form={}, headers=inner)[0] == 404,
          "внутренний ключ /vnutr годен у себя и не пускает сюда")
    real_refusal, stand.server.tg_web_app.refusal = stand.server.tg_web_app.refusal, lambda *_a, **_k: ""
    tma = {"Authorization": "tma proba"}
    judge(stand.call("GET", "/puls/snimok", headers=tma)[0] in (200, 503) and stand.missing(headers=tma)
          and stand.missing("POST", headers=tma), "вход карты /puls из Telegram годен у себя и не пускает сюда")
    stand.server.tg_web_app.refusal = real_refusal

    code, headers, body = stand.call("GET", PAGE, owner)
    text = body.decode()
    judge(code == 200 and "Скачать" in text and 'method="post"' in text, f"владельцу страница с кнопкой: {code}")
    judge("Приложи к записи в менеджере паролей сам файл" in text and "Текст не копируй: такая копия может не подойти" in text,
          "страница советует вложить файл, а не текст")
    judge(-1 < text.find("Открой запись заново и проверь, что файл на месте") < text.find("удали его из загрузок"),
          "страница велит проверить копию раньше, чем удалять файл")
    judge("Менеджер паролей не берёт файлы? Ничего не нажимай, напиши мне в чат" in text,
          "страница говорит, что делать, если файл сохранить негде")
    judge(headers.get("Cache-Control") == "no-store", "страница не кешируется")
    for agent in ("TelegramBot (like TwitterBot)", "Mozilla/5.0"):
        stand.call("GET", PAGE, owner, headers={"User-Agent": agent})
    judge(json.loads(stand.state.read_text())["stage"] == "ready", "просмотр и предпросмотр выдачу не тратят")

    judge(stand.call("POST", PAGE, owner, {"action": "download"})[0] == 403, "POST без знака записи: 403")
    foreign = stand.call("POST", PAGE, owner, {"csrf": stand.server.знак(owner), "action": "download"},
                         {"Origin": "https://evil.example"})
    judge(foreign[0] == 403, "POST с чужого сайта: 403")
    judge(stand.press("confirm")[0] == 409 and stand.tool("status") == 1, "«да» до скачивания: 409, не подтверждена")
    judge(stand.press("open")[0] == 409, "неизвестное действие: 409")

    wrong = "AAAAA-BBBBB-CCCCC-DDDDD-EEEEE"
    judge(stand.press("download")[0] == 403 and stand.press("download", code=wrong)[0] == 403
          and not is_key(stand, stand.press("download", code=wrong)), "без кода и с чужим кодом: 403, ключа нет")
    try:
        crooked = stand.call("POST", PAGE, owner, {"csrf": stand.server.знак(owner), "action": "download",
                                                   "code": "\ud800"}, {"Content-Type": "application/json"})[0]
    except http.client.HTTPException:
        crooked = 0
    judge(crooked == 403, f"негодная строка вместо кода: обычный отказ, {crooked}")
    judge(stand.press("code")[0] == 429 and len(stand.letters()) == 1, "новый код раньше минуты: 429, письма нет")
    old = stand.code()
    stand.rewrite(code_at=int(time.time()) - 599, misses=0)
    judge(stand.press("code")[0] == 200 and stand.code() != old and stand.press("download", code=old)[0] == 403,
          "новый код по кнопке пришёл, прежний умер")
    stand.rewrite(code_at=int(time.time()) - 601)
    judge(stand.download()[0] == 403 and stand.write_key("take", stand.code()).returncode == 6,
          "коду больше 10 минут: не годен")
    stand.rewrite(misses=4, code_at=int(time.time()) - 90)
    before, fifth = len(stand.letters()), stand.press("download", code=wrong)
    judge(json.loads(stand.state.read_text())["until"] == 0 and stand.write_key("take", stand.code()).returncode == 3,
          "пятая ошибка закрывает выдачу и верному коду")
    judge(fifth[0] == 410 and "Напиши мне в чат" in fifth[2].decode() and closed(stand),
          f"пятая ошибка: владельцу слова, а не JSON: {fifth[0]}")
    judge(len(stand.letters()) == before + 1 and "закрыл" in stand.letters()[-1], "о закрытии по ошибкам владельцу ушла весть")
    stand.reopen()
    (stand.root / "channel-down").touch()
    judge(stand.download()[0] == 502 and json.loads(stand.state.read_text())["stage"] == "ready",
          "весть о скачивании не ушла: ключ не отдан, ступень прежняя")
    (stand.root / "channel-down").unlink()
    before = len(stand.letters())

    answers = []
    crowd = [threading.Thread(target=lambda: answers.append(
        stand.download(path="/etc/passwd", file="/etc/passwd"))) for _ in range(5)]
    for one in crowd:
        one.start()
    for one in crowd:
        one.join()
    given = [answer for answer in answers if is_key(stand, answer)]
    judge(len(given) == 1 and sorted(a[0] for a in answers) == [200, 409, 409, 409, 409],
          f"пять нажатий разом — файл ушёл один раз: {sorted(a[0] for a in answers)}")
    judge(len(stand.letters()) == before + 1 and "скачивают" in stand.letters()[-1], "о скачивании владельцу ушла весть")
    code, headers, body = given[0] if given else (0, {}, b"")
    judge(headers.get("Cache-Control") == "no-store" and headers.get("Content-Disposition", "").startswith("attachment;")
          and KEY_NAME not in str(headers) and "key" not in headers.get("Content-Disposition", ""),
          "файл: no-store, вложение с нейтральным именем")
    saved = stand.root / "saved"
    saved.write_bytes(body)
    saved.chmod(0o600)
    derived = subprocess.run(["ssh-keygen", "-y", "-f", str(saved)], capture_output=True, text=True,
                             stdin=subprocess.DEVNULL).stdout.split()[:2]
    judge(derived == stand.public, "ssh-keygen -y по скачанному даёт ту же открытую половину")

    judge(stand.tool("status") == 1, "скачал, но не ответил: копия не подтверждена")
    text = stand.call("GET", PAGE, owner)[2].decode()
    judge("Да, сохранил" in text and "Нет, ещё раз" in text and "Скачать" not in text,
          "после скачивания страница спрашивает, а не предлагает файл")
    judge(stand.press("again")[0] == 200 and stand.download()[0] == 403, "«нет, ещё раз»: прежний код уже не годится")
    judge(stand.press("code")[0] == 200, "код потрачен: новый приходит сразу, без минуты ожидания")
    judge(is_key(stand, stand.press("download", code=f" {stand.code().lower()} ")),
          "«нет, ещё раз» и новый код: файл отдан снова, регистр и пробелы кода не важны")

    (stand.root / "channel-down").touch()
    judge(stand.press("confirm")[0] == 502 and stand.tool("status") == 1, "весть о подтверждении не ушла: копия не подтверждена")
    (stand.root / "channel-down").unlink()
    before = len(stand.letters())
    judge(stand.press("confirm")[0] == 200 and stand.tool("status") == 0, "«да, сохранил»: status подтверждает, код 0")
    confirmed = json.loads(stand.state.read_text())["confirmed"]
    judge(len(confirmed) == 1 and confirmed[0]["fingerprint"] == stand.finger and "T" in confirmed[0]["at"],
          "подтверждение несёт отпечаток открытой половины и время")
    judge(len(stand.letters()) == before + 1 and "подтверждена" in stand.letters()[-1],
          "о подтверждении владельцу ушла весть")
    judge(closed(stand), "после «да» выдача закрыта")

    stand.tool("open")
    judge(stand.tool("status") == 0, "новая выдача прежнего подтверждения не стирает")
    until = json.loads(stand.state.read_text())["until"]
    judge(0 < until - stand.state.stat().st_mtime <= 3600, "срок выдачи — не больше 60 минут")
    stand.rewrite(until=1)
    judge(closed(stand), "срок вышел: страница — 404, нажатие — словами")
    judge(stand.missing() and stand.missing("POST") and stand.missing("POST", stand.spare),
          "срок вышел: гостю и запасному коду — 404, как у несуществующего")
    late = stand.write_key("take", stand.code())
    judge(late.returncode == 3 and not late.stdout, "срок вышел: писатель и в обход страницы ключ не отдаёт")
    judge(stand.write_key("open").returncode == 2 and stand.missing(session=owner), "открыть выдачу через право панели нельзя")

    stand.reopen()
    judge(stand.tool("close") == 0 and stand.missing(session=owner), "close закрывает выдачу раньше срока")
    stand.reopen()
    stand.state.parent.chmod(0o770)
    judge(stand.missing(session=owner), "каталог состояния открыт группе: выдачи нет")
    stand.state.parent.chmod(0o700)
    judge(stand.call("GET", PAGE, owner)[0] == 200, "права каталога вернулись: выдача видна")

    foreign_owner = stand.root / "foreign.conf"
    foreign_owner.write_text((stand.root / "install.conf").read_text().replace(
        f'AGENT_USER="{pwd.getpwuid(os.getuid()).pw_name}"', 'AGENT_USER="nobody"'))
    judge(stand.write_key("state", env={"HARNESS_INSTALL_CONF": str(foreign_owner)}).returncode == 1
          and stand.write_key("state").returncode == 0, "хозяин каталога состояния не агент: отказ")

    os.environ["HARNESS_CHANNEL_MUTE"] = "идёт установка"
    muted = stand.tool("open")
    del os.environ["HARNESS_CHANNEL_MUTE"]
    judge(muted == 8 and not CODE.search((stand.root / "helpers-argv").read_text()),
          f"канал заглушён: open отказал ({muted}), кода в доводах помощников двери нет")

    import release_key_copy
    waits = re.findall(r"proxy_read_timeout (\d+)s;", (HERE / "nginx-panel.conf.in").read_text())
    judge(waits and getattr(release_key_copy, "DOOR_SECONDS", 60) < getattr(release_key_copy, "ANSWER_SECONDS", 90)
          < min(map(int, waits)), f"служба отвечает раньше, чем nginx бросит ждать: {waits}")

    check_sudo(stand)
    check_unit(stand)
    check_lock(stand)
    check_race(stand)

    stand.key.chmod(0)
    unread = stand.write_key("take", stand.code())
    judge(unread.returncode == 1 and KEY_NAME.encode() not in unread.stderr and b"PermissionError" in unread.stderr,
          "ключ не читается: назван вид ошибки, а не её слова с путём")
    stand.key.chmod(0o600)

    aside = stand.key.rename(stand.secrets / "aside")
    broken = stand.download()
    judge(broken[0] == 500 and KEY_NAME.encode() not in broken[2], f"ключ пропал: {broken[0]}, имени файла в ответе нет")
    judge(stand.tool("open") == 1, "ключа нет: open отказывает")
    aside.rename(stand.key)
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(stand.secrets / "other")], check=True)
    own = stand.key.read_bytes()
    stand.key.write_bytes((stand.secrets / "other").read_bytes())
    judge(stand.download()[0] == 500, "ключ сменился после открытия: не отдан")
    judge(stand.tool("status") == 1, "ключ сменился: прежнее подтверждение к нему не относится")
    stand.key.write_bytes(own)

    written = stand.said.encode() + b"".join(p.read_bytes() for d in (stand.logs, stand.panel)
                                             for p in d.rglob("*") if p.is_file())
    body_lines = own.splitlines()[1:-1]
    judge((stand.panel / "панель.jsonl").is_file()
          and not any(line in written for line in body_lines) and KEY_NAME.encode() not in written,
          "в журналах, состоянии и словах команды нет ни ключа, ни имени файла")
    codes = {found[0].encode() for found in map(CODE.search, stand.letters()) if found}
    judge(len(codes) >= 4 and (stand.logs / "tg_out.jsonl").is_file()
          and not any(code in written for code in codes), f"кодов ушло {len(codes)}, на диске и в журналах двери ни одного")
    helpers = (stand.root / "helpers-argv").read_bytes()
    judge((stand.root / "argv-leaks").read_text() == "" and b"channel_kinds.py" in helpers
          and not any(code in helpers for code in codes), "во время отправки кода нет в доводах ни одного процесса")


def check_sudo(stand: Stand) -> None:
    """Боевая дорога службы: писатель через sudo, код только в stdin."""
    import release_key_copy
    code, log = stand.code(), stand.root / "sudo-argv"
    del os.environ["PANEL_NO_SUDO"]
    try:
        call = f"/usr/bin/python3 {WRITER} --release-key-copy"
        root_rule = release_key_copy.ask("state")
        (stand.root / "agent-rule").touch()
        agent_rule = release_key_copy.ask("state")
        taken = release_key_copy.ask("take", code)
    finally:
        os.environ["PANEL_NO_SUDO"] = "1"
    agent = pwd.getpwuid(os.getuid()).pw_name
    said = log.read_text()
    judge(root_rule == agent_rule == (0, b"ready") and said.splitlines() == [
        f"-n -l -u {agent} {call} state", f"-n {call} state",
        f"-n -l -u {agent} {call} state", f"-n -u {agent} {call} state",
        f"-n -l -u {agent} {call} take", f"-n -u {agent} {call} take"], "через sudo: доводы ровно те, что пускает правило панели")
    judge(taken == (0, stand.key.read_bytes()) and code not in said, "через sudo: ключ по коду отдан, кода в доводах нет")
    stand.reopen()


def check_unit(stand: Stand) -> None:
    """Писатель и дверь канала под запретами юнита панели: пути записи берутся разбором шаблона."""
    unit = (HERE / "harness-panel.service.in").read_text()
    allowed = re.search(r"^ReadWritePaths=(.*)$", unit, re.M)[1].split()
    writable = [str(ours) for ours, name in ((stand.panel, "panel-state"), (stand.logs, "log/harness"))
                if any(path.endswith(name) for path in allowed)]
    judge(len(writable) == 2 and "\nProtectSystem=strict\n" in unit and "\nProtectHome=yes\n" in unit,
          "юнит панели: запись открыта каталогу состояния и журналам, остальное закрыто")
    private = stand.root / "private-tmp"   # PrivateTmp: временное своё, сюда же пишет подставной curl
    private.mkdir()
    # sudo сбрасывает окружение: пути писатель берёт из паспорта, локали нет.
    env = {name: os.environ[name] for name in ("HARNESS_CONF", "HARNESS_INSTALL_CONF", "PATH", "STATE_DIR", "TG_API_BASE")}
    env |= {"HOME": pwd.getpwuid(os.getuid()).pw_dir, "TMPDIR": str(private), "STAND": str(private)}
    # У службы PATH без /home, а у сессии там обёртки (rm): за стеной они дали бы код 126 вместо проверки.
    env["PATH"] = ":".join(part for part in env["PATH"].split(":") if not part.startswith("/home/"))

    def walled(*command, given=""):
        return subprocess.run([sys.executable, "-c", WALL, str(ROOT), *writable, str(private), "--", *command],
                              input=given.encode(), capture_output=True, env=env)
    outside = walled("touch", str(stand.root / "outside"))
    if outside.returncode == 77:
        print("пропуск · ядро без Landlock: запреты юнита не проверены")
        return
    judge(outside.returncode != 0 and not (stand.root / "outside").exists() and walled("ls", "/home").returncode != 0
          and walled("touch", str(stand.logs / "inside")).returncode == 0, "стена стоит: мимо путей юнита не пишется, /home закрыт")
    stand.rewrite(code_at=0)
    writer = ("/usr/bin/python3", str(WRITER), "--release-key-copy")
    sent = walled(*writer, "code")
    letter = (private / "letters").read_text() if (private / "letters").exists() else ""
    judge(sent.returncode == 0 and CODE.search(letter), f"под запретами юнита код уходит в чат: {sent.returncode} {sent.stderr[-300:]}")
    taken = walled(*writer, "take", given=CODE.search(letter)[0] if CODE.search(letter) else "")
    judge(taken.returncode == 0 and taken.stdout == stand.key.read_bytes(), f"под запретами юнита файл отдан: {taken.returncode}")
    judge(walled(*writer, "confirm").returncode == 0 and stand.tool("status") == 0, "под запретами юнита копия подтверждается")
    stand.reopen()


def check_lock(stand: Stand) -> None:
    """Замок держит проба: писатель обязан встать в очередь, а не пройти мимо."""
    place = os.open(stand.state.parent, os.O_RDONLY | os.O_DIRECTORY)
    fcntl.flock(place, fcntl.LOCK_EX)
    writer = subprocess.Popen([sys.executable, str(WRITER), "--release-key-copy", "state"], stdout=subprocess.PIPE)
    waits = re.compile(rf"-> FLOCK\s+ADVISORY\s+WRITE\s+{writer.pid}\s")
    waited = False
    while writer.poll() is None and not waited:
        waited = bool(waits.search(Path("/proc/locks").read_text()))
        time.sleep(0.02)
    os.close(place)
    judge(waited and writer.communicate(timeout=60)[0] == b"ready", "каталог занят: писатель ждёт замка, потом отвечает")


def check_race(stand: Stand) -> None:
    """Служба панели вправе переименовать каталог агента: меняет его со своим, где выдача «открыта»."""
    import release_key_copy
    stand.tool("close")
    real, evil = stand.state.parent, stand.panel / "evil"
    record = {"confirmed": [], "stage": "ready", "fingerprint": stand.finger, "until": int(time.time()) + 9999,
              "misses": 0, "code": "", "code_at": 0}
    evil.mkdir()
    (evil / stand.state.name).write_text(json.dumps(record))
    evil.chmod(0o777)
    swaps = subprocess.Popen([sys.executable, "-c", (
        "import ctypes, sys\nlibc = ctypes.CDLL(None)\na, b = (p.encode() for p in sys.argv[1:])\n"
        "while True: libc.renameat2(-100, a, -100, b, 2)"), str(real), str(evil)])
    fooled, judged = 0, set()
    try:
        for _ in range(RACE_TRIES):
            try:
                release_key_copy.step("state")
                fooled += 1
            except release_key_copy.Refusal as why:
                judged.add(why.code)
            except (OSError, ValueError):
                pass
    finally:
        swaps.kill()
        swaps.wait()
    if real.stat().st_mode & 0o077:   # обмен остановлен на чужом каталоге — вернуть свой
        ctypes.CDLL(None).renameat2(-100, str(real).encode(), -100, str(evil).encode(), 2)
    judge(fooled == 0 and judged == {release_key_copy.FAILED, release_key_copy.CLOSED},
          f"подмена каталога, попыток {RACE_TRIES}: чужая «открытая выдача» принята {fooled} раз, исходы {sorted(judged)}")
    shutil.rmtree(evil)
    stand.reopen()


with tempfile.TemporaryDirectory(prefix="release-key-copy-") as tmp:
    stand = Stand(Path(tmp))
    stand.start()
    check(stand)
print(f"ЗАПАСНАЯ КОПИЯ КЛЮЧА: путей {total}, неудач {failed}")
sys.exit(1 if failed else 0)
