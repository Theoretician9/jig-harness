#!/usr/bin/env python3
"""Ключ аккаунта подписки, присланный боту, подключается кнопкой и нигде не оседает.

Больной случай копии: владелец прислал пять ключей файлами, каждый заводили
руками, а файл с ключом лежал во входящих, и смену звали его «посмотреть».

Работают настоящие tg-dispatcher.sh, download_attachment.py и account-switch.py. Подставлены Bot
API и адрес живого вызова (один HTTP-сервер на 127.0.0.1), tmux, паспорт, пороги, каталоги
секретов и аккаунтов. Ключи собраны здесь из частей. Каждый случай — свой стенд.

    python3 scripts/test_account_key_intake.py [--случай <имя>]     # 0 — зелёная, 1 — красная
"""
from __future__ import annotations

import http.server
import io
import json
import os
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
from selftest_cases import Cases  # noqa: E402

OWNER, GROUP, PARTNER, STRANGER = 777000, -100123, 444000, 555000
WAIT_S = 40
ORG = "0a1b2c3d-1111-4222-8333-444455556666"
WORK_ORG = "9f8e7d6c-1111-4222-8333-444455556666"

cases = Cases()
check = cases.check


def fake_key() -> str:
    return "-".join(("sk", "ant", "oat01", secrets.token_urlsafe(64).replace("-", "x")))


