#!/usr/bin/env python3
"""Проба судьи одобрения спеки: «ок», «окей», «подтверждаю» с предметом.

БОЛЬНОЙ СЛУЧАЙ: голые «ок» и «подтверждаю» одобряли спеку, а «спека ок», «спека окей»,
«подтверждаю спеку» — нет: этих слов нет в признаке ОДОБРЕНИЕ, и ответ
владельца с названным предметом работу не открывал.

Граница слова — с ОБЕИХ сторон: «около», «окно», «подтверди» одобрением не
становятся. Отказ перевешивает, как и прежде.

«Обе спеки да» (живое слово 02.11.2026): окно первой из двух спек закрыто
отправкой второй, различающих слов нет, «все … спек» эта форма не задевает —
одобрение первой терялось. «Обе/оба/обеих/обоих … спек» одобряет ДВЕ последние
спеки, отправленные до слова, и только их; третья, более ранняя, остаётся ждать.
Слово собеседника группы (файл очереди начинается «от: <имя> <id>») спеку не
одобряет: кнопки и «да» — только владельцу.
Карта и письма владельца читаются один раз на прогон, пока файлы те же: доска зовёт судью на
каждую карточку, и разбор карты на каждого соседа растил её время как карточки × отправленные.
Стенды играют в СВОЁМ каталоге журналов (HARNESS_LOG_DIR) и на своей карте.

Модуль берётся РЯДОМ с пробой: из копии дерева она судит испорченную копию.
"""
import datetime
import importlib.util
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ЗДЕСЬ = Path(__file__).resolve().parent
sys.path.insert(0, str(ЗДЕСЬ / "lib"))
_спец = importlib.util.spec_from_file_location("spec_approval", ЗДЕСЬ / "spec_approval.py")
судья = importlib.util.module_from_spec(_спец)
_спец.loader.exec_module(судья)

СЛУЧАИ = (
    # (слова владельца, чужой вопрос позже, ждём одобрения, почему)
    ("спека ок", False, True, "БОЛЬНОЙ СЛУЧАЙ: «ок» с предметом"),
    ("спека окей", False, True, "БОЛЬНОЙ СЛУЧАЙ: «окей» с предметом"),
    ("подтверждаю спеку", False, True, "БОЛЬНОЙ СЛУЧАЙ: «подтверждаю» с предметом"),
    ("спеку подтверждаю", False, True, "БОЛЬНОЙ СЛУЧАЙ: обратный порядок"),
    ("спека ок", True, True, "предмет назван — чужой вопрос не мешает"),
    ("ок, но не выкатывай", False, False, "отказ перевешивает"),
    ("спека около готова", False, False, "«ок» внутри «около» — граница справа"),
    ("окно задачи закрой", False, False, "«ок» внутри «окно»"),
    ("спека не ок", False, False, "отказ перед «ок»"),
    ("подтверди спеку", False, False, "просьба подтвердить — не одобрение"),
    # Квитанция и вопрос с названным предметом одобрением НЕ становятся: предмет
    # открывает работу мимо окна и чужого вопроса, и «ок» в начале квитанции
    # запускал бы её без решения владельца.
    ("ок, получил спеку", False, False, "БОЛЬНОЙ СЛУЧАЙ: «ок» — квитанция о получении"),
    ("ок, спеку прочитаю", False, False, "БОЛЬНОЙ СЛУЧАЙ: «ок» — обещание прочитать"),
    ("спека ок?", False, False, "БОЛЬНОЙ СЛУЧАЙ: вопрос, а не одобрение"),
    ("пришли спеку на подтверждение", False, False, "БОЛЬНОЙ СЛУЧАЙ: существительное «подтверждение»"),
    ("подтверждаешь спеку?", False, False, "БОЛЬНОЙ СЛУЧАЙ: вопрос «подтверждаешь»"),
    ("жду подтверждения задачи от заказчика", False, False, "БОЛЬНОЙ СЛУЧАЙ: «подтверждения» о чужом"),
    ("ок", False, True, "контроль: голое «ок» одобряет, как прежде"),
    ("ок", True, False, "контроль: голое «ок» после чужого вопроса — нет"),
)


# Стенды очереди ждущих спек: (имя, слово владельца, отправки [(задача,
# сдвиг от t0 в секундах)], сдвиг слова, {задача: ждём одобрения}).
ДВЕ_ЗАДАЧИ = {"hr.slivaet": "Ротация ждёт очередь помощников",
              "hr.perezagr": "Перезагрузка в окне ротации",
              "hr.rannyaya": "Ранняя третья заявка владельца"}
