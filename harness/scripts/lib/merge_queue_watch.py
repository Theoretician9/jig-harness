# Часть scripts/merge-queue.py: откаты влитого, пульс, стоящая пачка и красный master.
# Исполняется в пространстве имён merge-queue.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции очереди в пробе видна каждой части.

# ───────────────────────────── запомненные пути (откат) ─────────────────────────────

def remembered_file(ctx: Context) -> Path:
    return ctx.log_dir / "merge-queue-paths.json"


def load_remembered(ctx: Context) -> dict:
    try:
        return json.loads(remembered_file(ctx).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def report_rollbacks(ctx: Context) -> None:
    """Чужой коммит, собранный до нашего ff, мог вернуть влитой путь к версии «до»: в
    master путь равен blob «до» и не равен «после». Событие один раз, запись снимается."""
    remembered = load_remembered(ctx)
    for path, versions in list(remembered.items()):
        current = rev(ctx.project, f"master:{path}")
        if current == versions["до"] and current != versions["после"]:
            say(f"откат: {path} в master вернулся к версии до слияния {versions['ветка']}")
            events.emit(SRC, "mq.откат", "error", journal="merge-queue",
                        data={"путь": path, "ветка": versions["ветка"]})
            del remembered[path]
    remembered_file(ctx).write_text(json.dumps(remembered, ensure_ascii=False), encoding="utf-8")


def remember_paths(ctx: Context, branch: str, before: str, tip: str, changes: list) -> None:
    remembered = load_remembered(ctx)
    for status, path in changes:
        was = rev(ctx.project, f"{before}:{path}")
        if status != "D" and was:
            remembered[path] = {"до": was, "после": rev(ctx.project, f"{tip}:{path}"),
                                "ветка": branch}
    kept = dict(list(remembered.items())[-REMEMBERED_PATHS:])
    remembered_file(ctx).write_text(json.dumps(kept, ensure_ascii=False), encoding="utf-8")


# ───────────────────────────── заявки очереди ─────────────────────────────

def beat(ctx: Context) -> None:
    """Пульс слиятеля: по его mtime подача отличает движущуюся очередь от стоящей (код 8)."""
    ctx.queue_dir.mkdir(parents=True, exist_ok=True)
    (ctx.queue_dir / "пульс").touch()


def pack_mark_file(ctx: Context) -> Path:
    return ctx.queue_dir / "пачка-идёт.json"


def mark_pack(ctx: Context, pack: list | None) -> None:
    """Метка идущей пачки: по ней дежурный видит, что пачка стоит без итога (пульс этого не
    скажет — он бьётся и во время долгих ворот). None — пачка кончилась. Раунд ворот растёт
    в run_prefix."""
    if pack is None:
        leave_turn(ctx)
        ctx.cut_until = 0.0
        pack_mark_file(ctx).unlink(missing_ok=True)
        return
    ctx.turn_urgent = any(entry.request.get("первой") for entry in pack)
    # Прерванную однажды второй раз не прерываем: срочные подряд гоняли бы её по кругу. Срочную — никогда:
    # вторая с ней не поедет, и ворота первой пропали бы зря.
    cut_before = any(entry.request.get(RETURN_COUNTERS["срочная"]) for entry in pack)
    # Подготовку прерывают в любом возрасте: ворот ещё не было, терять нечего; срок ставит start_cut_window.
    ctx.cut_until, ctx.cut_for = 0.0 if cut_before or ctx.turn_urgent or not ctx.urgent_cut_seconds else float("inf"), ""
    # Уступившая поезду второй раз не уступает: иначе долгая пачка ждала бы каждый ход подряд.
    ctx.turn_yields = not ctx.turn_urgent and not any(entry.request.get(RETURN_COUNTERS["поезд"]) for entry in pack)
    ctx.cut_by_train = False
    write_json_atomic(pack_mark_file(ctx), {
        "пачка": pack_id(pack[0].name), "ветки": [e.branch for e in pack],
        "с": time.time(), "раунд": 0, "причина_раунда": "первый круг", "слиятель": os.getpid()})


def update_mark(ctx: Context, change) -> None:
    with STATE_LOCK:
        try:
            mark = json.loads(pack_mark_file(ctx).read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return
        change(mark)
        write_json_atomic(pack_mark_file(ctx), mark)


def count_gate_round(ctx: Context) -> None:
    update_mark(ctx, lambda mark: mark.update({"раунд": mark["раунд"] + 1}))


def note_round(ctx: Context, reason: str) -> str:
    """Почему идёт следующий круг — в метку пачки: «раунд 4» без причины читался как повтор по
    сдвигу master, а это было деление красной пачки. Возвращает reason — для say."""
    update_mark(ctx, lambda mark: mark.update({"причина_раунда": reason}))
    return reason


def tell_owner(ctx: Context, told: Path, episode: str, text: str) -> None:
    """Карточка не будит владельца, а очередь стоит часами: весть в канал, раз на эпизод (он записан в
    told); код 1 двери (связь) эпизод не закрывает, повтор на след. обходе."""
    door = ctx.project / "scripts" / "tg_send.sh"
    if not door.is_file() or (told.is_file() and told.read_text(encoding="utf-8") == episode):
        return
    sent = subprocess.run(["bash", str(door), text[:300], "--вид", "авария"], capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, env={**os.environ, "HARNESS_SENDER": "scripts/merge-queue.py"})
    if sent.returncode == 0:
        told.write_text(episode, encoding="utf-8")


def tell_owner_pack_stall(ctx: Context, mark: dict, minutes: float) -> None:
    waiting = sum(len(list_names(ctx.queue_dir / sub)) for sub in ("заявки", "взяты"))
    text = (f"Очередь слияния: {minutes:.0f} мин без движения, пачка {', '.join(mark['ветки'])}, "
            f"заявок {waiting}")
    tell_owner(ctx, ctx.queue_dir / "пачка-тревога", mark["пачка"], text)


def refused_since_merge(ctx: Context) -> tuple[float, dict[str, Counter]]:
    """(время последнего слияния, {пачка: причины отказов} после него). Отказ соседа по слившейся пачке
    не в счёт; отказ подачи пачки не имеет. Возвраты итогом не являются."""
    merged_at, merged_pack, packs = 0.0, "", {}
    try:
        lines = (ctx.log_dir / f"{MQ_JOURNAL}.jsonl").read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        lines = []
    for line in lines:
        try:
            row = json.loads(line)
            data, moment = row["data"], dt.datetime.fromisoformat(row["ts"]).timestamp()
            pack, outcome = data["пачка"]["id"], data["итог"]
        except (ValueError, KeyError, TypeError):    # чужая или оборванная строка, событие без пачки
            continue
        if outcome in MERGED_RESULTS:
            merged_at, merged_pack, packs = moment, pack, {}
        elif outcome in RESULTS.values() and pack != merged_pack:
            detail = ", ".join(data.get("красные") or data.get("мешают") or data.get("конфликт") or [])
            packs.setdefault(pack, Counter())[outcome + (f" ({detail})" if detail else "")] += 1
    return merged_at, packs


def watch_drought(ctx: Context) -> None:
    """Дежурный: заявки ждут, пачки отказаны, а слияния нет дольше MERGE_QUEUE_DROUGHT_MIN или
    DROUGHT_PACKS пачек подряд — карточка и одна весть с причинами; первое же слияние гасит. Без отказов
    долгая пачка — не простой: зависшую видит watch_pack_stall."""
    if not ctx.drought_minutes or not (ctx.project / "scripts" / "alert-task.py").is_file():
        return
    episode = ctx.queue_dir / "простой.json"
    merged_at, packs = refused_since_merge(ctx)
    if not packs:
        if episode.exists():
            call_alert(ctx, ["--resolve=merge-queue:drought"])
            (ctx.queue_dir / "простой-весть").unlink(missing_ok=True)
            episode.unlink()
        return
    # Имя заявки начинается с наносекунд подачи; поле «подано» возврат переписывает.
    waiting = [int(name.split("-")[0]) / 1e9 for sub in ("заявки", "взяты") for name in list_names(ctx.queue_dir / sub)]
    if not waiting:
        return
    minutes = (time.time() - max(merged_at, min(waiting))) / 60
    if minutes <= ctx.drought_minutes and len(packs) < DROUGHT_PACKS:
        return
    causes = sum(list(packs.values())[-DROUGHT_PACKS:], Counter())
    text = (f"Очередь слияния: {minutes:.0f} мин без слияния, заявок {len(waiting)}, пачек отказано "
            f"{len(packs)}. Причины: " + "; ".join(f"{cause} ×{count}" for cause, count in causes.most_common()))
    write_json_atomic(episode, {"с": merged_at})
    call_alert(ctx, ["--key=merge-queue:drought", "--watcher", "merge-queue-duty", "--title",
                     "Очередь слияния: пачки отказаны, слияний нет", "--text", text])
    tell_owner(ctx, ctx.queue_dir / "простой-весть", str(merged_at), text)


def last_motion(pid: int) -> float:
    """Время рождения самого молодого живого потомка pid (эпоха, с); потомков нет — 0.
    Живые долгие ворота рождают процессы, зависшие — нет: по ним отличаем работу от стояния."""
    boot = next(float(l.split()[1]) for l in Path("/proc/stat").read_text().splitlines()
                if l.startswith("btime"))
    newest, queue = 0.0, [pid]
    while queue:
        cur = queue.pop()
        try:
            for task in Path(f"/proc/{cur}/task").iterdir():
                queue += [int(c) for c in (task / "children").read_text().split()]
            if cur == pid:
                continue
            # comm может содержать пробелы и скобки: поля считаем после последней «)»
            fields = Path(f"/proc/{cur}/stat").read_text().rsplit(")", 1)[1].split()
        except (FileNotFoundError, ProcessLookupError):
            continue
        if fields[0] != "Z":
            newest = max(newest, boot + int(fields[19]) / os.sysconf("SC_CLK_TCK"))
    return newest


def call_alert(ctx: Context, argv: list) -> int | None:
    """Код alert-task.py или None — итога не дождались за ctx.alert_wait. 16.12 зов встал за
    замком тревог на час, дежурные ждали его без предела и копились (97 штук, старейший 14 ч).
    Зов за пределом не обрывается: тревога доходит сама, дежурный идёт дальше с событием."""
    alert = ctx.project / "scripts" / "alert-task.py"
    proc = subprocess.Popen([sys.executable, str(alert), *argv], stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        return proc.wait(timeout=ctx.alert_wait)
    except subprocess.TimeoutExpired:
        events.emit(SRC, "mq.тревога-без-итога", "skipped", journal="merge-queue-duty",
                    data={"зов": argv[0], "pid": proc.pid, "ждали_с": ctx.alert_wait})
        return None


def watch_pack_stall(ctx: Context) -> None:
    """Дежурный: пачка без движения дольше MERGE_QUEUE_STALL_MIN минут — карточка через
    alert-task.py и весть владельцу (02.12 пачка стояла 4 ч без слияния, и никто не заметил);
    иначе тревога гасится. Движение — от начала пачки, записи её метки (новый круг ворот) или рождения
    потомка слиятеля, что позже: живые ворота четвёртым раундом идут дольше порога.
    Живость слиятеля — по pid метки: мёртвая метка — дело resolve_orphans, не тревоги."""
    alert = ctx.project / "scripts" / "alert-task.py"
    if not ctx.stall_minutes or not alert.is_file():
        return
    try:
        mark = json.loads(pack_mark_file(ctx).read_text(encoding="utf-8"))
        os.kill(mark["слиятель"], 0)
        written = pack_mark_file(ctx).stat().st_mtime
        minutes = (time.time() - max(mark["с"], written, last_motion(mark["слиятель"]))) / 60
    except (FileNotFoundError, ValueError, KeyError, ProcessLookupError):
        minutes = 0
    if minutes <= ctx.stall_minutes:
        argv = ["--resolve=merge-queue:pack-stall"]
        (ctx.queue_dir / "пачка-тревога").unlink(missing_ok=True)
    else:
        text = (f"Пачка {mark['пачка']} ({', '.join(mark['ветки'])}) без движения {minutes:.0f} мин "
                f"(итога нет), раунд ворот {mark['раунд']}; порог MERGE_QUEUE_STALL_MIN="
                f"{ctx.stall_minutes:g}.")
        argv = ["--key=merge-queue:pack-stall", "--watcher", "merge-queue-duty", "--title",
                f"Очередь слияния: пачка {mark['пачка']} без движения {minutes:.0f} мин", "--text", text]
        tell_owner_pack_stall(ctx, mark, minutes)
    call_alert(ctx, argv)


def master_red_file(ctx: Context) -> Path:
    return ctx.queue_dir / MASTER_RED_FILE


def open_master_red(ctx: Context, names: list) -> None:
    """Эпизод красного master начинается с первого прогона, красного только им; повторные его не сдвигают."""
    if not master_red_file(ctx).exists():
        write_json_atomic(master_red_file(ctx), {"с": time.time(), "красные": sorted(names),
                                                 "карточка_отдана": False, "долго_отдано": False})


SHIFT_DOOR = r'''source "$1/config.sh" && konf_zagruzit && source "$1/pane.sh" || exit 3
[ -n "${TMUX_SESSION:-}" ] || { echo "TMUX_SESSION не задан"; exit 1; }
held=$(pane_gate_owner); [ -z "$held" ] || { echo "$held"; exit 1; }
pane_kick_service "$2" || { echo "${PANE_REFUSAL:-причина не названа}"; exit 1; }'''
SHIFT_DOOR_SECONDS = 60


def read_json_or_empty(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


@contextlib.contextmanager
def forgiven_lock(ctx: Context):
    """Вести правят и отдают слиятель и дежурный — разные процессы: без замка файла одна терялась бы или
    уходила дважды."""
    with (ctx.queue_dir / "прощённые.lock").open("a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def undelivered(ctx: Context) -> dict:
    return {name: row for name, row in read_json_or_empty(ctx.queue_dir / FORGIVEN_FILE).items() if not row["отдана"]}


def note_forgiven(ctx: Context, names: list) -> None:
    """Прощённая красная — весть смене сразу и мимо карточек: их у сторожа потолок, а поезд скажет о красной
    только на своих воротах. Повтор по проверке — после нового узнавания
    («когда» памяти master): перенос итога на новую вершину master новостью не считается."""
    try:
        branches = json.loads(pack_mark_file(ctx).read_text(encoding="utf-8"))["ветки"]
    except (OSError, ValueError, KeyError):
        branches = []
    with STATE_LOCK:
        learned = read_json_or_empty(master_memory_file(ctx))
    with forgiven_lock(ctx):
        told = read_json_or_empty(ctx.queue_dir / FORGIVEN_FILE)
        for name in names:
            when = (learned.get(name) or {}).get("когда")
            if name not in told or told[name]["узнана"] != when:
                told[name] = {"узнана": when, "ветки": branches, "отдана": False}
        write_json_atomic(ctx.queue_dir / FORGIVEN_FILE, told)
        tell_shift(ctx)


def kick_shift(ctx: Context, text: str, about: dict) -> bool:
    """Толчок в панель смены. Ложь — не принят: отдаст следующий заход дежурного."""
    library = ctx.project / "scripts" / "lib"
    if not (library / "pane.sh").is_file():
        return False
    try:
        done = subprocess.run(["bash", "-c", SHIFT_DOOR, "merge-queue", str(library), text], capture_output=True,
                              text=True, stdin=subprocess.DEVNULL, timeout=SHIFT_DOOR_SECONDS)
        refusal = "" if done.returncode == 0 else (done.stdout.strip() or done.stderr.strip() or "?")[-300:]
    except subprocess.TimeoutExpired:
        refusal = f"дверь панели не ответила за {SHIFT_DOOR_SECONDS} с"
    events.emit(SRC, "mq.весть-смене", "skipped" if refusal else "ok", journal=MQ_JOURNAL,
                data={**about, "отказ": refusal})
    return not refusal


def tell_shift(ctx: Context) -> None:
    """Неотданные вести — одним толчком в панель смены (дверь lib/pane.sh), под forgiven_lock. Пауза, ротация,
    лимит или закрытая панель вести не теряют: следующий заход дежурного досылает."""
    waiting = undelivered(ctx)
    if not waiting:
        return
    named = "; ".join(f"«{name}» (пачка: {', '.join(row['ветки']) or 'не названа'})" for name, row in waiting.items())
    text = f"[очередь слияния] Красна на master, очередь её простила: {named}. Поезд на ней встанет — чинить сейчас."
    if not kick_shift(ctx, text, {"красные": sorted(waiting)}):
        return
    told = read_json_or_empty(ctx.queue_dir / FORGIVEN_FILE)
    told.update({name: {**row, "отдана": True} for name, row in waiting.items()})
    write_json_atomic(ctx.queue_dir / FORGIVEN_FILE, told)


def forget_green(ctx: Context, red: list, judged: float) -> None:
    """Позеленевшая до отдачи вестью не станет. Узнанная после суда judged или на вершине, что ещё едет в
    master, не позеленела: суд её не видел."""
    learned = read_json_or_empty(master_memory_file(ctx))
    told = read_json_or_empty(ctx.queue_dir / FORGIVEN_FILE)
    kept = {name: row for name, row in told.items()
            if name in red or (row["узнана"] or 0) >= judged
            or name in learned and not is_ancestor(ctx.project, learned[name]["sha"], "master")}
    if kept != told:
        write_json_atomic(ctx.queue_dir / FORGIVEN_FILE, kept)


def close_master_red(ctx: Context) -> None:
    for key in (MASTER_RED_KEY, MASTER_RED_LONG_KEY):
        (ctx.queue_dir / "тревоги" / f"{key.replace(':', '_')}.json").unlink(missing_ok=True)
        call_alert(ctx, [f"--resolve={key}"])
    master_red_file(ctx).unlink(missing_ok=True)


def watch_master_red(ctx: Context) -> None:
    """Дежурный: красный master — карточка на эпизод одна (иначе красное видели только по
    отказам веток, 12.12: 114 отказов «ворота» без своей поломки). Эпизод открывает прогон, чьё
    красное только master'а. Дольше порога — одна тревога «долго». Позеленел — обе гасятся. Без
    держимых и без эпизода master не судим: дерево и выбор стоят секунды, а обход — раз в 5 минут."""
    alert = ctx.project / "scripts" / "alert-task.py"
    episode = master_red_file(ctx)
    if not alert.is_file() or not (episode.exists() or undelivered(ctx) or list_names(ctx.queue_dir / HELD)):
        return
    judged = time.time()
    red = sorted(master_red_names(ctx))
    with forgiven_lock(ctx):
        forget_green(ctx, red, judged)
        tell_shift(ctx)
    if not red:
        if episode.exists():
            close_master_red(ctx)
        return
    open_master_red(ctx, red)
    state = json.loads(episode.read_text(encoding="utf-8"))
    state["красные"] = red
    names = ", ".join(red)
    if not state["карточка_отдана"]:
        write_alarm(ctx, MASTER_RED_KEY, "Очередь слияния: master красен",
                    f"Красны на master: {names}. Ветки без своей поломки сливаются, чинить надо master.")
        state["карточка_отдана"] = True
    hours = (time.time() - state["с"]) / HOUR_SECONDS
    if time.time() - state["с"] > ctx.master_red_alarm and not state["долго_отдано"]:
        events.emit(SRC, "mq.master-красен-долго", "skipped", journal=MQ_JOURNAL,
                    data={"красные": red, "часов": round(hours, 2)})
        write_alarm(ctx, MASTER_RED_LONG_KEY, f"Очередь слияния: master красен {hours:.1f} ч",
                    f"Красны на master {hours:.1f} ч: {names}. Держимые ветки стоят.")
        state["долго_отдано"] = True
    write_json_atomic(episode, state)


def pause(ctx: Context, point: str) -> None:
    """Дверь проб: MQ_TEST_PAUSE=<точка>:<секунд> — слиятель встаёт в названной точке. Не больше
    минуты и со строкой в журнале: утёкшая в бой переменная видна, а не тихо замедляет очередь."""
    name, _, raw = os.environ.get("MQ_TEST_PAUSE", "").partition(":")
    if name != point:
        return
    seconds = min(float(raw or 0), PAUSE_MAX_SECONDS)
    # Строка журнала — до метки: проба по метке убивает слиятеля, и строка не успела бы лечь.
    events.emit(SRC, "mq.пауза", "ok", journal=MQ_JOURNAL, data={"точка": point, "секунд": seconds})
    (ctx.log_dir / f"mq-pause-{point}").touch()
    time.sleep(seconds)
