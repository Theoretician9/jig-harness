# Часть scripts/merge-queue.py: цепочка пачки и ворота на её префиксах.
# Исполняется в пространстве имён merge-queue.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции очереди в пробе видна каждой части.

# ───────────────────────────── пачка: цепочка, ворота, ff ─────────────────────────────

class GateRun:
    """Один прогон ворот на префиксе цепочки 1..j."""

    def __init__(self, count: int, ok: bool, fields: dict, text: str):
        self.count, self.ok, self.fields, self.text = count, ok, fields, text


class GateResult:
    """Что дала бисекция: зелёный префикс, остальные ветки цепочки (первая из них — виновная),
    число прогонов. resume — продолжить деление остатка: он красный, а виновная ещё не найдена."""

    def __init__(self, green: list, rest: list, runs: int, guilty: tuple | None = None, resume=None):
        self.green, self.rest, self.runs, self.resume = green, rest, runs, resume
        # Бисекция называет одну виновную (первую в rest); спекулятивная пачка и поиск по pre-commit — всех,
        # кого выбросили.
        self.guilty = tuple(rest[:1]) if guilty is None else tuple(guilty)


def is_ancestor(project: Path, sha: str, of: str) -> bool:
    return git(project, "merge-base", "--is-ancestor", sha, of).returncode == 0


def conflict_owner(chain: list, entry: Entry, top: str, base: str, where: Path, union: tuple) -> str:
    """С кем конфликт: с master, если ветка не ложится и на него одного, иначе — с соседом,
    чья вершина top."""
    if top == base:
        return "master"
    git(where, "checkout", "--detach", entry.orig)
    try:
        rebase_onto(where, base, union)
    except Stop:
        return "master"
    return next(e.branch for e in chain if e.tip == top)


def require_own_tree(ctx: Context, entry: Entry) -> None:
    """Путь дерева из заявки — дерево именно этой ветки: заявку пишет любой, кто может писать
    в LOG_DIR, а слиятель зовёт в этом пути `reset --keep`. Без дерева путь не зовётся."""
    if entry.tree["path"] is None:
        return
    path = entry.tree["path"].resolve()
    if not any(t["path"].resolve() == path and t["branch"] == entry.branch for t in list_trees(ctx)):
        raise Stop(5, f"{path} — не дерево ветки {entry.branch}")


def raced_registries(ctx: Context, entry: Entry, base: str, top: str, tip: str) -> list[str]:
    """Реестры, где ветка и соседи под ней тронули одну запись, хотя git свёл их без конфликта."""
    fork = git_out(ctx.project, "merge-base", base, entry.orig)

    def raced(path: str) -> list[str]:
        refs = (fork, base, top, entry.orig, tip)
        blobs = {ref: blob(ctx.project, ref, path) for ref in refs}
        if blobs[top] == blobs[base] or blobs[entry.orig] == blobs[fork]:
            return []
        return record_merge.raced_records(path, *(as_text(blobs[ref]) for ref in refs))

    found = {path: names for path in ctx.pack_registries if (names := raced(path))}
    for path, names in found.items():
        say(f"{path}: одну запись правит и сосед по пачке: {', '.join(names)}")
    return list(found)


def yield_to_neighbour(entry: Entry, top: str, files: list[str], owner: str) -> str:
    """Спор за запись реестра с соседом по пачке — не отказ: ветка едет следующей пачкой."""
    entry.report.fields.update(конфликт=files, конфликт_с=owner)
    entry.fate = "neighbour"
    return top


def extend_chain(ctx: Context, entry: Entry, chain: list, top: str, base: str, where: Path,
                 check_map: bool) -> str:
    """Ветка встаёт в цепочку над top; возвращает новую вершину. Цепочка — только во временном
    дереве: ветки и деревья помощников до вердикта не меняются."""
    if not entry.orig:
        raise Stop(5, f"ветки {entry.branch} нет")
    if is_ancestor(ctx.project, entry.orig, base):
        entry.fate = "in_master"
        return top
    require_own_tree(ctx, entry)
    require_clean(entry.tree)
    checkout = git(where, "checkout", "--detach", entry.orig)
    if checkout.returncode:
        raise RuntimeError(f"checkout {entry.orig}: {checkout.stderr.strip()}")
    try:
        entry.report.fields["пересобрано"] = rebase_onto(where, top, ctx.pack_registries)
    except Stop as stop:
        owner = conflict_owner(chain, entry, top, base, where, ctx.pack_registries)
        if owner != "master" and stop.files and set(stop.files) <= set(ctx.pack_registries):
            return yield_to_neighbour(entry, top, stop.files, owner)
        entry.report.fields.update(конфликт=stop.files, пересоберёт=list(stop.rebuilt), конфликт_с=owner)
        raise
    tip = rev(where, "HEAD")
    if tip == top:
        # Вклад ветки уже у соседей выше или в master (rebase выбросил ставшие пустыми коммиты).
        entry.fate = "empty" if top == base else "back"
        return top
    raced = raced_registries(ctx, entry, base, top, tip) if chain else []
    if raced:
        return yield_to_neighbour(entry, top, raced, chain[-1].branch)
    rebuilt = rebuild_after_rebase(where, top)
    entry.report.fields["пересобрано"] += [p for p in rebuilt if p not in entry.report.fields["пересобрано"]]
    tip = rev(where, "HEAD")
    changes = branch_changes(ctx, top, tip)
    if check_map and any(path == MAP for _, path in changes):
        check_branch_map(where)
    try:
        entry.carry, entry.deleted = package_plan(ctx, tip, changes)
    except Stop as stop:
        stop.message += lag_note(ctx)
        raise
    entry.before, entry.tip, entry.changes = top, tip, changes
    entry.report.fields["дерево"] = rev(ctx.project, f"{tip}^{{tree}}") or ""
    chain.append(entry)
    return tip