СТЕНДЫ = (
    ("О1 живой: «обе спеки да» — А за окном, Б в окне",
     "обе спеки да", (("hr.slivaet", 0), ("hr.perezagr", 130)), 195,
     {"hr.slivaet": True, "hr.perezagr": True}),
    ("О2 три ждущие: «обе» — две последние до слова, третья ждёт",
     "обе спеки да", (("hr.rannyaya", -600), ("hr.slivaet", 0), ("hr.perezagr", 130)), 195,
     {"hr.rannyaya": False, "hr.slivaet": True, "hr.perezagr": True}),
    ("О3 «обе спеки нет» — отказ, ни одна",
     "обе спеки нет", (("hr.slivaet", 0), ("hr.perezagr", 130)), 195,
     {"hr.slivaet": False, "hr.perezagr": False}),
    ("О3б «обе спеки не надо» — отказ, ни одна",
     "обе спеки не надо", (("hr.slivaet", 0), ("hr.perezagr", 130)), 195,
     {"hr.slivaet": False, "hr.perezagr": False}),
    ("О4 «обе спеки?» — вопрос, ни одна",
     "обе спеки?", (("hr.slivaet", 0), ("hr.perezagr", 130)), 195,
     {"hr.slivaet": False, "hr.perezagr": False}),
    # Без «спек» «оба» не объемлет: по старым правилам слово с предметом
    # («задания» + «делай») достаётся только спеке с открытым окном.
    ("О5 «оба задания делай» — не объемлющее, только Б (окно открыто)",
     "оба задания делай", (("hr.slivaet", 0), ("hr.perezagr", 130)), 195,
     {"hr.slivaet": False, "hr.perezagr": True}),
    ("О6 регресс: «все спеки одобряю» — обе",
     "все спеки одобряю", (("hr.slivaet", 0), ("hr.perezagr", 130)), 195,
     {"hr.slivaet": True, "hr.perezagr": True}),
    # Файл очереди со словом собеседника группы (TG_GROUP_SPEAKERS) диспетчер начинает
    # строкой «от: <имя> <id>»: партнёр владельца пишет в ту же очередь, но спеку не одобряет.
    ("С1 БОЛЬНОЙ СЛУЧАЙ: «спека ок» собеседника группы — не одобрение",
     "от: Петя 555\nспека ок", (("hr.slivaet", 0),), 60, {"hr.slivaet": False}),
    ("С2 контроль: то же «спека ок» владельца — одобрение",
     "спека ок", (("hr.slivaet", 0),), 60, {"hr.slivaet": True}),
)


def стенд(имя, слово, отправки, сдвиг_слова, ждём) -> int:
    """Один стенд в своём каталоге журналов. → число неудач."""
    прежний = os.environ.get("HARNESS_LOG_DIR")
    неудач = 0
    with tempfile.TemporaryDirectory() as врем:
        двор = Path(врем)
        os.environ["HARNESS_LOG_DIR"] = str(двор)
        try:
            # Боевой журнал пробе запрещён: путь обязан лежать во временном дворе.
            if двор not in судья.журнал().parents:
                print(f"  ПЛОХО {имя}: журнал не во временном дворе — стенд не играет")
                return 1
            (двор / "dev-map.yaml").write_text("lines:\n" + "".join(
                f"  - id: {задача}\n    status: plan\n    title: {ДВЕ_ЗАДАЧИ[задача]}\n"
                for задача, _ in отправки), encoding="utf-8")
            t0 = datetime.datetime.now().replace(microsecond=0) - datetime.timedelta(hours=1)
            for задача, сдвиг in sorted(отправки, key=lambda о: о[1]):
                судья.дописать({"ts": (t0 + datetime.timedelta(seconds=сдвиг)).isoformat(),
                                "событие": "отправлена", "задача": задача, "файл": "x"})
            когда = (t0 + datetime.timedelta(seconds=сдвиг_слова)).timestamp()
            (двор / "inbox").mkdir()
            файл = двор / "inbox" / f"{когда:.0f}.txt"
            файл.write_text(слово, encoding="utf-8")
            os.utime(файл, (когда, когда))
            for задача, надо in ждём.items():
                try:
                    вышло = судья.найти_одобрение(задача, двор) is not None
                except Exception as беда:  # красный случай, а не падение прогона
                    вышло = f"исключение {type(беда).__name__}: {беда}"
                if вышло is надо:
                    print(f"  ок    {имя} · {задача} → {вышло}")
                else:
                    неудач += 1
                    print(f"  ПЛОХО {имя} · {задача} → {вышло}, ждали {надо}")
        finally:
            if прежний is None:
                os.environ.pop("HARNESS_LOG_DIR", None)
            else:
                os.environ["HARNESS_LOG_DIR"] = прежний
    return неудач


