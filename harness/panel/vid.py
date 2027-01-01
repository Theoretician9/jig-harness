#!/usr/bin/env python3
"""Вид панели: тёмные карточки, крупные числа, пилюли-переключатели.

Владелец 11.09.2026 прислал снимок панели, которая ему нравится, со словами
«Не забудь еще сделать всё это красиво, в каком нибудь таком стиле»: тёмный
фон, карточки со скруглёнными углами, крупные цифры, акценты оранжевым,
фиолетовым и зелёным.

Ограничение, из которого растёт вся вёрстка: панель не грузит НИЧЕГО извне —
ни шрифтов, ни библиотек, ни картинок. Это часть её защиты (CSP запрещает
чужие источники и inline-скрипты), поэтому здесь нет ни одного скрипта:
переключатели — обычные формы, кольца и полоски — CSS-градиенты.
"""
import html

import settings  # noqa: F401 — кладёт каталог scripts/lib в sys.path
import process_state  # noqa: F401
from page_frame import СТИЛЬ, _страница, _цвет_доли  # noqa: F401
# Служба и новый вид берут страницы отсюда, под прежними именами.
from page_guest import (  # noqa: F401
    key_copy, live_map_login, live_map_page, map_only_page, вход_по_ссылке, гость, запасной_вход)
from page_process_library import (  # noqa: F401
    PROCESS_ACCURACY, PROCESS_BARS, PROCESS_BARS_SHOWN, PROCESS_CLASS_TITLES, PROCESS_CLASS_WORDS,
    PROCESS_CORE_SLACK, PROCESS_CRON_PREFIX, PROCESS_FILTER_CLASSES, PROCESS_FILTER_STATES, PROCESS_LABELS,
    PROCESS_NOW_WINDOW, PROCESS_PARALLEL, PROCESS_PROTECTED_STATES, PROCESS_ROLLUP, PROCESS_SHOWN,
    PROCESS_SORTS, PROCESS_STATE_COLORS, PROCESS_STYLE, PROCESS_SUMMED, PROCESS_TABLE_KINDS,
    PROCESS_WHY_LIMIT, PROCESS_WINDOWS, PROCESS_WINDOW_HOURS, _p_card, _p_measure, _p_name, _p_number,
    _p_when)
from page_processes import (  # noqa: F401
    _p_age, _p_broken, _p_entries, _p_last_run, _p_order, _p_protected, _p_rollup, _p_sum, _p_unmarked,
    processes_page)
from page_tasks import (  # noqa: F401
    BOARD_STYLE, STEP_MARKS, UNASSIGNED_COLUMN, board, notice, paper, task_href, task_page, telegram_entry)


def _карта_работы(работа: dict) -> str:
    if работа.get("нет данных"):
        return (f'<div class="карта"><h2>Сейчас в работе</h2>'
                f'<div class="мелко">{html.escape(работа["нет данных"])}</div></div>')
    блокер = (f'<div class="пилюля жёлтая" style="margin-top:10px">'
              f'ждёт: {html.escape(работа["блокер"][:80])}</div>'
              if работа.get("блокер") else "")
    return (f'<div class="карта"><h2>Сейчас в работе</h2>'
            f'<div class="число" style="font-size:1.15rem">'
            f'{html.escape(работа.get("название") or работа["id"])}</div>'
            f'<div class="мелко">начата {html.escape(str(работа.get("начата") or "—"))}'
            f' · всего задач {работа.get("всего задач", "—")}</div>{блокер}</div>')


