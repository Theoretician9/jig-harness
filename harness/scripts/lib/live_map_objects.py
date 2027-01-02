# Часть scripts/live-map.py: объекты: владелец, смена, задачи, машина, топливо.
# Исполняется в пространстве имён live-map.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции сборщика в пробе видна каждой части.


def owner_object(item, col, now):
    """Владелец: вопросы без ответа и срока — плашка; когда писал и когда ответили."""
    asks = len(pending_asks(col.day, now))
    item["состояние"] = "waiting" if asks else "owner"
    item["плашка"] = f"ждёт твоей кнопки: {asks}" if asks else None
    day = col.day
    if day["inbox"]:
        item["строки"].append(f"последнее письмо {minutes_ago(day['inbox'], now)}")
    if day["sent"]:
        item["строки"].append(f"последний ответ {minutes_ago(day['sent'], now)}")
    return item


# События rotation, которые не толчки, но решают, идёт ли замена смены.
REPLACE_MARKS = ("rotation_flag_set", "agent_restarted", "work_resumed")
SILENCE_KICKS = ("pulse_kick", "silence_kick")


def shift_lead(table):
    """Ведущие события смены: строки rotation таблицы, приписанные объекту shift."""
    return {name for row in table.get("журналы_объектов") or []
            if row.get("объект") == "shift" and row.get("журнал") == "rotation" for name in row.get("события") or []}


@functools.lru_cache(maxsize=1)
def panel_session(_now):
    """Живая сессия главной панели по реестру Claude (тот же судья, что у warden); пусто — не узнана.
    Обход процессов дорог, поэтому один на снимок: ключ кэша — его момент."""
    return agent_processes.session_of_tmux(conf_value("TMUX_SESSION", "agent"))


def shift_session(rows, now):
    """Сессия Смены: сессия главной панели; её не узнать или её строк нет — сессия последнего
    ведущего события."""
    panel = panel_session(now)
    if any(r["сессия"] == panel for r in rows):
        return panel
    return max(rows, key=lambda r: parse_ts(r["ts"]))["сессия"]


def session_count(item, col, session):
    """Число, «за_час» и «последнее» Смены: толчки её сессии вместе с толчками без сессии."""
    key = f"{item['id']}#{session}"
    total = item["за_час"] + hour_total(col.hour["объекты"].get(key) or {})
    own, mine = item["последнее"], col.recent["объекты"].get(key)
    last = max((x for x in (own, mine) if x), key=lambda x: parse_ts(x["ts"]), default=None)
    item.update({"число": total, "за_час": total,
                 "последнее": {"ts": last["ts"], "фраза": last["фраза"]} if last else None})


def shift_object(item, col, now):
    """Смена: сессия и её начало, режим, замена и молчание владельцу."""
    lead = shift_lead(col.objects)
    rows = [r for r in col.shift["rows"] if r["событие"] in lead]
    if not rows:
        return item
    session = shift_session(rows, now)
    session_count(item, col, session)
    rows = [r for r in rows if r["сессия"] == session]
    started = col.shift["starts"].get(session) or min((r["ts"] for r in rows), key=parse_ts)
    marks = [r for r in col.shift["rows"] if r["событие"] in REPLACE_MARKS]
    replacing = bool(marks) and max(marks, key=lambda r: parse_ts(r["ts"]))["событие"] == "rotation_flag_set"
    kicks = [r["ts"] for r in rows if r["событие"] in SILENCE_KICKS]
    sent = col.day["sent"]
    silent = bool(kicks) and (not sent or (parse_ts(max(kicks, key=parse_ts)) - parse_ts(sent)).total_seconds()
                              > setting("LIVE_MAP_SILENT_S", 1800))
    mode = col.shift["mode"]
    item["внутри"] = {"сессия": session, "с": started, "замена": replacing,
                      "режим": mode and mode["режим"], "задач": mode and mode["задач"]}
    begun = parse_ts(started).astimezone()
    stamp = "%H:%M" if begun.date() == now.date() else "%d.%m %H:%M"
    item["строки"].append(f"смена {session[:8]} с {begun.strftime(stamp)}")
    if mode:
        item["строки"].append(f"режим: {mode['режим']}, задач {mode['задач']}")
    if item["последнее"]:
        item["строки"].append(f"последний толчок {minutes_ago(item['последнее']['ts'], now)}")
    item["состояние"] = "error" if silent else "waiting" if replacing else "active"
    return item


