# Часть scripts/remote-run.py: тень: пары, сверка, правило флейка.
# Исполняется в пространстве имён remote-run.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции клиента в пробе видна каждой части.


# ---- тень: пары, сверка, правило флейка (спека §3.1 п. 2, §9.2) ----

PAIR_MAX_AGE_SEC = 86400  # итоги и ссылки runner живут сутки (§3.2): позже итога не будет


def shadow_dir(d: Door) -> Path:
    return d.state_dir / "runner" / "тень"


def write_json(path: Path, data: dict) -> None:
    """Атомарно: сверку и отправку ведут разные процессы."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}")
    temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    temp.rename(path)


def start_shadow(d: Door, req: Request) -> int:
    """Отправить задание тени и НЕ ждать итога. Со stdin приходят строка ступеней (отправка версий
    начата раньше) и строка здешнего вердикта; пара ложится файлом. Пустой вердикт — пара не нужна,
    задание снимается."""
    def read_line() -> list | dict:
        try:
            return json.loads(sys.stdin.readline() or "null")
        except ValueError:
            return None

    sent = submit_job(d, req, late_stages=lambda: read_line() or [])
    if sent is None:
        return 0
    job, answer = sent
    run_id = job["id"]
    verdict = read_line()
    if isinstance(verdict, dict) and verdict:
        write_json(shadow_dir(d) / f"{run_id}.json",
                   {"задание": job, "локально": verdict, "sha_входа": f"{answer.get('sha_якоря')}:{job['вход']['груз_sha']}",
                    "правила_sha": passport_rules_sha()})
        (pending_dir(d) / run_id).unlink(missing_ok=True)
    else:
        cancel(d, run_id)
    return 0


def selection_names(job: dict) -> list:
    return next((step.get("имена", []) for step in job["ступени"] if step["имя"] == "выбор"), [])


def local_results(local: dict, scope: list, here: list) -> tuple[set, dict | None]:
    """Красные pre-commit здешнего вердикта и {имя: красная?} выбора (None — выбор здесь не шёл).
    Судится то, что гнал runner: гейты here (runner.yaml → здесь_pre_commit) коробка не гонит."""
    reds = set(local.get("красные") or [])
    if local.get("ступень") == "pre-commit":
        return reds - set(here), None
    return set(), {name: name in reds for name in local.get("выбор") or [] if name in scope}


def runner_results(summary: dict, names: list) -> tuple[set, dict | None]:
    """Красные pre-commit итога runner и {имя: красная?} выбора (None — выбор не шёл). names —
    выбор задания: runner-run пишет ступень {имя, код, секунд}, своих имён выбора у неё нет."""
    steps = {step["имя"]: step for step in summary.get("ступени", [])}
    pre = steps.get("pre-commit")
    if pre and pre.get("код"):
        return set(pre.get("красные") or []), None
    selection = steps.get("выбор") or {}
    reds = set(selection.get("красные") or [])
    return set(), {name: name in reds for name in names}


def gate_output_parser():
    """Разбор вывода ворот — у очереди слияния (red_names, read_log): вывод runner судится той же
    грамматикой строк, что очередь читает у своих ворот; копия разошлась бы с ней молча."""
    spec = importlib.util.spec_from_file_location("merge_queue_lib", HERE / "merge-queue.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fetch_summary(d: Door, job: dict) -> dict:
    """Итог runner; красным ступеням — «красные» из вывод-<ступень>.log: в ступени.jsonl их нет."""
    with tempfile.TemporaryDirectory(prefix="mq-runner-") as tmp:
        summary = receive_result(d, job, Path(tmp))
        parser = gate_output_parser()
        for step in summary.get("ступени", []):
            if step.get("код"):
                step["красные"] = parser.red_names(parser.read_log(Path(tmp), step["имя"]))
        return summary


def solo_job_request(job: dict, name: str) -> Request:
    ceiling = (job.get("потолки_с") or {}).get("выбор") or 3600
    return Request("ворота", None, job["основа"], job["предмет"], job["база"],
                   [{"имя": "выбор", "имена": [name], "потолок_с": ceiling}], None)


def start_solo(d: Door, job: dict, name: str) -> str:
    """Новое задание на тот же предмет с одной проверкой; задание переживает клиент."""
    solo, _ = submit_job(d, solo_job_request(job, name))
    (pending_dir(d) / solo["id"]).unlink(missing_ok=True)
    return solo["id"]


SOLO_TAIL_BYTES = 64 * 1024


def solo_log_path(d: Door, job: dict, name: str) -> Path:
    """Файл хвоста здешнего соло: в каталоге журналов, не в дереве соло — оно снимается."""
    safe = re.sub(r"[^\w.-]+", "_", name)
    return log_root(d) / "runner" / f"соло-{job.get('id')}-{safe}.log"


def local_solo(d: Door, job: dict, name: str) -> bool:
    """Красна ли проверка здесь: `gates.sh --только <имя>` в дереве на предмет (HEAD — основа).
    Вывод красного соло — доказательство расхождения: хвост stdout+stderr ложится файлом solo_log_path."""
    where = d.project / ".claude" / "worktrees" / f"shadow-{os.getpid()}-{time.time_ns()}"
    git_out(d.project, "worktree", "add", "--detach", str(where), job["основа"])
    try:
        git_out(where, "read-tree", "--reset", "-u", job["предмет"])
        env = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
               "LOG_DIR": str(log_root(d)), "HARNESS_GATE_RANGE": f"{job['база']}..{job['предмет']}"}
        try:
            # --всё — как у runner-run: соло тяжёлой без него «не прогнано» на обеих сторонах.
            done = subprocess.run(["bash", "scripts/gates.sh", "--только", name, "--всё"], cwd=where, env=env,
                                  capture_output=True, timeout=number(d.values, "GATES_RUN_TIMEOUT_SEC", 5400))
            if done.returncode != 0:
                log = solo_log_path(d, job, name)
                log.parent.mkdir(parents=True, exist_ok=True)
                log.write_bytes((done.stdout + done.stderr)[-SOLO_TAIL_BYTES:])
            return done.returncode != 0
        except subprocess.TimeoutExpired:
            return True
    finally:
        git_out(d.project, "worktree", "remove", "--force", str(where))


def count_pair(d: Door, pair: dict, outcome: str = "ok") -> int:
    """Пар с обнуления; правка кода стороны runner (sha_входа) или правил паспорта обнуляет счёт (§9.2).
    Пара чужого ключа, отправленная раньше обнуления, — 0: её итог приходит позже новых (сверка
    идёт по имени файла, а в нём pid), и она не свидетель ни нового ключа, ни повода его сбросить.
    Исход пары (ok/diverge) ложится в счёт: «последние N» иначе не вычислить."""
    path = d.state_dir / "runner" / "тень-счёт.json"
    key = {"sha_входа": pair.get("sha_входа"), "правила_sha": pair.get("правила_sha")}
    born = int(pair["задание"]["id"].rsplit("-", 1)[-1])  # new_run_id: хвост — time_ns отправки
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    if state.get("ключ") != key:
        if born < state.get("с", 0):
            return 0
        state = {"ключ": key, "пар": 0, "с": born, "исходы": []}
    state["пар"] += 1
    state["исходы"] = [*state.get("исходы", []), outcome]
    write_json(path, state)
    return state["пар"]


def emit_runner(event: str, outcome: str, data: dict) -> None:
    events.emit(SRC, event, outcome, journal="runner", data=data)


def conclude(d: Door, path: Path, pair: dict, flakes: dict, diverged: dict) -> None:
    """Суд над парой: события, счёт, пара снята. flakes/diverged — {имя: данные}."""
    run_id = pair["задание"]["id"]
    count = count_pair(d, pair, "diverge" if diverged else "ok")
    if count == 0:  # пара ключа, обнулённого до неё: ни свидетель, ни повод нового ключа
        emit_runner("runner.old-key", "skipped", {"id": run_id, "причина": "старый ключ"})
        path.unlink(missing_ok=True)
        return
    for name, data in flakes.items():
        emit_runner("runner.flake", "ok", {"имя": name, "id": run_id, "пар": count, **data})
    for name, data in diverged.items():
        emit_runner("runner.diverge", "error", {"имя": name, "id": run_id, "пар": count, **data})
    if not flakes and not diverged:
        emit_runner("runner.shadow", "ok", {"id": run_id, "пар": count})
    path.unlink(missing_ok=True)


def expired(pair: dict) -> bool:
    """Пара старше суток по id (хвост — time_ns отправки): runner снял итог и ссылки (§3.2). Возраст файла
    не годится: пару переписывают при каждом заходе."""
    return time.time_ns() - int(pair["задание"]["id"].rsplit("-", 1)[-1]) > PAIR_MAX_AGE_SEC * 10**9


def candidates_of(pair: dict, summary: dict) -> tuple[list, list]:
    """(имена с разным итогом, из них красные pre-commit). У pre-commit соло нет: его имена —
    не проверки gates.sh, расхождение там сразу расхождение. Выбор сравним, только если он шёл
    на обеих сторонах: за красным pre-commit его нет, и «не шёл» — не «зелёный»."""
    scope = selection_names(pair["задание"])
    pre_mine, mine = local_results(pair["локально"], scope, runner_conf()["здесь_pre_commit"])
    pre_theirs, theirs = runner_results(summary, scope)
    pre = sorted(pre_mine ^ pre_theirs)
    if pre or mine is None or theirs is None:
        return pre, pre
    return sorted(n for n in mine.keys() | theirs.keys() if mine.get(n) != theirs.get(n)), []


def open_pair(d: Door, path: Path, pair: dict, summary: dict) -> None:
    """Первый заход: итог runner получен. Совпало — суд; разное в pre-commit — расхождение;
    разное в выборе — соло-задания на runner, пара ждёт их."""
    differ, pre = candidates_of(pair, summary)
    if not differ:
        conclude(d, path, pair, {}, {})
    elif pre:
        conclude(d, path, pair, {}, {n: {"ступень": "pre-commit"} for n in pre})
    else:
        pair["кандидаты"] = {name: start_solo(d, pair["задание"], name) for name in differ}
        write_json(path, pair)


def finish_pair(d: Door, path: Path, pair: dict) -> None:
    """Второй заход: все соло-задания готовы — перегон здесь и сравнение."""
    job, flakes, diverged = pair["задание"], {}, {}
    for name, solo_id in pair["кандидаты"].items():
        solo = {"id": solo_id, "основа": job["основа"], "предмет": job["предмет"]}
        there = runner_results(fetch_summary(d, solo), [name])[1].get(name)
        here = local_solo(d, job, name)
        data = {"локально": here, "runner": there}
        log = solo_log_path(d, job, name)
        if here and log.is_file():
            data["вывод"] = str(log)
        (flakes if there == here else diverged)[name] = data
    conclude(d, path, pair, flakes, diverged)


def settle_pair(d: Door, path: Path) -> None:
    try:
        pair = json.loads(path.read_text(encoding="utf-8"))
        job, run_id = pair["задание"], pair["задание"]["id"]
        if not isinstance(pair["локально"], dict):
            raise TypeError
    except (OSError, ValueError, KeyError, TypeError):
        path.unlink(missing_ok=True)  # битая пара — судить нечем
        return
    waiting = pair.get("кандидаты")
    ids = list(waiting.values()) if waiting else [run_id]
    states = [run_state(d, i) for i in ids]
    if states != ["готов"] * len(ids) and expired(pair):
        # итога и не могло быть: runner снял его по сроку — это не расхождение и не в счёт
        emit_runner("runner.expired", "skipped", {"id": run_id, "причина": "пара старше суток, итога нет"})
        path.unlink(missing_ok=True)
        return
    if "нет такого" in states:
        conclude(d, path, pair, {}, {"прогон": {"причина": "прогон исчез на runner"}})
        return
    if states != ["готов"] * len(ids):
        return
    try:
        if waiting:
            finish_pair(d, path, pair)
            return
        summary = fetch_summary(d, job)
    except Unavailable:
        if expired(pair):
            conclude(d, path, pair, {}, {"прогон": {"причина": "итог runner не получен за сутки"}})
        return
    if summary.get("исход") != "готов":
        conclude(d, path, pair, {}, {"прогон": {"причина": f"исход runner: {summary.get('исход')}"}})
        return
    open_pair(d, path, pair, summary)


def shadow_total(d: Door) -> dict:
    """Критерий выхода тени (§9.2): не меньше порога пар под текущим ключом и ни одного расхождения в
    последних «порог» парах. Порог — данные runner.yaml; счёт хранит исход каждой пары."""
    try:
        state = json.loads((d.state_dir / "runner" / "тень-счёт.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    limit = runner_conf()["тень"]["пар_для_выхода"]
    outcomes = state.get("исходы", [])
    window = outcomes[-limit:]
    series = len(outcomes) - (max((i for i, o in enumerate(outcomes) if o != "ok"), default=-1) + 1)
    bad = window.count("diverge")
    return {"ключ": state.get("ключ"), "пар": state.get("пар", 0), "расхождений_в_последних": bad,
            "чистая_серия": series, "готово": state.get("пар", 0) >= limit and bad == 0, "порог": limit}


def cmd_total(argv: list[str]) -> int | None:
    if argv:
        return None
    d = door()
    if d is None:
        return UNAVAILABLE
    print(json.dumps(shadow_total(d), ensure_ascii=False))
    return 0


def settle_pairs(d: Door, until: float | None = None) -> int:
    """`тень-сверить`: судить законченные пары; незаконченные остаются. Один судья за раз.
    until — только пары, лёгшие до этого времени: цикл очереди судит пары, что были до него,
    а не ту, что кладёт сам."""
    where = shadow_dir(d)
    if not where.is_dir():
        return 0
    with (where / ".lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        for path in sorted(where.glob("*.json")):
            if until is None or path.stat().st_mtime < until:
                settle_pair(d, path)
    return 0
