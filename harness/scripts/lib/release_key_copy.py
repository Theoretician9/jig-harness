#!/usr/bin/env python3
"""Запасная копия закрытой половины ключа выпуска: выдать владельцу один раз и запомнить «сохранил».

Спека: docs/specs/2026-12-24-release-key-delivery.md, §5.3 и §7 п. 5. Выдачу открывает смена этой
командой; файл владелец берёт на странице панели /key-copy. Служба панели ключ прочесть не может и
просит о нём через write-key.py --release-key-copy: здесь, на стороне агента, судятся срок и
одноразовость. Открыть выдачу через право панели нельзя. Ключ идёт только в stdout действия take,
путь его берётся только из паспорта (RELEASE_SIGNING_KEY_FILE) и в слова не попадает.

Одного входа в панель мало: скачивание требует одноразовый код из чата владельца. Код рождается здесь,
уходит дверью канала через stdin (доводы процессов видны всем в ps), на диске лежит его хеш.

    release_key_copy.py open     # открыть на 60 минут и послать владельцу адрес и код
    release_key_copy.py status   # код 0 — копия нынешнего ключа подтверждена
    release_key_copy.py close    # закрыть раньше срока
"""
from __future__ import annotations

import contextlib
import datetime
import fcntl
import hashlib
import hmac
import json
import os
import pwd
import secrets
import stat
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402
import panel_writer  # noqa: E402
import release_key_pin  # noqa: E402
import release_signature  # noqa: E402

PAGE = "/key-copy"
OPEN_SECONDS = 60 * 60
STATE_NAME = "release-key-copy.json"
WRITER = Path(__file__).resolve().parents[1] / "write-key.py"
DOOR = WRITER.with_name("tg_send.sh")
OK, FAILED, USAGE, CLOSED, WRONG_STAGE, WRONG_CODE, NO_CODE, TOO_OFTEN, NOT_SENT = range(9)
CODE_SECONDS = 10 * 60
CODE_PAUSE_SECONDS = 60
MISSES_MAX = 5
# nginx ждёт панель 60 секунд: служба обязана ответить раньше, а дверь канала — раньше службы.
DOOR_SECONDS, ANSWER_SECONDS = 40, 55
# Вид запасного кода панели: такой код дверь канала прячет в своих журналах сама (mask_panel_code).
CODE_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
# Действие страницы: на какой ступени годится и какую ставит.
STEPS = {"take": ("ready", "sent"), "again": ("sent", "ready"), "confirm": ("sent", "confirmed")}


class Refusal(Exception):
    def __init__(self, code: int, words: str):
        super().__init__(words)
        self.code = code


def _agent() -> str:
    return config.конфиг().get("AGENT_USER") or "agent"


