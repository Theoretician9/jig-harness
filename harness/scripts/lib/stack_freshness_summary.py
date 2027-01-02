# Часть scripts/stack_freshness.py: сводка владельцу и вопросы.
# Исполняется в пространстве имён stack_freshness.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции судьи в пробе видна каждой части.


# ── сводка ──────────────────────────────────────────────────────────────────
def plural(n, one, few, many):
    if n % 10 == 1 and n % 100 != 11:
        return one
    return few if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else many


def week_key(moment):
    year, week, _ = moment.isocalendar()
    return f"{year}-{week:02d}"


def part_map(env):
    registry = load_registry(env.registry_path)
    return {} if isinstance(registry, Broken) else {p["имя"]: p for p in registry.parts}


def rows_for_summary(measurement, parts, deferred):
    """(пункты с номерами, строки вне номеров, ещё не влезшие) — харнес нумеруется, машина только высокой критичности."""
    numbered, outside = [], []
    for row in measurement["части"]:
        part = parts.get(row["имя"], {})
        if row["состояние"] not in STATE_OF_ATTENTION or deferred.get(row["имя"]) == row["свежая"]:
            continue
        if part.get("чьё") == "харнес":
            numbered.append(row)
        elif part.get("чьё") == "машина" and part.get("критичность") == "высокая":
            outside.append(row)
    numbered.sort(key=lambda r: (parts[r["имя"]].get("критичность") != "высокая", -r["безопасности"], r["имя"]))
    return numbered, outside


def item_line(number, row, part):
    patches = f", {row['безопасности']} с заплатками безопасности" if row["безопасности"] else ""
    words = plural(row["выпусков_новее"], "выпуск", "выпуска", "выпусков")
    line = f"{number}. {row['имя']} {row['текущая']} → {row['свежая']}: {row['выпусков_новее']} {words}{patches}. Рекомендую."
    door = part.get("установка") or {}
    if door.get("дверь") == "нет" and door.get("причина"):
        line += f" Сейчас не поставить: {door['причина']}."
    return line


def outside_line(row, part, neighbours, conf=None):
    days = row["суток_отставания"]
    waiting = f" ждёт {days} {plural(days, 'сутки', 'суток', 'суток')}" if days else " ждёт"
    touches = [n for item in part.get("задевает", []) for n in (neighbours if item == "$STACK_NEIGHBOURS" else [item])]
    effect = f"задевает {' и '.join(touches)}" if touches else part.get("риск", "")
    door = part.get("установка") or {}
    own = door.get("дверь") == "окно-ротации" and (conf or {}).get(door.get("ключ", ""), "") == "1"
    # Дверь «окно-ротации» при выключенном ключе значит одно: у агента нет права
    # на перезагрузку. «Решаешь ты» молчало бы о том, КАК, и звучало бы так, будто
    # агент может, но спрашивает.
    reboot_by_owner = door.get("дверь") == "окно-ротации" and not own
    decision = ("встанет сама при ближайшей смене сессии без помощников" if own
                else "перезагрузить может только ты, командой `sudo reboot` на сервере" if reboot_by_owner
                else "решаешь ты")
    return f"Вне номеров: {row['имя']}{waiting} ({row['текущая']} → {row['свежая']}), {effect} — {decision}."


def long_unknown(measurement, now):
    """Имена частей, которые UNKNOWN_DAYS суток и дольше не удаётся измерить: молчащий источник не должен молчать вечно."""
    return [r["имя"] for r in measurement["части"] if r["состояние"] == "не_узнать_свежую"
            and (now - dt.datetime.fromisoformat(r["не_узнать_с"])).days >= UNKNOWN_DAYS]


