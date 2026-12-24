#!/usr/bin/env python3
"""Проба: ключ доступа не ложится в журналы канала, отпечаток SSH секретом не считается.

СЛУЧАИ (разведка 23.12.2026, С11):
  * ключ коннектора стоит частью адреса; смена отправила адрес владельцу, и
    tg_send.sh записала текст в tg_out.jsonl как есть. Общий судья формы ключ
    внутри адреса не узнавал;
  * отпечаток открытого SSH-ключа («SHA256:…») приём канала положил в хранилище
    секретов, и гейт искал его во всех журналах. Доступа отпечаток не даёт.

Стражи: владельцу уходит ПОЛНЫЙ текст; закрытый ключ, токен и случайная строка
той же длины остаются секретом; хранилище закрыто — весть уходит, а подозрительное
в журнал не ложится; читатель журнала разбирает новую строку.

Стенд свой: копия scripts и harness/config, паспорт, хранилище, подставной curl.
Значения порождаются при каждом прогоне и не печатаются. Механизм берётся РЯДОМ
с пробой: из копии дерева судится копия.

Запуск: python3 scripts/test_tg_journal_mask.py; 0 — зелёная, 1 — красная.
"""
from __future__ import annotations

import contextlib
import datetime
import importlib.util
import io
import json
import os
import secrets
import shutil
import stat
import string
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import patterns  # noqa: E402
from selftest_cases import Cases  # noqa: E402

MASK = "<СКРЫТО>"
ALNUM = string.ascii_letters + string.digits
cases = Cases()
check = cases.check


def rnd(length: int, head: str = "x7Qk") -> str:
    """Случайное значение; начало мешает регистры и цифру — жребий не сложит слово."""
    return head + "".join(secrets.choice(ALNUM) for _ in range(length - len(head)))


def fingerprint() -> str:
    """Форма ssh-keygen -l: «SHA256:» и 43 знака base64; «+» и «/» есть всегда."""
    return "SHA256:" + rnd(20) + "+/" + rnd(21)


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def case_forms() -> None:
    print("── форма: отпечаток — не секрет, похожее на него — секрет ──")
    finger, token = fingerprint(), rnd(43)
    speech = patterns.секреты_в_речи
    check("БОЛЬНОЙ СЛУЧАЙ: отпечаток SSH в речи — не секрет", 0, len(speech(finger)))
    check("отпечаток в строке ssh-keygen -l — не секрет", 0,
          len(speech(f"256 {finger} agent@server (ED25519)")))
    check("отпечаток после «key=» — не секрет", 0, len(speech(f"key={finger}")))
    check("отпечаток как значение хранилища — не секрет", False, patterns.это_секрет(finger))
    check("страж: та же случайная строка без «SHA256:» — секрет", True, speech(finger[7:]) == [finger[7:]])
    check("страж: та же длина целиком без формы — секрет", 1, len(speech(rnd(50))))
    check("страж: на знак длиннее отпечатка — секрет", 1, len(speech(finger + "a")))
    check("страж: на знак короче отпечатка — секрет", 1, len(speech(finger[:-1])))
    check("страж: строка закрытого ключа — секрет", 1, len(speech(rnd(64))))
    check("страж: токен рядом с отпечатком — секрет", True, speech(f"{finger} {token}") == [token])


