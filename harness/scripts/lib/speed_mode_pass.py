# Часть harness/demons/speed_mode.py: один проход под замком и запись состояния.
# Исполняется в пространстве имён speed_mode.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции судьи в пробе видна каждой части.


def read_state(path: Path):
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None


def write_state(path: Path, state: dict, indent: int | None = 1) -> None:
    """indent=None — для памяти в мегабайты: с отступами JSON пишет медленный кодировщик."""
    tmp = path.with_name(f"{path.name}.tmp{os.getpid()}")
    try:
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=indent), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


@contextmanager
def state_lock(folder: Path):
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / "скорость.json.lock", "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def blocker_events(prev: dict, verdict: dict, meas: dict, now: float) -> None:
    before = set((prev.get("блокеры") or {}))
    for name in sorted(set(verdict["block"]) - before):
        record("blocker.on", "ok", {"блокер": name, "замер": meas["state"],
                                  "порог": verdict["block"][name]["причина"], "держался_мин": 0}, now)
    for name in sorted(before - set(verdict["block"])):
        record("blocker.off", "ok", {"блокер": name, "замер": meas["state"],
                                   "порог": (prev["блокеры"][name] or {}).get("причина"),
                                   "держался_мин": round((now - (parse_ts(prev["блокеры"][name].get("с")) or now)) / 60)}, now)


def task_events(prev: dict, snap: dict, now: float) -> None:
    old = set(prev.get("в_работе") or [])
    for task in sorted(set(snap["in_work"]) - old):
        origin = "без-метки" if task.startswith("без-") else "метка"
        record("task.taken", "ok", {"id": task, "откуда": origin,
                                  "вызовы": snap["launched"].get(task, [])}, now)
    for task in sorted(old - set(snap["in_work"])):
        record("task.released", "ok", {"id": task, "откуда": "в_работе", "вызовы": []}, now)


def run_pass(now: float, who: str | None = None) -> int:
    data = load_data()
    folder = panel_dir()
    with state_lock(folder):
        try:
            return judge_pass(now, who, data, folder / "скорость.json")
        except Exception as exc:  # любой сбой прохода: состояние не трогаем, судья не молчит
            why = str(exc) if isinstance(exc, MeasureError) else f"{type(exc).__name__}: {exc}"
            record("mode.decision", "error", {"причина": why}, now)
            print(f"проход упал: {why}", file=sys.stderr)
            return 2


def judge_pass(now: float, who: str | None, data: dict, path: Path) -> int:
    prev = read_state(path)
    meas = measure((prev or {}).get("cpu_прошлый"))
    snap = gather(now, data)
    fact = facts()
    mode, known = resolve_mode(data)
    verdict = decide(prev, now, data, snap, meas, fact, mode)
    eff, work = verdict["eff"], snap["in_work"]
    started = len(set(work) | set(snap["started"]) | set(snap["claimed"]))
    limit = started_limit(verdict["tasks"], data)
    quota, quota_why = fill_quota(eff, started, limit, snap["take"], meas["raw"], data, len(snap["queued"]),
                                  snap["helpers"])
    told, said = tell_owner(prev or {}, now, data, mode, verdict)
    selected_changed = bool(prev) and (prev.get("выбранный") != mode)
    chose = who is not None or selected_changed
    state = {
        "ts": to_iso(now), "выбранный": mode, "выбранный_задач": verdict["tasks"],
        "эффективный": eff, "в_работе": work, "готовых": len(snap["take"]),
        "помощников": snap["helpers"], "заблокированы": snap["blocked"],
        "ждут_владельца": snap["waiting_count"], "к_взятию": snap["take"], "ждут_слияния": snap["queued"],
        "фантомов": snap["phantoms"], "без_метки": snap["no_label"],
        "зависимостей": snap["deps"], "битые": snap["broken"],
        "блокеры": verdict["block"], "не_действуют": verdict["muted"], "кандидаты": verdict["cand"],
        "поднят_ts": verdict["raised_at"],
        "режим_харнеса": harness_mode(data)[0],
        "выбор_ts": to_iso(now) if chose else (prev or {}).get("выбор_ts"),
        "добор": quota, "добор_почему": quota_why, "доводить": finish_first(snap["started"], limit),
        "ждут_ответа": snap["waiting_answer"],
        "замер": meas["state"], "cpu_прошлый": meas["cpu"], "причина": verdict["reason"],
        "сказано": told,
    }
    outcome = "ok" if known else "error"
    fingerprint = json.dumps([mode, eff, work, sorted(verdict["block"]), state["готовых"], quota, outcome],
                             ensure_ascii=False)
    due = (not prev or prev.get("решение_отпечаток") != fingerprint
           or now - (parse_ts(prev.get("решение_ts")) or 0) >= PULSE_S or not known)
    state["решение_ts"] = to_iso(now) if due else prev.get("решение_ts")
    state["решение_отпечаток"] = fingerprint
    # Состояние раньше событий: сторож и launch-plan читают его, журнал может задержать.
    write_state(path, state)
    if prev:
        if chose:
            record("mode.selected", "ok", {"было": prev.get("выбранный"), "стало": mode,
                                         "кто": who or "неизвестно"}, now)
        if prev.get("эффективный") != eff:
            record("mode.change", "ok", {"было": prev.get("эффективный"), "стало": eff,
                                       "причина": verdict["reason"], "сказано": said}, now)
        blocker_events(prev, verdict, meas, now)
        task_events(prev, snap, now)
    if due:
        body = {"выбранный": mode, "выбранный_задач": verdict["tasks"], "эффективный": eff,
                "было": (prev or {}).get("эффективный"), "в_работе": work, "взято": len(work),
                "готовых": len(snap["take"]), "без_метки": snap["no_label"],
                "фантомов": snap["phantoms"], "ждут_владельца": snap["waiting_count"],
                "блокеры": {name: rec.get("замер") or rec["причина"] for name, rec in verdict["block"].items()},
                "не_действуют": {name: rec["причина"] for name, rec in verdict["muted"].items()},
                "замер": meas["state"], "добор": quota, "причина": verdict["reason"]}
        record("mode.decision", outcome, body if known else {**body, "ошибка": "незнакомый HARNESS_MODE"}, now)
    return 0
