# Часть harness/demons/speed_mode.py: ответы из записанного состояния: --показать, --сторожу, --журнал.
# Исполняется в пространстве имён speed_mode.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции судьи в пробе видна каждой части.


# ───────────────────────── чтение состояния ─────────────────────────

STATE_FIELDS = ("выбранный", "выбранный_задач", "в_работе", "блокеры", "кандидаты", "к_взятию", "добор",
                "добор_почему", "доводить", "причина", "готовых", "ждут_владельца", "фантомов", "зависимостей", "битые")


def fresh_state(now: float):
    """Состояние, которому можно верить: свежее с обеих сторон и со всеми полями, что печатают читатели."""
    st = read_state(panel_dir() / "скорость.json")
    ts = parse_ts((st or {}).get("ts"))
    if st is None or ts is None or not -FUTURE_SLACK_S <= now - ts <= STALE_S:
        return None
    eff = st.get("эффективный")
    if isinstance(eff, bool) or not isinstance(eff, int) or any(key not in st for key in STATE_FIELDS):
        return None
    return st


def in_work(now: float | None = None) -> list:
    return gather(time.time() if now is None else now, load_data(), want_ready=False)["in_work"]


def ceiling_alive(now: float | None = None):
    st = fresh_state(time.time() if now is None else now)
    if st is None:
        return None
    try:
        data = load_data()
    except DataError:
        return None
    if "авария" in (st.get("блокеры") or {}):
        return data["живых_при_аварии"]
    fits = [m for m in data["режимы"].values() if m["задач"] >= st["эффективный"]]
    return min(fits, key=lambda m: m["задач"])["живых_потолок"]


def effective(now: float | None = None):
    st = fresh_state(time.time() if now is None else now)
    return None if st is None else st["эффективный"]


def pinned_lines(st: dict) -> list:
    gauge = st.get("замер") or {}
    if "ядер_доступно" not in gauge:
        return []
    return [f"привязка к {gauge['ядер_доступно']} из {gauge['ядер']} ядер"]


def show(st: dict, data: dict, short: bool) -> list:
    name = data["режимы"][st["выбранный"]]["имя"]
    work = st["в_работе"]
    lines = []
    if short:
        why = "" if st["эффективный"] >= st["выбранный_задач"] else f" — {st['причина']}"
        # Начало «Режим «…»: N » разбирает сторож (session-warden.sh, число задач режима для эскалации).
        lines.append(f"Режим «{name}»: {tasks_word(st['выбранный_задач'])} одновременно — по режиму "
                     f"{st.get('режим_харнеса') or DEFAULT_HARNESS_MODE}, ступень от нагрузки. "
                     f"Сейчас могу {st['эффективный']}{why}.")
        queued = st.get("ждут_слияния") or []
        waits = f", ждут слияния {len(queued)}" if queued else ""
        # «помощников N» тоже разбирает сторож: прибавился помощник — пинок отвечен.
        helpers = st.get("помощников") or 0
        parts = f", помощников {helpers}" if helpers > len(work) else ""
        lines.append(f"В работе {len(work)}{parts}{waits}, {st['добор_почему']}.")
        return lines + pinned_lines(st)
    lines += [f"выбранный: {st['выбранный']} ({st['выбранный_задач']})",
              f"эффективный: {st['эффективный']}",
              f"в работе: {len(work)}" + (f" — {' '.join(work)}" if work else ""),
              f"готовых: {st['готовых']}", f"ждут владельца: {st['ждут_владельца']}",
              *([f"ждут ответа: {waiting_list(st)}"] if st.get("ждут_ответа") else []),
              f"фантомов: {st['фантомов']}",
              f"добор: {st['добор']} — {st['добор_почему']}"]
    lines += [f"блокер {n}: {rec['причина']}" for n, rec in st["блокеры"].items()]
    lines += [f"кандидат {n}: {rec['причина']} — жду {wait_minutes(n, rec, data, st)} мин"
              for n, rec in st["кандидаты"].items()]
    lines += pinned_lines(st)
    lines.append(f"зависимостей в карте: {st['зависимостей']}")
    lines += [f"битая зависимость: {line}" for line in st["битые"]]
    return lines


def wait_minutes(name: str, rec: dict, data: dict, st: dict) -> int:
    held = (parse_ts(st["ts"]) or 0) - (parse_ts(rec["признак"]["с"]) or 0)
    return max(0, math.ceil(data["блокеры"][name]["держится_мин"] - held / 60))