def case_urls() -> None:
    print("── форма: ключ внутри адреса ──")
    judge = getattr(patterns, "ключи_в_адресах", lambda text: ["судьи нет"])
    key, dashed = rnd(43), "-".join(rnd(9) for _ in range(4)) + "_a1"
    for where, url, want in (
            ("часть пути", f"https://203-0-113-7.example.com/mcp/{key}", key),
            ("часть пути, точка фразы в конце", f"Адрес: https://h.example.com/mcp/{key}.", key),
            ("часть пути, скобка", f"(https://h.example.com/mcp/{key})", key),
            ("ключ с «-» и «_»", f"https://h.example.com/mcp/{dashed}", dashed),
            ("параметр запроса", f"https://h.example.com/hook?token={key}&x=1", key),
            ("после решётки", f"https://h.example.com/#{key}", key),
            ("середина пути", f"https://h.example.com/s/{key}/info", key),
            ("короткий пароль базы", "postgres://app:kot-7x@db:5432/app", "kot-7x"),  # не-секрет: выдумано
            ("ключ на 22 знака", f"https://h.example.com/w/{key[:22]}", key[:22])):
        check(f"ключ в адресе найден: {where}", True, judge(url) == [want])
    for what, url in (
            ("сессия UUID", f"https://claude.ai/code/{uuid.uuid4()}"),
            ("ветка со словами", "https://github.com/o/r/tree/feature/add-warehouse-integration-2026"),
            ("файл с датой", "https://h.example.com/docs/SESSION-HANDOFF-2026-12-23-1842.md"),
            ("короткий хэш коммита", "https://github.com/someone/jig-harness/commit/65a59df"),
            ("порт без пароля", "http://127.0.0.1:8787/panel/tasks"),
            ("русское название в процентах", "https://ru.wikipedia.org/wiki/%D0%A1%D0%BE%D0%B7%D0%BD%D0%B0%D0%BD%D0%B8%D0%B5"),
            ("отпечаток в параметре", f"https://h.example.com/k?f={fingerprint()}")):
        check(f"страж: обычный адрес цел: {what}", 0, len(judge(url)))


CURL = """#!/usr/bin/env bash
cat > /dev/null
for a in "$@"; do case "$a" in text=*|caption=*) printf '%s\\0' "${a#*=}" >> "$STAND_SENT" ;; esac; done
if [ -n "${STAND_API_SAYS:-}" ]; then printf '%s' "$STAND_API_SAYS"; else
printf '{"ok":true,"result":{"message_id":1}}'; fi
"""
LIMIT = """import os, sys
held = os.environ.get("STAND_LIMIT") == "1"
if "--час-сброса" in sys.argv:
    print("15:00" if held else ""); sys.exit(0)
sys.exit(0 if held and "--лимит-держится" in sys.argv else 1)
"""


class Stand:
    """Копия дерева двери со своим паспортом, хранилищем и журналами."""

    def __init__(self, tmp: str) -> None:
        self.root = Path(tmp)
        self.project = self.root / "proekt"
        shutil.copytree(HERE, self.project / "scripts",
                        ignore=shutil.ignore_patterns("test_*", "fixtures", "__pycache__"))
        shutil.copytree(HERE.parent / "harness" / "config", self.project / "harness" / "config")
        (self.project / "dev-map.yaml").write_text("lines: []\n", encoding="utf-8")
        (self.project / "scripts" / "limit_mark.py").write_text(LIMIT, encoding="utf-8")
        self.logs, self.store = self.root / "zhurnal", self.root / "secrets"
        self.channel = self.logs / patterns.КАТАЛОГ_СЕКРЕТОВ_КАНАЛА
        self.channel.mkdir(parents=True)
        self.store.mkdir()
        self.bot, self.token = "8861234567:" + rnd(35), rnd(32)  # не-секрет: порождено здесь
        self.password, self.from_owner = "kot!" + rnd(6), rnd(36)
        self.url_key = rnd(43)
        (self.store / "tg_bot_token").write_text(self.bot + "\n", encoding="utf-8")
        # Не форма ключа, а имя: в речи такое значение судья формы не узнаёт.
        (self.store / "warehouse.txt").write_text(f"key={self.token[:18]}\n", encoding="utf-8")
        (self.project / ".env").write_text(f"DB_PASSWORD={self.password}\n", encoding="utf-8")
        (self.channel / "1.5").write_text(self.from_owner + "\n", encoding="utf-8")
        self.conf = self.root / "install.conf"
        self.conf.write_text("".join(f'{k}="{v}"\n' for k, v in {
            "TG_CHAT_ID": "100500", "TG_TOKEN_FILE": self.store / "tg_bot_token",
            "PROJECT_DIR": self.project, "LOG_DIR": self.logs, "SECRETS_DIR": self.store,
            "TMUX_SESSION": "proba-maski", "AGENT_START_CMD": "true"}.items()), encoding="utf-8")
        (self.root / "harness.conf").write_text("", encoding="utf-8")
        curl = self.root / "bin" / "curl"
        curl.parent.mkdir()
        curl.write_text(CURL, encoding="utf-8")
        curl.chmod(0o755)
        self.sent_file = self.root / "sent"

    def values(self) -> list[str]:
        return [self.bot, self.token[:18], self.password, self.from_owner, self.url_key]

    def text(self) -> str:
        return (f"Коннектор готов: https://h.example.com/mcp/{self.url_key}\n"
                f"Склад {self.token[:18]}, база {self.password}, прислан {self.from_owner}. Проверь вход.")

    def send(self, *args: str, **env: str) -> tuple[int, str]:
        self.sent_file.write_bytes(b"")
        clean = {k: v for k, v in os.environ.items() if k not in (
            "CLAUDE_CODE_SESSION_ID", "HARNESS_REPORT", "HARNESS_TG_FORCE", "PRODUCT_REPO")}
        clean.update(PATH=f"{self.root / 'bin'}:{clean['PATH']}", STAND_SENT=str(self.sent_file),
                     HARNESS_HOME=str(self.root), LOG_DIR=str(self.logs), PROJECT_DIR=str(self.project),
                     HARNESS_LOG_DIR=str(self.logs), HARNESS_INSTALL_CONF=str(self.conf),
                     HARNESS_CONF=str(self.root / "harness.conf"), STATE_DIR=str(self.root / "state"),
                     SECRETS_DIR=str(self.store), HEARTBEAT_DIR=str(self.logs / "heartbeat"),
                     CLAUDE_PROJECTS_DIR=str(self.root / "net"), **env)
        done = subprocess.run(["bash", str(self.project / "scripts" / "tg_send.sh"), *args],
                              env=clean, capture_output=True, text=True, timeout=120)
        return done.returncode, done.stdout + done.stderr

    def sent(self) -> str:
        return self.sent_file.read_bytes().decode().rstrip("\0")

    def raw(self, name: str) -> str:
        path = self.logs / name
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def last(self, name: str) -> dict:
        rows = self.raw(name).splitlines()
        return json.loads(rows[-1]) if rows else {}

    def leaked(self, name: str) -> int:
        """Сколько значений стенда лежит в журнале: само значение не печатается."""
        body = self.raw(name)
        return sum(value in body for value in self.values())


