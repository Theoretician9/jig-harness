# Часть scripts/merge-queue.py: круг пачки: доставка влитого, виновная, повтор ворот.
# Исполняется в пространстве имён merge-queue.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции очереди в пробе видна каждой части.

def move_branch(ctx: Context, entry: Entry, target: str) -> bool:
    """Ветку помощника — на влитую вершину, если он не коммитил после подачи. reset --keep
    не трогает незакоммиченное: отказ — работа влита, ветка остаётся как была. Без дерева
    двигается сама ссылка со сверкой вершины подачи."""
    where = entry.tree["path"]
    if where is None:
        return git(ctx.project, "update-ref", f"refs/heads/{entry.branch}", target, entry.orig).returncode == 0
    if rev(where, "HEAD") != entry.orig:
        say("коммиты после подачи не влиты")
        return False
    proc = git(where, "reset", "--keep", target)
    if proc.returncode == 0:
        return True
    note = "ветка не переставлена: незакоммиченное пересекается с влитым"
    say(f"{proc.stderr.strip()}\n{note}")
    entry.report.fields["оставлено"] += [proc.stderr.strip(), note]
    return False


def finish_tree(ctx: Context, entry: Entry) -> None:
    try:
        tree = find_tree(ctx, entry.branch)
    except Stop:
        return
    if tree["path"] is None:
        return
    left = clean_helper_tree(ctx, tree)
    if left:
        say(left)
        entry.report.fields["оставлено"].append(left)


def guarded(entry: Entry, steps) -> int:
    """Шаги ветки после ff: исключение — итог 6 этой ветке, пачка идёт дальше."""
    with capture(entry.out):
        try:
            return steps()
        except Exception:  # noqa: BLE001
            entry.report.fields["причина"] = "исключение"
            say(crash_text())
            return 6


# Панель импортирует scripts/lib (config, harness_modes, process_state, process_library…):
# правка библиотеки так же остаётся вне памяти службы, как правка самой панели.
PANEL_CODE_DIRS = ("harness/panel/", "scripts/lib/")
PANEL_UNIT = "harness-panel.service"


def restart_panel_if_touched(entry: Entry) -> None:
    """Служба панели держит код, с которым её запустили: слитая правка её кода без
    перезапуска ждала бы его сутками (03.12 — шесть суток на коде 27.11). Право на этот
    restart у агента уже есть (sudoers 50-agent); отказ слияние не валит, а называется."""
    if not any(path.startswith(PANEL_CODE_DIRS) for _, path in entry.changes):
        return
    command = [*shlex.split(os.environ.get("HARNESS_SYSTEMCTL") or "sudo -n systemctl"), "restart", PANEL_UNIT]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=120)
        refusal = (done.stderr or done.stdout).strip() if done.returncode else ""
    except (OSError, subprocess.SubprocessError) as error:
        refusal = str(error)
    if refusal:
        text = f"панель не перезапущена ({' '.join(command)}): {refusal} — служба на прежнем коде"
        say(text)
        entry.report.fields["оставлено"].append(text)


@timed("слияние")
def deliver_merged(ctx: Context, entry: Entry, judged: str = "") -> int:
    """Ветка влита ff: пакет, ключи, дерево. Код итога. judged — у последней ветки слияния: пакет,
    с которым судили ворота, — после неё пакет обязан быть ему равен."""
    fields = entry.report.fields
    fields.update(sha_до=entry.before, sha_после=entry.tip, файлов=len(entry.changes))

    def steps() -> int:
        moved = move_branch(ctx, entry, entry.tip)
        remember_paths(ctx, entry.branch, entry.before, entry.tip, entry.changes)
        if entry.deleted:
            say("удалены в ветке, в пакете остаются (решает человек): " + ", ".join(entry.deleted))
        fields["не_перенесено"] = not_carried(ctx, entry.changes)
        if fields["не_перенесено"]:
            say("в пакет не перенесено:\n  " + "\n  ".join(fields["не_перенесено"]))
        fields["пакет_файлов"], failed_command = sync_package(
            ctx, entry.carry, entry.branch, entry.before, entry.tip)
        if failed_command is None:
            package_settled(ctx, entry.tip)
        if judged:
            name_package_drift(ctx, entry, judged)
        keys_refusal = deliver_new_keys(ctx, entry.before, entry.tip, entry.report)
        restart_panel_if_touched(entry)
        if moved:
            finish_tree(ctx, entry)
        if failed_command:
            say("слито, но пакет не закоммичен; доделать:\n" + failed_command)
            return 9
        if keys_refusal:
            say(keys_refusal)
            return 10
        return 0

    return guarded(entry, steps)


