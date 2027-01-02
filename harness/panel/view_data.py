"""Данные прежних страниц для нового вида: тот же адрес и тот же вход, а ответ — JSON, если его просит Accept.

Доступ судит server.py одной проверкой на все адреса этого модуля: подписи Telegram и пропуска зрителя здесь
мало, нужен вход в панель. Записи тут нет: её двери — МАРШРУТЫ службы, одни на обе панели.

Числа процессов считает тот же код, что рисует прежнюю страницу (vid.py), чтобы две панели не разошлись.
"""
import datetime as dt
import urllib.parse

import agents_view
import letters
import overview
import process_state
import state
import task_manager
import token_spend
import vid

VERSION = 1                 # версия формата: страница и служба обновляются порознь
HEADERS = {"Cache-Control": "no-store", "Vary": "Accept"}
PAGE = 30                   # строк устройства за раз: группа проверок — больше тысячи записей
TONES = {"зелёная": "green", "красная": "red", "жёлтая": "amber"}
LIBRARY_STATES = {"идёт": ("включён", "green"), "погашен": ("погашен выключателем", "amber"), "снят": ("снят", "red"),
                  "вне": ("вне выключателя", None)}


def asked(accept: str | None) -> bool:
    """Браузер, открывая страницу, application/json не называет: ему прежняя страница."""
    return "application/json" in (accept or "")


def signed(body: dict) -> dict:
    """Версия формата и имя копии — в каждом ответе: по ним ответы разных копий различимы."""
    return {"v": VERSION, "копия": state.copy_name(), **body}


def live(body: dict) -> dict:
    """Ответ, собранный прямо сейчас: полное время снимка, чтобы открытая страница сама увидела, что он состарился."""
    return signed({**body, "снято": _now()})


def _now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _lost(reason: str, code: int = 404) -> tuple:
    return code, {"нет данных": reason}


# ── доска ────────────────────────────────────────────────────────────────────

KEYS = ("id", "хеш")         # по ним сверяют и открывают: их текст не правится


def _no_addresses(node):
    """Адреса серверов из журналов и писем на экран не едут. Путь бумаги тоже: странице довольно знать, что она есть."""
    if isinstance(node, dict):
        return {key: value if key in KEYS else bool(value) if key == "путь" else _no_addresses(value) for key, value in node.items()}
    if isinstance(node, list):
        return [_no_addresses(item) for item in node]
    return overview.hide_addresses(node) if isinstance(node, str) else node


def _card(task: dict) -> dict:
    """Карточка для списка: слова, журнал и коммиты полутора тысяч задач — это мегабайты, они едут с задачей."""
    steps = [step for step in task.get("шаги") or [] if isinstance(step, dict)]
    named = lambda done: [step.get("шаг") for step in steps if step.get("есть") is done]  # noqa: E731
    return {"id": task.get("id"), "название": task.get("название"), "колонка": task.get("колонка"),
            "пилюли": task.get("пилюли") or [], "пройдены": named(True), "не_пройдены": named(False)}


def _board(rest: list, params: dict) -> tuple:
    """/karta — доска; /karta/<id> — задача; /karta/<id>/fajl?n= — бумага."""
    shot = state.board()
    if "нет данных" in shot:
        return _lost(shot["нет данных"], 503)
    if not rest:
        return 200, {**{key: shot.get(key) for key in ("снято", "беда", "направление", "архив", "счёт")}, "устарел": shot["устарела"],
                     "колонки": shot.get("колонки") or [], "задачи": [_no_addresses(_card(task)) for task in shot["задачи"] if isinstance(task, dict)]}
    task = state.find_task(shot, urllib.parse.unquote(rest[0]))
    if task is None or rest[1:] not in ([], ["fajl"]):
        return _lost("Такой задачи на доске нет")
    if rest[1:]:
        code, text = state.read_paper(task, params.get("n", ""))
        return (200, {"текст": overview.hide_addresses(text)}) if code == 200 else _lost(text, code)
    return 200, {"снято": shot.get("снято"), "задача": _no_addresses(task), "комментарии": state.comments(task["id"]), "предел": state.comment_limit()}


# ── память и устройство ──────────────────────────────────────────────────────

def _memory(rest: list, params: dict) -> tuple:
    if params.get("имя"):
        note = state.запись(params["имя"])
        return _lost(note["нет данных"]) if "нет данных" in note else (200, note)
    found = state.память(params.get("искать", ""))
    return _lost(found["нет данных"], 503) if "нет данных" in found else (200, {"снято": _now(), **found})


