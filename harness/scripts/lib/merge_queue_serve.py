# Часть scripts/merge-queue.py: слиятель и дежурный: пачка за пачкой, тревоги, карантин, память.
# Исполняется в пространстве имён merge-queue.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции очереди в пробе видна каждой части.

def say_yield(ctx: Context, info: dict) -> str:
    """Почему пачка прекращена — словами и причиной возврата; прерывание срочной — ещё и событием."""
    if ctx.cut_by_train:
        say(f"пачка {info['id']} уступила второй сервер поезду: заявки вернулись в очередь")
        return "поезд"
    if not ctx.cut_for:
        say("выпуск ждёт замок: пачка прекращена, заявки вернулись в очередь")
        return "выпуск"
    urgent = (read_request(ctx, "заявки", ctx.cut_for) or {}).get("ветка") or ctx.cut_for
    say(f"пачка {info['id']} прервана ради срочной {urgent}: заявки вернулись в очередь, пачка собирается заново")
    events.emit(SRC, "mq.прервана", "skipped", journal=MQ_JOURNAL, data={"пачка": with_steps(info), "ради": urgent})
    return "срочная"


def run_pack_safely(ctx: Context, pack: list) -> None:
    """Исключение вне шагов одной ветки: не получившие итог — назад в очередь, слиятель
    выходит с кодом 6 (сирота не растёт: заявка не виновата)."""
    info = pack_info(pack)
    mark_pack(ctx, pack)
    try:
        run_pack(ctx, pack, info)
    except MapLockBusy:
        say("лок карты занят и на последнем повторе: пачка не отказана, заявки вернулись в очередь")
        for entry in pack:
            if not entry.done:
                send_back(ctx, entry, info, "лок-карты")
    except PackYields:
        # Доказанные зелёные тоже назад: слияние и выпуск в одно время не идут, а срочная сдвинет master.
        reason = say_yield(ctx, info)
        sent = [send_back(ctx, entry, info, reason) for entry in pack if not entry.done]
        if reason == "выпуск" and max((r["уступок_пачки"] for r in sent), default=0) >= RELEASE_YIELD_ALARM:
            write_alarm(ctx, f"merge-queue:release-yield:{info['id']}",
                        f"Очередь слияния: пачка {info['id']} уступает выпуску снова и снова",
                        f"Пачка {info['id']} ({', '.join(info['ветки'])}) уступила выпуску "
                        f"{RELEASE_YIELD_ALARM} раз: выпуск и очередь мешают друг другу.")
    except Exception as exc:  # noqa: BLE001
        trace = "\n".join(traceback.format_exc().splitlines()[-12:])
        sent = [send_back(ctx, entry, info, "исключение") for entry in pack if not entry.done]
        if any(r["падений"] >= ctx.return_limit for r in sent):
            where = traceback.extract_tb(exc.__traceback__)[-1].name
            write_alarm(ctx, f"merge-queue:crash:{type(exc).__name__}:{where}",
                        f"Очередь слияния: слиятель падает в {where} ({type(exc).__name__})",
                        f"Заявки {', '.join(r['ветка'] for r in sent)} лежат в держатся/ с причиной "
                        f"«падение», вернуть — новой подачей или mv.\n{trace}")
        raise Stop(6, f"слиятель упал вне шагов ветки, заявки вернулись в очередь:\n{trace}") from exc
    finally:
        mark_pack(ctx, None)


def alarm_file(ctx: Context, key: str) -> Path:
    return ctx.queue_dir / "тревоги" / f"{key.replace(':', '_')}.json"


def write_alarm(ctx: Context, key: str, title: str, text: str) -> None:
    """Метка тревоги: карточку заводит дежурный (watch_queue_alarms) — alert-task.py отказывает
    зову из сессии, а слиятель чаще всего потомок сессии помощника."""
    write_json_atomic(alarm_file(ctx, key), {"ключ": key, "заголовок": title, "текст": text})