class Stand:
    """Диспетчер на своих каталогах и подставной сервер. keys: ключ → организация живого вызова."""

    def __init__(self, chat: int = OWNER, owner: int | None = None, speakers: str = "", full: bool = False) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="proba-account-key-"))
        self.chat, self.updates, self.calls, self.files = chat, [], [], {}
        self.keys: dict[str, str] = {}
        self.live_calls = 0
        self.live_down = False
        self.live_delay = 0.0
        self.may_delete = True
        self.sent_id = 100
        for name in ("log", "project/scripts", "project/harness/demons", "panel", "acc", "secrets", "bin"):
            (self.root / name).mkdir(parents=True)
        (self.root / "secrets").chmod(0o700)
        (self.root / "project/dev-map.yaml").write_text("lines: []\n")
        (self.root / "token").write_text("000:STENDOVYJ")
        tmux = self.root / "bin/tmux"
        tmux.write_text(f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "{self.root}/tmux-calls"\n'
                        'case "$*" in *pane_dead*) echo 0 ;; *display-message*) echo claude ;; esac\n')
        tmux.chmod(0o755)
        self.work_key = fake_key()
        self.keys[self.work_key] = WORK_ORG
        self.put_secret("work-key", self.work_key)
        self.write("acc/profiles.json", {"профили": [{"имя": "work", "подпись": "Рабочий", "орг": WORK_ORG,
                                                      "почта": "", "ключ": "work-key", "отпечаток": "aaaa1111"}]})
        self.write("acc/state.json", {"запуск": "work", "идёт": "work", "переключения": []})
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), self.handler())
        self.server.handle_error = lambda *_: None   # опрос оборван остановкой диспетчера
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        passport = {"PROJECT_DIR": self.root / "project", "PROJECT_NAME": "стенд", "LOG_DIR": self.root / "log",
                    "TG_CHAT_ID": chat, "TG_OWNER_ID": owner or "", "TG_GROUP_SPEAKERS": speakers,
                    "TG_TOKEN_FILE": self.root / "token", "PANEL_STATE_DIR": self.root / "panel",
                    "SECRETS_DIR": self.root / "secrets", "AGENT_USER": subprocess.getoutput("id -un")}
        (self.root / "install.conf").write_text("".join(f'{k}="{v}"\n' for k, v in passport.items()))
        (self.root / "harness.conf").write_text(
            f'TMUX_SESSION="proba-account-key-{os.getpid()}"\nSERVICE_LOCKS_SUBDIR="services"\n'
            f'PANE_TMUX_TIMEOUT="3"\nPANE_ENTER_DELAY="0.1"\nLOGIN_EXPECTED_ORG="{WORK_ORG}"\n')
        if full:
            self.grant_full_rights()
        self.env = env = {**os.environ, "PATH": f"{self.root}/bin:{os.environ['PATH']}", "TG_API_BASE": self.url,
               "HARNESS_INSTALL_CONF": str(self.root / "install.conf"), "HARNESS_CONF": str(self.root / "harness.conf"),
               "HARNESS_PANEL_STATE": str(self.root / "panel"), "HARNESS_ACCOUNT_DIR": str(self.root / "acc"),
               "HARNESS_LOG_DIR": str(self.root / "log"), "ANTHROPIC_ORG_URL": f"{self.url}/v1/messages",
               "ACCOUNT_KEY_NET_PAUSES": "0.1", "ACCOUNT_KEY_SWEEP_EVERY_S": "1",
               "DISPATCH_SIDE_EVERY_S": "1", **{k: str(v) for k, v in passport.items()}}
        with open(self.root / "dispatcher.out", "w") as out:
            self.process = subprocess.Popen(["bash", str(HERE / "tg-dispatcher.sh")], env=env, stdout=out,
                                            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                            start_new_session=True)

    def __enter__(self) -> "Stand":
        return self

    def __exit__(self, *_exc) -> None:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(self.process.pid, sig)
            except ProcessLookupError:
                break
            time.sleep(0.3)
        self.process.wait()
        self.server.shutdown()
        shutil.rmtree(self.root, ignore_errors=True)

    def write(self, name: str, data: dict) -> None:
        (self.root / name).write_text(json.dumps(data, ensure_ascii=False))

    def put_secret(self, name: str, value: str) -> None:
        path = self.root / "secrets" / name
        path.write_text(value + "\n")
        path.chmod(0o600)

    def grant_full_rights(self) -> None:
        """Просьба и «Да» владельца в журналах стенда — тем же конвертом, что пишет бот."""
        data = {"nonce": "R" * 22, "вид": "полные-права", "цель": f"{PARTNER} вкл", "message_id": 7, "from_id": OWNER}
        for name, event, ago in (("consent-requests", "consent.request", 60), ("consent-buttons", "consent.yes", 50)):
            stamp = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() - ago))
            row = {"v": 1, "ts": stamp, "src": "проба", "event": event, "outcome": "ok", "data": data}
            (self.root / f"log/{name}.jsonl").write_text(json.dumps(row, ensure_ascii=False) + "\n")

    def handler(self):
        stand = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                pass

            def answer(self, body: bytes, code: int = 200, headers: dict | None = None) -> None:
                self.send_response(code)
                for name, value in {"Content-Length": str(len(body)), **(headers or {})}.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.path == "/v1/messages":
                    return self.live_call()
                if "/file/bot" in self.path:
                    return self.answer(stand.files[self.path.rsplit("/", 1)[1]])
                url = urllib.parse.urlsplit(self.path)
                form = {k: v[0] for k, v in urllib.parse.parse_qs(url.query or body.decode()).items()}
                method = url.path.rsplit("/", 1)[1]
                if method == "getUpdates":
                    found = [u for u in stand.updates if u["update_id"] >= int(form.get("offset") or 0)]
                    if not found:
                        time.sleep(0.2)
                    return self.answer(json.dumps({"ok": True, "result": found}).encode())
                reply = {"ok": True, "result": {"message_id": 1}}
                if method == "getFile":
                    reply["result"] = {"file_path": "documents/" + form["file_id"]}
                if method == "sendMessage":
                    stand.sent_id += 1
                    form["id"] = stand.sent_id
                    reply["result"]["message_id"] = stand.sent_id
                if method == "deleteMessage" and not stand.may_delete:
                    reply = {"ok": False, "description": "message can't be deleted"}
                stand.calls.append((method, form))
                self.answer(json.dumps(reply).encode())

            do_POST = do_GET

            def live_call(self) -> None:
                stand.live_calls += 1
                time.sleep(stand.live_delay)
                key = self.headers.get("Authorization", "").removeprefix("Bearer ")
                if stand.live_down:
                    return self.answer(b"{}", 503)
                if key not in stand.keys:
                    return self.answer(b"{}", 401)
                self.answer(b"{}", 200, {"anthropic-organization-id": stand.keys[key],
                                         "anthropic-ratelimit-unified-status": "allowed"})
        return Handler

    # ── что делает человек ──────────────────────────────────────────────────
    def push(self, body: dict) -> int:
        number = 500 + len(self.updates)
        if "message" in body:
            body["message"] = {"message_id": number, "date": 0, **body["message"]}
        self.updates.append({"update_id": number, **body})
        return number

    def say(self, text: str, sender: int = OWNER, chat: int | None = None) -> int:
        return self.push({"message": {"chat": {"id": chat or self.chat}, "from": {"id": sender, "first_name": "Имя"},
                                      "text": text}})

    def send_file(self, content: str | bytes, name: str = "key.txt", caption: str = "", sender: int = OWNER,
                  chat: int | None = None) -> int:
        file_id = f"file{len(self.files)}"
        data = content if isinstance(content, bytes) else content.encode()
        self.files[file_id] = data
        extra = {"caption": caption} if caption else {}
        return self.push({"message": {"chat": {"id": chat or self.chat}, "from": {"id": sender, "first_name": "Имя"},
                                      "document": {"file_id": file_id, "file_name": name, "file_size": len(data)},
                                      **extra}})

    def press(self, question: dict, answer: str, sender: int = OWNER, chat: int | None = None) -> int:
        return self.push({"callback_query": {"id": f"cb{len(self.updates)}", "from": {"id": sender},
                                             "message": {"message_id": question["id"], "chat": {"id": chat or self.chat}},
                                             "data": self.button(question, answer)}})

    # ── что видно снаружи ───────────────────────────────────────────────────
    @staticmethod
    def button(question: dict, answer: str) -> str:
        row = json.loads(question["reply_markup"])["inline_keyboard"][0]
        return next(b["callback_data"] for b in row if b["text"] == answer)

    def of(self, method: str) -> list[dict]:
        return [form for name, form in self.calls if name == method]

    def texts(self) -> list[str]:
        return [form["text"] for form in self.of("sendMessage")] + [form["text"] for form in self.of("editMessageText")]

    def questions(self) -> list[dict]:
        return [form for form in self.of("sendMessage") if "Подключить аккаунт" in form["text"]]

    def wait(self, ready) -> bool:
        deadline = time.monotonic() + WAIT_S
        while time.monotonic() < deadline:
            if ready():
                return True
            time.sleep(0.2)
        return False

    def heard(self, words: str) -> bool:
        return self.wait(lambda: any(words in text for text in self.texts()))

    def passed(self, number: int) -> bool:
        """Диспетчер закончил с этим обновлением."""
        offset = self.root / "log/tg_offset"
        return self.wait(lambda: offset.exists() and int(offset.read_text() or 0) > number)

    def deleted(self, number: int) -> bool:
        return self.wait(lambda: any(form["message_id"] == str(number) for form in self.of("deleteMessage")))

    def profiles(self) -> list[dict]:
        return json.loads((self.root / "acc/profiles.json").read_text())["профили"]

    def secret_files(self) -> list[str]:
        return sorted(path.name for path in (self.root / "secrets").iterdir())

    def leaks(self, key: str) -> list[str]:
        """Где вне каталога секретов лежит кусок ключа: файлы стенда и вызовы Bot API."""
        pieces = [key[i:i + 12] for i in range(len("sk-ant-oat01-"), len(key) - 12, 6)]
        found = [str(path.relative_to(self.root)) for path in self.root.rglob("*")
                 if path.is_file() and "secrets" not in path.parts
                 and any(piece in path.read_text(errors="replace") for piece in pieces)]
        calls = json.dumps(self.calls, ensure_ascii=False)
        return found + (["Bot API"] if any(piece in calls for piece in pieces) else [])

    def inbox(self) -> list[str]:
        return [path.read_text(errors="replace") for path in (self.root / "log/inbox").glob("*.txt")]


