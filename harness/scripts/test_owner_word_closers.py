#!/usr/bin/env python3
"""Чем закрывается нажатое «Да»: отзыв словами владельца (owner_word._это_отзыв) и
погашение — запись о том, что действие уже состоялось (owner_word.ПОГАШЕНИЕ).

Откуда взята. Дверь стережёт необратимое, поэтому сомнение читается отзывом. 26.12.2026 оборот
«не отвлекись от задачи» пробовали не считать отказом, и ревью нашло десять фраз, которые этим
открывали удаление: лишнее нажатие дешевле. Поэтому «копии» рядом с любым «не» закрывают дверь,
даже когда сказано о другом деле, а фразы ревью стоят здесь списком.

Погашение судится по каждому журналу одинаково: запись после «Да» гасит, запись раньше «Да»
и запись о другом предмете — нет, запись этого предмета без читаемого ts — НетНосителя.

    python3 scripts/test_owner_word_closers.py
Дверь мутаций: OWNER_WORD_UNDER_TEST — судимый файл owner_word.py.
Код: 0 — все пути прошли, 1 — есть упавший.
"""
from __future__ import annotations

import datetime
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

LIB = Path(__file__).resolve().parent / "lib"
sys.path.insert(0, str(LIB))
from selftest_cases import Cases  # noqa: E402

JUDGE_PATH = Path(os.environ.get("OWNER_WORD_UNDER_TEST") or LIB / "owner_word.py").resolve()
TARGET = "/srv/proba/a.key"

# Пример выдуман: дословные слова владельца в публичную сборку не едут.
UNRELATED_SPEECH = """Для серверов нужна отдельная служба, верно?

Только не отвлекись от основной задачи, сперва закончим копии и порядок в коде.
И запиши решения в общий план."""

REVIEW = "не отвлекайся от задачи"
DELETE_REVOKED = (
    "не удаляй", "стоп", "отмени удаление", "не надо удалять копии", "не трогай эти файлы", "не трогай", "не тронь",
    "нет", "подожди", "Да нет, файлы нужны", "Стоп. Файлы оставь", "не убирай файлы", "передумал, файлы нужны",
    "а файлы точно не нужны?", "ты писал «файлы не нужны» — это откуда?",
    # Отказ и предмет в разных предложениях: сомнение — в пользу отзыва.
    "Файлы ещё нужны. Я не уверен", "Не спеши. Копии пригодятся",
    # Слово о другом деле с предметом удаления: лишнее нажатие дешевле открытой двери.
    UNRELATED_SPEECH, "не отвлекись от основной задачи, копии заверши",
    f"{REVIEW} уборкой файлов", f"{REVIEW} чисткой копий", f"{REVIEW}, очистка файлов лишняя",
    f"{REVIEW}, чтобы убирать файлы", f"{REVIEW} этими файлами", f"{REVIEW}, файлы ещё нужны",
    f"{REVIEW}, файлы пусть лежат", f"{REVIEW} 2.1 на эти файлы", f"{REVIEW}\nна эти файлы",
    f"{REVIEW}, с ключом разберёмся сами", f"{REVIEW}, файлы убирать рано утром будем",
    f"{REVIEW}, подожди с файлами", f"{REVIEW}, файлы не нужно", f"{REVIEW}, отмени файлы",
    "не отвлекайся на удаление файлов", f"{REVIEW} на удаление файлов", f"{REVIEW} на эти файлы",
    f"{REVIEW}, файлы оставь", f"{REVIEW}, файлы потом", f"{REVIEW}. Файлы не удаляй",
    f"{REVIEW}, удаление файлов подождёт",
)
# Голый отказ: предмет назвала сама просьба, поэтому закрывается «Да» любого вида.
BARE_REFUSALS = ("отмени", "Отмени, пожалуйста.", "отменяй", "не надо", "Не надо, я сам", "ой, не надо", "не убирай",
                 "не чисти", "не делай этого", "Подумал ещё раз.\nНе надо",
                 # Остановка — тот же отказ, и короткая вводная перед ним его не прячет.
                 "Ну всё, стоп", "всё стоп", "Так, стоп. Сначала проверим", "ладно, не надо", "стой", "Стой, я передумаю",
                 "останови", "остановись", "Останови всё", "прекрати", "ну всё, прекращай", "хватит", "Так, хватит уже")
