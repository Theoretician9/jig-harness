# Часть scripts/update_impact.py: отчёт владельцу и память о сказанном.
# Исполняется в пространстве имён update_impact.py (exec), а не импортом: имена частей и точки
# входа общие, порядок частей — кортеж PARTS точки входа.

# ── отчёт владельцу (§7) ────────────────────────────────────────────────────
REPORT_LIMIT = 700
REPORT_HEAD = "Обновления на сегодня."
NO_DOOR = "Пока ставить нечем: ждёт двери установки."
# Режим SYSTEM_UPDATE_MODE не читается: до Ф3 двери установки нет, и ask/auto обязаны вести себя как manual (§5).
def code_fix_names(record):
    """Имена, из-за которых класс «правка_кода»: подтверждённые моделью (строка 3), иначе из ломающих пунктов (строка 2)."""
    return record["подтверждено_моделью"] or sorted({h["имя"] for h in fresh_breaking(record)})


def code_fix_action(record):
    names = code_fix_names(record)
    touched = f"Задевает наш код: {names_shown(names)}. " if names else ""
    return f"{touched}Сначала правка кода; карточку завести не удалось."


def names_shown(names, limit=3):
    return ", ".join(names[:limit]) + (f" и ещё {len(names) - limit}" if len(names) > limit else "")


ACTIONS = {
    "поставит_ночью": lambda r: "Ночные заплатки должны были поставить её сами, а она ждёт.",
    "сейчас_без_перезапуска": lambda r: f"Ставить без перезапуска. {NO_DOOR}",
    "с_перезапуском_сессии": lambda r: f"Ставить с перезапуском сессии. {NO_DOOR}",
    "с_перезапуском_службы": lambda r: f"Поставить и перезапустить {r['перезапуск'].partition(':')[2]} — заглушка: "
                                       "машина пока не ставит сама.",
    "в_окно_перезагрузки": lambda r: "Поставится перезагрузкой в окне смены сессии.",
    "правка_кода": code_fix_action,
    "отложить": lambda r: f"Отложено: {r['причина']}.",
}


def patches(record):
    return [entry for entry in record["записи"] if "безопасность" in entry["классы"]]


def security_age(record, row, today):
    """Суток от самой ранней заплатки: обычный выпуск, вышедший раньше неё, дыру не открывал."""
    released = min((e["выход"] for e in patches(record) if e.get("выход")), default=record["выход_по"])
    if released:
        return (today - sf.dt.date.fromisoformat(released[:10])).days
    return (row or {}).get("суток_отставания") or 0


def what_changed(record):
    classes = record["классы"]
    word = ("заплатка безопасности" if "безопасность" in classes else "ломающие изменения" if "ломающее" in classes
            else "новые возможности" if "новое" in classes else "исправления")
    released = f" (вышла {record['выход_по'][8:10]}.{record['выход_по'][5:7]})" if record["выход_по"] else ""
    return word + released


def news_of_run(record, when):
    """Что стало известно именно в этом прогоне: переходы §6 говорят ОДИН раз — в прогон, где поле поставлено."""
    return {field for field in ("не_вместилось_с", "модель_отказала_с")
            if record.get(field) and record[field] == when}


def in_map(record):
    """Правка кода с карточкой в карте — работа агента: смена берёт её из карты, напоминание «ждёт правки
    кода N суток» остаётся в разборе. Владельцу о ней не пишем — решать ему нечего."""
    return record["класс"] == "правка_кода" and bool(record["карточка"])


class Topic(NamedTuple):
    """Повод написать владельцу: одна часть, одна причина."""
    name: str                       # «часть: повод» — имя записи в сказано.json
    keys: list                      # о чём именно: новое здесь — новое сообщение
    line: str
    repeats: bool = False           # не закрыто — напоминать


def hole_text(record, age):
    since = f"открыта {age} {sf.plural(age, 'сутки', 'суток', 'суток')}"
    if record["класс"] == "поставит_ночью":
        return f"дыра безопасности {since}. Ночные заплатки должны были поставить её сами, а она ждёт."
    if in_map(record):
        return f"дыра безопасности {since}. Сначала правка нашего кода, она в работе."
    if record["класс"] in ("отложить", "правка_кода", "в_окно_перезагрузки"):
        return f"дыра безопасности {since}. {ACTIONS[record['класс']](record)}"
    return f"дыра безопасности {since}. Сервер пока не умеет ставить это сам."


def part_topics(record, age, today):
    """Заплатка ждёт дольше суток (ночная — двух) или двое суток не читается, правка кода без карточки, снятое
    моделью ломающее, стойкий сбой разбора. Открытая карточка гасит работу агента, но не дыру. Ключ — записи
    журнала, а не версия части: у Claude Code она меняется почти каждый день, а счётчик заплаток замера у пакета apt
    бывает только 0 или 1."""
    name, touched = record["имя"], sorted({hit["запись"] for hit in record["задетые"]})
    topics = []
    if "безопасность" in record["классы"] and age > (2 if record["класс"] == "поставит_ночью" else 1):
        topics.append(Topic(f"{name}: заплатка", [e["версия"] for e in patches(record)],
                            f"{name}: {hole_text(record, age)}", repeats=True))
    elif record["класс"] == "правка_кода" and not in_map(record):
        topics.append(Topic(f"{name}: правка кода", touched, f"{name}: {what_changed(record)}. {code_fix_action(record)}"))
    unread = record.get("не_прочитано")
    if unread and (today - dt_date.fromisoformat(unread["с"][:10])).days >= 2:
        topics.append(Topic(f"{name}: не прочитано", [record["по"]], f"{name}: не смог проверить: заплатка безопасности "
                                                                     f"вышла, а журнал изменений не читается ({unread['причина']}).",
                            repeats=True))
    if record["снято_моделью"] > 0 and not in_map(record):
        broken = sorted({hit["запись"] for hit in record["задетые"] if hit["ломающий"]})
        topics.append(Topic(f"{name}: снято моделью", broken, f"{name}: ломающее с нашим именем, модель сочла "
                                                              f"не о нас: {record['снято_моделью']}."))
    for field, text in (("модель_отказала_с", "второй день подряд модель не разбирает журнал: до новой записи разбор идёт без неё"),
                        ("не_вместилось_с", record["причина"])):
        if record.get(field):
            stuck = (record.get("стойкие_сбои") or {}).get(field) or [record[field]]
            topics.append(Topic(f"{name}: {field}", stuck, f"{name}: {text}."))
    return topics