def deliver_settled(ctx: Context, entry: Entry, base: str) -> int:
    """Вклад ветки уже в master (слиятель убит после ff или помощник сдал слитое): итог 0
    без ворот; пустой вклад — ветку на base, иначе её дерево не уберётся никогда."""
    entry.report.fields.update(sha_до=base, sha_после=base, файлов=0)

    def steps() -> int:
        if entry.fate != "empty" or move_branch(ctx, entry, base):
            finish_tree(ctx, entry)
        return 0

    return guarded(entry, steps)


def reject_green(entry: Entry, stop: Stop) -> int:
    """ff не состоялся: зелёному префиксу — отказ git (код 4/6), ветки не тронуты."""
    with capture(entry.out):
        say(stop.message)
    if stop.code == 4:
        entry.report.fields["мешают"] = stop.files
    return stop.code


def refuse_green(ctx: Context, entry: Entry, stop: Stop, info: dict) -> None:
    """Зелёная не слита: итог с причиной. Чужой коммит или чужие правки в основном дереве — не её вина:
    заявка лежит. Правки возвращают её сами, когда уйдут (return_unblocked), пока не исчерпан предел."""
    code = reject_green(entry, stop)
    if isinstance(stop, IndexBusy):
        alarm_index_lock(ctx, stop.message)
        send_back(ctx, entry, info, "замок-индекса")
    elif code == 4 and int(entry.request.get(RETURN_COUNTERS[BLOCKED]) or 0) < ctx.return_limit:
        send_back(ctx, entry, info, BLOCKED)
    else:
        finish(ctx, entry, code, info)


def blame(entry: Entry) -> int:
    """Виновная: поля и хвост ворот того прогона, где она последняя."""
    run = entry.red_run
    keys = ("причина", "красные", "не_прогнано", "ступень", "суд", "красны_на_master", "код_ступени", "хвост",
            "пакет_судили")
    entry.report.fields.update({k: run.fields[k] for k in keys if k in run.fields})
    entry.out.write(run.text)
    return 3


def narrow_regate(ctx: Context, base: str, chain: list, pack: list, span: str) -> bool:
    """Узкий повтор на вершине: pre-commit (судит дерево целиком и дешевле выбора) и выбор только
    по сдвигу span, правила — из дерева вершины. Поля прогона — в `узкий`, а не в `выбор`: выбор
    ветки судил прошлый круг, и итог его не теряет."""
    scratch, buffer, ok = Report("-"), io.StringIO(), True
    with capture(buffer):
        try:
            run_gates(ctx, base, chain[-1].tip, scratch, [span])
        except Stop as stop:
            if stop.code != 3:
                raise
            ok = False
            say(stop.message)
    narrow = {k: scratch.fields[k] for k in ("выбор", "красные", "ступень") if k in scratch.fields}
    chain[-1].report.fields.update(ворота_с=scratch.fields["ворота_с"], выбор_с=scratch.fields["выбор_с"],
                                    тяжёлых_с=scratch.fields["тяжёлых_с"])
    if "машина" in scratch.fields:
        chain[-1].report.fields["машина"] = scratch.fields["машина"]
    for entry in pack:
        entry.report.fields["узкий"] = narrow
        entry.report.fields["повторов_без_выбора"] += int(ok and not narrow["выбор"])
    text = buffer.getvalue()
    chain[-1].out.write(text if not ok else "".join(line + "\n" for line in reader_lines(text)))
    return ok


def writers_only(shift: list, chain: list, shift_data: list) -> bool:
    """Сдвиг master — только записи писателей (карта, журналы задач, данные смены — `данные_смены:`
    release-train.yaml): их коммит прошёл свой pre-commit, выбор их не раскрывает (читателей сверх
    потолка), а повтор стоит круга. Запись, которую правит и ветка, — уже не чужая: тогда ворота."""
    own = {path for entry in chain for _, path in entry.changes}
    notes = {path for path in shift if not writers_file(path)}
    return (all(any(fnmatch.fnmatchcase(path, pattern) for pattern in shift_data) for path in notes)
            and not notes & own)