NOT_REFUSALS = ("не надо спешить с переездом", "отмени встречу в пятницу", "не делай отчёт длинным",
                "останови встречу в пятницу", "хватит ли времени до обеда", "всё готово, стоит посмотреть",
                "так, встреча про стоп-лист")
# Имя цели и «ещё нужен»: совпало с предметом согласия — отзыв, чужое имя — нет.
TARGET_KEPT = ("a.key ещё нужен", "Оставь a.key", "A.KEY пригодится", "/srv/proba/a.key ещё нужен", "/srv/proba ещё нужна",
               "a.key пока подожди")
OTHER_KEPT = ("b.key ещё нужен", "aa.key ещё нужен", "a.key.old ещё нужен", "/srv/other/a.key ещё нужен",
              "отчёт ещё нужен", "a.key нужно удалить", "a.key уже видел")
# «Отмени <действие>» у каждого вида со своим предметом отзыва.
CANCELLED = {
    "выкат": ("отмени выкат", "отменяем выкат", "выкат отменить", "отмена выката", "не выкатывай", "стоп",
              "подожди с выкатом", "не отвлекайся от задачи выкатом", "останови выкат", "Давай остановим выкат",
              "выкат прекрати", "хватит выкатов на сегодня", "стой с выкатом"),
    "пуш": ("отмени пуш", "останови пуш"), "публикация": ("отмени публикацию", "останови публикацию"),
    "снос-базы": ("отмени снос базы", "останови снос базы"),
    "остановка-машины": ("отмени перезагрузку сервера", "останови перезагрузку"), "перепись": ("отмени перепись истории",),
    "ключ-сети": ("отмени подпись ключа",), "поезд": ("отмени поезд", "останови поезд", "Останови  поезд!", "приостанови поезд"),
    "обновление-runner": ("отмени обновление runner",), "ключ-runner": ("отмени ключ runner",),
}