def case_file() -> None:
    """Владелец прислал ключ файлом: вопрос, «Да», аккаунт в списке, работа на прежнем."""
    with Stand() as s:
        key = fake_key()
        s.keys[key] = ORG
        number = s.send_file(key + "\n", "claude-oauth-anna.txt")
        check("файл: пришёл вопрос с именем из имени файла", True, s.heard("Подключить аккаунт «anna»?"))
        check("файл: сообщение с ключом удалено", True, s.deleted(number))
        check("файл: до «Да» в списке только прежний аккаунт", ["work"], [p["имя"] for p in s.profiles()])
        waiting = [n for n in s.secret_files() if n != "work-key"]
        mode = oct(stat.S_IMODE((s.root / "secrets" / waiting[0]).stat().st_mode)) if waiting else ""
        check("файл: ключ ждёт одним файлом с правами 600", (1, "0o600"), (len(waiting), mode))
        check("файл: во входящих ничего", ([], []), (s.inbox(), list((s.root / "log/inbox").glob("файлы/*"))))
        if not s.questions():
            return
        s.press(s.questions()[0], "Да")
        check("файл: «Да» — ответ, что подключён и работа на прежнем", True,
              s.heard("Аккаунт «anna» подключён. Работаю на прежнем"))
        check("файл: аккаунт в списке", [("work", WORK_ORG), ("anna", ORG)], [(p["имя"], p["орг"]) for p in s.profiles()])
        state = json.loads((s.root / "acc/state.json").read_text())
        check("файл: смены аккаунта не было", ("work", "work", []),
              (state["запуск"], state["идёт"], state["переключения"]))
        check("файл: в секретах прежний ключ и новый под своим именем", ["account-key-anna", "work-key"], s.secret_files())
        check("файл: ключа вне секретов нет нигде", [], s.leaks(key))
        s.press(s.questions()[0], "Да")
        check("файл: второе «Да» отвергнуто", True,
              s.wait(lambda: any(f.get("text") == "Вопрос уже закрыт" for f in s.of("answerCallbackQuery"))))