def _harness(rest: list, params: dict) -> tuple:
    """Группы частями: `вид` — одна группа, `с` — с какой строки."""
    found = state.устройство(params.get("искать", ""))
    if "нет данных" in found:
        return _lost(found["нет данных"], 503)
    start = int(params["с"]) if params.get("с", "").isdecimal() else 0
    groups = []
    for group in found["группы"]:
        if params.get("вид", group["вид"]) == group["вид"]:
            name, meaning = vid.ПОДПИСИ_ВИДОВ.get(group["вид"], (group["вид"], ""))
            groups.append({"вид": group["вид"], "имя": name, "смысл": meaning, "число": len(group["строки"]),
                           "строки": group["строки"][start:start + PAGE]})
    return 200, {"снято": _now(), "всего": found["всего"], "найдено": found["найдено"], "группы": groups}


# ── процессы ─────────────────────────────────────────────────────────────────

def _block(source: dict, build) -> dict:
    """Беда одного блока названа и остальных не роняет."""
    made = {} if "нет данных" in source else state._section(build)
    return {"беда": source.get("нет данных") or made.get("нет данных"), **made}


def _library_card(card: dict) -> dict:
    word, tone = LIBRARY_STATES.get(card["состояние"], (card["статус"], "amber"))
    kept = ("id", "название", "класс", "запуск", "расписание", "что_делает", "шаги", "когда", "без_него", "файлы", "исключение")
    return {**{key: card[key] for key in kept}, "состояние": card["состояние"], "слово": f"погашен: {card['режим']}" if card["режим"] else word,
            "тон": "amber" if card["режим"] else tone, "замер": vid._p_measure(card["замер"])}


def _library(library: dict) -> dict:
    return {"ключ": library["ключ"], "исключений": library["исключений"], "записи": [_library_card(card) for card in library["записи"]]}


def _state_words(shown: dict | None, now: float) -> dict | None:
    if shown is None:
        return None
    running = shown["kind"] == "on_demand" and shown["running_n"]
    slow = shown["source"] in ("docker", "витрина диспетчера") and shown["checked"]
    notes = [shown["why"][:vid.PROCESS_WHY_LIMIT], f"проверено {round((now - shown['checked']) / 60)} мин назад" if slow else ""]
    return {"слово": f"идёт: {shown['running_n']}" if running else process_state.LABELS[shown["value"]],
            "тон": TONES.get(vid.PROCESS_STATE_COLORS.get(shown["value"])), "почему": ", ".join(note for note in notes if note)}


def _runs_words(entry: dict, window: str, schedule: str, now: float) -> tuple:
    """(когда работал, когда пойдёт) словами; None — сказать нечего."""
    shown, count = entry["state"] or {}, (entry["long"] or {}).get("запусков")
    kind, since = shown.get("kind"), shown.get("since")
    done = [f"{vid._p_number(count)} за {window}"] if count is not None else []
    if kind == "constant":
        word = {"running": "работает", "stopped": "не запущен"}.get(shown["value"])
        return (word + (f" с {dt.datetime.fromtimestamp(since):%d.%m %H:%M}" if since else "") if word else None), None
    if kind == "boot":
        return (f"при загрузке {process_state.clock(since, now)}" if since else None), None
    if kind != "scheduled":
        return ", ".join(done) or None, None
    if shown["last_run"]:
        done.append(vid._p_last_run(shown["last_run"], now))
    if skipped := (entry["long"] or {}).get("пропусков"):
        done.append(f"пропусков {vid._p_number(skipped)}")
    upcoming = f"{vid._p_when(shown['next_run'], now)}, {schedule}".rstrip(", ") if shown["next_run"] else shown["next_note"]
    return ", ".join(done) or None, upcoming or None


def _cost_row(entry: dict, context: dict) -> dict:
    long, short, now = entry["long"] or {}, entry["now"] or {}, context["now"]
    accuracy = long.get("точность") or {}
    ran, upcoming = _runs_words(entry, context["window"], context["schedules"].get(entry["id"], ""), now)
    broken = {key: entry[key] is not None and vid._p_broken(entry[key], context["covered"][key], context["cores"]) for key in ("now", "long")}
    return {"id": entry["id"], "название": vid._p_name(entry["id"], context["names"]), "члены": entry.get("members"),
            "состояние": _state_words(entry["state"], now), "запуски": ran, "дальше": upcoming, "первым": vid._p_protected(entry),
            "ядра_сейчас": None if broken["now"] else short.get("доля_ёмкости_проц"),
            "ядра": None if broken["long"] else long.get("доля_ёмкости_проц"), "сбой": broken["long"] or broken["now"],
            "память_мб": long.get("память_пик_мб"), "запусков": long.get("запусков"), "токены": long.get("токены"),
            "токены_проц": long.get("доля_токенов_проц"), "оценка": accuracy.get("сервер") == "≈", "оценка_токенов": accuracy.get("токены") == "≈"}