def _карта_проверок(проверки: dict) -> str:
    if проверки.get("нет данных"):
        return (f'<div class="карта"><h2>Проверки перед выкладкой</h2>'
                f'<div class="мелко">{html.escape(проверки["нет данных"])}</div></div>')
    зелёных, красных = проверки.get("зелёных", 0), проверки.get("красных", 0)
    всего = max(зелёных + красных, 1)
    пилюля = ("пилюля зелёная" if not красных else "пилюля красная")
    слово = "все прошли" if not красных else f"не прошли: {красных}"
    return (f'<div class="карта"><h2>Проверки перед выкладкой</h2>'
            f'<div class="число">{зелёных}<span class="мелко"> из {зелёных + красных}</span></div>'
            f'<div class="{пилюля}" style="margin-top:8px">{слово}</div>'
            f'<div class="полоса"><i style="width:{зелёных / всего * 100:.0f}%;'
            f'background:linear-gradient(90deg,var(--зелён),var(--фиолет))"></i></div>'
            f'<div class="подсказка">последний прогон {проверки.get("минут назад", "?")} мин назад'
            f'{" · устарело" if проверки.get("устарело") else ""}</div></div>')


def _карта_сторожей(сторожа: dict) -> str:
    if сторожа.get("нет данных"):
        return (f'<div class="карта"><h2>Сторожа</h2>'
                f'<div class="мелко">{html.escape(сторожа["нет данных"])}</div></div>')
    строки = сторожа["строки"]
    # Порог считает витрина (state.ПОТОЛКИ_ВОЗРАСТА), а не вид: иначе
    # «сутки» тут и «три часа» там — две правды об одном (спека, фаза 4).
    молчат = [с for с in строки if с.get("устарело")]
    доля = (len(строки) - len(молчат)) / max(len(строки), 1) * 100
    пилюля = "пилюля зелёная" if not молчат else "пилюля жёлтая"
    слово = "все отмечаются" if not молчат else f"устарели: {len(молчат)}"
    верх = sorted(строки, key=lambda с: -с["минут"])[:3]
    список = "".join(
        f'<div class="строка"><span class="метка">{html.escape(с["имя"])}</span>'
        f'<span title="{html.escape(str(с.get("пояснение", "")))}">'
        f'{с["минут"]} мин{" · устарело" if с.get("устарело") else ""}</span></div>'
        for с in верх)
    return (f'<div class="карта"><h2>Сторожа</h2>'
            f'<div class="число">{len(строки)}</div>'
            f'<div class="{пилюля}" style="margin-top:8px">{слово}</div>'
            f'<div class="полоса"><i style="width:{доля:.0f}%;'
            f'background:linear-gradient(90deg,var(--зелён),var(--оранж))"></i></div>'
            f'<div style="margin-top:10px">{список}</div></div>')


def _карта_канала(канал: dict) -> str:
    сколько = канал.get("в очереди", 0)
    когда = канал.get("последнее сообщение, минут назад")
    пилюля = "пилюля зелёная" if not сколько else "пилюля жёлтая"
    return (f'<div class="карта"><h2>Канал с вами</h2>'
            f'<div class="число">{сколько}</div>'
            f'<div class="{пилюля}" style="margin-top:8px">'
            f'{"всё разобрано" if not сколько else "ждут разбора"}</div>'
            f'<div class="подсказка">последнее сообщение '
            f'{html.escape(str(когда)) + " мин назад" if когда is not None else "не найдено"}</div></div>')


def _карта_машины(машина: dict, расход: dict) -> str:
    доля = машина.get("диск занято %", 0)
    # Числа расхода машинные: проценты собирает экран, а не сборщик. И если
    # замера ещё нет (сборщик ходит раз в час), карточка НАЗЫВАЕТ причину —
    # два прочерка владелец читал как «всё по нулям» (ревью 13.09.2026).
    нет_данных = расход.get("нет данных")
    доля_кэша = расход.get("доля попаданий кэша")
    попаданий = нет_данных or (f"{доля_кэша * 100:.1f}%".replace(".", ",")
                               if доля_кэша is not None else "—")
    шагов = нет_данных or расход.get("шагов")
    шагов = "—" if шагов is None else шагов
    return (f'<div class="карта"><h2>Машина и расход</h2>'
            f'<div class="число">{доля} %<span class="мелко"> диска занято</span></div>'
            f'<div class="полоса"><i style="width:{доля}%;background:{_цвет_доли(доля)}"></i></div>'
            f'<div class="строка" style="margin-top:12px">'
            f'<span class="метка">обращений за сутки</span><span>{html.escape(str(шагов))}</span></div>'
            f'<div class="строка"><span class="метка">экономия на памяти</span>'
            f'<span>{html.escape(str(попаданий))}</span></div>'
            f'<div class="строка"><span class="метка">службы</span>'
            f'<span>{html.escape(str(машина.get("системные службы", "—")))}</span></div></div>')


