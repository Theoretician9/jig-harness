# Часть scripts/remote-run.py: постановка задания и один прогон от места до кода.
# Исполняется в пространстве имён remote-run.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции клиента в пробе видна каждой части.


START_ATTEMPTS = 3
START_PAUSE_SEC = 2
JOB_CRASHED = 1  # runner-job упал или не запустил юнит; 2 — отказ по существу, 3 — нет места: их не повторяют


def start_run(d: Door, job: dict, owner: str) -> None:
    """«прогнать» после записи идут/<id>; временный отказ — до START_ATTEMPTS попыток с тем же id.

    После обрыва ssh прогон мог стартовать: повтору предшествует «состояние», и свой прогон там —
    удача, а не второе задание. Не ясно и после попыток — файл идут/<id> остаётся сироте.
    Новая попытка — только в пределах срока первой: ssh, молчавший весь срок ожидания места, уже
    отстоял очередь, и второе такое ожидание дольше здешнего прогона."""
    run_id = job["id"]
    pending = pending_dir(d) / run_id
    pending.parent.mkdir(parents=True, exist_ok=True)
    pending.write_text(owner, encoding="utf-8")
    body = json.dumps(job, ensure_ascii=False)
    limit = job["ждать_места_с"] + number(d.values, "RUNNER_SSH_TIMEOUT_SEC", 10)
    deadline = time.monotonic() + limit
    link_lost = False
    state = "нет такого"
    for attempt in range(1, START_ATTEMPTS + 1):
        if state == "нет такого":
            done = ssh_call(d, f"прогнать {run_id}", data=body, timeout=limit)
            if done is not None and done.returncode == 0:
                return
            if done is None or done.returncode == 255:
                link_lost = True
                why = "прогнать: ssh не ответил"
            else:
                last = (done.stderr.strip().splitlines() or ["?"])[-1][:200]
                why = f"прогнать: код {done.returncode}: {last}"
                # После обрыва отказ «прогон уже был» значит «поставлен»: судит состояние ниже.
                if done.returncode != JOB_CRASHED and not (link_lost and "уже был" in last):
                    break
        if link_lost:
            time.sleep(START_PAUSE_SEC)
            state = run_state(d, run_id)
            if state in ("идёт", "готов"):
                return
        elif attempt < START_ATTEMPTS:
            time.sleep(START_PAUSE_SEC)
        if time.monotonic() >= deadline:
            break
    if not link_lost:
        pending.unlink(missing_ok=True)
    raise Unavailable(why)


def submit_job(d: Door, req: Request, late_stages=None, extras=None) -> tuple[dict, dict] | None:
    """Версия → задание: всё до запуска на runner. Возврат — задание и ответ готовности входа.
    late_stages — ступени, которых пока нет (тень): версии уходят раньше, ступени берутся перед
    заданием; пустые — отправлять нечего, None. extras(run_id) — свои ссылки прогона (вид «типовая»)."""
    tree = req.tree or d.project
    # Версии сверяются до «готов»: чужой sha не должен стоить ssh на runner и события fallback.
    require_commits(tree, {"основа": req.base_commit, "предмет": req.subject, "база": req.range_base})
    package_sha = package_head(d, req.package)
    run_id = new_run_id()
    # Место — раньше ssh и снимка: занятому пулу отказ ничего не стоит, и спрашивать его можно часто.
    waited = 0.0
    if owner_of(req) == PROBE:
        waited = take_probe_place(d, run_id, req.place)
        if req.place_mark:
            req.place_mark.write_text("место", encoding="utf-8")
    else:
        # До отправки, а не при постановке: пока версии ворот едут, пробы не занимают места рядом с ними.
        pending_dir(d).mkdir(parents=True, exist_ok=True)
        (pending_dir(d) / run_id).write_text(owner_of(req), encoding="utf-8")
    try:
        job, answer = send_versions(d, req, run_id, package_sha, late_stages, extras)
    except BaseException:
        (pending_dir(d) / run_id).unlink(missing_ok=True)  # на runner ещё ничего не поставлено
        raise
    if job is None:
        (pending_dir(d) / run_id).unlink(missing_ok=True)
        return None
    began = time.monotonic()
    start_run(d, job, owner_of(req))  # «прогнать» отвечает, когда место на runner взято
    report_place("ok", owner_of(req), waited + time.monotonic() - began, req.place)
    return job, answer


def refuse_secrets(req: Request) -> None:
    """Мимо снимка едут слова ступеней и среда, а путь каталога секретов в приложенном файле снимок не судит."""
    root, values = passport()
    folder = values.get("SECRETS_DIR") or config._места(root, values.get("STATE_DIR", ""))["SECRETS_DIR"]
    words = [str(word) for step in req.stages for word in step.get("команда") or []]
    words += [f"{name}={value}" for name, value in task_environment().items()]
    found = outgoing_secrets.finding(words, folder)
    if found:
        raise Unavailable(f"в команде или среде {found}")
    for path in req.attached:
        if outgoing_secrets.finding([path.read_text(encoding="utf-8")], folder):
            raise Unavailable("снимок с секретом")


