#!/usr/bin/env python3
"""Ключ аккаунта подписки, присланный боту: узнать, спрятать, проверить, подключить кнопкой.

Ключ до «Да» лежит файлом 600 в каталоге секретов и в список аккаунтов не входит: автопереход
его не видит. Имя файла выводится из номера кнопки, поэтому журналу его знать не нужно. Наружу
(stdout, журнал, argv) идут подпись, организация и номер кнопки — ни ключа, ни имени файла ключа.
Кнопки и их журнал — lib/account_buttons.py, профиль заводит дверь account-switch.py.

Вызовы диспетчера:
  scrub                        .message на stdin → оно же, каждый ключ заменён пометкой
  take                         .message на stdin → {nonces, label, only[, say]}: ключи из текста отложены
  refuse <words>               .message на stdin → то же без сохранения: say — words, если ключ в самих словах
  check <log> <nonce> <label>  живой вызов → {text, wipe[, reply_markup, label, org]}
  connect <log> <nonce>        «Да» владельца → {text, done}
  decline <log> <nonce>        «Нет» владельца: отложенный ключ удалён → {text, done}
  newest <log> <nonce>         вопрос записан: прежние вопросы о том же ключе закрыты
  drop <nonce>                 вопрос не ушёл: отложенный ключ удалён
  sweep <log>                  ключи без вопроса и вопросы старше суток удалены → {say: [...]}
"""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import hashlib
import importlib.util
import io
import json
import os
import re
import secrets
import subprocess
import sys
import time
import zipfile
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import account_buttons as buttons  # noqa: E402
import accounts  # noqa: E402
import config  # noqa: E402
import patterns  # noqa: E402

DOOR = Path(__file__).resolve().parents[1] / "account-switch.py"
MARK = "[ключ аккаунта убран ботом: смене он не нужен]"
# Терминал рвёт длинный ключ переносами: строка из одних знаков ключа — его продолжение.
WRAPPED = r"(?:[ \t]*\r?\n[ \t]*(?!sk-ant-)[A-Za-z0-9_-]+(?=[ \t]*(?:\r?\n|$)))*"
KEY_RE = re.compile(r"sk-ant-oat\d*-[A-Za-z0-9_-]+" + WRAPPED)
# Пара к ключу в файле входа: сама по себе не ключ аккаунта, но такой же секрет.
LOGIN_RE = re.compile(r"sk-ant-ort\d*-[A-Za-z0-9_-]+" + WRAPPED)
MIN_KEY_LEN = 40
# Набрав полную длину, ключ кончился: короткая строка под ним — уже имя аккаунта, а не продолжение.
FULL_KEY_LEN = 108
MAX_NAME_LINE = 20
# Больше этого рядом с ключом — уже не «файл с ключом», а документ.
MAX_EXTRA = 200
MAX_LABEL = 40
# Вложение судится целиком: больше 20 МБ Telegram ботам не отдаёт.
JUDGED_BYTES = 21 * 1024 * 1024
ARCHIVE_FILES, ARCHIVE_FILE_BYTES = 200, 65536
WAIT_PREFIX = "account-key-wait-"
# Живой вызов с повторами короче: старше этого ключ без вопроса — след оборванной проверки.
ORPHAN_AGE_S = 600
OFFER_TTL_S = 86400
FILLER_RE = re.compile(r"^(?:(?:вот|мой|новый|ключи?|аккаунт[а-я]*|от|для|токен[а-я]*|подписк[а-я]*"
                       r"|claude|oauth|token|key|\d+/\d+)(?:[-_\s:,.…]+|$))+", re.I)
NET_PAUSES_S = tuple(float(p) for p in os.environ.get("ACCOUNT_KEY_NET_PAUSES", "3 10").split())
# Ответ сервера о самом ключе; прочее без организации — сбой связи или сервера.
KEY_REFUSED_CODES = (400, 401, 403)