def build_chain(ctx: Context, pack: list, base: str, check_map: bool, prefix: list | None = None,
                tag: str = "") -> list:
    """Цепочка пачки над base во временном дереве; выпавшие ветки несут свой отказ. prefix —
    уже собранная голова цепочки: pack встаёт над её вершиной (хвост за виновной); tag — имя
    дерева, когда две цепочки собираются одновременно."""
    where = ctx.mq_dir / f"mq-{os.getpid()}-chain{tag}"
    with TREE_LOCK:
        git(ctx.project, "worktree", "remove", "--force", str(where))
        proc = git(ctx.project, "worktree", "add", "--detach", str(where), base)
    if proc.returncode:
        raise Stop(6, f"временное дерево цепочки не создано: {proc.stderr.strip()}")
    chain: list = list(prefix or [])
    top = chain[-1].tip if chain else base
    try:
        for entry in pack:
            with capture(entry.out):
                try:
                    top = extend_chain(ctx, entry, chain, top, base, where, check_map)
                except Stop as stop:
                    entry.fate, entry.stop = "dropped", stop
                    if stop.message:
                        say(stop.message)
                except Exception:  # noqa: BLE001 — шаг одной ветки не роняет пачку
                    entry.report.fields["причина"] = "исключение"
                    entry.fate, entry.stop = "dropped", Stop(6, crash_text())
                    say(entry.stop.message)
            pause(ctx, "на_подготовке")
            # Подготовка идёт и дольше ворот: ждущие не ждут её конца. Сборка на повторе (check_map) — уже
            # с зелёными воротами: уступка выбросила бы их, а до слияния остались минуты.
            if not check_map:
                yield_to_release(ctx)
    finally:
        with TREE_LOCK:
            git(ctx.project, "worktree", "remove", "--force", str(where))
    return chain


def run_prefix(ctx: Context, base: str, chain: list, count: int, shift: tuple = (), merged: tuple = (),
               cheap: bool = False) -> GateRun:
    """Ворота на префиксе 1..count: красные — не исключение, а прогон с текстом и полями.
    shift — диапазоны сдвига master к выбору префикса (см. gate_chain); merged — уже слитое начало пачки;
    cheap — только ступень pre-commit."""
    run = run_probe(ctx, base, chain[count - 1].tip, shift, cheap)
    apply_run(run, chain[:count])
    judged = [*merged, *chain[:count]]
    # Строка на каждый прогон: без неё виновную красной пачки не видно до выхода слиятеля (17.12).
    events.emit(SRC, "mq.префикс", "ok" if run.ok else "error", journal=MQ_JOURNAL, data={
        "пачка": pack_id(judged[0].name), "ветки": [e.branch for e in judged],
        "итог": "зелёный" if run.ok else "красный", "красные": run.fields.get("красные") or [],
        "пакет_судили": run.fields.get("пакет_судили", ""), "без_выбора": cheap})
    return run


def run_probe(ctx: Context, base: str, tip: str, shift: tuple = (), cheap: bool = False) -> GateRun:
    """Прогон ворот на вершине tip, заявок не трогает: безопасен в потоке. cheap — выбор по пустому
    диапазону: гонится один pre-commit, тем же судьёй, что и в полном прогоне."""
    count_gate_round(ctx)
    scratch, buffer, ok = Report("-"), io.StringIO(), True
    with capture(buffer):
        try:
            run_gates(ctx, base, tip, scratch, [f"{tip}..{tip}"] if cheap else [f"{base}..{tip}", *shift])
        except Stop as stop:
            if stop.code != 3:
                raise
            # Ветка «не хуже master» красных master не умножает и сливается: держание стопорило
            # и ветку-починку одной из двух красных (18.12). Чинить master зовёт его тревога.
            ok = blameless(scratch.fields)
            if ok:
                remember_red_tip(ctx, tip, scratch.fields["красны_на_master"])
            # И при своей поломке ветки: красный master поезд встретит раньше следующей пачки.
            if scratch.fields["красны_на_master"]:
                open_master_red(ctx, scratch.fields["красны_на_master"])
                note_forgiven(ctx, scratch.fields["красны_на_master"])
            say(stop.message)
    return GateRun(0, ok, scratch.fields, buffer.getvalue())