def case_text() -> None:
    """Ключ строкой, с переносом и словами: слова доходят до смены, ключ — нет."""
    with Stand() as s:
        key, wrapped = fake_key(), fake_key()
        s.keys.update({key: ORG, wrapped: WORK_ORG})
        number = s.say(key)
        check("строка: вопрос с организацией вместо имени", True, s.heard(f"Подключить аккаунт «организация {ORG[:8]}»?"))
        check("строка: сообщение удалено", True, s.deleted(number))
        s.passed(number)
        check("строка: смене работы нет", [], s.inbox())
        number = s.say(f"вот ключ, и почини выкат сегодня\n{wrapped[:50]}\n{wrapped[50:]}")
        check("строка: разорванный переносом ключ собран и принят", True, s.wait(lambda: len(s.questions()) == 2))
        s.passed(number)
        check("строка: слова рядом с ключом дошли до смены", True, s.wait(lambda: any("почини выкат" in t for t in s.inbox())))
        check("строка: вопрос говорит, что аккаунт уже есть с другим ключом", True, s.heard("уже подключён как «Рабочий»"))
        named = (fake_key() + "x" * 20)[:108]   # длина настоящего ключа: дальше него продолжения нет
        s.keys[named] = ORG
        s.say(f"{named}\nboris")
        check("строка: имя строкой ниже не приклеилось к ключу", True, s.heard("Подключить аккаунт «boris»?"))
        check("строка: ключей вне секретов нет нигде", ([], [], []), (s.leaks(key), s.leaks(wrapped), s.leaks(named)))


