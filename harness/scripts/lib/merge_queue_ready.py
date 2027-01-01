# Часть scripts/merge-queue.py: отметки готовности: ветка с отметкой встаёт в очередь без смены.
# Исполняется в пространстве имён merge-queue.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции очереди в пробе видна каждой части.

# Знаков причины в толчке смене: панель — одна строка, целиком причина лежит в отметке.
REFUSAL_WORDS = 600


def ready_file(ctx: Context, branch: str) -> Path:
    return ctx.queue_dir / READY / f"{branch.replace('/', '%2F')}.json"


def ready_key(branch: str) -> str:
    """Ключ тревоги — строчная латиница, как у брошенных веток."""
    return READY_KEY_PREFIX + re.sub(r"[^a-z0-9._-]+", "-", branch.lower())


def mark_ready(ctx: Context, target: str, after: str | None, first: bool) -> None:
    """--готова: отметка файлом, подаёт дежурный, а срочную — сам зов. Повторная отметка заменяет
    прежнюю с её причиной."""
    tree = find_tree(ctx, target)
    require_clean(tree)
    branch = tree["branch"]
    if after == branch:
        raise Stop(2, f"ветка {branch} не может ждать саму себя")
    if after and not rev(ctx.project, f"refs/heads/{after}") and not landed(ctx, after, queue_outcomes(ctx)):
        raise Stop(2, f"зависимости {after} нет ни веткой, ни слитой")
    mark = {
        "ветка": branch, "sha": rev(ctx.project, f"refs/heads/{branch}"), "после": after, "первой": first,
        "кто": os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("USER") or "?", "когда": now_iso(),
        "подаёт": os.getpid() if first else None,
        "сказано": read_json_or_empty(ready_file(ctx, branch)).get("сказано")}
    write_json_atomic(ready_file(ctx, branch), mark)
    if first and submit_first(ctx, mark):
        return
    # До хода дежурного прежнюю заявку забрал бы любой слиятель — раньше зависимости.
    queued = find_request(ctx, branch) if after else None
    if queued and not landed(ctx, after, queue_outcomes(ctx)):
        withdraw(ctx, queued[0])
    say("отмечена готовой: подаст дежурный" + (f" после слияния {after}" if after else ""))


def submit_first(ctx: Context, mark: dict) -> bool:
    """Срочная не ждёт захода дежурного: тот же путь подачи, но сразу. Ложь — подавать рано (зависимость
    не слита, вершина сдвинулась): отметка осталась дежурному. Отказ предпроверки — код 3 и отметка с причиной."""
    require_main_on_master(ctx)
    submit_marked(ctx, mark, queue_outcomes(ctx))
    try:
        left = json.loads(ready_file(ctx, mark["ветка"]).read_text(encoding="utf-8"))
    except FileNotFoundError:
        say("срочная подана: встанет первой")
        wake_merger(ctx)
        return True
    if left.get("причина"):
        raise QueueStop(3, f"срочная не подана: {left['причина']}", {"причина": "не подана"}, journal=False)
    return False


def wake_merger(ctx: Context) -> None:
    """Слиятеля нет — дежурный зовётся сейчас, а не ходом крона. Своей сессией: слияние переживает зов."""
    lock = try_lock(ctx)
    if lock is None:
        return
    lock.close()
    with (ctx.log_dir / "merge-queue-duty.log").open("a", encoding="utf-8") as log:
        subprocess.Popen([sys.executable, str(HERE / "merge-queue.py"), "--дослужить"], cwd=ctx.project,
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)


def being_submitted(mark: dict) -> bool:
    """Срочную сейчас подаёт её зов. Умер, не подав, — отметка снова за дежурным."""
    try:
        os.kill(int(mark.get("подаёт") or ""), 0)
    except (ValueError, OSError):
        return False
    return True


def queue_outcomes(ctx: Context) -> dict:
    return abandoned.outcomes(ctx.queue_dir, ctx.log_dir / f"{MQ_JOURNAL}.jsonl")


def adds_nothing(ctx: Context, tip: str) -> bool:
    tree, conflicts = merge_preview(ctx.project, "master", tip)
    return not conflicts and tree == rev(ctx.project, "master^{tree}")