def is_due(topic, told, today, period):
    """Писать ли о поводе. Запись чужой формы — не сказано: лишнее сообщение лучше тишины о дыре."""
    try:
        fresh = set(topic.keys) - set(told["ключ"])
        silent = (today - dt_date.fromisoformat(told["когда"])).days
    except (KeyError, TypeError, ValueError):
        return True
    return bool(fresh) or topic.repeats and not 0 <= silent < period


def part_line(record, age, when):
    """Строка карточки на рассмотрение; владельцу идут поводы (part_topics)."""
    news = news_of_run(record, when)
    if in_map(record) or record["класс"] == "поставит_ночью" and not part_topics(record, age, dt_date.fromisoformat(when[:10])):
        return None
    if (record["класс"] == "отложить" and "безопасность" not in record["классы"] and not record["снято_моделью"]
            and not news):
        return None
    line = f"{record['имя']}: {what_changed(record)}. {ACTIONS[record['класс']](record)}"
    if record["смена_закрепления"]:
        line += f" Ставить = менять {record['смена_закрепления']} в паспорте."
    if record["снято_моделью"]:
        line += f" Ломающее с нашим именем, модель сочла не о нас: {record['снято_моделью']}."
    if "модель_отказала_с" in news:
        line += " Второй день подряд модель не разбирает журнал: до новой записи разбор идёт без неё."
    card = record["карточка"] or record.get("карточка_рассмотрения")
    return line + (f" Карточка {card}." if card else "")


def report_text(lines):
    """(нумерованные строки в пределе 700 знаков, сколько влезло); не влезшие — счётом «и ещё N»."""
    text, shown = REPORT_HEAD, 0
    for number, line in enumerate(lines, 1):
        rest = len(lines) - number
        candidate = f"{text}\n{number}. {line}"
        if len(candidate) + (len(f"\nи ещё {rest}.") if rest else 0) > REPORT_LIMIT:
            break
        text, shown = candidate, number
    return text + (f"\nи ещё {len(lines) - shown}." if shown < len(lines) else ""), shown


def report_topics(result, measurement, now):
    rows, today = {r["имя"]: r for r in measurement["части"]}, now.date()
    night = result.get("ночь") or {}
    topics = []
    if night and not night.get("известно"):
        reason = str(night.get("причина"))
        topics.append(Topic("ночные заплатки", [reason], f"{NIGHT_UNKNOWN}: {reason}.", repeats=True))
    unknown = sf.long_unknown(measurement, now)
    if unknown:
        topics.append(Topic("не измеряется", unknown, f"не могу проверить обновления больше {sf.UNKNOWN_DAYS} суток: "
                                                      f"{names_shown(unknown)}.", repeats=True))
    for record in result.get("части", []):
        if record.get("класс"):
            topics += part_topics(record, security_age(record, rows.get(record["имя"]), today), today)
    return topics


def told_path(stack_dir):
    return stack_dir / "сказано.json"


def read_told(stack_dir):
    try:
        told = sf.read_state_file(told_path(stack_dir))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {}
    return told if isinstance(told, dict) else {}


def report_dirs():
    env = sf.build_env()
    stack_dir = Path(os.environ.get("HARNESS_LOG_DIR") or env.log_dir) / "stack"
    return env, stack_dir, stack_dir / "отчёт-готов.json"


def command_report():
    env, stack_dir, ready = report_dirs()
    result = sf.read_state_file(stack_dir / "разбор.json")
    if result is None:
        print("молчу: разбора нет")
        return 3
    measurement = sf.read_state_file(stack_dir / "замер.json") or {"части": []}
    today = env.ctx.now.date()
    # Открытая дыра — первой: в предел знаков прочие поводы встают после неё.
    topics = sorted(report_topics(result, measurement, env.ctx.now), key=lambda topic: not topic.repeats)
    period, told = load_rules(rules_path()).settings["отчёт"]["напомнить_суток"], read_told(stack_dir)
    due = [topic for topic in topics if is_due(topic, told.get(topic.name), today, period)]
    if not due:
        print(f"молчу: {'всё уже сказано' if topics else 'решать нечего'}")
        return 3
    held = sf.hold_reason(env, "pause.py", "limit_mark.py")
    if held:
        print(f"отложено: {held}")
        return 3
    text, shown = report_text([topic.line for topic in due])
    sf.write_json_atomic(ready, {topic.name: {"ключ": topic.keys, "когда": today.isoformat()} for topic in due[:shown]})
    print("шлю: отчёт об обновлениях")
    print(text)
    return 0


def command_told():
    """Отчёт доставлен: названное в нём — сказано. Не влезшее и недоставленное придёт следующим прогоном."""
    _, stack_dir, ready = report_dirs()
    named = sf.read_state_file(ready)
    if named is None:
        print("отмечать нечего: отчёта не было")
        return 0
    sf.write_json_atomic(told_path(stack_dir), {**read_told(stack_dir), **named})
    ready.unlink()
    print(f"запомнено поводов: {len(named)}")
    return 0