def send_versions(d: Door, req: Request, run_id: str, package_sha: str, late_stages, extras) -> tuple:
    """Готовность входа, снимок и версии на runner. Возврат — задание (None — отправлять нечего) и ответ входа."""
    tree = req.tree or d.project
    refuse_secrets(req)
    master = master_entry(d.project)
    answer = ready(d, master)
    subject = req.subject
    if not subject:
        subject = take_snapshot(tree, req.attached)
        if not check_secrets("--range", f"HEAD..{subject}", str(tree), cwd=tree):
            raise Unavailable("снимок с секретом")
    refuse_redirects(tree)
    shas = (("основа", req.base_commit), ("предмет", subject), ("база", req.range_base))
    push_refs(d, tree, "project", {f"refs/runs/{run_id}/{name}": sha for name, sha in shas})
    # Коммит master — из здешнего проекта: у «пробы» tree — снимок, master в нём нет.
    push_refs(d, d.project, "project", {f"refs/runs/{run_id}/вход": master.commit})
    if extras:
        extras(run_id)
    push_refs(d, d.package, "package", {f"refs/runs/{run_id}/пакет": package_sha})
    if late_stages:
        req = req._replace(stages=late_stages())
        if not req.stages:
            return None, answer
        refuse_secrets(req)
    return build_job(d, req, run_id, subject, package_sha, master), answer


def log_root(d: Door) -> Path:
    root, values = passport()
    return Path(values.get("LOG_DIR") or config._места(root)["LOG_DIR"])


def keep_gate_timing(d: Door, folder: Path) -> None:
    """gate.check runner — в журнал gates-timing каталога $LOG_DIR/runner/: читатели длительностей не
    смешают скорости машин (§5.2). Запись — через events.emit; каталог журнала подменяется только
    на время записи, состояние журналов остаётся общим."""
    rows = folder / "gates-timing.jsonl"
    if not rows.is_file():
        return
    saved = {k: os.environ.get(k) for k in ("HARNESS_LOG_DIR", "HARNESS_EVENTS_STATE")}
    target = log_root(d) / "runner"
    target.mkdir(parents=True, exist_ok=True)
    os.environ.update(HARNESS_EVENTS_STATE=events.state_dir(), HARNESS_LOG_DIR=str(target))
    try:
        for line in rows.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
                events.emit(SRC, row["event"], row["outcome"], journal="gates-timing", data=row.get("data"),
                            at=row.get("ts"))
            except (ValueError, KeyError, TypeError):
                continue  # строка коробки без события — не журнал
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def check_gate_stages(req: Request, summary: dict) -> None:
    """Итог «готов» без ступени или без её кода — не зелёный: клиент уйдёт на здешний путь."""
    got = {step.get("имя"): step for step in summary.get("ступени", []) if isinstance(step, dict)}
    for step in req.stages:
        name = step["имя"]
        code = got.get(name, {}).get("код")
        if not isinstance(code, int):
            raise Unavailable(f"итог runner неполный: нет ступени {name} с кодом")
        if code:
            return  # красная ступень останавливает коробку: следующие не шли, и это не дыра


def run(d: Door, req: Request, extras=None, verdict_of=None) -> int:
    """Одна дорога на ворота, мутации, пробы и типовую: версия → задание → опрос → итог."""
    job, _ = submit_job(d, req, extras=extras)
    run_id = job["id"]
    emit_runner("runner.start", "ok", {"id": run_id})
    began, verdict = time.monotonic(), "error"
    try:
        wait_for_result(d, run_id)
        try:
            summary = receive_result(d, job, req.out_dir)
        finally:
            (pending_dir(d) / run_id).unlink(missing_ok=True)
        if summary.get("исход") in ("готов", "предел"):
            verdict = "ok"
    finally:
        emit_runner("runner.end", verdict, {"id": run_id, "секунд": round(time.monotonic() - began, 1),
                                            "исход": summary.get("исход") if verdict == "ok" else "error"})
    if req.kind == "ворота":
        keep_gate_timing(d, req.out_dir)
    outcome = summary.get("исход")
    answer = {"машина": "runner", "исход": outcome, "ступени": summary.get("ступени", [])}
    if outcome == "предел":
        print(json.dumps({**answer, "причина": "не дошли"}, ensure_ascii=False))
        return LIMIT
    if outcome != "готов":
        raise Unavailable(f"итог runner битый: исход {outcome!r}")
    if req.kind == "ворота":
        check_gate_stages(req, summary)
    if verdict_of:
        return verdict_of(summary, req.out_dir)
    print(json.dumps(answer, ensure_ascii=False))
    return 0


STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
