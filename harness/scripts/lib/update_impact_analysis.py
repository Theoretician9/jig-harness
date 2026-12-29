# Часть scripts/update_impact.py: разбор всех отставших частей и запись разбора.
# Исполняется в пространстве имён update_impact.py (exec), а не импортом: имена частей и точки
# входа общие, порядок частей — кортеж PARTS точки входа.

# ── разбор части ────────────────────────────────────────────────────────────
def part_record(row, entries, shape, rules, state, reason, requests):
    records = [{"версия": e.version, "выход": e.date, "классы": entry_classes(shape, e, row["текущая"], rules),
                "cve": sorted(set(rules.cve.findall(e.text)))} for e in entries]
    dates = [e.date for e in entries if e.date]
    return {"имя": row["имя"], "с": row["текущая"], "по": row["свежая"], "состояние": state,
            "классы": ordered(c for r in records for c in r["классы"]),
            "cve": sorted({c for r in records for c in r["cve"]}),
            "записи": records, "запросов": requests,
            "задетые": [], "перезапуск": None, "класс": None, "срочность": None,
            "выход_по": min(dates) if dates else None, "модель": False, "отброшено": 0, "снято_моделью": 0,
            "подтверждено_моделью": [], "нужна_среда": None, "карточка": None, "карточка_новая": False,
            "карточка_напомнено": None, "карточка_рассмотрения": None, "снято_карточкой": [], "не_вместилось_с": None,
            "модель_отказала_с": None, "смена_закрепления": None,
            "стойкие_сбои": {}, "не_прочитано": None, "причина": reason}


def analyse_part(row, part, session):
    ctx, rules = session.ctx, session.rules
    spec = (part or {}).get("изменения") or {}
    if spec.get("вид") not in KINDS:
        reason = f"в реестре у части нет источника изменений: {sf.too_wide(str(spec.get('вид')))!r}"
        return part_record(row, [], "debian", rules, "нет_изменений_источника", reason, 0)
    shape, read = KINDS[spec["вид"]]
    reader = Reader(ctx)
    try:
        entries = cut(shape, read(reader, part, spec, row["текущая"], row["свежая"]), row["текущая"], row["свежая"], ctx)
    except SourceFailed as failed:
        return part_record(row, failed.entries, shape, rules, "нет_изменений_источника", failed.reason, reader.requests)
    if not entries:
        return part_record(row, [], shape, rules, "нет_изменений_источника",
                           "в источнике нет записей новее текущей и не новее свежей", reader.requests)
    record = part_record(row, entries, shape, rules, "разобрана", None, reader.requests)
    record["снято_карточкой"] = session.board.covered(row["имя"], shape, entries)
    assess_impact(session, record, row, part, entries)
    record["_форма"] = shape
    return record


def unread_patch(record, row, previous, when):
    """Замер видит заплатку, а в записях её нет: с какого дня и почему. Иначе сбой источника выглядел бы как «заплаток нет»."""
    if not row.get("безопасности") or patches(record):
        return None
    since = ((previous or {}).get("не_прочитано") or {}).get("с") or when
    return {"с": since, "причина": record["причина"] or "в журнале этой заплатки нет"}


def deferred_record(row, rules):
    """Версию отклонил владелец («стек нет N»): источник не читается, класс решает строка 0 §3.5."""
    return part_record(row, [], "debian", rules, "отложено_владельцем", None, 0)


def analyse(measurement, parts, session):
    by_name = {p["имя"]: p for p in parts}
    deferred = measurement.get("отложено") or {}
    rows = [r for r in measurement.get("части", [])
            if r.get("состояние") in ATTENTION + ("отложено_владельцем",) and r.get("текущая") and r.get("свежая")]
    parts_result, when = [], session.ctx.now.isoformat(timespec="seconds")
    for row in rows:
        part = by_name.get(row["имя"]) or {}
        owner_no = deferred.get(row["имя"]) == row["свежая"]
        record = deferred_record(row, session.rules) if owner_no else analyse_part(row, part, session)
        if not owner_no:
            record["не_прочитано"] = unread_patch(record, row, session.previous.get(row["имя"]), when)
        shape = record.pop("_форма", None)
        if shape and not owner_no:
            file_code_card(session, record, part, shape)
        card, days = session.board.open_card(record, session.previous.get(row["имя"]))
        recommend(Facts(record, part, owner_no, lambda part=part: session.night.of(part), card, days))
        file_review_card(session, record, when)
        parts_result.append(record)
    return {"когда": when, "замер_когда": measurement.get("когда"),
            "части": parts_result, "ночь": session.night.summary(), "вызовов_модели": session.calls}


def rules_path():
    return next((c for c in (HERE.parent / "harness" / "config" / "update-impact.yaml",
                             HERE.parent / "config" / "update-impact.yaml") if c.is_file()),
                HERE.parent / "harness" / "config" / "update-impact.yaml")


def emit_installed(measurement, parts, session):
    """Часть встала: замер видит «текущая» не ниже прошлого разбора «по» — событие со сроком от выхода."""
    rows = {r["имя"]: r for r in measurement.get("части", [])}
    kinds = {p["имя"]: (p.get("изменения") or {}).get("вид") for p in parts}
    for name, prev in session.previous.items():
        row = rows.get(name)
        kind = kinds.get(name)
        if not row or not row.get("текущая") or kind not in KINDS:
            continue
        if sf.compare(KINDS[kind][0], row["текущая"], prev["по"], session.ctx) < 0:
            continue
        released = prev.get("выход_по")
        days = (session.ctx.now.date() - dt_date.fromisoformat(released[:10])).days if released else None
        events.emit(SRC, "update.installed", "ok", journal="обновления",
                    data={"часть": name, "по": prev["по"], "выход_по": released, "сутки": days,
                          "классы": prev.get("классы", [])})


def command_analyse():
    env = sf.build_env()
    registry = sf.load_registry(env.registry_path)
    if isinstance(registry, sf.Broken):
        print(f"реестр не разобран: {registry.reason}")
        return 2
    # Дверь HARNESS_LOG_DIR — как у events.py: паспорт установки её не знает, а прогон на копии входа должен писать в копию.
    # Кэш ответов по ETag живёт в work_dir контекста: без подмены он писался бы в живой $LOG_DIR/stack/кэш.
    stack_dir = Path(os.environ.get("HARNESS_LOG_DIR") or env.log_dir) / "stack"
    ctx = dataclasses.replace(env.ctx, work_dir=stack_dir)
    measurement = sf.read_state_file(stack_dir / "замер.json")
    if measurement is None:
        print("замера нет: сначала stack_freshness.py --замер")
        return 2
    rows = {r["имя"]: r for r in measurement.get("части", [])}
    session = Session(ctx, load_rules(rules_path()), env.project_dir, stack_dir / "разбор-кэш", rows, registry.parts,
                      previous=sf.read_state_file(stack_dir / "разбор.json"))
    result = analyse(measurement, registry.parts, session)
    emit_installed(measurement, registry.parts, session)
    sf.write_json_atomic(stack_dir / "разбор.json", result)
    print(f"разобрано частей {len(result['части'])}, вызовов модели {session.calls}")
    return 0