def case_bad() -> None:
    """Битый, просроченный, повторный ключ и файл входа: понятный ответ, ничего не сохранено."""
    with Stand() as s:
        dead = fake_key()
        s.send_file(dead)
        check("битый: просроченный — ответ словами", True, s.heard("Ключ не работает"))
        s.send_file(dead[:30])
        check("битый: обрезанный — ответ словами", True, s.heard("обрезанный ключ"))
        s.send_file(s.work_key)
        check("битый: повторный — назван подключённый аккаунт", True, s.heard("Этот ключ уже подключён: аккаунт «Рабочий»"))
        pair = dead.replace("oat01", "ort01")
        s.send_file(json.dumps({"claudeAiOauth": {"accessToken": dead, "refreshToken": pair}}), ".credentials.json")
        check("битый: файл входа — сказано, что прислать", True, s.heard("файл входа"))
        s.send_file("строка документа\n" * 40 + dead)
        check("битый: ключ внутри документа — просьба прислать отдельно", True, s.heard("отдельным файлом"))
        s.send_file("строка журнала\n" * 9000 + dead, "deploy.log")
        check("битый: ключ в конце большого файла найден", True,
              s.wait(lambda: sum("отдельным файлом" in t for t in s.texts()) == 2))
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("anna.txt", dead)
        s.send_file(packed.getvalue(), "keys.zip")
        check("битый: ключ в архиве найден", True, s.heard("В архиве ключ аккаунта"))
        s.passed(s.send_file(json.dumps({"refreshToken": pair}), "login.json"))
        check("битый: пара файла входа без ключа тоже не сохранена", ([], []),
              (list((s.root / "log/inbox").glob("файлы/*")), s.leaks(pair)))
        s.live_down = True
        unchecked = fake_key()
        number = s.send_file(unchecked)
        check("битый: нет связи — просьба повторить", True, s.heard("нет связи"))
        check("битый: при обрыве связи сообщение не удалено", False,
              any(f["message_id"] == str(number) for f in s.of("deleteMessage")))
        check("битый: в секретах только прежний ключ", ["work-key"], s.secret_files())
        check("битый: вопросов нет, список прежний", (0, 1), (len(s.questions()), len(s.profiles())))
        check("битый: ключей вне секретов нет", ([], [], []), (s.leaks(dead), s.leaks(s.work_key), s.leaks(unchecked)))


def case_no() -> None:
    """«Нет», повторная присылка и сорвавшееся подключение."""
    with Stand() as s:
        key = fake_key()
        s.keys[key] = ORG
        s.may_delete = False
        s.send_file(key, "anna.txt")
        check("нет: удалить нельзя — бот просит удалить", True, s.heard("Удали сообщение с ключом сам"))
        s.send_file(key, "anna.txt")
        check("нет: тот же ключ ещё раз — новый вопрос", True, s.wait(lambda: len(s.questions()) == 2))
        check("нет: копия ключа осталась одна", True, s.wait(lambda: len(s.secret_files()) == 2))
        if len(s.questions()) < 2:
            return
        old, new = s.questions()
        s.press(old, "Да")
        check("нет: прежний вопрос закрыт", True,
              s.wait(lambda: any(f.get("text") == "Вопрос уже закрыт" for f in s.of("answerCallbackQuery"))))
        s.live_down = True
        s.press(new, "Да")
        check("нет: подключение сорвалось — сказано, ключ цел", (True, 2), (s.heard("Ключ цел, кнопка работает"), len(s.secret_files())))
        s.press(new, "Нет", sender=STRANGER)
        s.passed(s.press(new, "Нет"))
        check("нет: «Нет» — ключ удалён, список прежний", (True, ["work-key"], 1),
              (s.heard("не подключаю, ключ удалён"), s.secret_files(), len(s.profiles())))