def landed(ctx: Context, branch: str, last: dict) -> bool:
    """Ветка слита. Очередь сливает rebase'ом, поэтому судим не по предкам: итог «слито» (её или её
    rb-ветки) и ни одной темы вне master, а без итога — слияние с master ничего к нему не добавляет."""
    names = (branch, rebased_name(branch))
    if any(find_request(ctx, name) or ready_file(ctx, name).exists() for name in names):
        return False
    merged = any(last[name]["итог"] in MERGED_RESULTS for name in names if name in last)
    tip = rev(ctx.project, f"refs/heads/{branch}")
    if tip is None:
        return merged
    if merged:
        subjects = set(git_out(ctx.project, "log", "--format=%s", "master").splitlines())
        return not abandoned.unmerged_subjects(ctx.project, branch, subjects)
    if is_ancestor(ctx.project, tip, "master"):     # ветка без единого коммита — не слитая
        return False
    return adds_nothing(ctx, tip)


def drop_ready(ctx: Context, branch: str) -> None:
    ready_file(ctx, branch).unlink(missing_ok=True)
    alarm_file(ctx, ready_key(branch)).unlink(missing_ok=True)
    if (ctx.project / "scripts" / "alert-task.py").is_file():
        call_alert(ctx, [f"--resolve={ready_key(branch)}"])


def refuse_ready(ctx: Context, mark: dict, reason: str) -> None:
    """Отметка остаётся с причиной, тревога — одна на причину; снимает её новая отметка. Смене скажет tell_refused."""
    if mark.get("причина") == reason:
        return
    write_json_atomic(ready_file(ctx, mark["ветка"]), {**mark, "причина": reason})
    write_alarm(ctx, ready_key(mark["ветка"]), f"Очередь слияния: готовая ветка {mark['ветка']} не подана",
                f"{reason[-1500:]}\nПочинить и отметить снова: python3 scripts/merge-queue.py {mark['ветка']} --готова")


def tell_refused(ctx: Context) -> None:
    """Отказы отметок — смене мимо карточек: их у сторожа потолок, а без починки ветка не встанет. Весть одна
    на вершину; не принятую панелью досылает следующий ход дежурного. Толчок один на все отметки: занятая
    панель держит его до минуты, и по толчку на отметку дежурный не дошёл бы до слияния."""
    fresh = []
    for name in list_names(ctx.queue_dir / READY):
        mark = read_json_or_empty(ctx.queue_dir / READY / name)
        if not mark.get("причина"):
            continue
        tip = rev(ctx.project, f"refs/heads/{mark['ветка']}") or ""
        if mark.get("сказано") != tip:
            fresh.append((mark, tip))
    if not fresh:
        return
    room = REFUSAL_WORDS // len(fresh)
    named = "; ".join(f"{mark['ветка']}: {events.mask_secrets(' '.join(mark['причина'].split()))[:room]}"
                      for mark, _ in fresh)
    text = (f"[очередь слияния] Готовые ветки не поданы — {named}. Починить и отметить снова: "
            f"python3 scripts/merge-queue.py <ветка> --готова")
    if not kick_shift(ctx, text, {"готовые": [mark["ветка"] for mark, _ in fresh]}):
        return
    for mark, tip in fresh:
        # Толчок идёт до минуты: отметку за это время могли заменить новой, и её не затираем.
        if read_json_or_empty(ready_file(ctx, mark["ветка"])) == mark:
            write_json_atomic(ready_file(ctx, mark["ветка"]), {**mark, "сказано": tip})


def remind_waiting(ctx: Context, mark: dict) -> None:
    """Зависимость не сливается долго: тревога одна на отметку, сама отметка ждёт дальше."""
    if mark.get("напомнено") or time.time() - requested_at({"подано": mark["когда"]}) < READY_WAIT_ALARM_SECONDS:
        return
    write_json_atomic(ready_file(ctx, mark["ветка"]), {**mark, "напомнено": True})
    write_alarm(ctx, ready_key(mark["ветка"]), f"Очередь слияния: готовая ветка {mark['ветка']} ждёт зависимость",
                f"{mark['после']} не слита с {mark['когда']}. Слить её или отметить ветку снова без --после.")


