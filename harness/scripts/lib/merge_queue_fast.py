# Часть scripts/merge-queue.py: быстрый путь хакатона.
# Исполняется в пространстве имён merge-queue.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции очереди в пробе видна каждой части.

def hackathon_values(ctx: Context) -> dict:
    """Конфиг, по которому судится режим хакатона для проекта очереди."""
    machine = config.из_файла(f"{config.корень_машины()}/install.conf").get("PROJECT_DIR", "").rstrip("/")
    own = bool(machine) and os.path.realpath(ctx.project) == os.path.realpath(machine)
    return hackathon.machine_values() if own else config.из_файла(config.путь_harness_conf())


def direct_only(ctx: Context) -> bool:
    """Хакатон на всю копию и правило слияния «сразу»: ворота ветки — pre-commit и её прямые пробы."""
    return (hackathon is not None and hackathon.covers(None, hackathon_values(ctx))
            and hackathon.rule("слияние") == "сразу")


def fast_judge(ctx: Context):
    """Судья быстрого пути: правило слияния «сразу», режим действует на пути, рычагов хакатона нет.
    Проект машины судится по конфигу МАШИНЫ: окружение не включает режим на настоящем master (И-2).
    Иной проект (стенд) — по конфигу, что читает очередь: живой хакатон машины на него не действует."""
    values = hackathon_values(ctx)
    # Сначала «режим действует»: правила режима (modes.yaml) читаются, только когда он включён —
    # каталог механизма без modes.yaml (стенд runner) без хакатона идёт прежним путём, а не падает.
    # Файлы пакета — прежним путём: их судит список «сходимость», а красную master от своей
    # отличает только он (learn_master), и только он гонит проверки на runner.
    converge = select_checks.convergence_names(ctx.project)
    return lambda paths: (hackathon.covers(paths, values) and hackathon.rule("слияние") == "сразу"
                          and not hackathon.touches_harness_guards(paths)
                          and not (converge and select_checks.package_files(paths)))


def branch_paths(ctx: Context, entry: Entry) -> list[str]:
    proc = git(ctx.project, "diff", "--name-only", "--no-renames", "-z", f"master...{entry.orig}")
    return [path for path in proc.stdout.split("\0") if path] if proc.returncode == 0 else []


def fast_lane(ctx: Context, pack: list, info: dict) -> None:
    """Хакатон (спека С3): ветка проходит pre-commit и свои прямые пробы и сразу сливается. Коммит
    помощника идёт лёгким путём хука, полный pre-commit ветки — только здесь; красная master ветку
    не держит — виновная получает код 3 без бисекции и держания."""
    for entry in pack:
        yield_to_release(ctx)
        entry.report.fields["путь"] = "хакатон"
        clear_dead_index_lock(ctx)
        retries, judged = 0, None
        while True:
            try:
                refusal = commit_dirty_map(ctx, entry.branch)
            except cards.LockBusy:
                refusal = None              # мешает ли грязная карта, решит слияние
            if refusal:
                say(refusal)
            if not hold_map_branches(ctx, refusal, [entry], info):
                break
            base = rev(ctx.project, "master")
            entry.begin_attempt(base)
            build_chain(ctx, [entry], base, check_map=True)
            if entry.fate != "dropped":
                gated = gated_before(ctx, entry, base, judged)
                judge_direct(ctx, entry, base, gated)
                judged = judged if gated else entry.tip     # сдвиги копятся от судимой вершины
            info["прогонов"] += 1
            code, map_busy = entry.stop.code if entry.fate == "dropped" else None, False
            stop = None
            if code is None:
                try:
                    merged = merge_chain(ctx, [entry])
                except Stop as refused:
                    stop, merged = refused, False
                except cards.LockBusy:
                    merged, map_busy = False, True
                if not merged and stop is None:
                    pause(ctx, "после_отказа_ff")
                    if retries < ctx.retries:
                        retries += 1
                        continue
                    if map_busy:
                        raise MapLockBusy()
                    code = 6
            entry.report.fields["повторов"] = retries
            if stop:
                refuse_green(ctx, entry, stop, info)
            else:
                finish(ctx, entry, deliver_merged(ctx, entry, entry.report.fields["пакет_судили"])
                       if code is None else code, info)
            break


def gated_before(ctx: Context, entry: Entry, base: str, judged: str | None) -> bool:
    """Pre-commit ветки в силе после ухода master: сдвиг от судимой вершины не задел ни файлов
    ветки, ни правил выбора. Карта и журналы задач не в счёт — карту сверил build_chain."""
    shift = shift_paths(ctx.project, judged, entry.tip) if judged else None
    if shift is None or rules_moved(ctx.project, (base, judged), shift):
        return False
    own = {path for _, path in entry.changes if not writers_file(path)}
    return not own & set(shift)


