# Часть scripts/stack_freshness.py: ответы владельца.
# Исполняется в пространстве имён stack_freshness.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции судьи в пробе видна каждой части.


# ── ответы владельца ────────────────────────────────────────────────────────
_MARKED_LINE = re.compile(r"^\s*" + MARKER + r"(?!\w)[\s:,.\-—]*(.*)$", re.I | re.S)
_BARE_YES_NO = re.compile(r"^\s*(да|нет)(?:[\s,.;]+\d+)+\s*$", re.I)


def parse_line(rest, items, week):
    """({номер: 'да'|'нет'}, отказ) для одной строки после метки."""
    verdicts, last_word = {}, None
    segments = [s for s in re.split(r"[,;]", rest) if s.strip()] or [""]
    for segment in segments:
        words = re.findall(r"[^\W\d_]+|\d+", segment.lower())
        marks = [w for w in words if w in ("да", "нет")]
        numbers = [int(w) for w in words if w.isdigit()]
        everything = "все" in words
        word = marks[0] if len(set(marks)) == 1 else (last_word if not marks else None)
        if len(set(marks)) > 1:
            return {}, "в одном куске и «да», и «нет»: раздели запятой"
        if word is None and numbers:
            return {}, "нужно слово «да» или «нет»: «стек да 1 2»"
        if not numbers and not everything:
            return {}, "назови номера: «стек да 1 2»"
        wanted = [int(k) for k in items] if everything else numbers
        for number in wanted:
            if str(number) not in items:
                return {}, f"пункта {number} в сводке недели {week} нет"
            verdicts[number] = word
        last_word = word
    return verdicts, None


def parse_answer(text, items, week=None):
    verdicts = {}
    marked = False
    for line in text.split("\n"):
        found = _MARKED_LINE.match(line)
        if not found:
            continue
        marked = True
        got, refusal = parse_line(found.group(1), items, week)
        if refusal:
            return Answer([], [], refusal)
        verdicts.update(got)
    if not marked:
        return Answer([], [], None, hint=bool(_BARE_YES_NO.match(text)))
    return Answer(sorted(n for n, w in verdicts.items() if w == "да"),
                  sorted(n for n, w in verdicts.items() if w == "нет"), None)


def answers_since(inbox_rows, question, next_ts=None):
    last = question["_ts"] + dt.timedelta(days=ANSWER_WINDOW_DAYS)
    if next_ts is not None:
        last = min(last, next_ts)
    found = []
    for row in inbox_rows:
        try:
            moment = dt.datetime.fromisoformat(row["ts"])
        except (KeyError, ValueError, TypeError):
            continue
        # message_id обязателен: по нему видно, что слово пришло из канала, а не записано рукой.
        if not row.get("message_id") or not question["_ts"] < moment <= last:
            continue
        answer = parse_answer(str(row.get("text", "")), question["пункты"], question.get("неделя"))
        if answer.yes or answer.no or answer.refusal or answer.hint:
            found.append(answer._replace(message_id=row["message_id"]))
    return found


def read_inbox(env):
    try:
        text = (env.log_dir / "inbox.jsonl").read_text(encoding="utf-8")
    except FileNotFoundError:
        return [], 0
    rows, broken = [], 0
    for line in text.split("\n"):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except ValueError:
            broken += 1
    return rows, broken


def command_answers(env):
    questions = read_questions(env.log_dir)
    measurement = read_state_file(env.stack_dir / "замер.json") or {}
    if not questions:
        print("ответов 0, отложено []")
        return 0
    question = questions[-1]
    rows, broken = read_inbox(env)
    handled_path = env.stack_dir / "ответы.json"
    handled = read_state_file(handled_path) or {}
    if handled.get("вопрос") != question["ts"]:
        handled = {"вопрос": question["ts"], "обработано": [], "сказано": [], "ждут": []}
    deferred, notices, count = measurement.get("отложено", {}), [], 0
    for answer in answers_since(rows, question):
        if answer.message_id in handled["обработано"]:
            continue
        handled["обработано"].append(answer.message_id)
        count += 1
        items = question["пункты"]
        for number in answer.no:
            deferred[items[str(number)]["имя"]] = items[str(number)]["версия"]
        for number in answer.yes:
            deferred.pop(items[str(number)]["имя"], None)
        if answer.yes:
            notices.append("установка не включена: сводка только рекомендует")
        if answer.hint:
            notices.append("для стека начни со слова «стек»: «стек да 1 2»")
        if answer.refusal:
            notices.append(answer.refusal)
    # Отказ владельцу «сказан» только после доставки (--сказано): до неё он лежит в «ждут» и печатается снова.
    waiting = handled.setdefault("ждут", [])
    for notice in notices:
        if notice not in handled["сказано"] and notice not in waiting:
            waiting.append(notice)
    held = hold_reason(env, "pause.py", "limit_mark.py") if waiting else None
    measurement["отложено"] = deferred
    if measurement.get("части"):
        write_json_atomic(env.stack_dir / "замер.json", measurement)
    write_json_atomic(handled_path, handled)
    print(f"ответов {count}, отложено {sorted(deferred)}" + (f", битых строк входящих {broken}" if broken else ""))
    if held:
        print(f"отложено: {held}")
    else:
        for notice in waiting:
            print(f"отказ: {notice}")
    return 0


def command_said(env, text):
    path = env.stack_dir / "ответы.json"
    handled = read_state_file(path) or {}
    if text in handled.get("ждут", []):
        handled["ждут"].remove(text)
        handled.setdefault("сказано", []).append(text)
        write_json_atomic(path, handled)
    return 0