def watch_queue_alarms(ctx: Context) -> None:
    """Дежурный: метки тревог слиятеля — в карточки alert-task.py; принятую метку снимаем. Повтор
    того же ключа alert-task.py считает повтором, а не новой карточкой. Отказ потолка кончает
    заход этого сторожа: 22.12 сорок меток переноса звали писателя по кругу каждые 10 минут."""
    alert = ctx.project / "scripts" / "alert-task.py"
    if not alert.is_file():
        return
    full = set()
    for name in list_names(ctx.queue_dir / "тревоги"):
        try:
            mark = json.loads((ctx.queue_dir / "тревоги" / name).read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        watcher = REBASE_WATCHER if mark["ключ"].startswith(REBASE_KEY_PREFIX) else "merge-queue-duty"
        if watcher in full:
            continue
        code = call_alert(ctx, [f"--key={mark['ключ']}", "--watcher", watcher,
                                "--title", mark["заголовок"], "--text", mark["текст"]])
        if code == 0:
            (ctx.queue_dir / "тревоги" / name).unlink(missing_ok=True)
        elif code == ALERT_CEILING:
            full.add(watcher)


def rebase_marks(ctx: Context) -> dict[str, Path]:
    """Ключ → метка тревоги переноса, которую карта ещё не приняла."""
    found = {}
    for name in list_names(ctx.queue_dir / "тревоги"):
        path = ctx.queue_dir / "тревоги" / name
        try:
            key = json.loads(path.read_text(encoding="utf-8"))["ключ"]
        except FileNotFoundError:
            continue
        if key.startswith(REBASE_KEY_PREFIX):
            found[key] = path
    return found


def rejected_branches(ctx: Context) -> list[dict] | None:
    """Ветки, что отказаны или выпали из очереди, — без срока: срок брошенной судит watch_abandoned.
    None — карта не разобралась: открытых тревог не видно, и гасить по такому суду нельзя."""
    try:
        return abandoned.find(ctx.queue_dir, ctx.project, ctx.log_dir / f"{MQ_JOURNAL}.jsonl",
                              ctx.project / "dev-map.yaml", 0, ctx.abandoned_window,
                              marks=set(rebase_marks(ctx)))
    except abandoned.yaml.YAMLError:
        say("карта не разобрана: суд отказанных веток ждёт следующего захода")
        return None


def settle_rebase_alarms(ctx: Context, rejected: list[dict]) -> None:
    """Дежурный: тревога «очередь не перенесла ветку» держится, пока ветка отказана. Слита, снята
    или подана снова — метка снимается, тревога гаснет: гасить её было некому."""
    if not (ctx.project / "scripts" / "alert-task.py").is_file():
        return
    red = {REBASE_KEY_PREFIX + name for item in rejected for name in item["имена"]}
    for key, path in rebase_marks(ctx).items():
        if key not in red:
            path.unlink(missing_ok=True)
    call_alert(ctx, ["--settle", REBASE_KEY_PREFIX, "--red", *sorted(red)])


def watch_abandoned(ctx: Context, rejected: list[dict]) -> None:
    """Дежурный: ветки, отказанные или выпавшие из очереди и не поданные снова, — тревога-карточка
    на каждую, событие и снимок для статуса. Переподачи нет: отказ воротами требует починки."""
    found = [item for item in rejected if time.time() - item["ждёт_с"] > ctx.abandoned_hours * 3600]
    emit = lambda item: events.emit(SRC, "mq.брошена", "error", journal="merge-queue-duty", data=item)  # noqa: E731
    abandoned.watch(ctx.queue_dir, found, lambda argv: call_alert(ctx, argv), emit, rejected)


def requeue_held(ctx: Context, name: str, request: dict, by_queue: bool = False) -> None:
    """Лежащая — назад в заявки/ под прежним именем (встанет в голову) по подаче ветки или самой
    очередью (by_queue: счёт возвратов помехой идёт дальше). Старый итог снимается: иначе ждущий
    новой подачи прочёл бы его."""
    # Подача помощника идёт без замка, слиятель — под замком: заявку забирает тот, чей rename
    # успел. Проигравший видит FileNotFoundError и ждёт итог, как при обычной подаче. Временное
    # имя `.tmp-` скрыто от list_names, а файл в держатся/ под прежним именем не пишется.
    held, claim = ctx.queue_dir / HELD / name, ctx.queue_dir / HELD / f".tmp-claim-{name}"
    try:
        os.rename(held, claim)
    except FileNotFoundError:
        return
    if request.pop("причина", None) == "падение":
        # Метки красной master старой пачки: по ним круг после падения прошёл бы без ворот.
        request.pop("красны_на_master", None)
        request.pop("sha_ветки", None)
    request["падений"] = 0
    if not by_queue:
        request.pop(RETURN_COUNTERS[BLOCKED], None)
    request["подано"] = now_iso()
    write_json_atomic(claim, request)
    (ctx.queue_dir / "заявки").mkdir(parents=True, exist_ok=True)
    os.rename(claim, ctx.queue_dir / "заявки" / name)
    (ctx.queue_dir / "итоги" / name).unlink(missing_ok=True)


def master_red_names(ctx: Context) -> set[str]:
    """Проверки, которые запомненные итоги master числят красными на нынешнем master."""
    where = ctx.mq_dir / f"mq-{os.getpid()}-held"
    proc = git(ctx.project, "worktree", "add", "--detach", str(where), "master")
    if proc.returncode:
        raise Stop(6, f"временное дерево не создано: {proc.stderr.strip()}")
    try:
        return {name for name, verdict in master_verdicts(ctx, where).items() if verdict["красна"]}
    finally:
        git(ctx.project, "worktree", "remove", "--force", str(where))


QUARANTINE = "harness/config/gates-quarantine.yaml"


def renew_quarantine(ctx: Context) -> None:
    """Срок карантина держит очередь, а не поезд: записи, чей срок кончается в окне, продлеваются
    один раз (gates-quarantine.py --продлить); правка файла уходит коммитом очереди."""
    path = ctx.project / QUARANTINE
    if not path.is_file():
        return
    before = path.read_bytes()
    done = subprocess.run([sys.executable, str(HERE / "gates-quarantine.py"), "--продлить",
                           "--карантин", str(path), "--карта", str(ctx.project / MAP)],
                          capture_output=True, text=True, timeout=120)
    for line in done.stdout.splitlines():
        say(f"карантин: {line.strip()}")
    if path.read_bytes() == before:
        return
    problem = commit_main_files(ctx, "master", [QUARANTINE], "продление карантина",
                                "Карантин ворот: автопродление записей, чей срок кончается в окне\n")
    if problem:
        say(problem)


def held_expired(ctx: Context, request: dict) -> bool:
    return time.time() - requested_at({"подано": request.get("держится_с")}) > ctx.blameless_ttl


def drop_expired(ctx: Context) -> None:
    """Вышедшие по сроку снимаются; ветка и дерево не трогаются. Зовётся в начале слиятеля и
    уборки, а не после пачки: только что удержанную заявку снимать рано. Следом — продление
    записей карантина, чей срок кончается в окне."""
    for name in list_names(ctx.queue_dir / HELD):
        request = read_request(ctx, HELD, name)
        if request and held_expired(ctx, request):
            (ctx.queue_dir / HELD / name).unlink(missing_ok=True)
            unheld(request["ветка"], "срок")
    renew_quarantine(ctx)  # те же сроки: держания снимаются, записи карантина продлеваются


def release_due(ctx: Context, own: str) -> bool:
    """Замок отпускается, когда заявка слиятеля получила итог или пропала либо очередь пуста:
    иначе его вызывающий простаивал бы, а publish и memory-commit голодали."""
    return locate(ctx, own) != "заявки" or not list_names(ctx.queue_dir / "заявки")


@timed("взятие")
def commit_memory(ctx: Context) -> None:
    """Память — до пачки: под замком очереди демон памяти коммит откладывает, и пачки подряд
    держали бы его без конца. Карту коммитит run_pack сам (commit_dirty_map)."""
    demon = ctx.project / "harness" / "demons" / "memory-commit.sh"
    if demon.is_file():
        done = subprocess.run(["bash", str(demon)], cwd=ctx.project, capture_output=True, text=True,
                              env={**git_env(), "MERGE_QUEUE_LOCK_HELD": str(queue_lock.path(ctx.log_dir))})
        say(f"память до пачки: код {done.returncode}")


def serve(ctx: Context, own: str) -> None:
    """Слиятель: пачка за пачкой, пока не получит итог заявка, которую ждёт его вызывающий."""
    beat(ctx)
    settling = start_settling(ctx)
    sweep_old_results(ctx)
    resolve_orphans(ctx)
    drop_expired(ctx)
    while True:
        restart_clock()
        try:
            prepare_pack(ctx)
        except Stop as stop:
            reject_own(ctx, own, stop)
            break
        pause(ctx, "перед_забором")
        pack = [] if release_waits(ctx) else claim_pack(ctx)
        if not pack:
            break
        beat(ctx)
        pause(ctx, "после_забора")
        commit_memory(ctx)
        fast, rest = split_fast(ctx, pack)
        if fast and not fast_lane_safely(ctx, fast, rest):
            rest = []
        if rest:
            if fast:
                restart_clock()
            run_pack_safely(ctx, rest)
        # Новый код — замок отпускаем: его вызывающий перезапустится (await_result).
        if release_due(ctx, own) or code_changed():
            break
    finish_settling(settling)
    pause(ctx, "перед_отпуском")
