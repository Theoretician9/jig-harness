"""Вести хода поезда владельцу: что сказать, что уже сказано и что осталось сказать.

Сказанное судится по журналу поезда, а не по памяти хода: ход, убитый на отправке, оставляет запись,
и несказанное говорит следующий заход. ctx всюду — Context хода из release-train.py.
"""
from __future__ import annotations

import os
import subprocess

import events
import train_journal

# Имя поезда в журнале и у канала: вести шлёт он, а не этот файл.
SRC = "scripts/release-train.py"
# Жёсткий предел сообщения владельцу (знаков): длиннее сторож канала весть отменяет, и владелец не
# узнаёт о выпуске. Носитель предела — строка «потолки: … жёсткий=1200» в память/TONE.md, которую
# читает сторож канала; здесь число продублировано: поезд режет весть сам, по смыслу, до отправки.
CHANNEL_LIMIT = 1200
OVERRUN, REFUSAL = "срок", "отказ"   # о чём сказано владельцу: train.told, поле «о»
OVERRUN_NEWS = "весть_о_сроке"


def own_rows(ctx, event: str) -> list[dict]:
    return [r for r in train_journal.rows(ctx.journal) if r.get("src") == SRC and r.get("event") == event]


def record(ctx, event: str, data: dict, outcome: str = "ok") -> None:
    # «конец» — прибытие поезда: от него новый поезд ждёт очередь, а допуск судит «Стоп».
    events.emit(SRC, event, outcome, journal="release-train",
                data={"на": ctx.at.isoformat(), "конец": ctx.now().isoformat(), **data})


def say(ctx, text: str) -> bool:
    """Доставлено ли: сторож канала отказывает кодом tg_send.sh, а не исключением."""
    print(text)
    return subprocess.run(["bash", str(ctx.project / "scripts" / "tg_send.sh"), text, "--вид", "ответ"],
                          env={**os.environ, "HARNESS_SENDER": SRC}).returncode == 0


def say_refusal(ctx, text: str) -> bool:
    """Отказ хода и превышение срока этим же ходом — одна весть. Не влезло в предел канала или не
    доставлено — о сроке скажет конец хода (say_overruns)."""
    overruns = untold_overruns(ctx)
    whole = "\n".join([text, *overruns])
    if len(whole) > CHANNEL_LIMIT:
        return say(ctx, text)
    delivered = say(ctx, whole)
    if delivered and overruns:
        record(ctx, "train.told", {"о": OVERRUN})
    return delivered


def untold_overruns(ctx) -> list[str]:
    """Вести о превышении срока, ещё не сказанные владельцу. Живут в журнале, а не в памяти хода:
    весть убитого хода говорит следующий заход. Выпуск вышел — владельцу делать нечего: разбивка по
    стадиям остаётся в журнале и в карточке смены. Тег в записи хода есть только у вышедшего."""
    texts: list[str] = []
    for row in train_journal.rows(ctx.journal):
        if row.get("src") != SRC:
            continue
        if row.get("event") == "train.told" and row["data"].get("о") == OVERRUN:
            texts = []
        elif row["data"].get(OVERRUN_NEWS):
            texts.append(row["data"][OVERRUN_NEWS])
        elif row.get("event") == "train.day" and row["data"].get("тег"):
            texts = []
    return texts


def say_overruns(ctx) -> None:
    """Превышения, о которых отказ хода не сказал: везти нечего, весть отказа — повтор
    или прошлый ход убит."""
    overruns = untold_overruns(ctx)
    for text in overruns:
        say(ctx, text)
    if overruns:
        record(ctx, "train.told", {"о": OVERRUN})


def tell_refusal(ctx, text: str) -> None:
    """Весть об отказе — после записи хода: убитый на отправке ход остаётся в журнале, а несказанное
    повторит следующий."""
    if say_refusal(ctx, text):
        record(ctx, "train.told", {"о": REFUSAL})


def red_names(data: dict) -> list[str]:
    return train_journal.split_names(data.get("красные"))


def last_day(ctx) -> dict:
    """data последнего хода поезда (train.day) или {} — поезда ещё не было. «владелец_знает» — уже
    сказанное до хода или доставленная весть этого хода (train.told)."""
    last: dict = {}
    for row in train_journal.rows(ctx.journal):
        if row.get("src") != SRC:
            continue
        if row.get("event") == "train.day":
            last = row["data"]
        elif row.get("event") == "train.told" and row["data"].get("о") == REFUSAL:
            last = {**last, "владелец_знает": True}
    return last


def turned_green(ctx) -> set[str]:
    """Красные прошлого хода, которые проверка (check_reds) после него видела зелёными, — этим заходом или прежним.
    Зелёная и перед прошлым ходом, а в нём красная, не в счёт: проверка порознь её не видит, и каждый
    перегон слал бы ту же весть."""
    names: set[str] = set()
    doubted: set[str] = set()
    for row in train_journal.rows(ctx.journal):
        if row.get("src") != SRC:
            continue
        if row.get("event") == "train.day":
            doubted, names = names, set()
        elif row.get("event") == "train.stage":
            names.update(train_journal.split_names(row["data"].get("позеленели")))
    return names - doubted


def already_told(ctx, why: str, reds: list[str] | tuple = ()) -> bool:
    """Владельцу уже сказано ровно это: прошлый ход встал по той же причине, и новых красных нет.
    Позеленевшая с тех пор и снова красная — новая поломка; недоставленная весть — не сказанная.
    Строки без поля «владелец_знает» — прежние: тогда весть уходила каждым ходом."""
    last = last_day(ctx)
    return (last.get("решение") == "не поехал" and last.get("причина") == why
            and set(reds) <= set(red_names(last)) - turned_green(ctx) and last.get("владелец_знает", True))