def events_lines(events):
    """Одна строка на событие, пока их мало; много — одна строка с перечнем, иначе ручной apt upgrade раздувает текст сверх потолка канала."""
    if len(events) <= 2:
        return [f"Обновлено мимо двери: {e['имя']} {e['было']} → {e['стало']}." for e in events]
    names = ", ".join(e["имя"] for e in events)
    if len(names) > EVENT_NAMES_MAX:
        names = names[:EVENT_NAMES_MAX].rsplit(", ", 1)[0] + " и другие"
    return [f"Обновлено мимо двери: {len(events)} частей — {names}."]


def summary_text(measurement, parts, deferred, week, neighbours, env_now, out_of_band=False, only=None, conf=None):
    numbered, outside = rows_for_summary(measurement, parts, deferred)
    if only is not None:
        numbered = [r for r in numbered if r["имя"] in only]
        outside = []
    shown, rest = numbered[:ITEMS_MAX], len(numbered) - ITEMS_MAX
    when = f"вне очереди, неделя {week}" if out_of_band else f"неделя {week}"
    lines = [f"Свежесть стека, {when}." + (f" Отстало {len(numbered)}:" if numbered else "")]
    lines += [item_line(i, r, parts[r["имя"]]) for i, r in enumerate(shown, 1)]
    if rest > 0:
        lines.append(f"Отстало ещё {rest}, в список не влезли.")
    lines += [outside_line(r, parts[r["имя"]], neighbours, conf) for r in outside]
    lines += events_lines(measurement.get("события", []))
    if not out_of_band:
        silent = long_unknown(measurement, env_now)
        if silent:
            lines.append(f"Не мерится {len(silent)} {plural(len(silent), 'часть', 'части', 'частей')} "
                         f"больше {UNKNOWN_DAYS} суток: {', '.join(silent)}.")
        os_row = next((r for r in measurement["части"] if parts.get(r["имя"], {}).get("свежая", {}).get("источник") == "apt-ждущие"
                       and r["состояние"] in STATE_OF_ATTENTION), None)
        if os_row:
            phased = sum(1 for r in measurement["части"] if r["состояние"] == "поэтапно")
            lines.append(f"Ещё {os_row['выпусков_новее']} обычных обновлений ОС" + (f" (поэтапно: {phased})" if phased else "") + ".")
    if shown:
        lines.append(f"Не напоминать про пункт: «стек нет {len(shown)}».")
    return "\n".join(lines), {str(i): {"имя": r["имя"], "версия": r["свежая"]} for i, r in enumerate(shown, 1)}


def due(now, last_sent_key, pending):
    """Срок недельной сводки: понедельник с 10:00 по поясу владельца, либо лежит метка «отложена»; раз в ISO-неделю."""
    if last_sent_key == week_key(now):
        return False
    return bool(pending) or (now.weekday() == 0 and now.hour >= 10)


