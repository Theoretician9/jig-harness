#!/usr/bin/env -S python3 -I
"""Согласие владельца на поезд выпусков (спека поезда выпусков §5.1–§5.2).

Судья верит записи $LOG_DIR/release-train-consent.json лишь настолько, насколько её
подтверждает журнал входящих: id входящего, цитата и момент «дано» берутся из inbox.jsonl
(слово владельца с message_id, который ставит телеграм), а не из самого файла. Писатель —
только код канала: диспетчер зовёт `inbox` на каждое входящее владельца. Из сессии зов
write/withdraw отменяет сторож (guard_bash.запуск_писателя_согласия_поезда).

Судить свободно (judge, stopped, restart_word, admit): ими пользуются release-train.py и
замок 2 поезда в deploy_guard.py — одна функция на оба места.

CLI (только для диспетчера):
  train_consent.py inbox <log_dir> <message_id>   слово «согласен на поезд…» → запись;
                                                  «останови поезд» → запись снята;
                                                  «перезапусти поезд» → владельцу «принято»
  train_consent.py write <log_dir> --id … --цитата … --до <ISO>
  train_consent.py withdraw <log_dir>
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402
import owner_word  # noqa: E402
import train_journal  # noqa: E402

CONSENT = "release-train-consent.json"
CONFIG = "harness/config/release-train.yaml"
DEFAULT_CAP_DAYS = 30
# Потолок срока согласия в коде: данные release-train.yaml могут его только сузить.
MAX_CAP_DAYS = 30
DEFAULT_NOTICE_MIN = 60
TRAIN_SRC = "scripts/release-train.py"
AT_FORMAT = re.compile(r"(\d{1,2}):(\d{2})")
STOP_WORD = re.compile(r"^\s*стоп\b", re.IGNORECASE)
WITHDRAW_WORD = re.compile(r"останови\s+поезд", re.IGNORECASE)
# Согласие — вся фраза и ничего кроме неё: вопрос, оговорка и отрицание согласием не станут.
GRANT_PHRASE = re.compile(r"согласен на поезд(?: выпусков)?(?: на 30 дней)?[.!]?", re.IGNORECASE)
RESTART_PHRASE = re.compile(r"перезапусти\s+поезд[.!]?", re.IGNORECASE)
STOP_REASON = "стоп владельца"
# Виды отказа admit: «нет согласия» — решает кнопка на срез; «правило дня» — слово и правило
# владельца (Стоп, один поезд в день, расписание), кнопка их не отменяет.
NO_CONSENT = "нет согласия"
DAY_RULE = "правило дня"


def is_grant(text: str) -> bool:
    """Слово владельца — сама фраза согласия на поезд."""
    return GRANT_PHRASE.fullmatch(text.strip()) is not None


def is_restart(text: str) -> bool:
    """Слово владельца — сама фраза «перезапусти поезд»: вопрос и оговорка перезапуском не станут."""
    return RESTART_PHRASE.fullmatch(text.strip()) is not None


class Unreadable(Exception):
    """Запись согласия есть, но разобрать её нельзя."""


def cap_days(project: Path | str | None) -> int:
    """Потолок срока согласия — данные release-train.yaml `согласие.потолок_сут`."""
    root = Path(project) if project else Path(config.конфиг().get("PROJECT_DIR") or ".")
    try:
        data = yaml.safe_load((root / CONFIG).read_text(encoding="utf-8")) or {}
        return min(int((data.get("согласие") or {}).get("потолок_сут") or DEFAULT_CAP_DAYS), MAX_CAP_DAYS)
    except (OSError, ValueError, TypeError, AttributeError, yaml.YAMLError):
        return DEFAULT_CAP_DAYS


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


def _withdrawn(words: list[dict], given: float, at: float) -> bool:
    return any(WITHDRAW_WORD.search(w["текст"]) and given < w["когда"] <= at for w in words)


def _from_owner_chat(holder, message_id: str) -> bool:
    """Входящее из чата владельца. Строки без chat_id пишет не диспетчер (у него поле есть всегда);
    их авторство держит message_id."""
    chat = str((_inbox_row(holder.папка, message_id) or {}).get("chat_id") or "").strip()
    return not chat or chat == str(holder.паспорт.get("TG_CHAT_ID") or "").strip()


def _judge_record(at: float, holder, project) -> tuple[bool, str, dict]:
    """Суд записи согласия по журналу входящих."""
    try:
        record = read(holder.папка)
        if record is None:
            return False, "нет согласия", {}
        words = owner_word.слова_владельца_с(0, holder)
    except Unreadable as err:
        return False, f"согласие не прочитано: {err}", {}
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
    until = owner_word._время(record.get("до"))
    if until is None:
        return False, "согласие не прочитано: срок «до» не разобран", record
    genuine, why, said = owner_word.telegram_confirms(source, holder)
    if not genuine or said is None:
        return False, why, record
    given, cap = said, cap_days(project)
    if until > given + cap * 86400:
        return False, f"срок больше потолка ({cap} суток)", record
    if at > until:
        return False, "согласие просрочено", record
    if _withdrawn(words, given, at):
        return False, "согласие снято словом владельца", record
    return True, f"согласие: есть, до {record['до']}, цитата «{quote}»", {**record, "дано": given}


def judge(at: float, carrier=None, project: Path | str | None = None) -> tuple[bool, str, dict]:
    """(годно, причина или «согласие: есть…», запись + «дано»). at — секунды эпохи.

    Запись судится по журналу входящих и Telegram. Кнопка «Да» согласием на срок не служит:
    нажатие задним числом в Telegram не сверить, а журнал кнопок дописывается, как входящие."""
    try:
        return _judge_record(at, owner_word._взять(carrier), project)
    except owner_word.НетНосителя as err:
        return False, f"нет в журнале входящих: журнал не прочитан ({err})", {}


def stopped(since: float, at: float, carrier=None) -> dict | None:
    """«Стоп» владельца (первое слово) не раньше since и не позже at; None — не было."""
    for word in owner_word.слова_владельца_с(since, carrier):
        if STOP_WORD.search(word["текст"]) and since <= word["когда"] <= at:
            return word
    return None


def _moment_in_day(moment: float | None, day_start: dt.datetime) -> bool:
    return moment is not None and day_start.timestamp() <= moment < (day_start + dt.timedelta(days=1)).timestamp()


def _day_moments(rows: list[dict], event: str, day_start: dt.datetime) -> list[float]:
    """Логические моменты («на») строк события поезда за день."""
    return [m for r in rows if r.get("src") == TRAIN_SRC and r.get("event") == event
            and _moment_in_day(m := owner_word._время(r["data"].get("на")), day_start)]


def _released_today(rows: list[dict], day_start: dt.datetime) -> bool:
    return any(r.get("event") == "train.step" and r["data"].get("состояние") == train_journal.RELEASED
               and _moment_in_day(owner_word._время(r.get("ts")), day_start) for r in rows)


def restart_word(day_start: dt.datetime, last_day: float, at: float, holder) -> float | None:
    """Момент годного слова «перезапусти поезд» или None.

    Годно: вся фраза, чат владельца, сказано сегодня и позже последнего хода дня (train.day) —
    любой ход гасит слово, и cron не гонит ворота на одном слове каждые пять минут."""
    since = max(day_start.timestamp(), last_day)
    found = [w for w in owner_word.слова_владельца_с(since, holder)
             if since < w["когда"] <= at and is_restart(w["текст"]) and _from_owner_chat(holder, w["message_id"])]
    # Telegram спрашивается от свежего слова и до первого подлинного: одна пересылка на ход.
    return next((w["когда"] for w in reversed(found) if owner_word.telegram_confirms(w, holder)[0]), None)


def _day_context(at: float, holder) -> tuple[dt.datetime, dt.datetime, list[dict], float | None]:
    """(начало дня, выход поезда, строки журнала, слово перезапуска) на момент at."""
    hour, minute = map(int, AT_FORMAT.fullmatch(str(holder.ручки.get("RELEASE_TRAIN_AT")).strip()).groups())
    day_start = dt.datetime.fromtimestamp(at).astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    rows = train_journal.rows(holder.папка / train_journal.JOURNAL)
    last_day = max(_day_moments(rows, "train.day", day_start), default=0.0)
    return day_start, day_start.replace(hour=hour, minute=minute), rows, restart_word(day_start, last_day, at, holder)


def _notice_moment(rows: list[dict], day_start: dt.datetime) -> float | None:
    """Момент последнего оповещения дня (train.notice поезда) или None."""
    return max(_day_moments(rows, "train.notice", day_start), default=None)


def _day_refusal(at: float, holder) -> str | None:
    """Причина отказа по «Стопу», «один поезд в день» и расписанию; None — пускать.

    «Стоп» судится от оповещения дня, а после слова «перезапусти поезд» — от слова: оно снимает
    только более ранний «Стоп», «Стоп» позже слова держит день."""
    day_start, departure, rows, restart = _day_context(at, holder)
    notice_min = str(holder.ручки.get("RELEASE_TRAIN_NOTICE_MIN") or "").strip()
    window = dt.timedelta(minutes=int(notice_min) if notice_min.isdigit() else DEFAULT_NOTICE_MIN)
    since = max(_notice_moment(rows, day_start) or (departure - window).timestamp(), restart or 0.0)
    if stopped(since, at, holder):
        return STOP_REASON
    if _released_today(rows, day_start):
        return "поезд сегодня уже выпускал"
    if at >= departure.timestamp() or restart is not None:
        return None
    return f"вне окна расписания (AT {departure:%H:%M}): нет слова «перезапусти поезд»"


def admit(at: float, carrier=None, project: Path | str | None = None) -> tuple[bool, str, str]:
    """(пускать ли публикацию поезда сейчас, причина, вид отказа NO_CONSENT | DAY_RULE | «»).

    Согласие, «Стоп», один поезд в день, расписание. Расписание — ручки носителя
    (RELEASE_TRAIN_AT, RELEASE_TRAIN_NOTICE_MIN), не окружение процесса."""
    try:
        holder = owner_word._взять(carrier)
        knob = str(holder.ручки.get("RELEASE_TRAIN_AT") or "").strip()
        if not knob:
            return False, "поезд выключен (RELEASE_TRAIN_AT пуст)", NO_CONSENT
        if not AT_FORMAT.fullmatch(knob):
            return False, f"RELEASE_TRAIN_AT=«{knob}» — нужно «ЧЧ:ММ»", NO_CONSENT
        ok, why, _ = judge(at, holder, project)
        if not ok:
            return False, why, NO_CONSENT
        refusal = _day_refusal(at, holder)
    except owner_word.НетНосителя as err:
        return False, f"нет в журнале входящих: журнал не прочитан ({err})", NO_CONSENT
    return (True, why, "") if refusal is None else (False, refusal, DAY_RULE)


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
    subprocess.run(["bash", str(root / "scripts" / "tg_send.sh"), f"Поезд выпусков: {text}"], check=False)


def _acknowledge_restart(folder: Path, message_id: str, given: float, project: Path | str | None) -> str:
    """Слово «перезапусти поезд» при годном согласии (запись или кнопка): владельцу — принято.

    Записи оно не меняет: ход и замок 2 читают слово из журнала входящих сами. Журнал и кнопки
    судятся по каталогу диспетчера, а не по носителю машины: писатель зовётся с готовым каталогом."""
    holder = owner_word.Носитель(папка=folder, uid=None, паспорт=config.конфиг(), граница=folder,
                                 окно_мин=60, срок_кнопки_мин=None, bot_api=owner_word.LIVE_BOT_API)
    if not _from_owner_chat(holder, message_id) or not judge(given, holder, project)[0]:
        return ""
    _tell_owner("принято, поезд пойдёт в ближайший ход", project)
    return "перезапуск принят"


def on_inbox(folder: Path, message_id: str, project: Path | str | None = None) -> str:
    """Что сделало входящее: «снято», «перезапуск принят», «записано до <ISO>» или «» (не про поезд)."""
    row = _inbox_row(folder, message_id)
    if row is None:
        return ""
    text = str(row.get("text") or row.get("текст") or "")
    if WITHDRAW_WORD.search(text):
        withdraw(folder)
        _tell_owner("согласие снято", project)
        return "снято"
    given = owner_word._время(row.get("ts"))
    if given is None:
        return ""
    if is_restart(text):
        return _acknowledge_restart(folder, message_id, given, project)
    if not is_grant(text):
        return ""
    until = (dt.datetime.fromtimestamp(given).astimezone() + dt.timedelta(days=cap_days(project))
             ).isoformat(timespec="seconds")
    write(folder, {"id_входящего": message_id, "цитата": text.strip(), "до": until})
    _tell_owner(f"согласие записано до {until}", project)
    return f"записано до {until}"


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
        write(folder, {"id_входящего": opts["--id"], "цитата": opts["--цитата"], "до": opts["--до"]})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