def case_foreign() -> None:
    """Чужой чат, посторонний и собеседник без прав: отказ словами, ключ не в журнале."""
    with Stand(chat=GROUP, owner=OWNER, speakers=str(PARTNER)) as s:
        refused = "Ключи аккаунтов "   # начало отказа чужому и отказа в группе
        keys = [fake_key() for _ in range(5)]
        s.keys.update(dict.fromkeys(keys, ORG))

        def refusals(count: int) -> bool:
            return s.wait(lambda: sum(refused in text for text in s.texts()) == count)
        s.say(keys[0], sender=STRANGER, chat=STRANGER)
        check("чужой: ключ строкой из чужого чата — отказ", True, refusals(1))
        s.send_file(keys[1], "claude-key.txt", sender=STRANGER, chat=STRANGER)
        check("чужой: ключ файлом из чужого чата — отказ", True, refusals(2))
        s.say(keys[2], sender=STRANGER)
        check("чужой: ключ постороннего в группе — отказ", True, refusals(3))
        check("чужой: файл не скачивался", 0, len(s.of("getFile")))
        s.say(keys[3], sender=PARTNER)
        check("чужой: ключ собеседника без полных прав — отказ", True, refusals(4))
        s.passed(s.send_file(keys[4], sender=PARTNER))
        check("чужой: файл собеседника без полных прав — отказ", True, refusals(5))
        s.passed(s.say(keys[3], sender=PARTNER, chat=PARTNER))
        check("чужой: собеседник без полных прав в личном чате — отказ", True, refusals(6))
        check("чужой: ничего не сохранено и не проверялось", (["work-key"], 0), (s.secret_files(), s.live_calls))
        check("чужой: ключей нет ни в журналах, ни в ответах", [], [leak for key in keys for leak in s.leaks(key)])


def case_group() -> None:
    """Ключ в группе видели другие: отказ и владельцу. Личный чат бота его принимает."""
    with Stand(chat=GROUP, owner=OWNER, speakers=str(PARTNER), full=True) as s:
        refused = "Ключи аккаунтов в группе не принимаю"
        by_owner, by_owner_file, by_partner, own, theirs = keys = [fake_key() for _ in range(5)]
        s.keys.update(dict.fromkeys(keys, ORG))

        def refusals(count: int) -> bool:
            return s.wait(lambda: sum(refused in text for text in s.texts()) == count)
        s.say(f"почини выкат сегодня {by_owner}")
        check("группа: ключ строкой от владельца — отказ", True, refusals(1))
        check("группа: слова рядом с ключом дошли до смены", True, s.wait(lambda: any("почини выкат" in t for t in s.inbox())))
        s.passed(s.send_file(by_owner_file, "anna.txt"))
        check("группа: ключ файлом от владельца — отказ", True, refusals(2))
        s.passed(s.send_file(by_partner, "anna.txt", sender=PARTNER))
        check("группа: собеседнику с полными правами — отказ", True, refusals(3))
        check("группа: отказ просит отозвать ключ и прислать в личный чат", True,
              any("отзови" in text and "в личный чат" in text for text in s.texts()))
        check("группа: ничего не сохранено и не проверялось", (["work-key"], 0), (s.secret_files(), s.live_calls))
        s.send_file(own, "anna.txt", chat=OWNER)
        check("группа: владелец прислал в личный чат — вопрос там же", True,
              s.wait(lambda: [q["chat_id"] for q in s.questions()] == [str(OWNER)]))
        s.say(f"ключ boris {theirs}", sender=PARTNER, chat=PARTNER)
        check("группа: собеседник с полными правами — вопрос в его личном чате", True,
              s.wait(lambda: [q["chat_id"] for q in s.questions()] == [str(OWNER), str(PARTNER)]))
        if len(s.questions()) == 2:
            s.passed(s.press(s.questions()[0], "Да", sender=STRANGER, chat=STRANGER))
            check("группа: «Да» постороннего отвергнуто", 1, len(s.profiles()))
            s.press(s.questions()[0], "Да", chat=OWNER)
            check("группа: «Да» владельца в личном чате подключает", True, s.heard("Аккаунт «anna» подключён"))
            s.press(s.questions()[1], "Да", sender=PARTNER, chat=PARTNER)
            check("группа: «Да» собеседника с полными правами подключает", True, s.heard("Аккаунт «boris» подключён"))
        s.passed(s.say("привет", chat=OWNER))
        check("группа: прочие слова из личного чата не принимаются", False, any("привет" in t for t in s.inbox()))
        check("группа: ключей вне секретов нет", [], [leak for key in keys for leak in s.leaks(key)])