def load_judge():
    spec = importlib.util.spec_from_file_location("owner_word_under_test", JUDGE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def revoke_cases(cases: Cases, judge) -> None:
    def revoked(text: str, kind: str = "удаление") -> bool:
        return judge._это_отзыв(text, kind, TARGET)

    for text in DELETE_REVOKED:
        cases.check(f"отзыв: «{text[-55:]}» закрывает удаление", True, revoked(text))
    for text in ("доступ у меня удаленный, не локальный", "скачать не удалось", "что это за файл?", "спасибо, хорошо",
                 "делай строго по плану, ничего не меняй", "про вопросы безопасности не забудь", *NOT_REFUSALS):
        cases.check(f"отзыв: «{text}» — не об удалении", False, revoked(text))
    cases.check("отзыв: у каждого вида со своим предметом есть фраза «отмени …»",
                sorted(set(judge.ПРЕДМЕТ_ОТЗЫВА) - {"удаление"}), sorted(CANCELLED))
    for kind, texts in CANCELLED.items():
        for text in texts:
            cases.check(f"отзыв: «{text}» закрывает «{kind}»", True, revoked(text, kind))
        for text in ("отмени встречу", "останови встречу"):
            cases.check(f"отзыв: «{text}» — не о «{kind}»", False, revoked(text, kind))
        # Слово поезда («останови поезд») чужого согласия не гасит.
        cases.check(f"отзыв: «останови поезд» — только о поезде, не о «{kind}»", kind == "поезд",
                    revoked("останови поезд", kind))
    for text in TARGET_KEPT:
        cases.check(f"отзыв: «{text}» закрывает удаление этой цели", True, revoked(text))
        cases.check(f"отзыв: «{text}» — не о выкате", False, revoked(text, "выкат"))
    for text in OTHER_KEPT:
        cases.check(f"отзыв: «{text}» — не об этой цели", False, revoked(text))
    cases.check("отзыв: путь с заглавными буквами — тот же предмет", True,
                judge._это_отзыв("/srv/Proba/a.key ещё нужен", "удаление", "/srv/Proba/a.key"))
    for kind in ("удаление", *CANCELLED):
        cases.check(f"отзыв: голый отказ закрывает «{kind}»", [],
                    [text for text in BARE_REFUSALS if not revoked(text, kind)])


YES_AT = 1_790_000_000.0
SUBJECT, OTHER = "роль=ведущий", "роль=другой"


def journal_rows() -> dict:
    """Вид согласия → (журнал, запись о предмете): так её пишет дверь этого вида."""
    def fields(subject: str) -> dict:
        name, value = subject.split("=")
        return {"состояние": "да", "поле": name, "значение": value}
    return {
        "удаление": ("удаления-секретов.jsonl", lambda s: {"файл": s}),
        "снос-базы": ("db-drops.jsonl", lambda s: {"база": s}),
        "выкат": ("deploy-releases.jsonl", lambda s: {"v": 1, "event": "deploy.release", "data": {"цель": s}}),
        "обновление-runner": (None, lambda s: {"data": {"цель": s, "состояние": "обновлено"}}),
        "слой-человека": ("self-set.jsonl", lambda s: {"data": fields(s)}),
    }


def redeemed(judge, kind: str, journal: str, row: dict, ts) -> object:
    with tempfile.TemporaryDirectory() as folder:
        line = {**row, "ts": ts if isinstance(ts, str) else
                datetime.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")}
        (Path(folder) / journal).write_text(json.dumps(line, ensure_ascii=False) + "\n", encoding="utf-8")
        try:
            return judge.ПОГАШЕНИЕ[kind](Path(folder), SUBJECT, YES_AT)
        except judge.НетНосителя:
            return "НетНосителя"


def redeem_cases(cases: Cases, judge) -> None:
    for kind, (journal, row) in journal_rows().items():
        journal = journal or judge.ЖУРНАЛ_ОБНОВЛЕНИЙ_RUNNER
        for name, subject, ts, want in (
                ("запись после «Да» гасит", SUBJECT, YES_AT + 60, True),
                ("запись в секунду «Да» гасит", SUBJECT, YES_AT, True),
                ("запись раньше «Да» не гасит", SUBJECT, YES_AT - 60, False),
                ("запись о другом предмете не гасит", OTHER, YES_AT + 60, False),
                ("запись без читаемого ts — НетНосителя", SUBJECT, "не время", "НетНосителя")):
            cases.check(f"погашение «{kind}»: {name}", want, redeemed(judge, kind, journal, row(subject), ts))
    alien = {"v": 1, "event": "deploy.other", "data": {"цель": OTHER}}
    cases.check("погашение «выкат»: строка не конверт выката — НетНосителя", "НетНосителя",
                redeemed(judge, "выкат", "deploy-releases.jsonl", alien, YES_AT + 60))
    skipped = {"data": {"цель": SUBJECT, "состояние": "сбой"}}
    cases.check("погашение «обновление-runner»: сбой не гасит", False,
                redeemed(judge, "обновление-runner", judge.ЖУРНАЛ_ОБНОВЛЕНИЙ_RUNNER, skipped, YES_AT + 60))


def main() -> int:
    cases = Cases()
    judge = load_judge()
    revoke_cases(cases, judge)
    redeem_cases(cases, judge)
    print(f"ИТОГ: путей {cases.paths}, неудач {len(cases.failures) if hasattr(cases.failures, '__len__') else cases.failures}")
    return 0 if cases.ok else 1


if __name__ == "__main__":
    sys.exit(main())