def reading_cases() -> list:
    """[(имя, ждали, вышло)]: сколько раз прочитаны карта и письма и видна ли правка файла."""
    tasks, parsed, read = sorted(ДВЕ_ЗАДАЧИ), [], []
    real_parse, real_read = судья.yaml_fast.load, Path.read_text

    def count_parse(source):
        parsed.append(1)
        return real_parse(source)

    def count_read(path, *args, **kwargs):
        if path.parent.name == "inbox":
            read.append(path.name)
        return real_read(path, *args, **kwargs)

    def write_map(yard, title):
        (yard / "dev-map.yaml").write_text("lines:\n" + "".join(
            f"  - id: {task}\n    status: plan\n    title: {title}\n" for task in tasks), encoding="utf-8")

    def letter(yard, name, text, when):
        (yard / "inbox" / name).write_text(text, encoding="utf-8")
        os.utime(yard / "inbox" / name, (when, when))

    # door_subjects берёт судью обычным import: без этой строки он завёл бы второй экземпляр со своей памятью.
    with tempfile.TemporaryDirectory() as folder, \
            mock.patch.dict(sys.modules, {"spec_approval": судья}), \
            mock.patch.dict(os.environ, {"HARNESS_LOG_DIR": folder}), \
            mock.patch.object(судья.yaml_fast, "load", count_parse), mock.patch.object(Path, "read_text", count_read):
        yard = Path(folder)
        (yard / "inbox").mkdir()
        write_map(yard, "Заявка")
        now = datetime.datetime.now().timestamp()
        for task in tasks:
            судья.дописать({"ts": datetime.datetime.fromtimestamp(now - 3600).isoformat(timespec="seconds"),
                            "событие": "отправлена", "задача": task, "файл": "x"})
        letter(yard, "old.txt", "до отправки", now - 7200)
        letter(yard, "new.txt", "как дела с отчётом", now - 60)
        for task in tasks:
            судья.найти_одобрение(task, yard)
        cases = [("карта разобрана один раз на три задачи", 1, len(parsed)),
                 ("письмо в окне прочитано один раз, письмо до отправки — ни разу", ["new.txt"], read[:])]
        write_map(yard, "Заявка с новым названием")
        cases.append(("правка карты видна тому же процессу", "Заявка с новым названием",
                      судья.карточка_задачи(tasks[0], yard)["title"]))
        letter(yard, "new.txt", "все спеки одобряю", now - 30)
        cases.append(("правка письма видна тому же процессу", True, судья.найти_одобрение(tasks[0], yard) is not None))
    return cases


def main() -> int:
    неудач = 0
    for текст, чужой, ждём, почему in СЛУЧАИ:
        вышло = судья.это_одобрение(текст, чужой_вопрос_позже=чужой)
        if вышло is ждём:
            print(f"  ок    «{текст}» (чужой вопрос: {чужой}) → {вышло} · {почему}")
        else:
            неудач += 1
            print(f"  ПЛОХО «{текст}» (чужой вопрос: {чужой}) → {вышло}, ждали {ждём} · {почему}")
    print(f"ОДОБРЕНИЕ-СПЕКИ: путей {len(СЛУЧАИ)}, неудач {неудач}")
    стендов = sum(len(с[4]) for с in СТЕНДЫ)
    неудач_стендов = sum(стенд(*с) for с in СТЕНДЫ)
    print(f"ОБЕ-СПЕКИ: путей {стендов}, неудач {неудач_стендов}")
    readings = reading_cases()
    wrong = [case for case in readings if case[1] != case[2]]
    for name, want, got in readings:
        print(f"  ок    {name}" if want == got else f"  ПЛОХО {name}: ждали {want}, вышло {got}")
    print(f"ЧТЕНИЕ: путей {len(readings)}, неудач {len(wrong)}")
    return 1 if неудач or неудач_стендов or wrong else 0


if __name__ == "__main__":
    sys.exit(main())