def _ручка(строка: dict, csrf: str) -> str:
    имя = html.escape(строка["имя"])
    пояснение = html.escape(строка.get("простыми словами", "").strip())
    сейчас = "" if строка.get("сейчас") is None else str(строка.get("сейчас"))
    # Ручка, чьё значение панели неизвестно, не притворяется настроенной:
    # серая, без кнопок, с причиной сверху (спека §10.1.4). Прежде здесь
    # печаталось слово «None», и владелец видел его как значение.
    if строка.get("состояние") == "неизвестно":
        почему = html.escape(str(строка.get("почему", "панель не смогла прочитать настройку")))
        return (f'<div class="ручка неизвестно"><div class="имя">{имя}</div>'
                f'<div class="пояснение">{пояснение}</div>'
                f'<div class="подсказка">Панель не знает: {почему}. '
                f'Переключать нечего, пока настройка не читается.</div></div>')
    опасно = ('<div class="подсказка">переключение подтверждается кодом в боте</div>'
              if строка.get("опасный") else
              f'<div class="подсказка">применяется {html.escape(строка["применяется"])}</div>')
    if строка["вид"] == "выбор":
        кнопки = []
        for значение in строка.get("значения") or []:
            з = str(значение.get("значение"))
            подпись = html.escape(str(значение.get("подпись", з)))
            выбрано = "выбрано" if з == сейчас else ""
            отключено = "disabled" if з == сейчас else ""
            кнопки.append(
                f'<form method="post" action="/kljuch">'
                f'<input type="hidden" name="csrf" value="{html.escape(csrf)}">'
                f'<input type="hidden" name="ключ" value="{html.escape(строка["ключ"])}">'
                f'<input type="hidden" name="значение" value="{html.escape(з)}">'
                f'<button class="{выбрано}" {отключено}>{подпись}</button></form>')
        управление = "".join(кнопки)
    elif строка["вид"] == "образец":
        управление = (
            f'<form method="post" action="/kljuch" class="кнопки">'
            f'<input type="hidden" name="csrf" value="{html.escape(csrf)}">'
            f'<input type="hidden" name="ключ" value="{html.escape(строка["ключ"])}">'
            f'<input type="text" name="значение" value="{html.escape(сейчас)}" '
            f'maxlength="200" autocomplete="off">'
            f'<button class="выбрано">Сохранить</button></form>'
            f'<div class="подсказка">пустое — выключено</div>')
    else:
        управление = (
            f'<form method="post" action="/kljuch" class="кнопки">'
            f'<input type="hidden" name="csrf" value="{html.escape(csrf)}">'
            f'<input type="hidden" name="ключ" value="{html.escape(строка["ключ"])}">'
            f'<input type="number" name="значение" value="{html.escape(сейчас)}" '
            f'min="{строка.get("от", 0)}" max="{строка.get("до", 100)}">'
            f'<button class="выбрано">Сохранить</button></form>'
            f'<div class="подсказка">от {строка.get("от")} до {строка.get("до")}'
            f'{" " + html.escape(строка["единица"]) if строка.get("единица") else ""}</div>')
    метка = ('<div class="подсказка">сейчас умолчание: ключа в настройках нет</div>'
             if строка.get("состояние") == "умолчание" else "")
    return (f'<div class="ручка"><div class="имя">{имя}</div>'
            f'<div class="пояснение">{пояснение}</div>'
            f'<div class="кнопки">{управление}</div>{метка}{опасно}</div>')


