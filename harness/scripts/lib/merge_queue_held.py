# Часть scripts/merge-queue.py: держания, перенос отказанной ветки в rb-ветку, остаток пачки.
# Исполняется в пространстве имён merge-queue.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции очереди в пробе видна каждой части.

def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def blameless(fields: dict) -> bool:
    """Код 3 не по вине ветки: красные выбора есть, и каждая красна и на master. Красные
    pre-commit и «не дошли» сюда не попадают — их master не объясняет. Ступень нужна: красные
    pre-commit тоже лежат в «красные», и без неё они сошли бы за красные выбора."""
    reds = fields.get("красные") or []
    return (fields.get("ступень") == "выбор" and bool(reds)
            and set(reds) <= set(fields.get("красны_на_master") or []))


def unheld(branch: str, reason: str) -> None:
    events.emit(SRC, "mq.держание-снято", "skipped", journal=MQ_JOURNAL,
                data={"ветка": branch, "причина": reason})


def blocked_requests(ctx: Context) -> dict[str, dict]:
    """Заявки, что лежат из-за правок основного дерева: имя → заявка."""
    found = {name: read_request(ctx, HELD, name) for name in list_names(ctx.queue_dir / HELD)}
    return {name: request for name, request in found.items() if request and request.get("причина") == BLOCKED}


def return_unblocked(ctx: Context) -> None:
    """Отпавшие кодом 4 — назад в очередь, когда мешавшее ушло: возврат раньше гнал бы ворота впустую.
    Спор карты судит тот же коммит, что и перед пачкой; журналы задач слияние коммитит само."""
    blocked = blocked_requests(ctx)
    by_map = [r["ветка"] for r in blocked.values() if set(r["мешают"]) & set(cards.MAP_FILES)]
    if by_map:
        with contextlib.suppress(cards.LockBusy):    # не легла — карта грязна, и заявки по ней лежат дальше
            commit_dirty_map(ctx, by_map[0])
    for name, request in blocked.items():
        paths = [path for path in request["мешают"] if not task_journal(path)]
        if paths and git_out(ctx.project, "status", "--porcelain", "--", *paths):
            continue
        requeue_held(ctx, name, request, by_queue=True)
        unheld(request["ветка"], "помеха ушла")


def rebased_name(branch: str) -> str:
    return REBASED_PREFIX + branch.removeprefix(LEGACY_BRANCH_PREFIX)


def drop_rebased(ctx: Context, where: Path, branch: str) -> None:
    """Неудавшийся перенос: дерево и свежая rb-ветка (создана этим же переносом) убираются."""
    git(ctx.project, "worktree", "remove", "--force", str(where))
    git(ctx.project, "branch", "-D", branch)


def enqueue_rebased(ctx: Context, branch: str, where: Path) -> None:
    """Заявка на rb-ветку — той же формой, что пишет подача руками; ждущего итога у неё нет."""
    name = f"{time.time_ns()}-{os.getpid()}.json"
    write_json_atomic(ctx.queue_dir / "заявки" / name,
                      {"ветка": branch, "дерево": str(where), "pid": os.getpid(), "подано": now_iso(),
                       "попыток": 0, "одна": False, "сирота": 0, "слиятель": None, "orig_sha": None,
                       "первой": False})


def move_to_rebased(ctx: Context, entry: Entry) -> tuple[str, list]:
    """Перенос ветки на текущий master в rb-ветку со своим деревом. → (rb-ветка, []) или
    ("", [причина отказа, файлы конфликта…]). Исходная ветка не трогается: rb-ветка встаёт на её
    вершину и двигается сама."""
    target = rebased_name(entry.branch)
    if entry.branch.startswith(REBASED_PREFIX):
        return "", ["rb-ветку повторно не переношу: перенос был, конфликт остался"]
    where = ctx.mq_dir / target
    added = git(ctx.project, "worktree", "add", "-b", target, str(where), entry.orig)
    if added.returncode:
        return "", [f"дерево переноса не создано: {added.stderr.strip()}"]
    try:
        rebase_onto(where, rev(ctx.project, "master"), union=UNION_REGISTRIES)
    except Stop as stop:
        drop_rebased(ctx, where, target)
        return "", ["конфликт не снят очередью"] + stop.files
    enqueue_rebased(ctx, target, where)
    return target, []


def rebase_refused_conflict(ctx: Context, entry: Entry) -> None:
    """Ветка отказана конфликтом (код 1): очередь сама переносит её в rb-ветку и ставит заявку
    снова, а если не вышло — зовёт смену: иначе брошенную ветку не заметит никто (42 % итогов
    за 12 ч). Одна попытка на ветку: rb-ветку и ветку, чья rb уже есть, повторно не переносят."""
    if not ctx.conflict_rebase or entry.stop.code != 1 or not entry.orig:
        return
    target, refusal = move_to_rebased(ctx, entry)
    if target:
        entry.report.fields["перенесено"] = target
        say(f"перенесено → {target}: заявка поставлена снова")
        return
    files = entry.stop.files or refusal[1:]
    say("перенос не удался: " + refusal[0])
    write_alarm(ctx, REBASE_KEY_PREFIX + entry.branch,
                f"Очередь не перенесла ветку {entry.branch} после конфликта",
                f"{refusal[0]}. Ветка: {entry.branch}. Файлы конфликта: {', '.join(files) or 'не названы'}. "
                "Перенос руками: rebase на master в rb-ветку и подача.")


def settle_rest(ctx: Context, pack: list, result: GateResult, base: str, info: dict) -> None:
    """Все, кроме влитых: выпавшие — со своим кодом, виновная — 3, хвост — назад в очередь
    (у спекулятивной пачки хвост судился в ней же: назад идут только вклад-уже-у-соседей)."""
    for entry in pack:
        if entry.done:
            continue
        if entry.fate == "dropped":
            with capture(entry.out):
                rebase_refused_conflict(ctx, entry)
            finish(ctx, entry, entry.stop.code, info)
        elif entry.fate in ("in_master", "empty"):
            finish(ctx, entry, deliver_settled(ctx, entry, base), info)
        elif entry in result.guilty:
            finish(ctx, entry, blame(entry), info)
        elif entry.fate == "neighbour":
            send_back(ctx, entry, info, "сосед")
        else:
            send_back(ctx, entry, info, "хвост")