SAY_ARCHIVE = "В архиве ключ аккаунта. Не сохранил — удали сообщение и пришли ключ отдельным файлом."
SAY_BROKEN = "Это обрезанный ключ аккаунта. Не сохранил — скопируй его целиком и пришли ещё раз."
SAY_LOGIN = ("Это файл входа, а не ключ аккаунта: он живёт несколько часов. Не сохранил — удали сообщение. Нужен ключ "
             "из команды «claude setup-token».")
SAY_MIXED = ("В файле кроме ключа аккаунта есть другой текст. Не сохранил — удали сообщение и пришли ключ "
             "отдельным файлом.")
SAY_FOREIGN = "Ключи аккаунтов принимаю только от владельца. Не сохранил — удали сообщение с ключом."
SAY_NOT_STORED = "Ключ не сохранил: каталог секретов недоступен на запись ({why}). Пришли ещё раз позже."


def split_found(found: str) -> tuple[str, str]:
    """(ключ одной строкой, строки под ним, которые ключом уже не являются)."""
    key, *lines = found.split("\n")
    key = key.strip()
    for number, line in enumerate(lines):
        if len(key) >= FULL_KEY_LEN and len(line.strip()) <= MAX_NAME_LINE:
            return key, "\n" + "\n".join(lines[number:])
        key += line.strip()
    return key, ""


def keys_in(text: str) -> list[str]:
    return list(dict.fromkeys(split_found(found)[0] for found in KEY_RE.findall(text)))


def scrub_text(text: str) -> str:
    for pattern in (KEY_RE, LOGIN_RE):
        text = pattern.sub(lambda found: MARK + split_found(found.group())[1], text)
    return text


def scrub(node):
    """Ключ может стоять и в цитате, и в сообщении, на которое отвечают."""
    if isinstance(node, str):
        return scrub_text(node)
    if isinstance(node, list):
        return [scrub(item) for item in node]
    if isinstance(node, dict):
        return {name: scrub(value) for name, value in node.items()}
    return node


def beside_key(text: str) -> str:
    """Что в тексте, кроме ключей."""
    return " ".join(scrub_text(text).replace(MARK, " ").split())


def name_beside(text: str) -> str:
    return FILLER_RE.sub("", beside_key(text))


def nothing_to_do(text: str) -> bool:
    """Рядом с ключом не больше одного слова — имя аккаунта, а не поручение."""
    return len(name_beside(text).split()) <= 1


def label_from(raw: str) -> str:
    label = name_beside(raw)
    return "" if len(label) > MAX_LABEL or patterns.секреты_в_речи(label) else label


def refusal(text: str) -> str:
    """Почему найденное не годится в ключ аккаунта; пусто — годится."""
    if LOGIN_RE.search(text):
        return SAY_LOGIN
    return "" if all(len(key) >= MIN_KEY_LEN for key in keys_in(text)) else SAY_BROKEN


def decode(data: bytes) -> str:
    wide = data[:2] in (b"\xff\xfe", b"\xfe\xff")   # так сохраняет «Блокнот»
    return data.decode("utf-16" if wide else "utf-8-sig", "replace")


def secrets_dir() -> Path:
    return Path(config.конфиг()["SECRETS_DIR"])


def waiting_name(nonce: str) -> str:
    return WAIT_PREFIX + hashlib.sha256(nonce.encode()).hexdigest()[:16]