def _bars(rows: list, names: dict) -> list:
    """Верхние восемь по каждой мере и сколько осталось за ними."""
    made = []
    for _, title, field, unit in vid.PROCESS_BARS:
        rated = sorted((row for row in rows if row.get(field)), key=lambda row: -row[field])
        tail = rated[vid.PROCESS_BARS_SHOWN:]
        made.append({"имя": title, "единица": unit, "ещё": len(tail), "ещё_сумма": sum(row[field] for row in tail),
                     "строки": [{"название": vid._p_name(row["id"], names), "значение": row[field]} for row in rated[:vid.PROCESS_BARS_SHOWN]]})
    return made


def _window(view: dict, key: str, states: dict, shared: dict) -> dict:
    label, name = vid.PROCESS_WINDOWS[key]
    window = view["окна"].get(label) or {}
    rows, covered = window.get("строки") or [], window.get("покрытие_ч")
    failed = [row for row in rows if vid._p_broken(row, covered, shared["cores"])]
    good = [row for row in rows if row not in failed]
    context = {**shared, "window": name, "covered": {"now": (view["окна"].get(vid.PROCESS_NOW_WINDOW) or {}).get("покрытие_ч"), "long": covered}}
    entries = vid._p_order(vid._p_rollup(vid._p_entries(view, {"okno": key}, states), shared["names"]), "")
    unsorted = [{"имя": unit.replace("_", " "), "доля": share} for unit, share in vid._p_unmarked(view, window, rows).items() if share is not None]
    return {"имя": name, "покрытие_ч": covered, "часов": vid.PROCESS_WINDOW_HOURS[label], "ядра": vid._p_sum(good, "доля_ёмкости_проц"),
            "память_мб": window.get("память_пик_мб"), "запусков": vid._p_sum(rows, "запусков"), "пропусков": vid._p_sum(rows, "пропусков"),
            "токены": vid._p_sum(rows, "токены"), "отброшено": window.get("отброшено_строк", view.get("отброшено_строк")),
            "сбой": [vid._p_name(row["id"], shared["names"]) for row in failed], "полосы": _bars(good, shared["names"]),
            "строки": [_cost_row(entry, context) for entry in entries], "не_разобрано": unsorted}


def _cost(view: dict, states: dict, shared: dict) -> dict:
    taken, age = vid._p_age(view, shared["now"])
    check, trouble = view.get("сверка") or {}, states.get("нет данных")
    return {"снято": view.get("снято"), "устарел": taken is None or age > process_state.PROCESS_STALE_MIN, "беда_состояний": trouble,
            "расхождение_токенов": check.get("расхождение_токенов"), "без_метки_проц": check.get("без_метки_проц"),
            "окна": [_window(view, key, {} if trouble else states, shared) for key in vid.PROCESS_WINDOWS]}


def _outcome(code, card: dict, limit: int) -> dict:
    if code is None:
        return {"слово": "без кода", "тон": None}
    value, why = process_state.exit_state(card, code, limit)
    return {None: {"слово": "успешно", "тон": "green"}, "skipped": {"слово": f"пропущен: {why}", "тон": "amber"}}.get(value, {"слово": why, "тон": "red"})


def _checks(checks: dict, cards: dict) -> dict:
    limit = process_state.limit_code()
    return {"срез": checks["срез"], "таймеры": [
        {**timer, "прогоны": [{**run, "исход": _outcome(run["rc"], cards.get(timer["id"], {}), limit)} for run in timer["прогоны"]]}
        for timer in checks["таймеры"]]}


def _processes(rest: list, params: dict) -> tuple:
    data = state.processes()
    library, view, checks = data["библиотека"], data["диспетчер"], data["проверки"]
    cards = {card["id"]: card for card in library.get("записи") or []}
    shared = {"now": data["снято"], "cores": data["ядер"], "names": data["названия"],
              "schedules": {ident: card["расписание"] for ident, card in cards.items()}}
    return 200, {"снято": _now(), "библиотека": _block(library, lambda: _library(library)),
                 "расходы": _block(view, lambda: _cost(view, data["состояния"], shared)),
                 "проверки": _block(checks, lambda: _checks(checks, cards))}


# ── вход модуля ──────────────────────────────────────────────────────────────

ROOTS = {"karta": _board, "pamyat": _memory, "ustrojstvo": _harness, "processy": _processes, "perepiska": letters.answer,
         "task-manager": task_manager.answer, "tokens": token_spend.answer, "agenty": agents_view.answer}


def find(path: str):
    """(обработчик, остаток пути) или None — адрес не наш. Глубже первого звена бывает только доска."""
    root, *rest = path.strip("/").split("/")
    return (ROOTS[root], rest) if root in ROOTS and (root == "karta" or not rest) else None


def answer(found: tuple, query: str) -> tuple:
    build, rest = found
    code, body = build(rest, {key: values[0] for key, values in urllib.parse.parse_qs(query).items()})
    return code, signed(body)