def _шаги(шаги: dict, csrf: str) -> str:
    """Шаги работы по уровням задачи, каждый — включаемый.

    Концов пайплайна (проверок перед выкладкой и живой пробы на бою) здесь нет
    вовсе: ими держатся инварианты, и выключателя у них не существует.
    """
    if шаги.get("нет данных"):
        return (f'<div class="карта"><h2>Шаги работы</h2>'
                f'<div class="мелко">{html.escape(шаги["нет данных"])}</div></div>')
    подписи = {"мелкая": "мелкая правка", "обычная": "обычная задача",
               "крупная": "крупная задача"}
    куски = []
    for уровень, включённые in шаги["уровни"].items():
        строки = []
        for шаг in шаги["все шаги"]:
            включён = шаг in включённые
            снят_опорой = включён and шаг not in шаги["действующие"][уровень]
            опоры = ", ".join(шаги["опоры"].get(шаг, []))
            действие = "выключить" if включён else "включить"
            строки.append(
                f'<form method="post" action="/shag">'
                f'<input type="hidden" name="csrf" value="{html.escape(csrf)}">'
                f'<input type="hidden" name="уровень" value="{html.escape(уровень)}">'
                f'<input type="hidden" name="шаг" value="{html.escape(шаг)}">'
                f'<input type="hidden" name="действие" value="{действие}">'
                f'<button class="{"выбрано" if включён else ""}" '
                f'title="{html.escape(шаги["поясняет"].get(шаг, ""))}">'
                f'{html.escape(шаг.replace("_", " "))}'
                f'{f" (выключен опорой: {html.escape(опоры)})" if снят_опорой else ""}</button></form>')
        куски.append(f'<div class="карта"><h2>{html.escape(подписи.get(уровень, уровень))}</h2>'
                     f'<div class="кнопки">{"".join(строки)}</div>'
                     f'<div class="подсказка">подсвеченные — обязательны; '
                     f'нажатие включает или выключает</div></div>')
    пояснения = "".join(
        f'<div class="строка"><span class="метка">{html.escape(ш.replace("_", " "))}</span>'
        f'<span class="мелко" style="text-align:right;max-width:60%">'
        f'{html.escape(т)}</span></div>'
        for ш, т in шаги["поясняет"].items())
    куски.append(f'<div class="карта"><h2>Что значит каждый шаг</h2>{пояснения}'
                 f'<div class="подсказка">Проверки перед выкладкой и живая проба '
                 f'на рабочем сервере выключателя не имеют вовсе — ими держится '
                 f'обещание «готово значит проверено».</div></div>')
    return "".join(куски)


def _карта_обновлений(данные: dict) -> str:
    версия = (данные.get("версия") or {}).get("коммит", "")
    подпись = f"версия {версия[:7]}" if версия else "версия ещё не записана"
    if данные.get("нет данных"):
        return (f'<div class="карта"><h2>Версия харнеса</h2>'
                f'<div class="мелко">{html.escape(данные["нет данных"])}</div>'
                f'<div class="подсказка">{html.escape(подпись)}</div></div>')
    цвет = {"есть новая версия": "var(--оранж)",
            "спросить не удалось": "var(--тихо)",
            "обновление откатилось": "var(--красн)"}.get(данные["состояние"],
                                                         "var(--зелён)")
    return (f'<div class="карта"><h2>Версия харнеса</h2>'
            f'<div class="число" style="font-size:1.1rem;color:{цвет}">'
            f'{html.escape(данные["состояние"])}</div>'
            f'<div class="мелко">{html.escape(подпись)} · проверено '
            f'{данные.get("проверено минут назад", "?")} мин назад</div>'
            f'<div class="подсказка">{html.escape(данные.get("строка", ""))}</div></div>')