def status_moves(old, new):
    """Переходы статуса карточек между двумя разрезами {id: статус}; первый разрез — не переход."""
    return [(key, old.get(key), status) for key, status in new.items() if old and old.get(key) != status]


def status_column(statuses, status):
    return (statuses.get(status) or {}).get("колонка", "прочее")


def tasks_object(item, col, now):
    """Задачи: карточки по колонкам статуса; переходы считает сборщик (task.move)."""
    names = col.objects.get("статусы_задач") or {}
    counts = dict.fromkeys([v.get("колонка") for v in names.values()] + ["прочее"], 0)
    for card in col.tasks.values():
        counts[status_column(names, card.get("status"))] += 1
    item["внутри"] = {"статусы": counts}
    item["строки"] = [f"в работе {counts.get('wip', 0)} · ждут проверки {counts.get('test', 0)} · план {counts.get('plan', 0)}",
                      f"беклог {counts.get('беклог', 0)}"]
    return item


OBJECT_BUILDERS.update({"owner": owner_object, "shift": shift_object, "tasks": tasks_object})


def heartbeat_periods():
    """HEARTBEAT_PERIODS: «имя:минуты» через пробел → [(имя, минуты)] в порядке записи."""
    return [(name, int(minutes)) for name, minutes in
            (pair.rsplit(":", 1) for pair in (conf_value("HEARTBEAT_PERIODS") or "").split())]


def mark_age_s(path, now):
    try:
        return now.timestamp() - path.stat().st_mtime
    except FileNotFoundError:
        return math.inf


def watch_marks(periods, hb_dir, now):
    """Сторожа по меткам свежести: молчит тот, чья метка старше периода × HEARTBEAT_MULT."""
    silent = [name for name, minutes in periods
              if mark_age_s(Path(hb_dir) / name, now) > minutes * 60 * HEARTBEAT_MULT]
    return {"живы": len(periods) - len(silent), "молчат": silent}


def runner_state(col, now):
    """Runner: выключен → идёт → последнее событие журнала runner (писатель прогонов — срез 5)."""
    if not conf_value("REMOTE_RUNNER"):
        return {"идёт": 0, "состояние": "выключен", "причина": None}
    running = len(list((Path(config.конфиг()["STATE_DIR"]) / "runner" / "идут").glob("*")))
    if running:
        return {"идёт": running, "состояние": "идёт", "причина": None}
    last = col.day["runner"]
    if last:
        return {"идёт": 0, "состояние": "отказ", "причина": last["причина"]}
    return {"идёт": 0, "состояние": "нет данных", "причина": None}


def runner_line(state):
    if state["состояние"] == "выключен":
        return "runner: выключен"
    if state["состояние"] == "идёт":
        return f"runner: идёт {state['идёт']}"
    if state["состояние"] == "отказ":
        return f"runner: отказ — {state['причина']}"
    return "runner: включён, событий нет"


def machine_object(item, col, now):
    """Машина: нагрузка, места пула, сторожа по меткам, runner."""
    load1, cores, seats = (machine()[k] for k in ("load1", "ядер", "места"))
    watch = watch_marks(heartbeat_periods(), config.heartbeat_dir(), now)
    runner = runner_state(col, now)
    hot = load1 > cores
    busy = load1 > MACHINE_BUSY * cores or seats["занято"] >= seats["всего"]
    item["состояние"] = "error" if hot or watch["молчат"] else "waiting" if busy else "active"
    item["число"] = f"{load1:.1f}".replace(".", ",") + f" из {cores}"
    silent = (f"{count_words(len(watch['молчат']), 'молчит', 'молчат', 'молчат')} ({', '.join(watch['молчат'])})"
              if watch["молчат"] else "молчащих нет")
    item["строки"] = [f"места {seats['занято']}/{seats['всего']}",
                      f"сторожа: {count_words(watch['живы'], 'жив', 'живы', 'живы')}, " + silent,
                      runner_line(runner)]
    item["внутри"] = {"нагрузка": round(load1, 2), "ядер": cores, "места": seats, "сторожа": watch, "runner": runner}
    return item


def limit_rates(panel_dir, now):
    """Окна лимита подписки из записи смены с числовыми долей и сроком; записи нет — пусто.
    Записи других сессий не берутся: дорабатывающая смена идёт на другом аккаунте."""
    snapshot = account_status.session_snapshots(panel_dir).get(panel_session(now)) or {}
    rates = snapshot.get("rate_limits") or {}
    number = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool)  # noqa: E731
    return {key: v for key, v in rates.items()
            if isinstance(v, dict) and number(v.get("used_percentage")) and number(v.get("resets_at"))}


