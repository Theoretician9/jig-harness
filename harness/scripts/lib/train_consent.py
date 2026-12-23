#!/usr/bin/env -S python3 -I
"""Согласие владельца на поезд выпусков (спека поезда выпусков §5.1–§5.2) и допуск поезда.

Допуск (admit) согласия не спрашивает: владелец 03.12–04.12 — «А зачем мне подтверждать поезд? Это
же противоречит цели», поезд едет сам, стоп — только «Стоп» (память/owner-orders-03-12-verbatim.md).
Суд согласия (judge) остался для `release-train.py --согласие`. Судья верит записи
$LOG_DIR/release-train-consent.json лишь настолько, насколько её подтверждает журнал входящих:
id входящего, цитата и момент «дано» берутся из inbox.jsonl (слово владельца с message_id,
который ставит телеграм), а не из самого файла. Записи нет — судится последнее слово согласия
журнала входящих; нет ни одного — согласия нет. Писатель —
только код канала: диспетчер зовёт `inbox` на каждое входящее владельца. Из сессии зов
write/withdraw отменяет сторож (guard_bash.запуск_писателя_согласия_поезда).

Судить свободно (judge, stopped, restart_word, admit): ими пользуются release-train.py и
замок 2 поезда в deploy_guard.py — одна функция на оба места.

CLI (только для диспетчера):
  train_consent.py inbox <log_dir> <message_id>   слово «согласен на поезд…» → запись;
                                                  «останови поезд» → запись снята, владельцу
                                                  «поезд остановлен» (допуск судит его, как «Стоп»);
                                                  «перезапусти поезд» → владельцу «принято»
  train_consent.py write <log_dir> --id … --цитата …
  train_consent.py withdraw <log_dir>
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402
import owner_word  # noqa: E402
import train_journal  # noqa: E402

CONSENT = "release-train-consent.json"
AT_FORMAT = re.compile(r"(\d{1,2}):(\d{2})")
STOP_WORD = re.compile(r"^\s*стоп\b", re.IGNORECASE)
WITHDRAW_WORD = re.compile(r"останови\s+поезд", re.IGNORECASE)
# Согласие — вся фраза и ничего кроме неё: вопрос, оговорка и отрицание согласием не станут.
GRANT_PHRASE = re.compile(r"согласен на поезд(?: выпусков)?[.!]?", re.IGNORECASE)
RESTART_PHRASE = re.compile(r"перезапусти\s+поезд[.!]?", re.IGNORECASE)
STOP_REASON = "стоп владельца"
# Виды отказа admit: NO_CONSENT — поезд выключен или ручка негодна, решает кнопка на срез; «правило
# дня» — слово владельца («Стоп»), кнопка его не отменяет. Имя NO_CONSENT держат вызывающие.
NO_CONSENT = "нет согласия"
DAY_RULE = "правило дня"


def is_grant(text: str) -> bool:
    """Слово владельца — сама фраза согласия на поезд."""
    return GRANT_PHRASE.fullmatch(text.strip()) is not None


def is_restart(text: str) -> bool:
    """Одна строка слова владельца — сама фраза «перезапусти поезд».

    Строка, а не всё сообщение: приказ бывает с продолжением на других строках («Перезапусти
    поезд\\nИ в следующий раз не спрашивай»). Вопрос и оговорка в той же строке — не перезапуск."""
    return any(RESTART_PHRASE.fullmatch(line.strip()) for line in text.splitlines())


class Unreadable(Exception):
    """Запись согласия есть, но разобрать её нельзя."""


def read(folder: Path) -> dict | None:
    """Запись согласия; нет файла — None, битый — Unreadable."""
    try:
        text = (folder / CONSENT).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as err:
        raise Unreadable(str(err)) from err
    try:
        record = json.loads(text)
    except ValueError as err:
        raise Unreadable(str(err)) from err
    if not isinstance(record, dict):
        raise Unreadable("запись не объект")
    return record


def _last_grant(words: list[dict], at: float) -> dict | None:
    """Запись из последнего слова согласия, сказанного не позже at; None — слова не было.

    Запись пропала (снята, не записана), а слово в журнале есть — согласие дано; снято ли оно
    после, судит _withdrawn."""
    word = next((w for w in reversed(words) if w["когда"] <= at and is_grant(w["текст"])), None)
    return None if word is None else {"id_входящего": word["message_id"], "цитата": word["текст"].strip()}


def _withdrawn(words: list[dict], given: float, at: float) -> bool:
    return any(WITHDRAW_WORD.search(w["текст"]) and given < w["когда"] <= at for w in words)


def _from_owner_chat(holder, message_id: str) -> bool:
    """Входящее из чата владельца. Строки без chat_id пишет не диспетчер (у него поле есть всегда);
    их авторство держит message_id."""
    chat = str((_inbox_row(holder.папка, message_id) or {}).get("chat_id") or "").strip()
    return not chat or chat == str(holder.паспорт.get("TG_CHAT_ID") or "").strip()


def _judge_record(at: float, holder) -> tuple[bool, str, dict]:
    """Суд записи согласия (или последнего слова согласия) по журналу входящих."""
    try:
        record = read(holder.папка)
        words = owner_word.слова_владельца_с(0, holder)
    except Unreadable as err:
        return False, f"согласие не прочитано: {err}", {}
    record = record if record is not None else _last_grant(words, at)
    if record is None:
        return False, "нет согласия", {}
    source = next((w for w in words if w["message_id"] == str(record.get("id_входящего"))), None)
    if source is None:
        return False, "id входящего нет в журнале входящих", record
    if not is_grant(source["текст"]):
        return False, "входящее — не фраза согласия на поезд", record
    quote = str(record.get("цитата") or "")
    if quote != source["текст"].strip():
        return False, "цитата не совпадает с текстом входящего", record
    if not _from_owner_chat(holder, str(record.get("id_входящего"))):
        return False, "входящее не из чата владельца", record
    genuine, why, said = owner_word.telegram_confirms(source, holder)
    if not genuine or said is None:
        return False, why, record
    given = said
    if _withdrawn(words, given, at):
        return False, "согласие снято словом владельца", record
    when = dt.datetime.fromtimestamp(given).astimezone().isoformat(timespec="seconds")
    return True, f"согласие: есть, дано {when}, цитата «{quote}»", {**record, "дано": given}


def judge(at: float, carrier=None, project: Path | str | None = None) -> tuple[bool, str, dict]:
    """(годно, причина или «согласие: есть…», запись + «дано»). at — секунды эпохи.

    Запись судится по журналу входящих и Telegram. Кнопка «Да» согласием не служит: нажатие
    задним числом в Telegram не сверить, а журнал кнопок дописывается, как входящие. project
    оставлен для вызывающих (release-train.py, deploy_guard.py): суд от проекта не зависит."""
    try:
        return _judge_record(at, owner_word._взять(carrier))
    except owner_word.НетНосителя as err:
        return False, f"нет в журнале входящих: журнал не прочитан ({err})", {}


def stopped(since: float, at: float, carrier=None) -> dict | None:
    """«Стоп» владельца (первое слово) или «останови поезд» не раньше since и не позже at; None — не было.

    «Останови поезд» прежде снимало согласие; допуск согласия не спрашивает, и без этой ветки
    слово владельца остановить поезд молча ничего бы не делало."""
    for word in owner_word.слова_владельца_с(since, carrier):
        text = word["текст"]
        if (STOP_WORD.search(text) or WITHDRAW_WORD.search(text)) and since <= word["когда"] <= at:
            return word
    return None


def restart_word(day_start: dt.datetime, last_day: float, at: float, holder) -> float | None:
    """Момент годного слова «перезапусти поезд» или None.

    Годно: вся фраза, чат владельца, сказано сегодня и позже прибытия прошлого поезда (конец его
    хода, last_day) — любой ход гасит слово, и cron не гонит ворота на одном слове каждые пять минут.
    Слово судится, как «Стоп» (stopped): по строке журнала с message_id. Сверка с Telegram —
    forwardMessage из чата владельца, а пересланное владелец видит своим сообщением от бота."""
    since = max(day_start.timestamp(), last_day)
    found = [w["когда"] for w in owner_word.слова_владельца_с(since, holder)
             if since < w["когда"] <= at and is_restart(w["текст"]) and _from_owner_chat(holder, w["message_id"])]
    return found[-1] if found else None


def arrival_moment(at: float, holder) -> tuple[dt.datetime, float]:
    """(начало дня, прибытие прошлого поезда) на момент at; поезда не было — начало дня."""
    day_start = dt.datetime.fromtimestamp(at).astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    came = train_journal.arrival(holder.папка / train_journal.JOURNAL)
    return day_start, came.timestamp() if came else day_start.timestamp()


@dataclasses.dataclass(frozen=True)
class Admission:
    """Суд допуска: вердикт, начало окна «Стопа» (since) и момент годного «перезапусти поезд».

    since — от прибытия прошлого поезда, а после слова «перезапусти поезд» — от слова: оно снимает
    только более ранний «Стоп». Ход пишет since в train.cut, замок 2 пересчитывает «Стоп» от него."""
    ok: bool
    why: str
    kind: str
    since: float
    restart: float | None


def _switch_refusal(holder) -> str | None:
    """Выключатель — ручка носителя RELEASE_TRAIN_AT (пусто — поезд выключен), не окружение процесса."""
    knob = str(holder.ручки.get("RELEASE_TRAIN_AT") or "").strip()
    if not knob:
        return "поезд выключен (RELEASE_TRAIN_AT пуст)"
    return None if AT_FORMAT.fullmatch(knob) else f"RELEASE_TRAIN_AT=«{knob}» — нужно «ЧЧ:ММ»"


def _verdict(holder, since: float, at: float) -> tuple[bool, str, str]:
    """(пускать ли, причина, вид отказа): выключатель, затем «Стоп» в окне since…at.

    Поезд ходит по заполнению, не по расписанию. Отказ «Стопом» — сам ход поезда: его запись
    сдвигает прибытие, «Стоп» отменяет один выход."""
    if (why := _switch_refusal(holder)) is not None:
        return False, why, NO_CONSENT
    if stopped(since, at, holder):
        return False, STOP_REASON, DAY_RULE
    return True, "поезд едет сам: «Стопа» нет", ""


def _unreadable(holder, err: Exception) -> tuple[bool, str, str]:
    switch = _switch_refusal(holder) if holder is not None else None
    return False, switch or f"нет в журнале входящих: журнал не прочитан ({err})", NO_CONSENT


def admission(at: float, carrier=None) -> Admission:
    """Полный суд допуска на момент at — один за ход: окно «Стопа», слово перезапуска, вердикт.

    Согласия допуск не спрашивает: поезд едет сам (слово владельца 03.12–04.12), а прежний суд
    согласия сверял слово пересылкой в Telegram и с запретом пересылки в чат владельца останавливал
    поезд. Журнал не прочитан — отказ, а не «слова нет»."""
    holder = None
    try:
        holder = owner_word._взять(carrier)
        day_start, came = arrival_moment(at, holder)
        restart = restart_word(day_start, came, at, holder)
        since = max(came, restart or 0.0)
        return Admission(*_verdict(holder, since, at), since, restart)
    except owner_word.НетНосителя as err:
        return Admission(*_unreadable(holder, err), 0.0, None)


def recount(since: float, at: float, carrier=None) -> tuple[bool, str, str]:
    """Допуск на момент at по окну since из записи хода: заново судит выключатель и «Стоп», но не
    прибытие и не перезапуск — их судил ход. Кто since не знает, зовёт admission."""
    holder = None
    try:
        holder = owner_word._взять(carrier)
        return _verdict(holder, since, at)
    except owner_word.НетНосителя as err:
        return _unreadable(holder, err)


def admit(at: float, carrier=None, project: Path | str | None = None) -> tuple[bool, str, str]:
    """(пускать ли публикацию поезда сейчас, причина, вид отказа NO_CONSENT | DAY_RULE | «»).

    project оставлен вызывающим: допуск от проекта не зависит."""
    done = admission(at, carrier)
    return done.ok, done.why, done.kind


def write(folder: Path, record: dict) -> None:
    """Запись согласия: целиком, через временный файл рядом (читатель не видит полузаписи)."""
    folder.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=CONSENT + ".", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"v": 1, "источник": "inbox", **record}, fh, ensure_ascii=False)
            fh.write("\n")
        os.chmod(tmp, 0o640)
        os.replace(tmp, folder / CONSENT)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def withdraw(folder: Path) -> bool:
    """Снять запись (слово «останови поезд»). True — запись была."""
    try:
        (folder / CONSENT).unlink()
    except FileNotFoundError:
        return False
    return True


def _inbox_row(folder: Path, message_id: str) -> dict | None:
    try:
        lines = (folder / owner_word.ЖУРНАЛ_ВХОДЯЩИХ).read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    found = None
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and str(row.get("message_id")) == message_id:
            found = row
    return found


def _tell_owner(text: str, project: Path | str | None) -> None:
    """Итог слова владельца — ему в канал: он не видит терминала и иначе не знает, принято ли слово."""
    root = Path(project) if project else Path(config.конфиг().get("PROJECT_DIR") or ".")
    subprocess.run(["bash", str(root / "scripts" / "tg_send.sh"), f"Поезд выпусков: {text}", "--вид", "ответ"],
                   env={**os.environ, "HARNESS_SENDER": "scripts/lib/train_consent.py"}, check=False)


def _acknowledge_restart(folder: Path, message_id: str, project: Path | str | None) -> str:
    """Слово «перезапусти поезд» из чата владельца: владельцу — принято.

    Согласия не судит, как и допуск: суд сверял бы слово пересылкой в Telegram. Записи слово не
    меняет: ход и замок 2 читают его из журнала входящих сами. Журнал судится по каталогу
    диспетчера, а не по носителю машины: писатель зовётся с готовым каталогом."""
    holder = owner_word.Носитель(папка=folder, uid=None, паспорт=config.конфиг(), граница=folder,
                                 окно_мин=60, срок_кнопки_мин=None, bot_api=owner_word.LIVE_BOT_API)
    if not _from_owner_chat(holder, message_id):
        return ""
    _tell_owner("принято, поезд пойдёт в ближайший ход", project)
    return "перезапуск принят"


def on_inbox(folder: Path, message_id: str, project: Path | str | None = None) -> str:
    """Что сделало входящее: «снято», «перезапуск принят», «записано» или «» (не про поезд)."""
    row = _inbox_row(folder, message_id)
    if row is None:
        return ""
    text = str(row.get("text") or row.get("текст") or "")
    if WITHDRAW_WORD.search(text):
        withdraw(folder)
        _tell_owner("поезд остановлен", project)
        return "снято"
    given = owner_word._время(row.get("ts"))
    if given is None:
        return ""
    if is_restart(text):
        return _acknowledge_restart(folder, message_id, project)
    if not is_grant(text):
        return ""
    write(folder, {"id_входящего": message_id, "цитата": text.strip()})
    _tell_owner("согласие записано, поезд едет сам; остановить — «останови поезд»", project)
    return "записано"


def main(argv: list[str]) -> int:
    if len(argv) < 3 or argv[1] not in ("inbox", "write", "withdraw"):
        print(__doc__)
        return 2
    command, folder = argv[1], Path(argv[2])
    if command == "inbox":
        print(on_inbox(folder, argv[3]))
    elif command == "withdraw":
        print("снято" if withdraw(folder) else "записи не было")
    else:
        opts = dict(zip(argv[3::2], argv[4::2]))
        write(folder, {"id_входящего": opts["--id"], "цитата": opts["--цитата"]})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