@timed("ворота")
def judge_direct(ctx: Context, entry: Entry, base: str, gated: bool = False) -> None:
    """Pre-commit (gated — уже зелёный) и прямые пробы ветки во временном дереве; красная —
    entry.fate «dropped» с кодом 3."""
    tip, fields = entry.tip, entry.report.fields
    with STATE_LOCK:
        number = next(_tree_numbers)
    where = ctx.mq_dir / f"mq-{os.getpid()}-{int(time.time())}-{number}"
    with TREE_LOCK:
        proc = git(ctx.project, "worktree", "add", "--detach", str(where), base)
    if proc.returncode:
        raise Stop(6, f"временное дерево не создано: {proc.stderr.strip()}")
    env = {k: v for k, v in os.environ.items()
           if k not in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE")}
    env.update(gate_env(ctx.project, base, tip))
    try:
        with capture(entry.out):
            checkout = git(where, "read-tree", "--reset", "-u", tip)
            if checkout.returncode:
                fields.update(причина="не развёрнута", ступень="выбор")
                raise Stop(3, f"ворота не запущены: ветка не развёрнута: {checkout.stderr.strip()}")
            start_cut_window(ctx)
            with contextlib.nullcontext() if gated else judged_by_master(
                    ctx, where, env, base, tip, entry.report, lambda: must_yield(ctx)):
                if gated or checked_tree(ctx, tip):
                    fields["ворота_с"] = 0
                else:
                    run_pre_commit(ctx, where, env, entry.report, yield_now=lambda: must_yield(ctx))
            picked = subprocess.run([sys.executable, str(HERE / "select-checks.py"), "--корень", str(where),
                                     "--диапазон", f"{base}..{tip}", "--прямые"],
                                    capture_output=True, text=True, errors="replace")
            if picked.returncode:
                fields.update(причина="нет выбора", ступень="выбор")
                raise Stop(3, f"выбор проверок не получен: {picked.stderr.strip()}")
            with capture(entry.out):
                for line in reader_lines(picked.stderr):
                    say(line)
            names = merge_fast.direct_names(picked.stdout)
            fields["выбор"] = names
            if not names:
                return
            if ctx.slot_package:
                fields["пакет_судили"] = package_view(ctx, base, tip)
            code, output, fields["выбор_с"] = run_in_slot(where, names, env, ctx.project, lambda: beat(ctx),
                                                        lambda: must_yield(ctx), judged_slot(ctx, entry.report))
            fields["тяжёлых_с"] = heavy_seconds(output)
            if code:
                say("\n".join(output.splitlines()[-40:]))
                unrun = unrun_names(output)
                fields.update(refusal(code, output, [n for n in red_names(output) if n not in unrun]))
                if unrun:
                    fields["не_прогнано"] = unrun
                raise Stop(3, "ворота красные")
    except Stop as stop:
        entry.fate, entry.stop = "dropped", stop
        if stop.message:
            with capture(entry.out):
                say(stop.message)
    finally:
        with TREE_LOCK:
            git(ctx.project, "worktree", "remove", "--force", str(where))


def split_fast(ctx: Context, pack: list) -> tuple[list, list]:
    """(быстрые, остальные). Нет режима хакатона или проекта в контексте — всё идёт прежним путём."""
    if hackathon is None or getattr(ctx, "project", None) is None:
        return [], pack
    return merge_fast.split_pack(pack, lambda entry: branch_paths(ctx, entry), fast_judge(ctx))


def fast_lane_safely(ctx: Context, pack: list, rest: list) -> bool:
    """Исключение вне шагов одной ветки: не получившие итог (и быстрые, и rest той же пачки) — назад
    в очередь, слиятель выходит с кодом 6; выпуск или срочная ждёт — все не слитые назад, rest не гоним.
    Истина — быстрая дорожка прошла нормально и rest можно вести прежним путём."""
    info = pack_info(pack)
    mark_pack(ctx, pack)
    try:
        fast_lane(ctx, pack, info)
    except MapLockBusy:
        say("лок карты занят и на последнем повторе: быстрые заявки вернулись в очередь")
        for entry in pack:
            if not entry.done:
                send_back(ctx, entry, info, "лок-карты")
    except PackYields:
        reason = say_yield(ctx, info)
        for entry in pack + rest:
            if not entry.done:
                send_back(ctx, entry, info, reason)
        return False
    except Exception as exc:  # noqa: BLE001
        trace = "\n".join(traceback.format_exc().splitlines()[-12:])
        for entry in pack + rest:
            if not entry.done:
                send_back(ctx, entry, info, "исключение")
        raise Stop(6, f"слиятель упал вне шагов ветки, заявки вернулись в очередь:\n{trace}") from exc
    finally:
        mark_pack(ctx, None)
    return True