def subscription_limits(panel_dir, now):
    """Несброшенное окно лимита подписки с наибольшей долей: (доля, окно, сброс); данных нет — None."""
    rates = limit_rates(panel_dir, now)
    live = [(v["used_percentage"], key, v["resets_at"]) for key, v in rates.items() if key in LIMIT_WINDOWS and v["resets_at"] > now.timestamp()]
    return max(live, default=None)


def human_count(n):
    """Токены словами: миллионы — «3,3 млн», тысячи — «12 тыс»."""
    if n >= 1e6:
        return f"{n / 1e6:.1f}".replace(".", ",") + " млн"
    if n >= 1e3:
        return f"{round(n / 1e3)} тыс"
    return str(n)


def account_label(name):
    return str((accounts.профиль(name) or {}).get("подпись") or name)


def account_rows(state, window, now):
    """Все профили: подпись (имя файла ключа, орг и отпечаток наружу не идут — И-3), идёт ли,
    в лимите ли и до когда. Долю знает только файл лимитов, и только у идущего аккаунта."""
    limits = state.get("лимиты") or {}
    rows = []
    for profile in accounts.профили():
        name = profile.get("имя")
        hit = limits.get(name) or {}
        reset = hit.get("сброс")
        held = isinstance(reset, int) and reset > now.timestamp()
        row = {"имя": account_label(name), "сейчас": name == state.get("идёт"), "в_лимите": held,
               "сброс": dt.datetime.fromtimestamp(reset).astimezone().isoformat(timespec="seconds") if held else None,
               "окно": LIMIT_WINDOWS.get(hit.get("окно")) if held else None, "доля": None}
        if row["сейчас"] and window and not held:
            share, key, end = window
            row.update(доля=share, окно=LIMIT_WINDOWS[key],
                       сброс=dt.datetime.fromtimestamp(end).astimezone().isoformat(timespec="seconds"))
        rows.append(row)
    return rows


def planned_switch(state):
    """Куда уйдёт смена: идущее переключение важнее заранее выбранного кандидата готовности."""
    going = state.get("переключение") or {}
    if going.get("куда"):
        return {"куда": account_label(going["куда"]), "идёт": True, "когда": going.get("начало")}
    ready = state.get("готовность") or {}
    if ready.get("кандидат") and ready["кандидат"] != state.get("идёт"):
        return {"куда": account_label(ready["кандидат"]), "идёт": False, "когда": ready.get("когда")}
    return None


def fuel_object(item, col, now):
    """Топливо: доля лимита подписки, сброс окна, аккаунты, токены за час; придержано лимитом — красное."""
    window = subscription_limits(config.конфиг()["PANEL_STATE_DIR"], now)
    held = hour_outcomes(col, now, "придержано-лимитом", "tg.held")
    item["состояние"] = "error" if held else "quiet" if window is None else "waiting" if window[0] >= FUEL_WARN else "fuel"
    state = accounts.состояние() or {}
    account = state.get("идёт")
    item["внутри"] = {"доля": None, "окно": None, "сброс": None, "аккаунт": account,
                      "аккаунты": account_rows(state, window, now), "переход": planned_switch(state)}
    if window is None:
        item["число"] = None
        item["строки"] = ["лимит: нет свежих данных"]
    else:
        share, key, reset = window
        begun = dt.datetime.fromtimestamp(reset).astimezone()
        item["число"] = f"{round(share)} %"
        item["строки"] = [f"сброс {begun.strftime('%d.%m %H:%M')} · окно {LIMIT_WINDOWS[key]}"]
        item["внутри"].update({"доля": share, "окно": LIMIT_WINDOWS[key], "сброс": begun.isoformat(timespec="seconds")})
    if account:
        item["строки"].append(f"аккаунт {account}")
    tokens = col.token_field
    if tokens:
        item["строки"].append(f"токенов {human_count(tokens['за_час'])} за час")
    return item


def link_list(doc, collector):
    out = []
    for link in doc.get("связи") or []:
        seen = collector.recent["связи"].get(link["id"]) or {}
        out.append({"id": link["id"], "имя": link.get("имя"), "отрезки": link.get("отрезки"),
                    "цвет": link.get("цвет"), "знак": link.get("знак"), "пунктир": bool(link.get("пунктир")),
                    "за_час": hour_total(collector.hour["связи"].get(link["id"]) or {}),
                    "последнее": seen.get("ts")})
    return out