def judge_round(ctx: Context, base: str, chain: list, pack: list, last) -> tuple:
    """Ворота круга → (итог, вершина судимого дерева). last — (имена, вершина, выборы веток)
    прошлого зелёного, но не влитого круга; None — первый круг или прошлый не зелёный целиком.

    Писатели карты и оркестратор двигают master каждые минуты, а круг ворот — 25–30 мин под
    нагрузкой: полный повтор на каждом сдвиге стоил ≈ 9,7 ч слиятеля за 48 ч. Порядок ветвей
    важен: «только картой» — раньше правил выбора, иначе стенды без ключа шли бы полным кругом."""
    tip = chain[-1].tip if chain else None
    # Пропуск или узкий повтор — только для той же цепочки, что судили: на повторе ветка могла
    # выпасть, и остаток никто не судил. Судимая цепочка непуста, так что пустая — тоже другая.
    if last is None or [e.name for e in chain] != last[0]:
        if last is not None:
            say(note_round(ctx, "цепочка изменилась после сдвига master: ворота повторяю"))
        return gate_round(ctx, base, chain), tip
    judged_tip = last[1]
    # Выбор ветки судил прошлый круг; begin_attempt его обнулил, а итог должен его нести.
    for entry, chosen in zip(chain, last[2]):
        entry.report.fields["выбор"] = chosen
    shift = shift_paths(ctx.project, judged_tip, tip)
    # Дерево не изменилось и вершина та же — ff ждал лок карты, master стоит: судить нечего.
    # Пустой сдвиг при новой вершине — master двинулся мимо дерева, это полный круг.
    shift_data = train_patterns(ctx.project, base, "данные_смены")
    if shift is not None and (shift or tip == judged_tip) and writers_only(shift, chain, shift_data):
        # Коммит карты прошёл свой pre-commit, карту ветки сверил build_chain; разность копится
        # от последнего судимого дерева.
        say(note_round(ctx, "master сдвинут только картой: ворота не повторяю"))
        for entry in pack:
            entry.report.fields["повторов_без_ворот"] += 1
        return GateResult(chain, [], 0), judged_tip
    span = (f"{judged_tip}..{tip}",)
    if shift is None or rules_moved(ctx.project, (base, judged_tip), shift):
        say(note_round(ctx, "сдвиг master задел правила выбора: полный круг"))
    else:
        note_round(ctx, f"сдвиг master ({len(shift)} файлов) вне правил выбора: узкий повтор")
        if narrow_regate(ctx, base, chain, pack, span[0]):
            return GateResult(chain, [], 1), tip
        note_round(ctx, "узкий повтор красный: круг ворот по сдвигу")
    # Тот же base и та же итерация: повтор не тратится, красная узкого входит в каждый прогон.
    return gate_round(ctx, base, chain, span), tip


def judged_package(ctx: Context, result: GateResult, judged_tip: str) -> str:
    """Пакет, с которым судили зелёное. Ключ — дерево: сборка цепочки заново даёт то же дерево с новым
    sha. Прогонов не было (сдвиг только картой) — судили прошлую вершину, а не слитую."""
    tip = result.green[-1].tip if result.runs else judged_tip
    return ctx.judged_packages.get(rev(ctx.project, f"{tip}^{{tree}}") or "", "")


def fresh_round(ctx: Context, pack: list, judged: list, last, repeated: bool, info: dict) -> tuple:
    """Цепочка judged на нынешнем master и ворота на ней → (основа, итог, вершина судимого дерева)."""
    # Карта коммитится до цепочки, чтобы ворота шли один раз; под долгим локом
    # оставляем — мешает ли она, решит слияние.
    try:
        refusal = commit_dirty_map(ctx, pack[0].branch)
    except cards.LockBusy:
        refusal = None
    if refusal:
        say(refusal)
    judged = hold_map_branches(ctx, refusal, judged, info)
    base = rev(ctx.project, "master")
    for entry in judged:
        entry.begin_attempt(base)
    # Карта ветки сверяется на любом повторе: «только картой» решается уже после цепочки, а её
    # дерево build_chain снимает.
    chain = build_chain(ctx, judged, base, check_map=last is not None)
    started = time.monotonic()
    result, judged_tip = judge_round(ctx, base, chain, judged, last)
    spent = time.monotonic() - started
    if repeated:
        for entry in pack:
            entry.report.fields["повторы_с"] = round(entry.report.fields["повторы_с"] + spent, 1)
    return base, result, judged_tip