def waiting_list(st: dict) -> str:
    rows = st.get("ждут_ответа") or []
    more = ", …" if len(rows) > WAITING_SHOWN else ""
    return f"{len(rows)}: " + ", ".join(rows[:WAITING_SHOWN]) + more


def nothing_to_take(st: dict, otherwise: str) -> str:
    """Причина молчания, когда взять нечего: ждущих ответа называют — смена видит, кого ждёт,
    а не «готовых задач нет»."""
    if st.get("ждут_ответа") and not st["к_взятию"] and not st.get("доводить"):
        return f"молчу\tждут {waiting_list(st)}"
    return f"молчу\t{otherwise}"


DECLINE_MAX_S = 86400
# Столько сторож спрашивает между отказами: за час проходят три его пинка, и неотвеченные станут карточкой.
DECLINE_GAP_S = 3600


def decline_path() -> Path:
    return panel_dir() / "скорость-отказ.json"


def decline_until(text: str, now: float) -> float | None:
    """Срок отказа: ISO 8601 или ЧЧ:ММ — ближайшее такое время. None — не время."""
    if not re.fullmatch(r"\d{1,2}:\d\d", text):
        return parse_ts(text)
    try:
        clock = dt.datetime.strptime(text, "%H:%M").time()
    except ValueError:
        return None
    today = dt.datetime.fromtimestamp(now)
    moment = dt.datetime.combine(today.date(), clock)
    return (moment if moment.timestamp() > now else moment + dt.timedelta(days=1)).timestamp()


def decline_start(now: float) -> float:
    """Начало цепочки отказов: продлённый раньше, чем сторож успел спросить, — тот же отказ."""
    said = read_state(decline_path()) or {}
    since, until = parse_ts(said.get("с")), parse_ts(said.get("до"))
    return since if since is not None and until is not None and since <= now < until + DECLINE_GAP_S else now


def decline(why: str, until_text: str, now: float) -> int:
    """Ответ смены «не беру»: до срока сторож новых задач не просит. Бессрочного нет — иначе это выключатель."""
    why, until, since = " ".join(why.split()), decline_until(until_text, now), decline_start(now)
    wrong = ("причина пуста" if not why else f"--до: не время: «{until_text}»" if until is None
             else "--до: срок уже прошёл" if until <= now
             else "--до: срок дольше суток" if until - now > DECLINE_MAX_S
             else (f"отказы подряд с {to_iso(since)} вместе дольше суток: новый — через час после срока прежнего"
                   if until - since > DECLINE_MAX_S else ""))
    if wrong:
        print(f"--не-беру: {wrong}", file=sys.stderr)
        return 1
    panel_dir().mkdir(parents=True, exist_ok=True)
    write_state(decline_path(), {"с": to_iso(since), "до": to_iso(until), "причина": why})
    record("speed.declined", "ok", {"причина": why, "до": to_iso(until)}, now)
    print(f"принято: до {to_iso(until)} сторож новых задач не просит")
    return 0


def declined(now: float) -> str:
    """Слова действующего отказа; пусто — его нет или срок вышел."""
    said = read_state(decline_path()) or {}
    until = parse_ts(said.get("до"))
    if until is None or now >= until:
        return ""
    return f"смена не берёт до {dt.datetime.fromtimestamp(until):%d.%m %H:%M} — {said.get('причина')}"