def raise_tree(ctx: Context, branch: str) -> Path:
    where = ctx.mq_dir / f"q-{branch.removeprefix(LEGACY_BRANCH_PREFIX).replace('/', '-')}"
    added = git(ctx.project, "worktree", "add", str(where), branch)
    if added.returncode:
        raise Stop(6, f"дерево ветки не заведено: {added.stderr.strip()}")
    return where


def withdraw(ctx: Context, name: str) -> bool:
    """Заявка снята отметкой; и лежащая: её очередь вернула бы сама. Ложь — её уже взяла пачка."""
    return cancel_request(ctx, name) or cancel_request(ctx, name, HELD)


def submit_marked(ctx: Context, mark: dict, last: dict) -> None:
    branch = mark["ветка"]
    tip = rev(ctx.project, f"refs/heads/{branch}")
    found = find_request(ctx, branch)
    ended = max((last[name] for name in (branch, rebased_name(branch)) if name in last),
                key=lambda row: row["ts"], default={})
    waits = bool(mark.get("после")) and not landed(ctx, mark["после"], last)
    if find_request(ctx, rebased_name(branch)):
        return None    # прежняя вершина едет rb-веткой: обе разом судились бы дважды
    if found and waits:
        if not withdraw(ctx, found[0]):
            return None    # пачка уже взяла её: отметка дождётся итога
    # Подана руками мимо отметки и ждёт в очереди.
    elif found and not (ctx.queue_dir / HELD / found[0]).exists():
        # В пачке прежняя вершина: отметка на новую ждёт её итога. Вне пачки вершину перечитает забор.
        if found[1].get("orig_sha") not in (None, mark["sha"]) and (ctx.queue_dir / "взяты" / found[0]).exists():
            return None
        if mark.get("первой"):
            make_first(ctx, *found)
        return drop_ready(ctx, branch)
    # Слита мимо отметки: ветка сдвинута на влитое либо снята. Судим по содержимому, а не по темам коммитов:
    # у исправленного коммита (--amend) тема прежняя.
    if (ended.get("итог") in MERGED_RESULTS and ended["ts"] >= requested_at({"подано": mark["когда"]})
            and (tip is None or is_ancestor(ctx.project, tip, "master") or adds_nothing(ctx, tip))):
        return drop_ready(ctx, branch)
    if tip != mark["sha"]:
        return refuse_ready(ctx, mark, f"вершина сдвинулась после отметки {mark['sha'][:10]}")
    if mark.get("причина"):
        return None
    if waits:
        return remind_waiting(ctx, mark)
    said = io.StringIO()
    try:
        with capture(said):
            tree = find_tree(ctx, branch)
            require_clean(tree)
            presubmit(ctx, branch, Report(branch), None)
            if tree["path"] is None:
                tree["path"] = raise_tree(ctx, branch)
    except Stop as stop:
        return refuse_ready(ctx, mark, f"{said.getvalue()}{stop.message}")
    # Предпроверка шла минуты: сдвиг за это время скажет следующий ход.
    if rev(ctx.project, f"refs/heads/{branch}") == tip:
        place_request(ctx, tree, bool(mark.get("первой")))
        drop_ready(ctx, branch)
    return None


def submit_ready(ctx: Context) -> None:
    """Дежурный, под своим замком: отмеченные ветки — в очередь. Порядок — по времени отметки."""
    marks = []
    for name in list_names(ctx.queue_dir / READY):
        try:
            marks.append(json.loads((ctx.queue_dir / READY / name).read_text(encoding="utf-8")))
        except FileNotFoundError:
            continue
        except ValueError:
            quarantine(ctx, READY, name)
    if not marks or git_out(ctx.project, "symbolic-ref", "--short", "-q", "HEAD") != "master":
        return
    last = queue_outcomes(ctx)
    for mark in sorted(marks, key=lambda mark: mark["когда"]):
        if being_submitted(mark):
            continue
        # Предпроверка каждой — минуты: поданное до неё сливает другой процесс, а не этот после последней.
        if list_names(ctx.queue_dir / "заявки"):
            wake_merger(ctx)
        try:
            submit_marked(ctx, mark, last)
        except Exception:  # noqa: BLE001 — одна отметка не роняет дежурного: за ним слияние всей очереди
            refuse_ready(ctx, mark, crash_text())
    tell_refused(ctx)
