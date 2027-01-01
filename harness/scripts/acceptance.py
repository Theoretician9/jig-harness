#!/usr/bin/env python3
"""Приёмка задач: что доказано механизмом, а что остаётся владельцу.

Владелец 11.09.2026: «Нужен механизм фильтрации, чтобы ты мне давал из этого
списка именно то, что надо проверить, а там где большая уверенность, проверено
тобой конкретно что точно работает, то там сам закрывай проверку».

Замер, который задаёт задачу: в карте 105 задач, 89 в статусе `test`, а
проверена владельцем ОДНА. Список «проверь меня» перестал быть списком.

## Чем доказывается

Способ проверки — ДАННЫЕ в карточке задачи, поле `проверка:`:

    проверка:
      команда: "python3 scripts/tasks-from-channel.py --selftest"
      ждём: "САМОТЕСТ ПРОЙДЕН"

Почему данными, а не догадкой по тексту: замер 11.09.2026 показал, что признак
способа находится в прозе у 84 задач из 89 — то есть не находится ни у одной.
Слово «ворота» в описании не делает задачу проверяемой воротами.

## Что механизм НЕ делает

Не чинит, не пишет код, не трогает ничего, кроме статуса и поля с исходом
проверки (слова владельца: «Ничего не чинит, ничего не создает не пишет код, а
именно проверяет»).

Исходы (каждый говорит, ЧЕЙ это долг):
  • `доказано`       — команда отработала и вывод содержит всё ожидаемое;
  • `провал`         — команда вернула не ноль: сломан механизм, долг
                       разработчика, текст идёт ему;
  • `проверка-врёт`  — команда вернула НОЛЬ, а обещанного в выводе нет: неверно
                       обещание, долг строителя проверок (27.09.2026 так
                       провалились восемь задач на здоровых механизмах);
  • `доказать-нечем` — проверки нет или её форма негодна: долг строителя;
  • `ждёт-владельца` — доказать может только человек: это его очередь, и у неё
                       есть потолок OWNER_QUEUE_MAX.
Доказанная задача уходит в статус `принято` — «проверено машиной, вот команда».
Владельцу остаётся то, чего машина не умеет: как это выглядит на экране, удобно
ли, то ли это, что он просил. Его `done` остаётся его: `принято` — не подмена
подтверждения, а честное имя машинному доказательству.

Запуск:
    python3 scripts/acceptance.py              # сухой прогон: только отчёт
    python3 scripts/acceptance.py --применить  # + записать исходы в карту
    python3 scripts/acceptance.py --задача <id>[,<id>] [--применить]  # приёмка названных карточек под локом карты
    python3 scripts/acceptance.py --selftest
    python3 scripts/acceptance.py --мутации-задачи <id>  # шаг «мутации»: бумага .tasks/<id>/мутации.log
    python3 scripts/acceptance.py --мутации-задачи <id1>,<id2>  # пачка: один заход в срез
    python3 scripts/acceptance.py --история <id1>,<id2> --в <файл>  # чтения истории для захода в срезе (зовёт очередь)
    python3 scripts/acceptance.py --кандидаты  # «сделано, но не заявлено»: только список
Код возврата: 0 — прогон состоялся, 1 — есть провалы, 75 — лок карты занят, исходы не записаны
(с --задача — 2), 3 — судья упал: итогу и записи верить нельзя.

Проверки идут по снимку карты без лока; лок берётся только на запись исходов.
"""
from __future__ import annotations

import contextlib
import functools
import os
import re
import json
import signal
import subprocess
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import config as конф                                    # noqa: E402
import events                                           # noqa: E402
import cards as разбор_карточки                     # noqa: E402
import layout_manifest                                  # noqa: E402
import patterns as формы                            # noqa: E402
import task_history                                     # noqa: E402
from roots import project_root  # noqa: E402

КОРЕНЬ = project_root(Path(__file__).resolve().parent.parent)
КАРТА = КОРЕНЬ / "dev-map.yaml"
СПИСОК_ВЛАДЕЛЬЦУ = КОРЕНЬ / "docs" / "приёмка" / "очередь-владельца.md"
ПОТОЛОК_СЕК = 120
# Необработанное исключение python отдаёт кодом 1, а 1 здесь — «есть провалы».
CRASH_RC = 3

# Тело приёмки — части lib/acceptance_<имя>.py. Они исполняются здесь, в пространстве имён этого модуля:
# подмена функции или константы приёмки в пробе видна каждой части.
PARTS = ("forms", "cards", "verdict", "history", "papers", "lines", "runs", "builder")
try:
    PART_TEXTS = {path: path.read_text(encoding="utf-8") for path in (
        Path(__file__).resolve().parent / "lib" / f"acceptance_{part}.py" for part in PARTS)}
except FileNotFoundError as gone:
    if __name__ != "__main__":
        raise
    print(f"acceptance.py: нет части {gone.filename}: раскладка не закончена, повтори позже", file=sys.stderr)
    sys.exit(CRASH_RC)
for _part, _text in PART_TEXTS.items():
    exec(compile(_text, str(_part), "exec"), globals())
del _part, _text