def read_questions(log_dir):
    """Список строк журнала по времени; битая строка — ошибка, а не пустота: пропуск был бы тихим."""
    try:
        text = (log_dir / QUESTIONS_LOG).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    rows = []
    for number, line in enumerate(text.split("\n"), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            row["_ts"] = dt.datetime.fromisoformat(row["ts"])
        except (ValueError, KeyError) as error:
            raise ValueError(f"{QUESTIONS_LOG}:{number}: {error}")
        rows.append(row)
    return sorted(rows, key=lambda r: r["_ts"])


def budget_ok(questions, now, n_items):
    """≤1 вне очереди в сутки, и пунктов за сутки не больше потолка (спека 4.5)."""
    today = [q for q in questions if q["_ts"].astimezone().date() == now.date()]
    return not any(q["вне_очереди"] for q in today) and sum(len(q["пункты"]) for q in today) + n_items <= ITEMS_MAX


def out_of_band_candidates(measurement, parts, deferred, questions):
    named = {(item["имя"], item["версия"]) for q in questions for item in q["пункты"].values()}
    numbered, _ = rows_for_summary(measurement, parts, deferred)
    return [r for r in numbered if r["состояние"] == "отстала_с_заплаткой"
            and (r["суток_отставания"] or 0) > OUT_OF_BAND_MIN_DAYS and (r["имя"], r["свежая"]) not in named]


def hold_reason(env, pause_script, limit_script):
    """'пауза' | 'лимит' | None. Код вне 0/1 — ошибка двери, а не «не стоит»."""
    for script, args, word in ((pause_script, "--идёт-ли", "пауза"), (limit_script, "--лимит-держится", "лимит")):
        code, _, err = run_argv([sys.executable, str(env.project_dir / "scripts" / script), args])
        if code not in (0, 1):
            raise RuntimeError(f"{script} {args}: код {code} {err.strip()[:60]}")
        if code == 0:
            return word
    return None


def command_summary(env):
    measurement = read_state_file(env.stack_dir / "замер.json")
    if measurement is None:
        print("молчу: замера нет")
        return 3
    parts, deferred, now = part_map(env), measurement.get("отложено", {}), env.ctx.now
    questions = read_questions(env.log_dir)
    last_asked = questions[-1]["_ts"] if questions else None
    # Событие уже названо в прошлом сообщении — второй раз не повторяем.
    measurement["события"] = [e for e in measurement.get("события", [])
                              if last_asked is None or dt.datetime.fromisoformat(e["когда"]) > last_asked]
    pending = measurement.get("сводка_отложена")
    sent_key = max((week_key(q["_ts"].astimezone()) for q in questions if not q["вне_очереди"]), default=None)
    week = now.isocalendar()[1]
    numbered, outside = rows_for_summary(measurement, parts, deferred)
    has_news = bool(numbered or outside or measurement.get("события") or long_unknown(measurement, now))
    kind, only = None, None
    if has_news and due(now, sent_key, pending):
        kind = "weekly"
    else:
        candidates = out_of_band_candidates(measurement, parts, deferred, questions)
        if candidates and budget_ok(questions, now, len(candidates[:ITEMS_MAX])):
            kind, only = "out_of_band", {r["имя"] for r in candidates[:ITEMS_MAX]}
    if kind is None:
        if pending and not has_news:
            measurement.pop("сводка_отложена")
            write_json_atomic(env.stack_dir / "замер.json", measurement)
        print("молчу: " + ("нечего рекомендовать" if not has_news else
                          "уже ушла на этой неделе" if sent_key == week_key(now) else "не срок"))
        return 3
    held = hold_reason(env, "pause.py", "limit_mark.py")
    if kind == "weekly":
        measurement["сводка_отложена"] = {"с": (pending or {}).get("с", now.isoformat()),
                                          "причина": held or "не доставлена", "неделя": week}
        write_json_atomic(env.stack_dir / "замер.json", measurement)
    if held:
        print(f"отложено: {held}")
        return 3
    text, items = summary_text(measurement, parts, deferred, week, env.neighbours, now, kind == "out_of_band", only,
                               env.ctx.conf)
    write_json_atomic(env.stack_dir / "сводка-готова.json",
                      {"неделя": week, "пункты": items, "текст": text, "вне_очереди": kind == "out_of_band"})
    print(f"шлю: {week}" + (" вне_очереди" if kind == "out_of_band" else ""))
    print(text)
    return 0


def command_sent(env, week, out_of_band):
    prepared = read_state_file(env.stack_dir / "сводка-готова.json")
    if prepared is None:
        print("нечего записывать: сводка не готовилась")
        return 2
    record_question(env.log_dir, env.ctx.now, week, prepared["пункты"], out_of_band, prepared["текст"])
    (env.stack_dir / "сводка-готова.json").unlink()
    if not out_of_band:
        measurement = read_state_file(env.stack_dir / "замер.json") or {}
        if measurement.pop("сводка_отложена", None) is not None:
            write_json_atomic(env.stack_dir / "замер.json", measurement)
    log_line(env, f"сводка недели {week} доставлена" + (" (вне очереди)" if out_of_band else ""))
    return 0
