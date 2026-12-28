# Часть scripts/merge-queue.py: отметки готовности: ветка с отметкой встаёт в очередь без смены.
# Исполняется в пространстве имён merge-queue.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции очереди в пробе видна каждой части.

def ready_file(ctx: Context, branch: str) -> Path:
    return ctx.queue_dir / READY / f"{branch.replace('/', '%2F')}.json"


def ready_key(branch: str) -> str:
    """Ключ тревоги — строчная латиница, как у брошенных веток."""
    return READY_KEY_PREFIX + re.sub(r"[^a-z0-9._-]+", "-", branch.lower())


def mark_ready(ctx: Context, target: str, after: str | None, first: bool) -> None:
    """--готова: отметка файлом, подаёт дежурный. Повторная отметка заменяет прежнюю с её причиной."""
    tree = find_tree(ctx, target)
    require_clean(tree)
    branch = tree["branch"]
    if after == branch:
        raise Stop(2, f"ветка {branch} не может ждать саму себя")
    if after and not rev(ctx.project, f"refs/heads/{after}") and not landed(ctx, after, queue_outcomes(ctx)):
        raise Stop(2, f"зависимости {after} нет ни веткой, ни слитой")
    write_json_atomic(ready_file(ctx, branch), {
        "ветка": branch, "sha": rev(ctx.project, f"refs/heads/{branch}"), "после": after, "первой": first,
        "кто": os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("USER") or "?", "когда": now_iso()})
    say("отмечена готовой: подаст дежурный" + (f" после слияния {after}" if after else ""))


def queue_outcomes(ctx: Context) -> dict:
    return abandoned.outcomes(ctx.queue_dir, ctx.log_dir / f"{MQ_JOURNAL}.jsonl")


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
    tree, conflicts = merge_preview(ctx.project, "master", tip)
    return not conflicts and tree == rev(ctx.project, "master^{tree}")


def drop_ready(ctx: Context, branch: str) -> None:
    ready_file(ctx, branch).unlink(missing_ok=True)
    alarm_file(ctx, ready_key(branch)).unlink(missing_ok=True)
    if (ctx.project / "scripts" / "alert-task.py").is_file():
        call_alert(ctx, [f"--resolve={ready_key(branch)}"])


def refuse_ready(ctx: Context, mark: dict, reason: str) -> None:
    """Отметка остаётся с причиной, тревога — одна на причину; снимает её новая отметка."""
    if mark.get("причина") == reason:
        return
    write_json_atomic(ready_file(ctx, mark["ветка"]), {**mark, "причина": reason})
    write_alarm(ctx, ready_key(mark["ветка"]), f"Очередь слияния: готовая ветка {mark['ветка']} не подана",
                f"{reason[-1500:]}\nПочинить и отметить снова: python3 scripts/merge-queue.py {mark['ветка']} --готова")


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


def submit_marked(ctx: Context, mark: dict, last: dict) -> None:
    branch = mark["ветка"]
    tip = rev(ctx.project, f"refs/heads/{branch}")
    found = find_request(ctx, branch)
    ended = last.get(branch, {})
    # Подана руками мимо отметки: ждёт в очереди или слита (ветка сдвинута на влитое либо снята).
    if (found and not (ctx.queue_dir / HELD / found[0]).exists()
            or ended.get("итог") in MERGED_RESULTS and ended["ts"] >= requested_at({"подано": mark["когда"]})):
        return drop_ready(ctx, branch)
    if tip != mark["sha"]:
        return refuse_ready(ctx, mark, f"вершина сдвинулась после отметки {mark['sha'][:10]}")
    if mark.get("причина"):
        return None
    if mark.get("после") and not landed(ctx, mark["после"], last):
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
        try:
            submit_marked(ctx, mark, last)
        except Exception:  # noqa: BLE001 — одна отметка не роняет дежурного: за ним слияние всей очереди
            refuse_ready(ctx, mark, crash_text())
