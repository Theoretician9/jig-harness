# Часть scripts/merge-queue.py: подача и ожидание итога, дежурный без сессии, уборка.
# Исполняется в пространстве имён merge-queue.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции очереди в пробе видна каждой части.

# ───────────────────────────── подача ─────────────────────────────

class QueueStop(Stop):
    """Отказ подачи с полями в объект --json; journal — писать ли строку (отмену заявки, которую
    ждут две подачи, пишет одна)."""

    def __init__(self, code: int, message: str, fields: dict, journal: bool = True):
        super().__init__(code, message)
        self.fields, self.journal = fields, journal


def try_lock(ctx: Context):
    return queue_lock.try_take(ctx.log_dir)


def read_result(ctx: Context, name: str) -> dict | None:
    try:
        return json.loads((ctx.queue_dir / "итоги" / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def last_result(ctx: Context, branch: str) -> tuple[float, dict]:
    """(время, отчёт) последнего итога ветки из каталога итогов; нет — (0, {}). Отказ предпроверки
    итогом не лежит, и повторная предпроверка не заслоняет слов ворот."""
    last = (0.0, {})
    for path in (ctx.queue_dir / "итоги").glob("*.json"):
        try:
            moment, fields = path.stat().st_mtime, json.loads(path.read_text(encoding="utf-8"))["отчёт"]
        except (OSError, ValueError, KeyError, TypeError):    # убран уборкой или оборван
            continue
        if fields.get("ветка") == branch and moment > last[0]:
            last = (moment, fields)
    return last


def say_last_refusal(ctx: Context, branch: str) -> None:
    """Прошлый отказ ворот — словами гейта: имя не говорит, что чинить."""
    moment, fields = last_result(ctx, branch)
    if fields.get("код") != 3 or not fields.get("хвост"):
        return
    judge = f" (суд {fields['суд']})" if fields.get("суд") else ""
    say(f"прошлый отказ {dt.datetime.fromtimestamp(moment):%d.%m %H:%M}{judge}: "
        f"{', '.join(fields.get('красные') or []) or fields.get('причина')}")
    for line in fields["хвост"]:
        say(f"  | {line}")


def stalled_refusal(ctx: Context, requested: float, journal: bool) -> QueueStop:
    return QueueStop(8, f"очередь не двигалась дольше {ctx.wait_seconds / 60:g} мин, заявка снята",
                     {"ожидание_с": round(time.time() - requested, 1), "предел_с": ctx.wait_seconds},
                     journal)


def withdrawn_by_mark(ctx: Context, name: str) -> QueueStop | None:
    """Заявку сняла отметка --готова --после: очередь не стоит, и подавать снова незачем."""
    branch = (read_request(ctx, "отменены", name) or {}).get("ветка", "")
    try:
        after = json.loads(ready_file(ctx, branch).read_text(encoding="utf-8")).get("после")
    except (OSError, ValueError):
        return None
    return QueueStop(8, f"заявку сняла отметка --готова: ветку подаст дежурный после слияния {after}",
                     {"причина": "снята отметкой"}, journal=False) if after else None


def cancel_request(ctx: Context, name: str, where: str = "заявки") -> bool:
    (ctx.queue_dir / "отменены").mkdir(parents=True, exist_ok=True)
    try:
        os.rename(ctx.queue_dir / where / name, ctx.queue_dir / "отменены" / name)
    except FileNotFoundError:
        return False
    return True


def stalled(ctx: Context, requested: float) -> bool:
    """Очередь не двигалась дольше предела: от пульса слиятеля, а не от подачи — вернувшиеся
    и стоящие в хвосте за честной пачкой кодом 8 не наказываются."""
    try:
        pulse = (ctx.queue_dir / "пульс").stat().st_mtime
    except FileNotFoundError:
        pulse = 0.0
    return time.time() - max(pulse, requested) > ctx.wait_seconds


def await_result(ctx: Context, name: str, requested: float) -> dict:
    """Итог заявки: ждём, а при свободном замке сливаем сами."""
    while True:
        result = read_result(ctx, name)
        if result is not None:
            return result
        if code_changed():
            # Повторная подача находит эту заявку (find_request) и ждёт её уже новым кодом.
            os.execv(sys.executable, [sys.executable, *sys.argv])
        where = locate(ctx, name)
        if where == "итоги":
            time.sleep(0.05)
            continue
        if where in (None, "битые"):
            raise QueueStop(6, "заявка пропала из очереди", {"причина": "заявка пропала"})
        if where == "отменены":
            raise withdrawn_by_mark(ctx, name) or stalled_refusal(ctx, requested, journal=False)
        handle = None if release_waits(ctx) else try_lock(ctx)
        if handle is not None:
            try:
                serve(ctx, name)
            except Stop:
                raise
            except Exception as exc:  # noqa: BLE001
                # Без перевода трасса ушла бы кодом 1 — зовущий прочёл бы «конфликт».
                trace = "\n".join(traceback.format_exc().splitlines()[-12:])
                raise Stop(6, f"слиятель упал вне пачки:\n{trace}") from exc
            finally:
                handle.close()
                # Подача уходит со своим итогом, а у срочной, отмеченной --готова, ждущего процесса нет.
                if urgent_queued(ctx):
                    wake_merger(ctx)
            continue
        if where == "заявки" and stalled(ctx, requested):
            if cancel_request(ctx, name):
                raise stalled_refusal(ctx, requested, journal=True)
            continue
        time.sleep(POLL_SECONDS)


def submit(ctx: Context, target: str, report: Report, first: bool = False,
           skip_presubmit: str | None = None) -> dict:
    """Подача: цель разбирает она (у слиятеля другой cwd), заявка — файлом, дальше ждём итог."""
    require_main_on_master(ctx)
    tree = find_tree(ctx, target)
    report.fields["ветка"] = tree["branch"]
    require_clean(tree)
    found = find_request(ctx, tree["branch"])
    if not found or (ctx.queue_dir / HELD / found[0]).exists():
        presubmit(ctx, tree["branch"], report, skip_presubmit)
    name, request = place_request(ctx, tree, first)
    return await_result(ctx, name, requested_at(request))


def place_request(ctx: Context, tree: dict, first: bool) -> tuple[str, dict]:
    """Заявка ветки: лежащая в держатся/ возвращается, ждущая остаётся одна, иначе пишется новая."""
    found = find_request(ctx, tree["branch"])
    if found:
        name, request = found
        if (ctx.queue_dir / HELD / name).exists():
            requeue_held(ctx, name, request)
        if first:
            make_first(ctx, name, request)
        return name, request
    name = f"{time.time_ns()}-{os.getpid()}.json"
    request = {"ветка": tree["branch"], "дерево": str(tree["path"] or ""), "pid": os.getpid(),
               "подано": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
               "попыток": 0, "одна": False, "сирота": 0, "слиятель": None, "orig_sha": None,
               "первой": first}
    write_json_atomic(ctx.queue_dir / "заявки" / name, request)
    if first:
        raise_urgent(ctx, name)
    return name, request


def raise_urgent(ctx: Context, name: str) -> None:
    """Знак слиятелю: встала срочная. Прерывать ли пачку, решает он (urgent_waits)."""
    (ctx.queue_dir / URGENT_SIGN).write_text(name, encoding="utf-8")


def urgent_queued(ctx: Context) -> bool:
    return any((read_request(ctx, "заявки", name) or {}).get("первой") for name in list_names(ctx.queue_dir / "заявки"))


def make_first(ctx: Context, name: str, request: dict) -> None:
    """Ждущая заявка становится срочной. Файл готов заранее и подменяется двумя rename: слиятель мог
    забрать заявку в этот миг (тогда менять нечего), а её подача не должна застать место пустым."""
    folder = ctx.queue_dir / "заявки"
    ready, claim = folder / f".tmp-first-{name}", folder / f".tmp-claim-{name}"
    write_json_atomic(ready, {**request, "первой": True})
    try:
        os.rename(folder / name, claim)
    except FileNotFoundError:
        ready.unlink()
        return
    os.rename(ready, folder / name)
    claim.unlink()
    raise_urgent(ctx, name)


def check_only(ctx: Context, target: str, report: Report) -> None:
    """--только-предпроверка: вердикт без заявки; находки — отказ QueueStop из presubmit."""
    ctx.presubmit = True
    tree = find_tree(ctx, target)
    report.fields["ветка"] = tree["branch"]
    presubmit(ctx, tree["branch"], report, None)
    say("предпроверка: чисто")
    report.success = "предпроверка"
    raise QueueStop(0, "", {}, journal=False)


def merge_released(ctx: Context) -> None:
    """Заявки сирот ждать некому (их зовёт дежурный): сливаем сами. Основное не на master —
    заявки остаются в очереди до следующей подачи."""
    while True:
        restart_clock()
        try:
            prepare_pack(ctx)
        except Stop:
            return
        # Знак — как в serve: уступившая пачка вернулась в голову очереди, и без него дежурный
        # брал её снова, не отпуская замок (06.12: 47 возвратов без ворот, поезд отказал по 1800 с).
        pack = [] if release_waits(ctx) else claim_pack(ctx)
        if not pack:
            return
        beat(ctx)
        run_pack_safely(ctx, pack)


def take_duty(ctx: Context):
    """Замок дежурного без ожидания: один на машину. 16.12 cron звал его каждые 10 мин, пока
    прежние ждали тревогу, — 97 копий. Файл держится открытым до выхода процесса."""
    path = ctx.log_dir / "locks" / "merge-queue-duty.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a", encoding="utf-8")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def serve_orphans(ctx: Context, duty) -> int:
    """Дежурный cron: подача — дитя сессии, и с её концом заявки лежат до чужой подачи.
    Свободный замок значит, что живого слиятеля нет; занят — слиятель есть, выходим."""
    # До замка: стоящая пачка держит его сама, и после try_lock дежурный уходил бы молча.
    watch_pack_stall(ctx)
    watch_drought(ctx)
    watch_master_red(ctx)
    rejected = rejected_branches(ctx)
    if rejected is not None:
        settle_rebase_alarms(ctx, rejected)
        watch_abandoned(ctx, rejected)
    watch_index_lock(ctx)
    watch_map_dispute(ctx)
    submit_ready(ctx)
    watch_queue_alarms(ctx)
    # Дальше дежурный — слиятель на часы, и второго не пустит замок очереди. Свой замок отпускаем:
    # иначе всё это время некому подавать отмеченные ветки и видеть простой.
    duty.close()
    return merge_waiting(ctx)


def merge_waiting(ctx: Context) -> int:
    """Слить стоящее, если живого слиятеля нет. Замка дежурного не требует: его держит и тот, кто
    минуты судит отметки, а поданное до них ждать не должно."""
    if release_waits(ctx):
        return 0
    handle = try_lock(ctx)
    if handle is None:
        return 0
    try:
        catch_up_package(ctx)
        if any(list_names(ctx.queue_dir / sub) for sub in ("заявки", "взяты")) or blocked_requests(ctx):
            beat(ctx)
            resolve_orphans(ctx)
            drop_expired(ctx)
            merge_released(ctx)
    finally:
        handle.close()
    return 0


def tidy(ctx: Context, report: Report) -> None:
    drop_expired(ctx)
    found = cleanup(ctx, queued_branches(ctx))
    report.fields["оставлено"] = found["оставлено"]
    say("убрано: " + (", ".join(found["убрано"]) or "ничего"))
    for line in found["оставлено"]:
        say(f"оставлено: {line}")
    notes = [line.rsplit(": ", 1)[-1] for line in found["оставлено"]]
    # Оставленные по возрасту — отдельно: `git status` в дереве освежает mtime индекса,
    # и мерило «0 слитых чистых старше срока» без этого числа не сверить.
    say(f"убрано {len(found['убрано'])}, оставлено {len(found['оставлено'])} "
        f"(грязных {notes.count(DIRTY_NOTE)}, неслитых {len(found['неслитых'])}, "
        f"в очереди {notes.count(QUEUED_NOTE)}); не простояли срок: {notes.count(IDLE_NOTE)}")
    say(f"неслитых веток {len(found['неслитых'])}: " + ", ".join(found["неслитых"]))


def run_tidy(ctx: Context, report: Report) -> None:
    lock, waited = take_lock(ctx)
    try:
        report.fields["ожидание_с"] = round(waited, 1)
        tidy(ctx, report)
    finally:
        lock.close()