def _run_probe(file: str) -> int:
    """Самотест из пробы, лежащей рядом с точкой входа."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(Path(file).stem, Path(__file__).resolve().parent / file)
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    return probe._selftest()


_selftest = functools.partial(_run_probe, "test_acceptance.py")


def main() -> int:
    if "--история" in sys.argv:
        names, target = sys.argv[sys.argv.index("--история") + 1], sys.argv[sys.argv.index("--в") + 1]
        return _record_history([n for n in names.split(",") if n], target)
    if "--мутации-задачи" in sys.argv and not os.environ.get("HARNESS_IN_CHECKS_SLICE"):
        # Под потолок среза идёт только настоящий прогон мутаций: пустой набор
        # (нет механизмов, git молчит) дёшев и очередь не занимает.
        # Заявка встаёт в очередь пачек, а не гонит заход сама.
        if any(механизмы_задачи(ид, КОРЕНЬ) for ид in _batch_ids()):
            return _queued_mutations(_batch_ids())
    if "--selftest" in sys.argv:
        return _selftest()
    if "--формы" in sys.argv:
        # Промпт строителя берёт формы ОТСЮДА, а не из головы автора: иначе
        # они расходятся с гейтом молча (12.09.2026 — все 19 написанных
        # проверок оказались запрещёнными, и цикл крутился впустую).
        for форма in ФОРМЫ_СЛОВАМИ:
            print(f"   • {форма}")
        return 0
    if "--мутации-долга" in sys.argv:
        return _ночные_мутации()
    if "--мутации-задачи" in sys.argv:
        return _task_mutations(_batch_ids())
    if "--кандидаты" in sys.argv:
        # «Сделано, но не заявлено»: только список, статус не меняется (И-4).
        return _print_closing_candidates()
    if "--долг" in sys.argv:
        # Работа строителя проверок — ПО МЕРКЕ СУДЬИ, а не по своей. Формы
        # команд он уже берёт отсюда (`--формы`); отбор задач шёл своей мерой
        # «поле проверка есть», и 18 задач с негодной командой не брал никто.
        # Команды здесь НЕ исполняются: судится только форма.
        порция = next((int(а) for а in sys.argv[sys.argv.index("--долг") + 1:]
                       if а.isdigit()), 0)
        return _печать_долга(порция)
    только = None
    if "--задача" in sys.argv:
        после = sys.argv[sys.argv.index("--задача") + 1:]
        названные = [и for и in (после[0].split(",") if после else []) if и]
        if not названные:
            print("--задача требует id карточки: --задача <id>[,<id>]", file=sys.stderr)
            return 2
        только = set(названные)
    import yaml
    карта = yaml.safe_load(КАРТА.read_text(encoding="utf-8"))
    вердикты = разбор(карта, КОРЕНЬ, только)
    if только is not None:
        нет = sorted(только - {в["id"] for в in вердикты})
        if нет:
            print(f"--задача: нет среди карточек в статусе test: {', '.join(нет)}", file=sys.stderr)
            return 2
    итог = свод(вердикты)
    print(json.dumps({"задач в test": len(вердикты), "итог": итог,
                      "очередь владельца": len(очередь_владельца(вердикты)),
                      "долг механизма": len(долг_механизма(вердикты))},
                     ensure_ascii=False))
    for строка in строки_отчёта(вердикты):
        print(строка)
    # Список для владельца пишет ЭТОТ ЖЕ прогон из СВОИХ вердиктов. Отдельный
    # режим, собиравший список прямо из карты, был вторым прибором на тот же
    # факт: как только строитель напишет работающую проверку, число в канале и
    # состав файла разъехались бы (находка ревью безопасности 27.09.2026, тот
    # же класс, что [[two-writers-one-mark-different-thresholds]]).
    # Список пишется только в боевом прогоне: сухой не должен оставлять в дереве
    # неотслеживаемый файл — иначе сторож чужих правок у строителя каждую ночь
    # винит агента (находка G-13 ревью 27.09.2026). Пустая очередь ПЕРЕЗАПИСЫВАЕТ
    # файл: иначе рядом лежал бы вчерашний список как сегодняшний.
    if "--применить" in sys.argv and только is None:
        ждут = очередь_владельца(вердикты)
        СПИСОК_ВЛАДЕЛЬЦУ.parent.mkdir(parents=True, exist_ok=True)
        СПИСОК_ВЛАДЕЛЬЦУ.write_text(
            документ_очереди(ждут, карточки(карта)), encoding="utf-8")
    if "--применить" in sys.argv:
        # Одну карточку ждёт человек или помощник, целый прогон — никто.
        wait_sec = float(os.environ.get("HARNESS_MAP_LOCK_WAIT")
                         or (MAP_LOCK_WAIT_SEC if только is None else 30))
        try:
            закрыто, вернулось = записать_исходы(вердикты, карта, КАРТА, wait_sec)
        except разбор_карточки.LockBusy as занят:
            print(f"приёмка: лок карты занят ({занят}), исходы не записаны", file=sys.stderr)
            return QUEUE_BUSY_RC if только is None else 2
        print(f"записано в карту: принято {закрыто}, вернулось в работу {вернулось}")
    return 1 if итог.get("провал") else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(CRASH_RC)