def warden_line(st: dict, last_kick: float, now: float, data: dict, last_over: float = 0.0,
                offered: frozenset = frozenset()) -> str:
    block = st["блокеры"]
    for name in ("пауза", "лимит", "выкат", "ротация", "диск"):
        if name in block:
            return f"молчу\t{block[name]['причина']}"
    refusal = declined(now)
    if refusal:
        return f"отказ\t{refusal}"
    work, eff = len(st["в_работе"]), st["эффективный"]
    if eff == 0:
        return nothing_to_take(st, st["причина"])
    if work > eff:
        gap = data["сторож"]["лишнее_не_чаще_мин"]
        if last_over > 0 and now - last_over < gap * 60:
            return f"молчу\tо лишнем говорили {round((now - last_over) / 60)} мин назад"
        return f"лишнее\t{work - eff}"
    if eff - max(work, st.get("помощников") or 0) < 1:
        return "ровно"
    cfg = data["сторож"]
    finish = st.get("доводить") or []
    if not st["к_взятию"] and not finish:
        return nothing_to_take(st, "готовых задач нет")
    chosen = parse_ts(st.get("выбор_ts"))
    if last_kick > 0 and now - last_kick < cfg["пинок_не_чаще_мин"] * 60 and (chosen is None or last_kick >= chosen):
        return f"молчу\tпинок был {round((now - last_kick) / 60)} мин назад"
    raised = parse_ts(st.get("поднят_ts"))
    if raised is not None and now - raised < cfg["после_подъёма_ждать_мин"] * 60:
        return f"молчу\tмощность недавно поднята, жду {math.ceil(cfg['после_подъёма_ждать_мин'] - (now - raised) / 60)} мин"
    for name, label in (("мощность", "мощности"), ("авария", "аварии")):
        if name in st["кандидаты"]:
            rec = st["кандидаты"][name]
            return f"молчу\tкандидат {label}: {rec['причина']}, жду {wait_minutes(name, rec, data, st)} мин"
        if (block.get(name) or {}).get("признак", {}).get("есть"):
            return f"молчу\tпризнак {label} держится: {block[name]['причина']}"
    names = finish or sorted(st["к_взятию"], key=lambda task: task in offered)[:max(st["добор"], 0)]
    repeat = cfg["повтор_не_чаще_мин"] * 60
    if (names and set(names) <= offered and last_kick > 0 and now - last_kick < repeat
            and (chosen is None or last_kick >= chosen)):
        return f"молчу\tте же задачи предлагали {round((now - last_kick) / 60)} мин назад"
    # Выключенная мощность режим не режет, но и помощников на занятый процессор не зовём.
    power = (st.get("не_действуют") or {}).get("мощность") or {}
    if finish and (power.get("признак") or {}).get("есть"):
        return f"молчу\tсвободных задач нет, а сервер занят: {power['причина']}"
    if finish:
        return f"доведи\t{len(finish)}\t{' '.join(finish)}"
    if st["добор"] < 1:
        return f"молчу\t{st['добор_почему']}"
    take = sorted(st["к_взятию"], key=lambda task: task in offered)
    return f"недобор\t{st['добор']}\t{' '.join(take[:st['добор']])}"


# ───────────────────────── лента событий ─────────────────────────

CALL_EVENTS = ("agent.launch", "agent.finish")
PART_ID = re.compile(r"Часть:\s*([^\s#]+)")


def journal_text(row: dict) -> str | None:
    data = row.get("data")
    if not isinstance(data, dict):
        data = {}
    event = row.get("event")
    if event == "mode.decision":
        return str(data.get("причина", ""))
    if event == "mode.change":
        return f"{data.get('было')}→{data.get('стало')}"
    if event == "speed.kick":
        return "пинок: " + " ".join(map(str, data.get("предложено") or []))
    if event == "speed.declined":
        return f"не беру до {data.get('до')}: {data.get('причина')}"
    if event == "task.taken":
        return f"взята {data.get('id')}"
    if event == "agent.launch":
        found = PART_ID.search(str(data.get("часть", "")))
        return f"запуск {found.group(1) if found else '?'}"
    if event == "agent.finish":
        return "конец"
    return None


def journal_rows(path: Path, only: tuple | None) -> list:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        stamp = parse_ts(row.get("ts")) if isinstance(row, dict) else None
        if stamp is not None and (only is None or row.get("event") in only):
            rows.append((stamp, row))
    return rows


def run_journal(args: list, now: float) -> int:
    window = pop_value(args, "--за")
    since = None
    if window is not None:
        found = re.fullmatch(r"(\d+(?:[.,]\d+)?)ч", window)
        if not found:
            print(f"--за: ожидаю Nч, получено «{window}»", file=sys.stderr)
            return 1
        since = now - float(found.group(1).replace(",", ".")) * 3600
    if args:
        print(f"--журнал: незнакомый ключ {args[0]}", file=sys.stderr)
        return 1
    logs = Path(events.log_dir())
    rows = journal_rows(logs / f"{JOURNAL}.jsonl", None) + journal_rows(logs / "вызовы-агентов.jsonl", CALL_EVENTS)
    lines = []
    for stamp, row in sorted(rows, key=lambda item: item[0]):
        text = journal_text(row)
        if text is not None and (since is None or since <= stamp) and stamp <= now:
            lines.append(f"{dt.datetime.fromtimestamp(stamp).strftime('%H:%M')} {text}")
    print("\n".join(lines) if lines else "событий нет")
    return 0