def _блок_режима(режим: dict, csrf: str) -> str:
    """Кнопки режимов: нажатие зовёт /rezhim, а тот — scripts/harness-mode.py (единственного писателя)."""
    сейчас = режим["сейчас"]
    кнопки = "".join(
        f'<form method="post" action="/rezhim" class="кнопки">'
        f'<input type="hidden" name="csrf" value="{html.escape(csrf)}">'
        f'<input type="hidden" name="режим" value="{html.escape(р["имя"])}">'
        f'<button{" disabled" if р["имя"] == сейчас else ""}>{html.escape(р["имя"])}</button></form>'
        f'<div class="подсказка">{html.escape(р["смысл"])}</div>'
        for р in режим["режимы"])
    return (f'<div class="ручка"><div class="имя">Режим: {html.escape(сейчас)}</div>'
            f'<div class="пояснение">Режим решает, какие фоновые процессы работают.</div>{кнопки}</div>')


def подтвердить_режим(имя: str, доля: str, csrf: str) -> str:
    """Вопрос перед более тяжёлым режимом: «да» шлёт ту же кнопку с да=1, «нет» — назад."""
    return _страница("Сменить режим?",
                     f'<div class="ручка"><div class="имя">Включить режим «{html.escape(имя)}»?</div>'
                     f'<div class="пояснение">{html.escape(доля)}</div>'
                     f'<form method="post" action="/rezhim" class="кнопки">'
                     f'<input type="hidden" name="csrf" value="{html.escape(csrf)}">'
                     f'<input type="hidden" name="режим" value="{html.escape(имя)}">'
                     f'<input type="hidden" name="да" value="1"><button>да</button></form>'
                     f'<a href="/">нет</a></div>')


def панель(снимок: dict, ручки: list[dict], csrf: str, сообщение: str = "") -> str:
    шапка = ('<div class="шапка"><div style="display:flex;align-items:center;gap:12px">'
             '<div class="значок">✳</div><h1>Панель управления харнесом</h1></div>'
             '<div class="кнопки">'
             '<a href="/karta"><button>Карта работы</button></a>'
             '<a href="/ustrojstvo"><button>Как устроено</button></a>'
             '<a href="/processy"><button>Процессы</button></a>'
             '<a href="/puls"><button>Живая карта</button></a>'
             '<a href="/pamyat"><button>Память</button></a>'
             '<form method="post" action="/vyjti">'
             f'<input type="hidden" name="csrf" value="{html.escape(csrf)}">'
             '<button>Выйти</button></form></div></div>')
    полоска = (f'<div class="карта" style="border-color:var(--оранж);margin-bottom:14px">'
               f'{html.escape(сообщение)}</div>' if сообщение else "")
    витрина = ('<div class="сетка">'
               + _карта_работы(снимок["работа"])
               + _карта_проверок(снимок["проверки"])
               + _карта_сторожей(снимок["сторожа"])
               + _карта_канала(снимок["канал"])
               + _карта_машины(снимок["машина"], снимок["расход"])
               + _карта_обновлений(снимок.get("обновления", {"нет данных": "нет данных"}))
               + '</div>')
    заголовок_шагов = ('<h2 style="font-size:1rem;color:var(--тихо);margin:22px 2px 12px">'
                       'Как я работаю над задачей</h2>')
    экран_шагов = ('<div class="сетка">' + _шаги(снимок.get("шаги", {}), csrf)
                   + '</div>')
    заголовок_ручек = ('<h2 style="font-size:1rem;color:var(--тихо);margin:22px 2px 12px">'
                       'Чем можно управлять</h2>')
    блок_режима = _блок_режима(снимок["режим"], csrf) if снимок.get("режим") else ""
    список = ('<div class="сетка">' + блок_режима
              + "".join(_ручка(с, csrf) for с in ручки) + '</div>')
    низ = (f'<div class="подсказка" style="margin:18px 2px">Снято в '
           f'{html.escape(снимок["снято"])}. Опасные переключатели спрашивают '
           f'подтверждение в боте — даже с открытой панелью их нельзя переключить '
           f'без доступа к вашему чату.</div>')
    return _страница("Панель харнеса", шапка + полоска + витрина +
                     заголовок_шагов + экран_шагов +
                     заголовок_ручек + список + низ)


