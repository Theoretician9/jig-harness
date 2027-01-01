# Часть harness/demons/speed_mode.py: текст сообщения владельцу о смене режима.
# Исполняется в пространстве имён speed_mode.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции судьи в пробе видна каждой части.


# ───────────────────────── сообщения владельцу (7.2) ─────────────────────────

# Техническое «почему» блокера владельцу надо обернуть в простые слова.
WHY_PREFIX = {"мощность": "сервер загружен", "авария": "авария на сервере"}
BACK_WORDS = {"мощность": "сервер разгрузился", "авария": "сервер разгрузился"}
SEND_TIMEOUT_S = 30


def tasks_dative(count: int) -> str:
    return f"{count} {plural(count, 'задаче', 'задачи', 'задач')}"


def binding_blocker(verdict: dict):
    """Имя блокера с наименьшим потолком, если он режет ниже выбранного; иначе None."""
    name, rec = min(verdict["block"].items(), key=lambda item: item[1]["потолок"], default=(None, None))
    return name if rec and rec["потолок"] < verdict["tasks"] else None


def message_text(changes: int, old_blocker, eff: int, mode: str, data: dict, verdict: dict, now: float) -> str:
    tasks, binding = verdict["tasks"], binding_blocker(verdict)
    if binding is None:
        back = BACK_WORDS.get(old_blocker, "помехи ушли")
        text = f"Скорость: вернул «{data['режимы'][mode]['имя']}», {tasks_word(tasks)} — {back}."
    else:
        detail = verdict["block"][binding]["причина"].rsplit(" — потолок", 1)[0]
        why = f"{WHY_PREFIX[binding]} ({detail})" if binding in WHY_PREFIX else detail
        head = "стою" if eff == 0 else f"работаю по {tasks_dative(eff)} вместо {tasks}"
        text = f"Скорость: {head} — {why}. Верну сам."
    if changes >= 2:
        text += f" Пока ждал, режим менялся {changes} {plural(changes, 'раз', 'раза', 'раз')}."
    return text


def plan_message(prev: dict, now: float, data: dict, mode: str, verdict: dict, window_s: float):
    """(запись «сказано» без отправки, запись после доставки или None, метка для mode.change).

    «Сказано» — последнее, что владелец услышал: с ним сравнивается ТЕКУЩЕЕ состояние, поэтому
    несколько смен за окно дают одно сообщение с итогом, а возврат к сказанному — ни одного.
    """
    eff, binding = verdict["eff"], binding_blocker(verdict)
    told = dict(prev.get("сказано") or {"эфф": prev.get("эффективный", eff), "режим": mode, "ts": None,
                                        "блокер": None, "смен": 0})
    if prev.get("эффективный", eff) != eff:
        told["смен"] += 1
    if told["режим"] != mode:
        # Смену режима владельцем сообщает диспетчер, судья не дублирует.
        return {**told, "эфф": eff, "режим": mode, "блокер": binding, "смен": 0}, None, "нет"
    if eff == told["эфф"]:
        return {**told, "смен": 0}, None, "нет"
    if binding is None and told["блокер"] is not None and not acts(data["блокеры"].get(told["блокер"], {})):
        # Сказанный блокер выключили данными: возврат скорости — не новость, владелец о нём не просил.
        return {**told, "эфф": eff, "блокер": None, "смен": 0}, None, "нет"
    if binding is not None and data["блокеры"][binding]["говорить"] != "да":
        return told, None, "нет"
    sent_at = parse_ts(told["ts"])
    if sent_at is not None and now - sent_at < window_s:
        return told, None, "подавлено: окно"
    return told, {**told, "эфф": eff, "ts": to_iso(now), "блокер": binding, "смен": 0}, "да"