def case_race() -> None:
    """«Нет» вслед за «Да» и один ключ двумя сообщениями: ответ не расходится с делом, копий нет."""
    with Stand() as s:
        key = fake_key()
        s.keys[key] = ORG
        s.send_file(key, "anna.txt")
        s.send_file(key, "anna.txt")
        check("гонка: один ключ дважды разом — открыт один вопрос", True, s.wait(
            lambda: len(s.questions()) == 2 and len(s.secret_files()) == 2))
        s.live_delay = 3
        for question in s.questions():
            s.press(question, "Да")
        s.passed(s.press(s.questions()[-1], "Нет") if s.questions() else 0)
        s.passed(s.press(s.questions()[0], "Нет") if s.questions() else 0)
        check("гонка: подключён один раз", True, s.heard("Аккаунт «anna» подключён"))
        time.sleep(4)
        check("гонка: профиль и ключ по одному", (2, ["account-key-anna", "work-key"]), (len(s.profiles()), s.secret_files()))
        check("гонка: «ключ удалён» не сказано о подключённом", False, any("ключ удалён" in t for t in s.texts()))


def case_sweep() -> None:
    """Ключ без вопроса (перезапуск посередине) и вопрос без ответа: ключ удаляется, человеку сказано."""
    with Stand() as s:
        s.put_secret("account-key-wait-" + "0" * 16, fake_key())
        os.utime(s.root / "secrets" / ("account-key-wait-" + "0" * 16), (1, 1))
        check("уборка: ключ без вопроса удалён", True, s.wait(lambda: s.secret_files() == ["work-key"]))
        check("уборка: о нём сказано", True, s.heard("проверить не успел"))
        key = fake_key()
        s.keys[key] = ORG
        s.send_file(key, "anna.txt")
        check("уборка: вопрос называет срок", True, s.heard("Сутки без ответа"))
        time.sleep(3)
        check("уборка: свежий вопрос не тронут", 2, len(s.secret_files()))
        journal = s.root / "log/account-buttons.jsonl"
        rows = [json.loads(line) for line in journal.read_text().splitlines()]
        journal.write_text("".join(json.dumps({**row, "ts": "2026-01-01T00:00:00+00:00"}, ensure_ascii=False) + "\n"
                                   for row in rows))
        check("уборка: истёкший вопрос — ключ удалён, сказано", (True, ["work-key"]),
              (s.heard("«anna» закрыт"), s.secret_files()))
        s.press(s.questions()[0], "Да")
        check("уборка: кнопка истёкшего вопроса закрыта", True,
              s.wait(lambda: any(f.get("text") == "Вопрос уже закрыт" for f in s.of("answerCallbackQuery"))))


def case_plain() -> None:
    """Обычный файл и разговор о ключах идут прежним путём."""
    with Stand() as s:
        body = "Список дел\n" + "строка\n" * 20000
        s.passed(s.send_file(body, "todo.txt"))
        saved = list((s.root / "log/inbox/файлы").glob("*"))
        check("обычный: файл лёг во входящие целиком", [body], [p.read_text() for p in saved])
        s.passed(s.say("почему ключ sk-ant-oat01 не берётся?"))
        check("обычный: вопрос о ключе дошёл до смены дословно", True,
              any("почему ключ sk-ant-oat01 не берётся?" in t for t in s.inbox()))
        check("обычный: живых вызовов нет", 0, s.live_calls)


CASES = {"файл": case_file, "строка": case_text, "битый": case_bad, "нет": case_no, "чужой": case_foreign,
         "группа": case_group, "гонка": case_race, "уборка": case_sweep, "обычный": case_plain}


def main(argv: list[str]) -> int:
    if argv and (len(argv) != 2 or argv[0] != "--случай" or argv[1] not in CASES):
        print(f"использование: [--случай {'|'.join(CASES)}]", file=sys.stderr)
        return 2
    for name in argv[1:] or CASES:
        print(f"── {name}")
        CASES[name]()
    print(f"{'ЗЕЛЁНАЯ' if cases.ok else 'КРАСНАЯ'}: падений {cases.failures} из {cases.paths} путей")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