def settle_green(ctx: Context, result: GateResult, judged_tip: str | None, stop: Stop | None, info: dict) -> None:
    """Зелёные: слитым — пакет и итог, не слитым — отказ с причиной."""
    if not result.green:
        return
    if stop is None:
        pause(ctx, "после_ff")
    judged_sha = judged_package(ctx, result, judged_tip)
    for entry in result.green:
        entry.report.fields["пакет_судили"] = judged_sha
        after = judged_sha if entry is result.green[-1] else ""
        if stop is None:
            finish(ctx, entry, deliver_merged(ctx, entry, after), info)
        else:
            refuse_green(ctx, entry, stop, info)


def run_pack(ctx: Context, pack: list, info: dict) -> None:
    clear_dead_index_lock(ctx)
    # judged — кого судит круг (пусто — деление остатка продолжает resume); held — виновные и хвосты
    # прошлых кругов: их вердикт уже есть.
    retries, last, judged, held, held_guilty = 0, None, pack, [], ()
    own_shifts, resume = 0, None
    while True:
        if judged:
            base, result, judged_tip = fresh_round(ctx, pack, judged, last, bool(retries), info)
        else:
            # Вершины остатка стоят на слитом префиксе; ушёл master дальше — это увидит ff, и
            # зелёное пересоберёт обычный повтор.
            result, judged_tip = resume(), None
            held = [e for e in held if e not in result.green + result.rest]
        # Остаток собран поверх всего префикса: выпала на повторе хоть одна его ветка — ff остатка внёс бы
        # отказанную, и остаток идёт назад в очередь.
        if result.rest or len(result.green) < len(judged):
            resume = result.resume
        info["прогонов"] += result.runs
        stop, map_busy = None, False
        if result.green:
            try:
                merged = merge_chain(ctx, result.green)
            except Stop as refused:
                stop, merged = refused, False
            except cards.LockBusy:
                merged, map_busy = False, True
            if not merged and stop is None:
                pause(ctx, "после_отказа_ff")
                own = (not map_busy and own_shifts < OWN_SHIFTS_MAX
                       and moved_only_by_queue(ctx, result.green[0].before))
                if own or retries < ctx.retries:
                    if own:
                        own_shifts += 1
                        say("master сдвинут только коммитами записей очереди: повтор не в счёт")
                    else:
                        retries += 1
                    # Красное найдено: повтор судит только зелёный префикс — иначе сдвиг master
                    # картой гнал всю пачку полным кругом (30.11: три круга по 34–50 мин).
                    if result.rest:
                        judged, held, judged_tip = result.green, result.rest + held, result.green[-1].tip
                        held_guilty = result.guilty + held_guilty
                    last = ([e.name for e in result.green], judged_tip,
                            [e.report.fields["выбор"] for e in result.green])
                    continue
                if map_busy:
                    raise MapLockBusy()
                stop = Stop(6, f"master уходит из-под слияния: предел повторов {ctx.retries}")
        for entry in pack:
            entry.report.fields["повторов"] = retries
        # Не слит префикс — делить остаток незачем: он стоит на неслитом и внёс бы его с собой.
        if resume is None or stop:
            break
        settle_green(ctx, result, judged_tip, None, info)
        held, held_guilty = result.rest + held, result.guilty + held_guilty
        judged, last, retries, own_shifts = [], None, 0, 0
    result = GateResult(result.green, result.rest + held, result.runs, result.guilty + held_guilty)
    write_json_atomic(batch_size_file(ctx),
                      {"размер": next_batch_size(batch_size(ctx), result, stop, ctx.batch_min, ctx.batch_max)})
    settle_green(ctx, result, judged_tip, stop, info)
    settle_rest(ctx, pack, result, base, info)