def case_sent(st: Stand) -> None:
    print("── отправка: владельцу полный текст, в журнале маска ──")
    text = st.text()
    code, _ = st.send("--вид", "вопрос", text)
    check("весть доставлена", 0, code)
    check("страж: владельцу ушёл полный текст", True, st.sent() == text)
    row = st.last("tg_out.jsonl")
    check("БОЛЬНОЙ СЛУЧАЙ: ключа из адреса в журнале нет", False, st.url_key in st.raw("tg_out.jsonl"))
    check("ни одного значения хранилищ в журнале нет", 0, st.leaked("tg_out.jsonl"))
    want = text
    for value in st.values():
        want = want.replace(value, MASK)
    check("остальной текст цел, на месте значений маска", True, row.get("text") == want)
    check("поля строки прежние", ["ts", "level", "kind", "from_session", "method", "text"], list(row))
    check("новый журнал — 0600", "0o600", oct(stat.S_IMODE((st.logs / "tg_out.jsonl").stat().st_mode)))
    plain = f"Отпечаток {fingerprint()}, сессия https://claude.ai/code/{uuid.uuid4()} жива."
    st.send("--вид", "вопрос", plain)
    check("страж: весть без секретов легла как есть", True, st.last("tg_out.jsonl").get("text") == plain)
    os.chmod(st.logs / "tg_out.jsonl", 0o644)
    st.send("--вид", "вопрос", "Третья весть.")
    check("права живого журнала дверь не меняет", "0o644",
          oct(stat.S_IMODE((st.logs / "tg_out.jsonl").stat().st_mode)))
    check("строк в журнале три", 3, len(st.raw("tg_out.jsonl").splitlines()))

    reader = load("map_from_message_mask", HERE / "map-from-message.py")
    judge = type("Judge", (), {"ровно": staticmethod(str.strip)})
    now = datetime.datetime.now().timestamp() + 60
    lines = reader.наши_строки(st.logs / "tg_out.jsonl", now, judge)
    check("читатель карточек берёт время и текст новой строки", True,
          f"Коннектор готов: https://h.example.com/mcp/{MASK}" in lines and "Третья весть." in lines)