def hold(keys: list[str]) -> list[str]:
    nonces = []
    for key in keys:
        nonce = secrets.token_urlsafe(16)
        handle = os.open(secrets_dir() / waiting_name(nonce),
                         os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as fh:
            fh.write(key + "\n")
        nonces.append(nonce)
    return nonces


@contextlib.contextmanager
def decisions():
    """Подключение, «Нет», замена вопроса и уборка — по одному: замок на самом каталоге секретов."""
    handle = os.open(secrets_dir(), os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        os.close(handle)


def drop(nonce: str) -> None:
    (secrets_dir() / waiting_name(nonce)).unlink(missing_ok=True)


def taken(text: str, label: str, only: bool) -> dict:
    verdict = {"nonces": [], "label": label, "only": only}
    say = refusal(text)
    if say:
        return {**verdict, "say": say}
    try:
        return {**verdict, "nonces": hold(keys_in(text))}
    except OSError as err:
        return {**verdict, "say": SAY_NOT_STORED.format(why=err.strerror)}


def take(message: dict, refused: str = "") -> dict:
    """Ключи из слов сообщения. only — кроме ключа и имени аккаунта в нём ничего нет."""
    text = str(message.get("text") or message.get("caption") or "")
    if not KEY_RE.search(text) and not LOGIN_RE.search(text):
        return {"nonces": [], "label": "", "only": False}   # ключ стоял только в цитате
    only = "text" in message and nothing_to_do(text)
    if refused:
        return {"nonces": [], "label": "", "only": only, "say": refused}
    return taken(text, label_from(text), only)


def key_in_archive(data: bytes) -> bool:
    """Архив с ключом распаковала бы модель. Зашифрованный и битый судить нечем."""
    if not data.startswith(b"PK\x03\x04"):
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for member in archive.infolist()[:ARCHIVE_FILES]:
                with archive.open(member) as fh:
                    text = decode(fh.read(ARCHIVE_FILE_BYTES))
                if LOGIN_RE.search(text) or any(len(key) >= MIN_KEY_LEN for key in keys_in(text)):
                    return True
    except (zipfile.BadZipFile, zlib.error, RuntimeError, OSError, EOFError, ValueError):
        pass
    return False


def judge_file(data: bytes, message: dict, allowed: bool) -> dict | None:
    """Вложение с ключом, которому не место во входящих; None — обычный файл."""
    caption = str(message.get("caption") or "")
    verdict = {"nonces": [], "label": "", "only": nothing_to_do(caption)}
    if key_in_archive(data):
        return {**verdict, "say": SAY_ARCHIVE if allowed else SAY_FOREIGN}
    text = decode(data)
    keys = keys_in(text)
    login = LOGIN_RE.search(text)
    alone = len(beside_key(text)) <= MAX_EXTRA
    if not login and (not keys or not alone and all(len(key) < MIN_KEY_LEN for key in keys)):
        return None   # ключа нет либо документ лишь упоминает его форму
    if not allowed:
        return {**verdict, "say": SAY_FOREIGN}
    if not alone and not login:
        return {**verdict, "say": SAY_MIXED}
    file_name = str((message.get("document") or {}).get("file_name") or "")
    return taken(text, label_from(caption) or label_from(Path(file_name).stem), verdict["only"])


# ── проверка живым вызовом и кнопка ─────────────────────────────────────────
def live_access(key: str) -> dict:
    """Ответ живого вызова; нет связи или сбой на той стороне — ещё попытки."""
    spec = importlib.util.spec_from_file_location("check_login_expiry", DOOR.with_name("check-login-expiry.py"))
    watcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(watcher)
    access = watcher.доступ(key)
    for pause in NET_PAUSES_S:
        if access["орг"] or access["код"] in KEY_REFUSED_CODES:
            break
        time.sleep(pause)
        access = watcher.доступ(key)
    return access


def connected_as(key: str) -> str:
    """Подпись подключённого аккаунта с этим же ключом; пусто — такого нет."""
    for profile in accounts.профили():
        path, missing = accounts.файл_ключа(profile)
        if not missing and accounts.ключ(path) == key:
            return buttons.label_of(str(profile["имя"]))
    return ""


def key_of(nonce: str) -> str:
    path, missing = accounts.путь_ключа(waiting_name(nonce))
    return "" if missing else accounts.ключ(path)


def newest(log: Path, nonce: str) -> None:
    """Тот же ключ прислан ещё раз: действует новая кнопка. Зовётся после записи вопроса: два вопроса
    об одном ключе, пришедшие разом, видят друг друга, и открытым остаётся один."""
    with decisions():
        key, offers = key_of(nonce), buttons.open_key_offers(log)
        if not key or nonce not in [offer["nonce"] for offer in offers]:
            return   # этот вопрос уже решён или заменён
        for older in (str(offer["nonce"]) for offer in offers):
            if older != nonce and key_of(older) == key:
                buttons.answer_key_offer(log, older, "заменён")
                drop(older)


def offer_text(label: str, access: dict) -> str:
    lines = [f"Подключить аккаунт «{label}»?", f"Ключ принят, организация {access['орг'][:8]}."]
    if access["статус"] == "rejected":
        until = f" до {buttons.owner_hhmm(access['сброс'])}" if access["сброс"] else ""
        lines.append(f"Сейчас он в лимите{until}.")
    if access["код"] in (402, 403):
        lines.append("Но подписка сейчас отказывает в работе — проверь оплату.")
    same = [buttons.label_of(str(p["имя"])) for p in accounts.профили() if p.get("орг") == access["орг"]]
    if same:
        lines.append(f"Этот аккаунт уже подключён как «{same[0]}» с другим ключом; новый встанет рядом.")
    lines += ["Работа останется на прежнем аккаунте. Когда тот упрётся в лимит, смогу перейти на этот сам.",
              "«Нет» — ключ удалю. Сутки без ответа — тоже."]
    return "\n".join(lines)


def check(log: Path, nonce: str, label: str) -> dict:
    key = key_of(nonce)
    if not key:
        return {"text": "Ключ не нашёл — пришли ещё раз.", "wipe": False}
    known = connected_as(key)
    if known:
        drop(nonce)
        return {"text": f"Этот ключ уже подключён: аккаунт «{known}». Ничего не менял.", "wipe": True}
    access = live_access(key)
    if not access["орг"]:
        drop(nonce)
        if access["код"] in KEY_REFUSED_CODES:
            return {"text": "Ключ не работает: он обрезан, просрочен или отозван. Не сохранил — выпусти новый "
                            "командой «claude setup-token» и пришли.", "wipe": True}
        return {"text": "Проверить ключ не смог: нет связи с сервером Claude. Не сохранил — пришли ещё раз "
                        "через несколько минут.", "wipe": False}
    label = label or f"организация {access['орг'][:8]}"
    return {"text": offer_text(label, access), "wipe": True, "label": label, "org": access["орг"],
            "reply_markup": buttons.key_offer_markup(nonce)}


# ── «Да»: профиль заводит дверь ─────────────────────────────────────────────
def free_name(label: str, org: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")[:16].strip("-")
    if len(base) < 2 or base == buttons.LOGIN or re.search("[а-яё]", label.lower()):
        base = "acc-" + re.sub(r"[^a-z0-9]", "", org.lower())[:8]
    number, name = 1, base
    while accounts.профиль(name) or (secrets_dir() / f"account-key-{name}").exists():
        number += 1
        name = f"{base}-{number}"
    return name


def open_offer(log: Path, nonce: str) -> dict | None:
    return next((row for row in buttons.open_key_offers(log) if row.get("nonce") == nonce), None)


def connect(log: Path, nonce: str) -> dict:
    with decisions():
        offer = open_offer(log, nonce)
        if offer is None:
            return {"text": "", "done": False}   # второе нажатие: первое уже решило
        key, label = key_of(nonce), str(offer["подпись"])
        if not key:
            return {"text": "Ключ не нашёл — пришли ещё раз.", "done": False}
        known = connected_as(key)
        if known:   # тот же ключ подключён по другому вопросу
            drop(nonce)
            buttons.answer_key_offer(log, nonce, "уже подключён")
            return {"text": f"Этот ключ уже подключён: аккаунт «{known}».", "done": True}
        name = free_name(label, str(offer["орг"]))
        door = subprocess.run([sys.executable, str(DOOR), "--профиль-добавить", name, f"--подпись={label}",
                               "--ключ", f"account-key-{name}", "--ключ-из", waiting_name(nonce),
                               "--орг-владельца"], capture_output=True, text=True)
        if door.returncode != 0:
            why = (door.stderr.strip().splitlines() or ["дверь не ответила"])[-1].removeprefix("ОТКАЗ: ")
            return {"text": f"Аккаунт «{label}» не подключён: {why}. Ключ цел, кнопка работает — нажми позже.",
                    "done": False}
        buttons.answer_key_offer(log, nonce, "да", name)
        drop(nonce)
    return {"text": f"Аккаунт «{label}» подключён. Работаю на прежнем; перейти — слово «аккаунт».", "done": True}


def decline(log: Path, nonce: str) -> dict:
    """«Нет» ждёт идущее «Да»: сказать «удалён» о подключённом ключе нельзя."""
    with decisions():
        offer = open_offer(log, nonce)
        if offer is None:
            return {"text": "«Нет» опоздало: вопрос уже решён прежним нажатием.", "done": False}
        drop(nonce)
        buttons.answer_key_offer(log, nonce, "нет")
    return {"text": f"Аккаунт «{offer['подпись']}» не подключаю, ключ удалён.", "done": True}


def sweep(log: Path) -> dict:
    """Ключ не лежит дольше вопроса о нём: ни после обрыва проверки, ни без ответа."""
    say, asked, now = [], set(), time.time()
    with decisions():
        for offer in buttons.open_key_offers(log):
            nonce = str(offer["nonce"])
            if now - dt.datetime.fromisoformat(str(offer["ts"])).timestamp() < OFFER_TTL_S:
                asked.add(waiting_name(nonce))
                continue
            drop(nonce)
            buttons.answer_key_offer(log, nonce, "истёк")
            say.append(f"Вопрос об аккаунте «{offer['подпись']}» закрыт: сутки без ответа, ключ удалён. "
                       "Нужен — пришли ещё раз.")
        for path in secrets_dir().glob(WAIT_PREFIX + "*"):
            if path.name not in asked and now - path.lstat().st_mtime > ORPHAN_AGE_S:
                path.unlink(missing_ok=True)
                say.append("Присланный ключ аккаунта проверить не успел — удалил. Пришли ещё раз.")
    return {"say": say}


def main(argv: list[str]) -> int:
    command, rest = (argv[1] if len(argv) > 1 else ""), argv[2:]
    if command == "scrub":
        raw = sys.stdin.read()
        answer = scrub(json.loads(raw))
        if answer == json.loads(raw):
            print(raw)   # диспетчер узнаёт «ключа нет» по нетронутой строке
            return 0
    elif command == "take":
        answer = take(json.load(sys.stdin))
    elif command == "refuse" and len(rest) == 1:
        answer = take(json.load(sys.stdin), rest[0])
    elif command == "check" and len(rest) == 3:
        answer = check(Path(rest[0]), rest[1], rest[2])
    elif command == "connect" and len(rest) == 2:
        answer = connect(Path(rest[0]), rest[1])
    elif command == "decline" and len(rest) == 2:
        answer = decline(Path(rest[0]), rest[1])
    elif command == "newest" and len(rest) == 2:
        newest(Path(rest[0]), rest[1])
        answer = {}
    elif command == "sweep" and len(rest) == 1:
        answer = sweep(Path(rest[0]))
    elif command == "drop" and len(rest) == 1:
        drop(rest[0])
        answer = {}
    else:
        print("account_key_intake: scrub | take | refuse <words> | check <log> <nonce> <label> | "
              "connect|decline|newest <log> <nonce> | drop <nonce> | sweep <log>",
              file=sys.stderr)
        return 2
    print(json.dumps(answer, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