@contextlib.contextmanager
def _locked():
    """Дескриптор каталога агента под блокировкой: два нажатия разом не получат два файла.

    Каталог открывается один раз, и дальше имя не читается: пользователь панели вправе переименовать
    его и подложить свой, а с ним и открытую выдачу. Группе панели каталог агента закрыт."""
    try:
        place = os.open(config.agent_state_dir(), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        raise Refusal(CLOSED, "выдача не открыта") from None
    try:
        info = os.fstat(place)
        # До root-акта право панели исполняется от root, поэтому хозяин сверяется с агентом, а не с собой.
        if info.st_uid != pwd.getpwnam(_agent()).pw_uid or info.st_mode & 0o077:
            raise Refusal(FAILED, "каталог состояния агента не его или открыт другим")
        fcntl.flock(place, fcntl.LOCK_EX)
        yield place
    finally:
        os.close(place)


def _load(place: int) -> dict:
    try:
        with open(os.open(STATE_NAME, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=place), encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return {}


def _save(place: int, record: dict) -> None:
    draft, owner = f"{STATE_NAME}.tmp", os.fstat(place)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
    with open(os.open(draft, flags, 0o600, dir_fd=place), "w", encoding="utf-8") as handle:
        os.fchown(handle.fileno(), owner.st_uid, owner.st_gid)   # писал root — читать всё равно агенту
        json.dump(record, handle)
    os.replace(draft, STATE_NAME, src_dir_fd=place, dst_dir_fd=place)


def _tell_owner(text: str) -> None:
    """Весть владельцу штатной дверью. Не дошла сразу — отказ: ни кода, ни ключа без вести нет."""
    # Журналы двери — агента: root оставил бы их своими.
    as_agent = ["runuser", "-u", _agent(), "--"] if os.geteuid() == 0 else []
    done = subprocess.run([*as_agent, "bash", str(DOOR), "--несмотря-на-лимит", "--не-досылать", "--вид", "ответ",
                           "--со-stdin"], input=text.encode(), capture_output=True, timeout=DOOR_SECONDS,
                          env={**os.environ, "HARNESS_SENDER": "scripts/lib/release_key_copy.py"})
    if done.returncode != 0:
        raise Refusal(NOT_SENT, f"весть владельцу не ушла, код двери {done.returncode}")


def _page() -> str:
    site = config.из_файла(config.путь_harness_conf()).get("PANEL_URL", "").rstrip("/")
    return f"{site}{PAGE}"


def _send_code(record: dict) -> dict:
    """Новый код владельцу; запись несёт только его хеш. Прежний код с этим умирает."""
    code = "-".join("".join(secrets.choice(CODE_LETTERS) for _ in range(5)) for _ in range(5))
    _tell_owner(f"Забери запасную копию ключа обновлений. Лучше с компьютера.\n"
                f"1. Напиши мне «панель» и войди по ссылке.\n"
                f"2. В том же браузере открой {_page()}\n"
                f"3. Введи код: {code}\n"
                f"Код живёт {CODE_SECONDS // 60} минут, новый пришлёт кнопка на странице. Никому его не пересылай.")
    return {**record, "code": hashlib.sha256(code.encode()).hexdigest(), "code_at": int(time.time())}


def _judge_code(place: int, record: dict, given: str) -> None:
    if not record.get("code") or record["code_at"] + CODE_SECONDS <= time.time():
        raise Refusal(NO_CODE, "живого кода нет")
    if hmac.compare_digest(hashlib.sha256(given.strip().upper().encode()).hexdigest(), record["code"]):
        return
    misses = record["misses"] + 1
    _save(place, {**record, "misses": misses, **({"until": 0} if misses >= MISSES_MAX else {})})
    if misses >= MISSES_MAX:
        _tell_owner("Страницу с запасной копией ключа обновлений я закрыл: пять раз ввели неверный код. "
                    "Напиши мне, ты это был или нет: если ты, открою заново.")
    raise Refusal(WRONG_CODE, "код не подошёл")


def _read_key() -> tuple[bytes, str]:
    """(файл ключа, отпечаток его открытой половины)."""
    key = release_signature._signing_key()
    if key is None:
        raise Refusal(FAILED, "ключ выпуска не найден")
    body = key.read_bytes()
    public = subprocess.run(["ssh-keygen", "-y", "-f", str(key)], capture_output=True, text=True,
                            stdin=subprocess.DEVNULL, timeout=30, start_new_session=True)
    if public.returncode != 0:
        raise Refusal(FAILED, "ключ выпуска не читается")
    line = " ".join(public.stdout.split()[:2])
    return body, release_key_pin.parse_signer(f'harness-release namespaces="git" {line}')[1]


def open_issue() -> str:
    finger = _read_key()[1]
    config.make_agent_state_dir()
    with _locked() as place:
        _save(place, _send_code({"confirmed": [], **_load(place), "stage": "ready", "fingerprint": finger,
                                 "misses": 0, "until": int(time.time()) + OPEN_SECONDS}))
    return (f"выдача открыта на {OPEN_SECONDS // 60} минут, отпечаток {finger}. Код и порядок ушли владельцу: "
            f"сначала войти по ссылке из бота, потом в том же браузере открыть {_page()}")


def close_issue() -> str:
    with _locked() as place:
        _save(place, {**_load(place), "until": 0})
    return "выдача закрыта"


def status() -> str:
    finger = _read_key()[1]
    config.make_agent_state_dir()
    with _locked() as place:
        record = _load(place)
    times = [one["at"] for one in record.get("confirmed", []) if one["fingerprint"] == finger]
    if not times:
        raise Refusal(FAILED, f"копия ключа {finger} не подтверждена")
    return f"копия ключа {finger} подтверждена {times[-1]}"


def step(action: str, given: str = "") -> bytes:
    """Действие страницы: state — ступень, take — сам ключ по коду given, остальные — пусто."""
    with _locked() as place:
        record = _load(place)
        if record.get("until", 0) <= time.time():
            raise Refusal(CLOSED, "выдача не открыта")
        if action == "state":
            return record["stage"].encode()
        if action == "code":
            if record["code_at"] + CODE_PAUSE_SECONDS > time.time():
                raise Refusal(TOO_OFTEN, "код уже послан, новый — через минуту")
            _save(place, _send_code(record))
            return b""
        before, after = STEPS[action]
        if record["stage"] != before:
            raise Refusal(WRONG_STAGE, "не та ступень выдачи")
        body = b""
        if action == "take":
            _judge_code(place, record, given)
            body, finger = _read_key()
            if finger != record["fingerprint"]:
                raise Refusal(FAILED, "ключ сменился после открытия выдачи")
            _tell_owner("Запасную копию ключа обновлений сейчас скачивают со страницы панели. "
                        "Если это не ты, сразу напиши мне: ключ придётся менять.")
            record.update(code="", code_at=0)   # код потрачен: новый можно просить сразу
        if action == "confirm":
            _tell_owner("Запасная копия ключа обновлений подтверждена: на странице нажали «Да, сохранил». "
                        "Если это не ты, сразу напиши мне.")
            now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
            record["confirmed"].append({"fingerprint": record["fingerprint"], "at": now})
            record["until"] = 0
        _save(place, {**record, "stage": after})
        return body


def ask(action: str, given: str = "") -> tuple[int, bytes]:
    """(код возврата, ответ) для службы панели: сама она состояния и ключа не читает. Код владельца
    given идёт через stdin: доводы sudo пишет в журнал."""
    command = ["/usr/bin/python3", str(WRITER), "--release-key-copy", action]
    try:
        if not os.environ.get("PANEL_NO_SUDO"):
            command = panel_writer._с_правом(command)
        done = subprocess.run(command, input=given.encode(errors="replace"), capture_output=True,
                              timeout=ANSWER_SECONDS)
    except (OSError, subprocess.SubprocessError):
        return FAILED, b""
    return done.returncode, done.stdout


def _run(action) -> int:
    """Слова чужих ошибок не печатаются: в них бывает путь ключа (И-3)."""
    try:
        said = action()
    except Refusal as why:
        print(f"[запасная копия] {why}", file=sys.stderr)
        return why.code
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, release_key_pin.Refusal) as trouble:
        print(f"[запасная копия] сбой: {type(trouble).__name__}", file=sys.stderr)
        return FAILED
    sys.stdout.buffer.write(said if isinstance(said, bytes) else f"[запасная копия] {said}\n".encode())
    return OK


def panel_main(argv: list[str]) -> int:
    """Вход write-key.py: только действия страницы."""
    if len(argv) != 1 or argv[0] not in ("state", "code", *STEPS):
        return USAGE
    return _run(lambda: step(argv[0], sys.stdin.read(100) if argv[0] == "take" else ""))


def main(argv: list[str]) -> int:
    commands = {"open": open_issue, "status": status, "close": close_issue}
    if len(argv) != 1 or argv[0] not in commands:
        print(__doc__, file=sys.stderr)
        return USAGE
    return _run(commands[argv[0]])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
