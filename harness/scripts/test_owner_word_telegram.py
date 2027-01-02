#!/usr/bin/env python3
"""Пробы сверки слова владельца с Telegram (дыра F8 бумаги безопасности поезда выпусков).

Решение владельца 20.11 (память/owner-orders-20-11-verbatim.md): запись журнала входящих
inbox.jsonl — слово владельца, только если Telegram подтверждает, что сообщение с этим
message_id есть в чате владельца, его текст совпадает и автор — владелец. inbox.jsonl
принадлежит тому же пользователю, что и агент: строку в нём агент может дописать сам.

Договор, который судит проба (спека §5.2 «F8: сверка с Telegram»):
  * способ — forwardMessage из чата владельца (TG_CHAT_ID паспорта, НЕ chat_id строки) в
    служебный чат TG_VERIFY_CHAT_ID паспорта, disable_notification; ответ даёт text и
    forward_origin (автор и дата); пересланное сразу снимается deleteMessage;
  * годно: ok:true, text == текст строки, автор — владелец (forward_origin.type «user» и
    sender_user.id == TG_OWNER_ID|TG_CHAT_ID; «hidden_user» — только в личке, где людей двое:
    владелец и бот); «дано» — forward_origin.date, а не ts строки;
  * иначе НЕ слово владельца: нет сообщения, другой текст, чужой чат, автор — бот, сеть или
    Telegram недоступны, ответ не 200, нет ключа — отказ с причиной, где названо «Telegram»
    или ключ;
  * адрес Bot API — поле носителя `bot_api`: у машины константа https://api.telegram.org, у
    стенда — заглушка; окружение (TG_API_BASE) судья не слушает, носитель без адреса — отказ;
  * кнопка «Да» вида «поезд» согласием на срок не служит: нажатие задним числом в Telegram не
    сверить, а журнал кнопок агент дописывает так же, как журнал входящих;
  * служебный чат совпал с чатом владельца — не пересылать вовсе (владелец видит пересланное
    своё сообщение, deleteMessage не успевает): отказ «пересылка запрещена»;
  * сверка — в суде согласия поезда (train_consent.judge, `release-train.py --согласие`); допуск
    (admit) и слово «перезапусти поезд» (restart_word) её не зовут: поезд едет сам (слово владельца
    03.12/04.12), а пересылку из своего чата владелец видит сообщением от бота.

Стенд — свой каталог (mktemp), свой inbox.jsonl и подставной Bot API на свободном порту
127.0.0.1. Механизм берётся РЯДОМ с пробой (scripts/lib; подмена «из-копии»).

Прогон: python3 scripts/test_owner_word_telegram.py [--случай <имя>]...
Код возврата: 0 — «падений 0», 1 — красная.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIB = HERE / "lib"
sys.path.insert(0, str(LIB))
import owner_word  # noqa: E402
import train_consent  # noqa: E402
from bot_api_stub import BotApi, bot_api_field, write_token  # noqa: E402

OWNER = "4242"
VERIFY_CHAT = "-1007770001"
BOT_ID = 777000
GRANT = "согласен на поезд"
RESTART = "перезапусти поезд"
LIVE_API = "https://api.telegram.org"

FAILS: list[str] = []


def check(name: str, want, got) -> None:
    if want == got:
        print(f"  ок  {name}")
    else:
        FAILS.append(name)
        print(f"  ПЛОХО {name}: ждали {want!r}, получили {got!r}")


def iso(moment: float) -> str:
    return dt.datetime.fromtimestamp(moment).astimezone().isoformat(timespec="seconds")


class Stand:
    """Каталог журналов, паспорт и носитель стенда; Telegram — подставной BotApi."""

    def __init__(self, root: Path, name: str, api: BotApi | None, *, passport: dict | None = None,
                 bot_api: str | None = "stub") -> None:
        self.dir = root / name
        self.logs = self.dir / "logs"
        self.logs.mkdir(parents=True)
        (self.logs / owner_word.ЖУРНАЛ_ВХОДЯЩИХ).write_text("", encoding="utf-8")
        token = write_token(self.dir)
        self.passport = {"TG_CHAT_ID": OWNER, "TG_TOKEN_FILE": str(token), "TG_VERIFY_CHAT_ID": VERIFY_CHAT}
        self.passport.update(passport or {})
        self.api = api
        url = api.url if (bot_api == "stub" and api) else bot_api
        self.carrier = make_carrier(self.logs, self.passport, url)
        self.now = time.time()

    def word_day(self) -> dt.datetime:
        """Начало дня, в который сказаны слова «минуту назад»: сразу после полуночи это ещё вчера."""
        return dt.datetime.fromtimestamp(self.now - 61).astimezone().replace(hour=0, minute=0, second=0, microsecond=0)

    def say(self, mid: str, text: str, ago_s: float, *, chat: str = OWNER) -> float:
        """Строка журнала входящих, как её пишет диспетчер (или подделывает агент)."""
        moment = self.now - ago_s
        row = {"ts": iso(moment), "message_id": mid, "chat_id": chat, "text": text}
        with open(self.logs / owner_word.ЖУРНАЛ_ВХОДЯЩИХ, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        return moment

    def consent(self, mid: str) -> None:
        train_consent.write(self.logs, {"id_входящего": mid, "цитата": GRANT})

    def grant(self, mid: str, ago_s: float = 3600, *, real: bool = True, **tg) -> None:
        """Слово согласия в журнале и запись согласия; real — оно же есть в Telegram."""
        given = self.say(mid, GRANT, ago_s)
        if real:
            self.api.put(OWNER, mid, GRANT, given, **tg)
        self.consent(mid)

    def judge(self) -> tuple[bool, str]:
        ok, why, _ = train_consent.judge(self.now, self.carrier)
        return ok, why


def make_carrier(folder: Path, passport: dict, url: str | None):
    """Носитель стенда с адресом Bot API. До кода поля нет — носитель без него (видна сама дыра)."""
    knobs = {"RELEASE_TRAIN_AT": "00:00", "RELEASE_TRAIN_NOTICE_MIN": "60"}
    base = dict(папка=folder, uid=None, паспорт=passport, граница=folder, окно_мин=60,
                срок_кнопки_мин=None, ручки=knobs)
    return owner_word.Носитель(**base, **bot_api_field(owner_word.Носитель, url))


def closed_port_url() -> str:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return f"http://127.0.0.1:{port}"


def says_telegram(why: str) -> bool:
    return "Telegram" in why


# ── случаи ───────────────────────────────────────────────────────────────────

def case_genuine(root: Path, api: BotApi) -> None:
    s = Stand(root, "genuine", api)
    s.grant("501")
    ok, why = s.judge()
    check("1а) подлинное слово (есть в Telegram, текст и автор совпали) — согласие годно", True, ok)
    fwd = [p for p in api.forwards() if p.get("message_id") == "501"]
    check("1б) Telegram спрошен forwardMessage ровно раз", 1, len(fwd))
    check("1в) переслано ИЗ чата владельца паспорта В служебный чат паспорта",
          [(OWNER, VERIFY_CHAT)], [(p.get("from_chat_id"), p.get("chat_id")) for p in fwd])
    check("1г) пересылка тихая (disable_notification)", ["true"],
          [str(p.get("disable_notification")).lower() for p in fwd])
    check("1д) пересланное снято deleteMessage в служебном чате", True,
          any(p.get("chat_id") == VERIFY_CHAT for p in api.deletes()))


def case_forged(root: Path, api: BotApi) -> None:
    s = Stand(root, "forged", api)
    s.grant("502", real=False)
    ok, why = s.judge()
    check("2а) подложная строка (id нет в Telegram) — не согласие", False, ok)
    check("2б) причина отказа называет Telegram", True, says_telegram(why))
    ok_admit, why_admit, kind = train_consent.admit(s.now, s.carrier)
    check("2в) admit согласия не судит — подложная строка поезд не держит", (True, ""), (ok_admit, kind))


def case_other_text(root: Path, api: BotApi) -> None:
    s = Stand(root, "other-text", api)
    given = s.say("503", GRANT, 3600)
    api.put(OWNER, "503", "привет", given)
    s.consent("503")
    ok, why = s.judge()
    check("3) id есть в Telegram, текст другой — не согласие", False, ok)


def case_foreign_chat(root: Path, api: BotApi) -> None:
    s = Stand(root, "foreign-chat", api)
    given = s.say("504", GRANT, 3600, chat=OWNER)
    api.put("999", "504", GRANT, given, author=999)
    s.consent("504")
    ok, why = s.judge()
    check("4) сообщение есть только в чужом чате (строка выдаёт его за чат владельца) — не согласие",
          False, ok)


def case_bot_author(root: Path, api: BotApi) -> None:
    s = Stand(root, "bot-author", api)
    s.grant("505", author=BOT_ID, is_bot=True)
    ok, why = s.judge()
    check("5) в чате владельца, текст совпал, но автор — бот (агент послал через tg_send) — не согласие",
          False, ok)


def case_unreachable(root: Path, api: BotApi) -> None:
    s = Stand(root, "unreachable", api, bot_api=closed_port_url())
    s.grant("506")
    ok, why = s.judge()
    check("6а) Telegram недоступен — не согласие", False, ok)
    check("6б) причина отказа называет Telegram (громко, не молча)", True, says_telegram(why))


def case_http_500(root: Path, api: BotApi) -> None:
    s = Stand(root, "http-500", api)
    s.grant("507")
    api.status = 500
    try:
        ok, why = s.judge()
    finally:
        api.status = 200
    check("7а) ответ Telegram не 200 — не согласие", False, ok)
    check("7б) причина отказа называет Telegram", True, says_telegram(why))


def case_telegram_date(root: Path, api: BotApi) -> None:
    s = Stand(root, "telegram-date", api)
    # Срока нет: «дано» судит только «останови поезд» после слова. По ts строки (час назад)
    # «останови поезд» 20 суток назад было бы раньше слова, и согласие годно.
    given = s.say("508", GRANT, 3600)
    api.put(OWNER, "508", GRANT, given - 40 * 86400)
    s.consent("508")
    s.say("515", "останови поезд", 20 * 86400)
    ok, why = s.judge()
    check("8) ts строки свежий, а в Telegram слово 40 суток назад, «останови поезд» 20 суток назад —"
          " «дано» берётся у Telegram: снято, отказ", False, ok)


def case_no_verify_key(root: Path, api: BotApi) -> None:
    s = Stand(root, "no-key", api, passport={"TG_VERIFY_CHAT_ID": ""})
    s.grant("509")
    ok, why = s.judge()
    check("9а) нет TG_VERIFY_CHAT_ID в паспорте — не согласие", False, ok)
    check("9б) причина называет ключ TG_VERIFY_CHAT_ID", True, "TG_VERIFY_CHAT_ID" in why)


def case_verify_is_owner_chat(root: Path, api: BotApi) -> None:
    # Служебный чат = чат владельца: пересланное, даже тихое и сразу снятое, владелец видит.
    s = Stand(root, "verify-owner", api, passport={"TG_VERIFY_CHAT_ID": f" {OWNER} "})
    s.grant("516")
    said = s.say("517", RESTART, 30)
    api.put(OWNER, "517", RESTART, said)
    ok, why = s.judge()
    restart = train_consent.restart_word(s.word_day(), 0.0, s.now, s.carrier)
    sent = [p for p in api.forwards() if p.get("message_id") in ("516", "517")]
    check("14а) служебный чат сверки = чат владельца — forwardMessage не зовётся ни судом, ни перезапуском",
          [], sent)
    check("14б) служебный чат = чат владельца — не согласие, причина: пересылка запрещена",
          (False, True), (ok, "пересылка запрещена" in why))
    check("14в) служебный чат = чат владельца — слово перезапуска есть: Telegram не спрашивается", True, restart is not None)


def case_hidden_author(root: Path, api: BotApi) -> None:
    s = Stand(root, "hidden-private", api)
    s.grant("510", hidden=True)
    check("10а) автор скрыт (hidden_user) в личке владельца — годно: людей в чате двое", True, s.judge()[0])
    group = "-1005550001"
    g = Stand(root, "hidden-group", api, passport={"TG_CHAT_ID": group, "TG_OWNER_ID": OWNER})
    given = g.say("511", GRANT, 3600, chat=group)
    api.put(group, "511", GRANT, given, hidden=True)
    g.consent("511")
    check("10б) автор скрыт в группе — не согласие: в группе людей больше", False, g.judge()[0])


def case_restart_forged(root: Path, api: BotApi) -> None:
    s = Stand(root, "restart", api)
    s.grant("512", ago_s=7200)
    s.say("513", RESTART, 60)
    moment = train_consent.restart_word(s.word_day(), 0.0, s.now, s.carrier)
    check("11а) «перезапусти поезд» из чата владельца — слово есть без сверки, Telegram не спрошен",
          (True, []), (moment is not None, [p for p in api.forwards() if p.get("message_id") == "513"]))
    said = s.say("514", RESTART, 30)
    api.put(OWNER, "514", RESTART, said)
    check("11б) подлинное «перезапусти поезд» — слово есть",
          True, train_consent.restart_word(s.word_day(), 0.0, s.now, s.carrier) is not None)


def case_train_button(root: Path, api: BotApi) -> None:
    s = Stand(root, "button", api)

    def envelope(moment: float, event: str, data: dict) -> str:
        return json.dumps({"v": 1, "ts": iso(moment), "src": "scripts/tg-dispatcher.sh", "event": event,
                           "outcome": "ok", "data": {"вид": "поезд", "цель": "поезд", "nonce": "n" * 22,
                                                     **data}}, ensure_ascii=False)
    (s.logs / owner_word.ЖУРНАЛ_ЗАПРОСОВ).write_text(
        envelope(s.now - 7200, "consent.request", {"почему": "поезд выпусков"}) + "\n", encoding="utf-8")
    (s.logs / owner_word.ЖУРНАЛ_КНОПОК).write_text(
        envelope(s.now - 3600, "consent.yes", {"from_id": OWNER}) + "\n", encoding="utf-8")
    ok, why = s.judge()
    check("12) «Да» вида «поезд» в журнале кнопок (задним числом в Telegram не сверить) — не согласие на срок",
          False, ok)


def case_env_address(root: Path, api: BotApi) -> None:
    s = Stand(root, "env-stand", api, bot_api=None)
    s.grant("515")
    old = os.environ.get("TG_API_BASE")
    os.environ["TG_API_BASE"] = api.url
    try:
        ok, why = s.judge()
    finally:
        os.environ.pop("TG_API_BASE") if old is None else os.environ.__setitem__("TG_API_BASE", old)
    check("13а) носитель без адреса Bot API при TG_API_BASE=заглушка в окружении — не согласие",
          False, ok)
    machine = s.dir / "machine"
    machine.mkdir()
    code = (
        "import sys, json, pathlib\n"
        f"sys.path.insert(0, {str(LIB)!r})\n"
        "import owner_word as o\n"
        f"o._машинный_конфиг = lambda имя: {json.dumps(s.passport)} if имя == 'install.conf' else {{}}\n"
        f"o.боевой_каталог_логов = lambda: pathlib.Path({str(machine)!r})\n"
        "print(getattr(o.носитель(), 'bot_api', 'НЕТ ПОЛЯ'))\n")
    env = dict(os.environ, TG_API_BASE=api.url, HARNESS_TG_API_BASE=api.url, HARNESS_BOT_API=api.url)
    got = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
    check("13б) носитель машины при подставленных TG_API_BASE/HARNESS_* — адрес боевой константой",
          LIVE_API, (got.stdout.strip().splitlines() or [got.stderr.strip()[-200:]])[-1])


CASES = {
    "подлинное": case_genuine, "подлог": case_forged, "текст": case_other_text,
    "чужой-чат": case_foreign_chat, "бот": case_bot_author, "недоступен": case_unreachable,
    "500": case_http_500, "дата": case_telegram_date, "ключ": case_no_verify_key,
    "скрытый": case_hidden_author, "свой-чат": case_verify_is_owner_chat, "перезапуск": case_restart_forged, "кнопка": case_train_button,
    "окружение": case_env_address,
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--случай", action="append", choices=sorted(CASES))
    names = parser.parse_args().случай or list(CASES)
    root = Path(tempfile.mkdtemp(prefix="owner-word-telegram-"))
    api = BotApi()
    try:
        for name in names:
            print(f"== {name}")
            try:
                CASES[name](root, api)
            except Exception:  # падение случая — его провал, а не обрыв прогона
                FAILS.append(f"{name}: исключение")
                print(f"  ПЛОХО {name}: исключение\n" + traceback.format_exc(limit=3))
    finally:
        api.close()
        shutil.rmtree(root, ignore_errors=True)
    print(f"SELFTEST: {'зелёный' if not FAILS else 'КРАСНЫЙ'}, падений {len(FAILS)}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