def case_neighbours(st: Stand) -> None:
    print("── соседние журналы: отказы, придержанное, под капотом ──")
    text = st.text()
    code, _ = st.send("--вид", "вопрос", text, STAND_API_SAYS=json.dumps(
        {"ok": False, "description": f"bad url {st.url_key} {st.from_owner}"}))
    check("отказ API — код 1", 1, code)
    check("отказ записан", True, "API не подтвердил" in st.last("tg_failures.log").get("why", ""))
    check("в журнале отказов значений нет", 0, st.leaked("tg_failures.log"))
    st.send("--вид", "вопрос", text, STAND_LIMIT="1")
    held = st.last("придержано-лимитом.jsonl")
    check("придержанное записано", True, "Проверь вход." in held.get("text", ""))
    check("в журнале придержанного значений нет", 0, st.leaked("придержано-лимитом.jsonl"))
    check("страж: очередь досыла держит полный текст", True,
          st.last("панель-недоставленное.jsonl").get("текст") == text)
    code, _ = st.send("--вид", "служебное", text)
    hood = st.raw("under-hood.jsonl")
    check("служебное легло под капот", True, code == 0 and "Проверь вход." in hood)
    check("под капотом ключа из адреса нет", False, st.url_key in hood)
    check("под капотом значений хранилищ нет", 0, st.leaked("under-hood.jsonl"))


def case_attachments(st: Stand) -> None:
    print("── вложение с подписью: доставка и отказ кнопки ──")
    doc = st.root / "otchet.txt"
    doc.write_text("отчёт\n", encoding="utf-8")
    text = st.text()
    code, _ = st.send("--вид", "вопрос", "--file", str(doc), "--caption", text)
    row = st.last("tg_out.jsonl")
    check("вложение доставлено, владельцу ушла полная подпись", True, code == 0 and st.sent() == text)
    check("подпись вложения записана", True, row.get("method") == "file" and "Проверь вход." in row["text"])
    check("в журнале подписи вложения значений нет", 0, st.leaked("tg_out.jsonl"))
    # Кнопка стоит только под сводкой и при адресе панели.
    st.send("--вид", "сводка", "--file", str(doc), "--caption", text, PANEL_URL="https://h.example.com",
            STAND_API_SAYS=json.dumps({"ok": False, "error_code": 400, "description":
                                       f"BUTTON_TYPE_INVALID {st.url_key} {st.from_owner}"}))
    check("отказ кнопки вложения записан", True, "вложение ушло без неё" in st.raw("tg_failures.log"))
    check("в отказе кнопки вложения значений нет", 0, st.leaked("tg_failures.log"))


def case_nested_and_wrapped(st: Stand) -> None:
    print("── значение внутри другого и ключ с переносом строки ──")
    tail = rnd(20)
    longer = st.channel / "2.5"
    longer.write_text(st.token[:18] + tail + "\n", encoding="utf-8")
    st.send("--вид", "вопрос", f"Ключ {st.token[:18]}{tail} принят.")
    longer.unlink()
    check("длинное значение скрыто целиком, хвоста нет", f"Ключ {MASK} принят.",
          st.last("tg_out.jsonl").get("text"))
    wrap = lambda value, at: value[:at] + "\n" + value[at:]  # noqa: E731
    fresh = rnd(43)
    for what, value, text in (
            ("значение хранилища", st.from_owner, "Ключ {} принят."),
            ("ключ в адресе", fresh, "Адрес https://h.example.com/mcp/{}\nПроверь вход."),
            ("ключ в речи", fresh, "Ключ {} принят.")):
        for at in (12, 25):
            st.send("--вид", "вопрос", text.format(wrap(value, at)))
            check(f"перенос после {at} знаков, {what}: скрыто целиком", text.format(MASK),
                  st.last("tg_out.jsonl").get("text"))
    lines = "Готово:\nscripts/tg_send.sh\nscripts/lib/patterns.py\nПроверь вход."
    st.send("--вид", "вопрос", lines)
    check("страж: список путей по строкам цел", lines, st.last("tg_out.jsonl").get("text"))