def apply_run(run: GateRun, chain: list) -> None:
    """Итог прогона — в заявки префикса chain (последняя из них — вершина прогона)."""
    run.count = len(chain)
    last = chain[-1]
    last.report.fields.update(ворота_с=run.fields.get("ворота_с"), выбор_с=run.fields.get("выбор_с"),
                              тяжёлых_с=run.fields.get("тяжёлых_с"))
    if "машина" in run.fields:
        for entry in chain:
            entry.report.fields["машина"] = run.fields["машина"]
    if "ворота" in run.fields:
        last.report.fields["ворота"] = run.fields["ворота"]
    for entry in chain:
        # Судилось дерево вершины прогона, а не дерево каждой ветки: чужая починка выше по цепочке
        # зеленит и то, что ветка сломала. Поезд зачитывает зелёное по судимому дереву.
        entry.report.fields.update(выбор=run.fields.get("выбор", []), зелёные=run.fields.get("зелёные", []),
                                   судили_дерево=run.fields.get("дерево", ""),
                                   красны_на_master=run.fields.get("красны_на_master", []))
    if run.ok:
        # Текст зелёного прогона выбрасывается, а отказ «читатели:» должен остаться в журнале.
        last.out.write("".join(line + "\n" for line in reader_lines(run.text)))
    else:
        last.red_run = run


def gate_without_cheap_red(ctx: Context, base: str, chain: list, shift: tuple) -> GateResult:
    """Цепочка красна на pre-commit: виновная ищется одной этой ступенью (минуты), а выбор (десятки
    минут) идёт раз — по цепочке, собранной без неё."""
    green, red, runs = 0, len(chain), 1
    while red - green > 1:
        middle = (green + red + 1) // 2
        runs += 1
        yield_to_release(ctx)
        note_round(ctx, f"красен pre-commit: ищу виновную им одним, префикс {middle} из {len(chain)}")
        if run_prefix(ctx, base, chain, middle, cheap=True).ok:
            green = middle
        else:
            red = middle
    guilty, left, tail = chain[green], chain[:green], chain[red:]
    if tail:
        left = build_chain(ctx, tail, base, False, prefix=left)
    note_round(ctx, f"полные ворота без виновной {guilty.branch}")
    result = gate_chain(ctx, base, left, shift)
    return GateResult(result.green, [*result.rest, guilty], runs + result.runs, (*result.guilty, guilty),
                      result.resume)


def gate_chain(ctx: Context, base: str, chain: list, shift: tuple = (), red_size: int = 0,
               merged: tuple = ()) -> GateResult:
    """Бисекция пополам: ищет наименьший красный префикс — его последняя ветка виновна, префикс
    короче на одну зелёный. Снятие по одной с хвоста стоило до len(chain) прогонов на пачку, а
    красной бывает каждая третья ветка — пачка выходила дороже одиночек. Деление пополам — log2.
    Первый же зелёный префикс отдаётся на слияние: ждать виновную ему незачем. Остаток делит дальше
    resume с тем же base — выбор и сверка с master те же, что у красного прогона, поэтому «первые
    red_size красны» остаётся верным и целый остаток второй раз не судится. merged — слитое начало
    пачки: прогон остатка судит и его.
    Середина берётся с округлением вверх: красная последняя (частый случай — свежая ветка)
    находится за два прогона.
    Перепрогонов не больше ⌈log2 len(chain)⌉ — потолка не нужно: пачку ограничивает её размер.
    shift — диапазон сдвига prev_tip..tip в выбор КАЖДОГО прогона: проверка, задетая только
    сдвигом, в выбор ветки не входит, и без него круг слил бы при известной красной.
    Красное только master'а прогон считает зелёным (run_probe): бисекции по нему нет."""
    if not chain:  # все ветки пачки выпали при сборке (конфликт) — судить нечего
        return GateResult([], [], 0)
    count = 0
    if not red_size:
        yield_to_release(ctx)
        whole = run_prefix(ctx, base, chain, len(chain), shift)
        if whole.ok:
            return GateResult(chain, [], 1)
        if whole.fields.get("ступень") == "pre-commit" and len(chain) > 1:
            return gate_without_cheap_red(ctx, base, chain, shift)
        count, red_size = 1, len(chain)
    while red_size > 1:
        middle = (red_size + 1) // 2
        count += 1
        yield_to_release(ctx)
        note_round(ctx, f"деление красной пачки: префикс {len(merged) + middle} из {len(merged) + len(chain)}")
        if run_prefix(ctx, base, chain, middle, shift, merged).ok:
            green, rest, left = chain[:middle], chain[middle:], red_size - middle
            if left == 1:
                return GateResult(green, rest, count)
            return GateResult(green, rest, count, (),
                              lambda: gate_chain(ctx, base, rest, shift, left, (*merged, *green)))
        red_size = middle
    return GateResult([], chain, count)