def память(список: dict, csrf: str, искать: str = "", сообщение: str = "") -> str:
    """Список записей памяти: поиск, признак набора, переход к правке."""
    if список.get("нет данных"):
        тело = f'<div class="карта">{html.escape(список["нет данных"])}</div>'
        return _страница("Память харнеса", тело)
    строки = []
    for з in список["строки"]:
        пилюля = ('<span class="пилюля зелёная">в наборе новой установки</span>'
                  if з["в наборе"] else '<span class="пилюля">только здесь</span>')
        действие = "исключить" if з["в наборе"] else "включить"
        строки.append(
            f'<div class="ручка"><div class="имя">'
            f'<a href="/pamyat?имя={html.escape(з["имя"])}" '
            f'style="color:inherit">{html.escape(з["имя"])}</a></div>'
            f'<div class="пояснение">{html.escape(з["тема"] or "—")}</div>'
            f'<div class="кнопки">{пилюля}'
            f'<form method="post" action="/nabor">'
            f'<input type="hidden" name="csrf" value="{html.escape(csrf)}">'
            f'<input type="hidden" name="имя" value="{html.escape(з["имя"])}">'
            f'<input type="hidden" name="действие" value="{действие}">'
            f'<button>{действие} в набор</button></form>'
            f'<span class="мелко">{з["знаков"]} знаков</span></div></div>')
    полоска = (f'<div class="карта" style="border-color:var(--оранж);margin-bottom:14px">'
               f'{html.escape(сообщение)}</div>' if сообщение else "")
    шапка = ('<div class="шапка"><div style="display:flex;align-items:center;gap:12px">'
             '<div class="значок">✳</div><h1>Память харнеса</h1></div>'
             '<a href="/"><button>На панель</button></a></div>')
    поиск = (f'<form method="get" action="/pamyat" class="кнопки" '
             f'style="margin:0 2px 14px">'
             f'<input type="text" name="искать" value="{html.escape(искать)}" '
             f'placeholder="искать по словам" '
             f'style="font:inherit;flex:1;min-width:12rem;padding:8px 14px;'
             f'border-radius:99px;border:1px solid var(--рамка);'
             f'background:var(--карта2);color:var(--текст)">'
             f'<button class="выбрано">Найти</button></form>')
    сводка = (f'<div class="карта" style="margin-bottom:14px">'
              f'<div class="число">{len(список["строки"])}'
              f'<span class="мелко"> из {список["всего"]} записей</span></div>'
              f'<div class="подсказка">В наборе новой установки: '
              f'{список["в наборе"]}. Эти записи достанутся новому харнесу, '
              f'когда его поставят с нуля.</div></div>')
    return _страница("Память харнеса",
                     шапка + полоска + поиск + сводка +
                     '<div class="сетка">' + "".join(строки) + '</div>')


def правка_записи(запись: dict, csrf: str) -> str:
    if запись.get("нет данных"):
        return _страница("Запись памяти",
                         f'<div class="карта">{html.escape(запись["нет данных"])}</div>')
    шапка = ('<div class="шапка"><div style="display:flex;align-items:center;gap:12px">'
             '<div class="значок">✳</div>'
             f'<h1>{html.escape(запись["имя"])}</h1></div>'
             '<a href="/pamyat"><button>К списку</button></a></div>')
    форма = (f'<form method="post" action="/pamyat">'
             f'<input type="hidden" name="csrf" value="{html.escape(csrf)}">'
             f'<input type="hidden" name="имя" value="{html.escape(запись["имя"])}">'
             f'<textarea name="текст" rows="24" style="width:100%;font:14px/1.5 '
             f'ui-monospace,SFMono-Regular,Menlo,monospace;padding:14px;'
             f'border-radius:16px;border:1px solid var(--рамка);'
             f'background:var(--карта2);color:var(--текст)">'
             f'{html.escape(запись["текст"])}</textarea>'
             f'<div class="кнопки" style="margin-top:12px">'
             f'<button class="выбрано">Сохранить</button>'
             f'<span class="подсказка">прежний текст уходит в копию, '
             f'правка сама попадёт в хранилище кода</span></div></form>')
    return _страница(запись["имя"], шапка + f'<div class="карта">{форма}</div>')

