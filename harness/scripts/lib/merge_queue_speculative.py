# Часть scripts/merge-queue.py: спекулятивная пачка: два прогона ворот разом.
# Исполняется в пространстве имён merge-queue.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции очереди в пробе видна каждой части.

# Второй прогон спекулятивной пачки ждёт общее место пула столько секунд и не больше.
SPECULATIVE_SLOT_WAIT_SECONDS = 20


def gate_round(ctx: Context, base: str, chain: list, shift: tuple = ()) -> GateResult:
    """Судья круга: спекулятивная пачка (MQ_SPECULATIVE=1) или бисекция."""
    if ctx.speculative:
        return gate_speculative(ctx, base, chain, shift)
    return gate_chain(ctx, base, chain, shift)


def pool_has_room(ctx: Context) -> bool:
    """Свободно ли общее место пула для второго прогона. Нет каталога мест — пул не занят ничем."""
    folder = ctx.log_dir / "heavy-slots"
    if not folder.is_dir():
        return True
    for number in range(1, ctx.heavy_slots + 1):
        try:
            with open(folder / f"{number}.lock", "a") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return True
        except OSError:  # BlockingIOError — место занято
            continue
    return False


class Probe(NamedTuple):
    """Что судить: вершина, имена веток под ней и дерево вершины (ключ запомненных итогов)."""
    tip: str
    names: list
    tree: str


def hypothetical_tip(ctx: Context, base: str, current: list, skip: int) -> str | None:
    """Вершина цепочки без ветки skip: хвост за ней собирается поверх головы на копиях заявок.
    None — хвост на другой основе не лёг, догадка отпадает."""
    tail = [e.clone() for e in current[skip + 1:]]
    if not tail:
        return current[skip - 1].tip if skip else base
    try:
        built = build_chain(ctx, tail, base, False, prefix=current[:skip], tag="-spec")
    except Stop:
        return None
    return built[-1].tip if len(built) == len(current) - 1 else None


def spec_plan(current: list, green: int, red: int | None) -> list:
    """Что судить на этом круге на двух местах. Цель круга — сузить пару «зелёный префикс green <
    красный red»: без красного — целое и половина; ширина 2 — префикс и догадка «виновна верхняя
    красного префикса» (хвост уже собран без неё); шире — два префикса на третях."""
    size = len(current)
    if red is None:
        middle = (green + size + 1) // 2
        return [("prefix", size)] + ([("prefix", middle)] if green < middle < size else [])
    width = red - green
    if width == 2:
        # Догадка «виновна последняя красного префикса»: своё целое — если красный и есть вся цепочка,
        # тогда без неё остаётся сам префикс, уже судимый.
        return [("prefix", green + 1), ("without", green if red == size else red - 1)]
    return [("prefix", green + width // 3), ("prefix", green + (2 * width + 2) // 3)]


def tree_of(ctx: Context, trees: dict, tip: str) -> str:
    if tip not in trees:
        trees[tip] = rev(ctx.project, f"{tip}^{{tree}}") or tip
    return trees[tip]


def spec_probes(ctx: Context, base: str, current: list, plan: list, trees: dict) -> list:
    probes = []
    for kind, number in plan:
        if kind == "prefix":
            tip, names = current[number - 1].tip, [e.name for e in current[:number]]
        else:
            tip = hypothetical_tip(ctx, base, current, number)
            names = [e.name for i, e in enumerate(current) if i != number]
        if tip:
            probes.append(Probe(tip, names, tree_of(ctx, trees, tip)))
    return probes


def run_probes(ctx: Context, base: str, probes: list, shift: tuple) -> list:
    """Прогоны на двух потоках. Второму нужно общее место пула: нет места — идёт один. Упал один
    или выпуск ждёт — гасится и другой (его группа процессов убивается в run_in_slot)."""
    if len(probes) > 1 and not pool_has_room(ctx):
        probes = probes[:1]
    stop = threading.Event()

    def work(index: int, probe: Probe) -> GateRun:
        _local.cancel = stop
        _local.slot_wait = SPECULATIVE_SLOT_WAIT_SECONDS if index else None
        try:
            return run_probe(ctx, base, probe.tip, shift)
        except BaseException:
            stop.set()
            raise

    if len(probes) == 1:
        return [run_probe(ctx, base, probes[0].tip, shift)]
    with concurrent.futures.ThreadPoolExecutor(len(probes)) as pool:
        futures = [pool.submit(work, i, p) for i, p in enumerate(probes)]
        errors = [f.exception() for f in futures]
    real = [e for e in errors if e and not isinstance(e, ReleaseWaits)]
    if real:
        raise real[0]
    if any(errors):
        raise ReleaseWaits()
    return [f.result() for f in futures]


def gate_speculative(ctx: Context, base: str, chain: list, shift: tuple = ()) -> GateResult:
    """Деление красной пачки на двух местах сразу (план «поезд каждый час» Ф4.3, как Zuul).
    Бисекция gate_chain выбрасывает виновную и отдаёт хвост за ней следующей пачкой: полный круг
    ворот заново (44 красные пачки за 7 дней — 49 веток назад). Здесь хвост судится в этой же
    пачке: найдя виновную, цепочка собирается без неё, хвост поверх зелёной головы, а итог цепочки
    уже мог быть получен догадкой на втором месте.
    Итоги ключатся деревом вершины, а не sha: пересборка хвоста даёт те же деревья с новыми sha."""
    if not chain:
        return GateResult([], [], 0)
    by_name = {e.name: e for e in chain}
    results, trees, found = {}, {}, []
    current, green, red, red_run, runs = list(chain), 0, None, None, 0
    while current:
        yield_to_release(ctx)
        known = results.get(tree_of(ctx, trees, current[-1].tip))
        if red is None and known is not None:
            if known.ok:
                break
            red, red_run = len(current), known
        if red is not None and red - green == 1:
            found.append((current[green], red_run))
            tail = current[green + 1:]
            current = build_chain(ctx, tail, base, False, prefix=current[:green]) if tail else current[:green]
            red, red_run = None, None
            continue
        plan = spec_plan(current, green, red)
        probes = [p for p in spec_probes(ctx, base, current, plan, trees) if p.tree not in results]
        fresh = run_probes(ctx, base, probes, shift) if probes else []
        for probe, run in zip(probes, fresh):
            run.names = probe.names
            results[probe.tree] = run
        runs += len(fresh)
        if red is None:
            whole = results[tree_of(ctx, trees, current[-1].tip)]
            if whole.ok:
                break
            red, red_run = len(current), whole
        for number in sorted(n for kind, n in plan if kind == "prefix"):
            run = results.get(tree_of(ctx, trees, current[number - 1].tip))
            if run is None or number <= green or number >= red:
                continue
            if run.ok:
                green = number
            else:
                red, red_run = number, run
                break
    for entry, run in found:
        apply_run(run, [by_name[name] for name in run.names])
    if current:
        apply_run(results[tree_of(ctx, trees, current[-1].tip)], current)
    return GateResult(current, [entry for entry, _ in found], runs, tuple(e for e, _ in found))