def case_blind(st: Stand) -> None:
    print("── хранилище недоступно: весть уходит, подозрительное не пишется ──")
    text = st.text()

    def judged(how: str) -> None:
        code, _ = st.send("--вид", "вопрос", text)
        row = st.last("tg_out.jsonl")
        check(f"{how}: весть доставлена целиком", True, code == 0 and st.sent() == text)
        check(f"{how}: значений в журнале нет", 0, st.leaked("tg_out.jsonl"))
        check(f"{how}: русский текст и время целы", True, "Проверь вход." in row.get("text", "")
              and bool(datetime.datetime.fromisoformat(row.get("ts", "2000-01-01"))))

    if os.geteuid() != 0:                # под root права не держат
        os.chmod(st.store / "warehouse.txt", 0o040)
        try:
            judged("файл хранилища закрыт")
        finally:
            os.chmod(st.store / "warehouse.txt", 0o600)
    moved = st.root / "secrets-moved"
    token = st.root / "tg-token"
    token.write_text(st.bot + "\n", encoding="utf-8")
    conf = st.conf.read_text(encoding="utf-8")
    st.conf.write_text(conf.replace(str(st.store / "tg_bot_token"), str(token)), encoding="utf-8")
    st.store.rename(moved)
    judged("каталога хранилища нет")
    moved.rename(st.store)
    (st.project / "scripts" / "check-secret-in-logs.py").unlink()
    judged("маскировщика нет")
    st.conf.write_text(conf, encoding="utf-8")


def case_gate_and_intake(st: Stand) -> None:
    print("── отпечаток: приём канала и гейт «секрет в логах» ──")
    finger, token = fingerprint(), rnd(40)
    intake = load("secret_intake_mask", HERE / "secret-intake.py")
    logs = st.root / "intake"
    logs.mkdir()
    said = f"Отпечаток сервера: {finger}"
    check("БОЛЬНОЙ СЛУЧАЙ: приём не откладывает отпечаток", True, intake.отделить(said, logs, "1.5") == said)
    check("хранилище из-за отпечатка не заведено", False, (logs / patterns.КАТАЛОГ_СЕКРЕТОВ_КАНАЛА).exists())
    check("страж: токен приём откладывает", False, token in intake.отделить(f"вот {token}", logs, "2.5"))

    gate = load("secret_in_logs_mask", HERE / "check-secret-in-logs.py")

    def verdict(channel: str, env: str, store: str, log: str) -> int:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("repo", "logs", "secrets"):
                (root / name).mkdir()
            box = root / "logs" / patterns.КАТАЛОГ_СЕКРЕТОВ_КАНАЛА
            box.mkdir(parents=True)
            (box / "1.5").write_text(channel + "\n", encoding="utf-8")
            (root / "repo" / ".env").write_text(env + "\n", encoding="utf-8")
            (root / "secrets" / "a").write_text(store + "\n", encoding="utf-8")
            (root / "logs" / "a.log").write_text(log + "\n", encoding="utf-8")
            (root / "install.conf").write_text(f'SECRETS_DIR="{root / "secrets"}"\n', encoding="utf-8")
            (root / "harness.conf").write_text("", encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                return gate.проверить(False, root / "repo", root / "logs", root / "install.conf",
                                      root / "harness.conf", транскрипты=[])

    log = f"ключ сервера {finger} принят"
    check("БОЛЬНОЙ СЛУЧАЙ: отпечаток из хранилища канала в журнале — не находка", 0,
          verdict(finger, "A=1", "b", log))
    check("отпечаток под секретным именем в .env — не находка", 0,
          verdict("пусто", f"DEPLOY_KEY_FP={finger}", "b", log))
    check("отпечаток в каталоге секретов — не находка", 0, verdict("пусто", "A=1", finger, log))
    check("страж: токен из хранилища канала в журнале — находка", 1,
          verdict(f"{finger}\n{token}", "A=1", "b", f"вход {token}"))
    check("страж: строка той же длины без формы — находка", 1,
          verdict(finger[7:], "A=1", "b", f"вход {finger[7:]}"))


def main() -> int:
    case_forms()
    case_urls()
    with tempfile.TemporaryDirectory() as tmp:
        st = Stand(tmp)
        case_sent(st)
        case_neighbours(st)
        case_attachments(st)
        case_nested_and_wrapped(st)
        case_gate_and_intake(st)
        case_blind(st)
    print(f"{'ЗЕЛЁНАЯ' if cases.ok else 'КРАСНАЯ'}: путей {cases.paths}, упало {cases.failures}")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