ПОДПИСИ_ВИДОВ = {
    "демон": ("Работают сами по расписанию",
              "Никто их не запускает: следят за машиной, памятью, рабочими "
              "окнами и копиями данных."),
    "хук": ("Срабатывают прямо во время работы",
            "Перехватывают момент, когда я запускаю команду, пишу файл или "
            "заканчиваю ход."),
    "гейт": ("Проверки перед записью и выкатом",
             "Красная проверка останавливает работу — в этом её смысл."),
    "скил": ("Правила шагов работы",
             "Пошаговые инструкции: как принять задачу, описать её, проверить "
             "и закрыть."),
}


def _механизм(строка: dict) -> str:
    return (f'<div class="ручка"><div class="имя">{html.escape(строка["имя"])}</div>'
            f'<div class="пояснение">{html.escape(строка["роль"])}</div>'
            f'<div class="пояснение" style="margin-top:8px">'
            f'<b>Когда:</b> {html.escape(строка["когда"])}<br>'
            f'<b>Без него:</b> {html.escape(строка["без него"])}<br>'
            f'<b>Что пишет:</b> {html.escape(строка["пишет"])}</div>'
            f'<div class="мелко" style="margin-top:8px">'
            f'{html.escape(строка["файл"])}</div></div>')


def устройство(данные: dict, искать: str = "") -> str:
    """Экран «как всё устроено»: тот же реестр, что и в документе."""
    шапка = ('<div class="шапка"><div style="display:flex;align-items:center;gap:12px">'
             '<div class="значок">✳</div><h1>Как устроен харнес</h1></div>'
             '<a href="/"><button>На панель</button></a></div>')
    if данные.get("нет данных"):
        return _страница("Устройство харнеса",
                         шапка + f'<div class="карта">'
                         f'{html.escape(данные["нет данных"])}</div>')
    поиск = (f'<form method="get" action="/ustrojstvo" class="кнопки" '
             f'style="margin:0 2px 14px">'
             f'<input type="text" name="искать" value="{html.escape(искать)}" '
             f'placeholder="искать по словам" '
             f'style="font:inherit;flex:1;min-width:12rem;padding:8px 14px;'
             f'border-radius:99px;border:1px solid var(--рамка);'
             f'background:var(--карта2);color:var(--текст)">'
             f'<button class="выбрано">Найти</button></form>')
    сводка = (f'<div class="карта" style="margin-bottom:14px">'
              f'<div class="число">{данные["найдено"]}'
              f'<span class="мелко"> из {данные["всего"]} частей</span></div>'
              f'<div class="подсказка">Каждая часть описана в одном месте, '
              f'и проверка не даёт списку отстать от того, что есть на самом '
              f'деле.</div></div>')
    разделы = []
    for группа in данные["группы"]:
        заголовок, пояснение = ПОДПИСИ_ВИДОВ.get(
            группа["вид"], (группа["вид"], ""))
        разделы.append(
            f'<h2 style="font-size:1rem;color:var(--тихо);margin:22px 2px 6px">'
            f'{html.escape(заголовок)} — {len(группа["строки"])}</h2>'
            f'<div class="подсказка" style="margin:0 2px 12px">'
            f'{html.escape(пояснение)}</div>'
            f'<div class="сетка">'
            + "".join(_механизм(с) for с in группа["строки"]) + '</div>')
    return _страница("Устройство харнеса",
                     шапка + поиск + сводка + "".join(разделы))
