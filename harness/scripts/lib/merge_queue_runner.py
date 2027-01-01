# Часть scripts/merge-queue.py: ворота на втором сервере, тень и суд кругом.
# Исполняется в пространстве имён merge-queue.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции очереди в пробе видна каждой части.

# ───────────────────────────── ворота на втором сервере ─────────────────────────────
# Клиент runner — scripts/remote-run.py: ssh и отправка версий живут там, здесь только вызов
# клиента и разбор его итога (спека §8). Дверь закрыта (REMOTE_RUNNER пуст) — ничего из этого
# не вызывается, поля «машина» нет.

RUNNER_CLIENT = HERE / "remote-run.py"
CLIENT_UNAVAILABLE = 10
CLIENT_LIMIT = 11
RUNNER_BEAT_SECONDS = 30
# Тень отправляет задание параллельно здешним воротам; сверх них очередь ждёт отправку не дольше.
SHADOW_SEND_WAIT_SECONDS = 120
SHADOW_JUDGE_WAIT_SECONDS = 30


class Plan(NamedTuple):
    names: list   # проверки выбора целиком
    here: list    # из них идущие здесь (runner.yaml → здесь)
    stages: list  # ступени задания: что уходит на runner


class ClientCall:
    """Запущенный remote-run.py; вывод — во временных файлах, чтобы опрос не упирался в канал."""

    def __init__(self, *args: str, stdin: bool = False, env: dict | None = None):
        self.out, self.err = tempfile.TemporaryFile("w+"), tempfile.TemporaryFile("w+")
        self.proc = subprocess.Popen([sys.executable, str(RUNNER_CLIENT), *args], text=True,
                                     stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
                                     stdout=self.out, stderr=self.err, env=env)
        self.finished = False
        self.red: bool | None = None    # answered_red: ответ прочитан

    def result(self) -> tuple[int, str, str]:
        texts = []
        for fh in (self.out, self.err):
            fh.seek(0)
            texts.append(fh.read())
            fh.close()
        return self.proc.returncode, texts[0], texts[1]


def runner_here_names() -> list:
    """Проверки, что идут здесь, а не на runner: runner.yaml → здесь и живое gates-live.yaml.
    Живые судят эту машину: в коробке они зелёные вхолостую (10.12: «журналы: диск» здесь
    refused, на runner зелёный). LookupError (живое не разобрано, имя вне gates.sh) не гасится:
    список «здесь» без живых — молчаливая дыра; remote_plan ловит его так же, как ошибку выбора."""
    path = HERE.parent / "harness" / "config" / "runner.yaml"
    try:
        listed = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("здесь") or []
    except OSError:
        listed = []
    gates_text = (HERE / "gates.sh").read_text(encoding="utf-8")
    live = select_checks.live_names(project_root(HERE.parent), {c.name for c in select_checks.parse_checks(gates_text)})
    return list(dict.fromkeys([*listed, *sorted(live)]))


def remote_plan(ctx: Context, where: Path, spans: list, same: str) -> Plan | None:
    """Что отправить на runner; None — отправлять нечего или выбор не получен (тогда всё идёт
    нынешним путём, и он сам скажет про выбор на своём месте)."""
    try:
        names = pick_checks(where, spans, direct_only(ctx))
        here_names = runner_here_names()
    except LookupError:
        return None
    here = [n for n in names if n in here_names]
    there = [n for n in names if n not in here]
    stages = [] if same else [{"имя": "pre-commit", "потолок_с": ctx.gates_timeout}]
    if there:
        stages.append({"имя": "выбор", "имена": there,
                       "потолок_с": int(selection_ceiling(ctx.project) * 60) or 1})
    return Plan(names, here, stages) if stages else None


def gates_args(where: Path, base: str, tip: str, package_sha: str) -> list:
    """Доводы `remote-run.py ворота`: основа — HEAD временного дерева, предмет — вершина ветки,
    пакет — каким он станет после слияния (package_view)."""
    return ["ворота", "--основа", rev(where, "HEAD") or "", "--предмет", tip, "--база", base,
            "--пакет", package_sha]


def judged_slot(ctx: Context, report: Report) -> PackageAt | None:
    """Пакет для судьи среза — тот, что назван в отчёте прогона; None — судья «legacy»."""
    return ctx.slot_package and ctx.slot_package._replace(sha=report.fields["пакет_судили"])


def await_client(ctx: Context, call: ClientCall, yield_now=lambda: False) -> tuple[int, str, str]:
    """Ждать клиента, пока слиятель жив для подачи: пульс бьётся и во время опроса runner.
    yield_now — знак «выпуск ждёт»: выбор на runner идёт до 40 мин, и без уступки здесь поезд
    отказывал по пределу ожидания замка (15.12)."""
    beaten = 0.0
    while True:
        if time.monotonic() - beaten >= RUNNER_BEAT_SECONDS:
            beat(ctx)
            beaten = time.monotonic()
        if yield_now():
            stop_client(call)
            raise PackYields()
        try:
            call.proc.wait(timeout=POLL_SECONDS)
            return call.result()
        except subprocess.TimeoutExpired:
            continue


CUT_SHORT = "второй сервер красен на pre-commit: круг оборван, остальное не судилось"
# Столько клиент снимает своё задание на runner, получив TERM; дольше держать круг незачем — снимет следующий.
CLIENT_CANCEL_SECONDS = 25


def answered_red(call: ClientCall | None) -> bool:
    """Второй сервер кончил, и его ступень pre-commit красна: выбор после неё не идёт ни там, ни здесь. Жёлтое и
    карантин дают код 0; недоступный и оборванный клиент — не красное."""
    if call is None or call.proc.poll() != 0:
        return False
    if call.red is None:
        call.out.seek(0)
        try:
            steps = json.loads(call.out.read())["ступени"]
        except (ValueError, KeyError):
            steps = []
        call.red = any(step["имя"] == "pre-commit" and step["код"] for step in steps)
    return call.red


def leave_round(ctx: Context) -> bool:
    """Пора бросить свои ворота: ждут выпуск, срочная или поезд, упал соседний прогон, красен суд master."""
    return must_yield(ctx) or cancelled() or answered_red(getattr(_local, "second", None))


def stop_client(call: ClientCall) -> None:
    if answered_red(getattr(_local, "second", None)):
        # Срочности нет, а убитый клиент оставил бы задание идти на runner: TERM снимает и его.
        call.proc.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            call.proc.wait(timeout=CLIENT_CANCEL_SECONDS)
    call.proc.kill()
    call.proc.wait()
    call.result()


def say_tail(text: str) -> None:
    say("\n".join(text.splitlines()[-40:]))


def say_unavailable(code: int, stderr: str) -> None:
    """Уход на здешний прогон НЕ молча: строку причины печатает клиент, прочее вышедшее — мы."""
    lines = [x for x in stderr.splitlines() if x.startswith("runner недоступен")]
    if lines:
        say(lines[-1])
    elif code != CLIENT_UNAVAILABLE:  # код 10 без строки — дверь закрыта в паспорте, не сбой
        say(f"runner недоступен: клиент вышел с кодом {code} — прогон локально")


def read_log(folder: Path, step: str) -> str:
    path = folder / f"вывод-{step}.log"
    return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""


def master_on_runner(ctx: Context, where: Path, env: dict, names: list) -> tuple[str, list]:
    """Сверка красных на master — на runner, если в RUNNER_KINDS слово «master»: основа, предмет и база —
    master. Имена «здесь» и отказ клиента остаются здешнему прогону. Возврат — (вывод runner, имена здесь)."""
    if not (ctx.runner_address and "master" in ctx.runner_kinds):
        return "", names
    try:
        here = set(runner_here_names())
    except LookupError:
        return "", names
    there = [n for n in names if n not in here]
    if not there:
        return "", names
    master = rev(where, "master") or ""
    stages = [{"имя": "выбор", "имена": there, "потолок_с": int(selection_ceiling(ctx.project) * 60) or 1}]
    with tempfile.TemporaryDirectory(prefix="mq-runner-master-") as out:
        call = ClientCall("ворота", "--основа", master, "--предмет", master, "--база", master,
                          "--ступени", json.dumps(stages, ensure_ascii=False), "--итог-в", out,
                          env=runner_client_env(ctx, {**env, "HARNESS_GATE_RANGE": f"{master}..{master}"}))
        code, _, stderr = await_client(ctx, call)
        if code != 0:
            say_unavailable(code, stderr)
            return "", names
        return read_log(Path(out), "выбор"), [n for n in names if n in here]


def runner_pre_commit(report: Report, same: str, steps: dict, folder: Path) -> None:
    if same:
        report.fields["ворота_с"] = 0
        report.fields["ворота"] = f"то же дерево {same[:8]}"
        return
    pre = steps.get("pre-commit") or {}
    report.fields["ворота_с"] = round(pre.get("секунд", 0), 1)
    if pre.get("код"):
        text = read_log(folder, "pre-commit")
        say_tail(text)
        report.fields.update(pre_commit_refusal(text))
        raise Stop(3, "ворота красные")


def runner_selection(report: Report, plan: Plan, steps: dict, folder: Path, here: tuple) -> None:
    """Выбор: красные runner и здешней части вместе; секунды — от взятия места, дольшая из частей."""
    scratch, here_stop = here
    report.fields["выбор"] = plan.names
    sel = steps.get("выбор") or {}
    seconds = [max(sel.get("секунд", 0) - sel.get("ждал_места_с", 0), 0)] if sel else []
    seconds += [scratch.fields["выбор_с"]] if scratch.fields["выбор_с"] is not None else []
    report.fields["выбор_с"] = round(max(seconds), 1) if seconds else None
    report.fields["зелёные"] = green_names(read_log(folder, "выбор")) + scratch.fields["зелёные"]
    reds, text = [], ""
    if sel.get("код"):
        text = read_log(folder, "выбор")
        say_tail(text)
        reds = red_names(text)
    if here_stop and scratch.fields.get("причина") == "не дошли" and not sel.get("код"):
        report.fields.update(причина="не дошли", красные=[], ступень="выбор")
        raise here_stop
    if sel.get("код") or here_stop:
        reds += scratch.fields["красные"] if here_stop else []
        text = "\n".join([text, *scratch.fields.get("хвост", [])])
        code = sel.get("код") or scratch.fields.get("код_ступени")
        report.fields.update(refusal(code, text, list(dict.fromkeys(reds))))
        raise Stop(3, "ворота красные")
    held = red_names(read_log(folder, "выбор")) + scratch.fields.get("под_карантином", [])
    report.fields["под_карантином"] = list(dict.fromkeys(held))


def run_here_part(ctx: Context, where: Path, env: dict, spans: list, plan: Plan, yield_now,
                  package: PackageAt | None) -> tuple:
    """Имена «здесь» гонятся локально, пока runner считает остальное. Возврат — (отчёт части, Stop|None)."""
    scratch = Report("-")
    if not plan.here:
        return scratch, None
    try:
        run_selection(where, spans, env, scratch, ctx.project, lambda: beat(ctx), plan.here,
                      yield_now, package)
    except Stop as stop:
        return scratch, stop
    return scratch, None


def release_running(ctx: Context) -> bool:
    """Идёт выпуск: живая метка lib/release_mark.sh — та же, по которой делит места пул heavy-slot."""
    done = subprocess.run(["bash", "-c", '. "$1"; release_mark_owner', "_", str(HERE / "lib" / "release_mark.sh")],
                          env={**os.environ, "LOG_DIR": str(ctx.log_dir)}, capture_output=True)
    return done.returncode == 0


def turns_on(ctx: Context) -> bool:
    return bool(ctx.turn_limit and ctx.runner_address and "ворота" in ctx.runner_kinds)


@timed("ждёт поезд")
def await_train(ctx: Context, train: list, seat=lambda: False) -> None:
    """Пачка собрана и ждёт конца хода поезда train. Один ход: сменился держатель — ждать больше нечего.
    seat — подсадка готовых заявок: состав закрывается, когда сервер получен. Истина — пачка выросла, и
    срок прерывания у неё новый (mark_pack)."""
    say("ворота ждут: второй сервер занят воротами поезда")
    note_round(ctx, "ждёт конца хода поезда")
    beaten, cut_until = 0.0, ctx.cut_until
    while server_turn.holders(ctx.log_dir, server_turn.TRAIN) == train:
        now = time.monotonic()
        if now - beaten >= RUNNER_BEAT_SECONDS:
            beat(ctx)
            # Ждущая пачка — не стоящая: дежурный меряет движение от этой метки.
            update_mark(ctx, lambda mark: mark.update({"с": time.time()}))
            beaten = now
        # Ворот ещё не было, и прервать её ради срочной даром — даже прерванную раньше.
        ctx.cut_until = now + ctx.urgent_cut_seconds
        yield_to_release(ctx)
        if seat():
            cut_until = ctx.cut_until
            note_round(ctx, "ждёт конца хода поезда")
        time.sleep(POLL_SECONDS)
    ctx.cut_until = cut_until
    note_round(ctx, "первый круг")


def enter_turn(ctx: Context, seat=lambda: False) -> None:
    """Вход собранной пачки в ворота: второй сервер держит она до своего итога (leave_turn). Срочная поезда не ждёт:
    без починки красной он не поедет."""
    if ctx.turn or not turns_on(ctx):
        return
    started = time.monotonic()
    turn = server_turn.take(ctx.log_dir, server_turn.PACK)
    train = server_turn.holders(ctx.log_dir, server_turn.TRAIN)
    if train and not ctx.turn_urgent:
        if turn:
            turn.close()
        await_train(ctx, train, seat)
        turn = server_turn.take(ctx.log_dir, server_turn.PACK)
    ctx.turn, ctx.turn_waited = turn, time.monotonic() - started


def leave_turn(ctx: Context) -> None:
    if not ctx.turn:
        return
    held = server_turn.held_seconds(ctx.log_dir, server_turn.PACK)
    ctx.turn.close()
    ctx.turn = None
    events.emit(SRC, "mq.ход", "ok", journal=MQ_JOURNAL, data={"ход_с": round(held), "ждал_с": round(ctx.turn_waited)})


def runner_shared(ctx: Context) -> bool:
    """Рядом с пачкой на втором сервере поезд: по расписанию — держит свой ход, без него — идёт выпуск."""
    return bool(server_turn.holders(ctx.log_dir, server_turn.TRAIN)) if turns_on(ctx) else release_running(ctx)


def runner_client_env(ctx: Context, env: dict) -> dict:
    """Пока идёт выпуск, задание очереди на runner берёт меньшую долю потоков ворот: поезд и очередь
    делят ядра runner, и поровну обе идут дольше (16.12: проверка в 1,38 раза дольше при двух
    заданиях сразу). Без выпуска доли нет — очередь берёт всё. Доля — среда HARNESS_*: другую
    коробка из задания не примет."""
    if not ctx.runner_jobs_in_release or not runner_shared(ctx):
        return env
    return {**env, "HARNESS_GATES_JOBS": ctx.runner_jobs_in_release}


def judge_on_runner(ctx: Context, where: Path, env: dict, base: str, tip: str, same: str, spans: list,
                    report: Report, known: dict, plan: Plan) -> None:
    """Вердикт — с runner (RUNNER_KINDS). Недоступен — здешний путь; предел (код 11) — «не дошли»
    без здешнего перегона: он удвоил бы потолок."""
    with tempfile.TemporaryDirectory(prefix="mq-runner-out-") as out:
        call = ClientCall(*gates_args(where, base, tip, report.fields["пакет_судили"]), "--ступени",
                          json.dumps(plan.stages, ensure_ascii=False), "--итог-в", out,
                          env=runner_client_env(ctx, env))
        yield_now = lambda: leave_round(ctx)  # noqa: E731
        here = Report("-"), None
        try:
            # Гейты runner.yaml → здесь_pre_commit коробка пропускает, а коммит в ветке помощника их
            # не гонит (лёгкий путь pre-commit-gate.sh): их единственный судья — этот зов.
            if not same:
                run_pre_commit(ctx, where, env, report, "--здесь", yield_now=lambda: yield_now() or answered_red(call))
            here = run_here_part(ctx, where, env, spans, plan, lambda: yield_now() or answered_red(call),
                                 judged_slot(ctx, report))
        except (PackYields, Stop) as cut:
            if not (isinstance(cut, PackYields) and answered_red(call)):
                stop_client(call)
                raise
            say(CUT_SHORT)
        code, stdout, stderr = await_client(ctx, call, yield_now)
        try:
            answer = json.loads(stdout) if code in (0, CLIENT_LIMIT) else None
        except ValueError:
            answer = None
        if answer is None:
            say_unavailable(code, stderr)
            return judge_locally(ctx, where, env, same, spans, report, known, plan.names)
        report.fields["машина"] = "runner"
        if code == CLIENT_LIMIT:
            report.fields.update(причина="не дошли", красные=[], ступень="выбор")
            raise Stop(3, "ворота не дошли: потолок runner вышел")
        steps = {step["имя"]: step for step in answer.get("ступени", [])}
        runner_pre_commit(report, same, steps, Path(out))
        try:
            runner_selection(report, plan, steps, Path(out), here)
        except Stop:
            report.fields["красны_на_master"] = learn_master(ctx, where, env, report, known)
            raise
        judge_quarantined(ctx, where, env, report, known)


def shadow_verdict(report: Report, code: int) -> dict:
    """Здешний вердикт для пары тени; пусто — пара не нужна (код не 0 и не 3)."""
    if code not in (0, 3):
        return {}
    return {"код": code, **{k: report.fields.get(k) for k in ("ступень", "красные", "выбор")}}


def feed_shadow(call: ClientCall, *lines) -> None:
    """Клиенту тени — строки stdin JSON: сначала ступени задания (пусто — отправлять нечего), затем
    здешний вердикт. Ступени приходят раньше вердикта: отправка версий идёт, пока здешние ворота
    ещё считают; после вердикта stdin закрывается."""
    try:
        for line in lines:
            call.proc.stdin.write(json.dumps(line, ensure_ascii=False) + "\n")
        call.proc.stdin.flush()
    except BrokenPipeError:
        pass


def wait_shadow(call: ClientCall) -> None:
    """Остаток отправки: ворота ждут её не дольше SHADOW_SEND_WAIT_SECONDS, итог runner — никогда."""
    call.finished = True
    try:
        call.proc.stdin.close()
    except BrokenPipeError:
        pass
    try:
        call.proc.wait(timeout=SHADOW_SEND_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        return
    code, _, stderr = call.result()
    if code == CLIENT_UNAVAILABLE:
        say_unavailable(code, stderr)


def start_shadow(ctx: Context, where: Path, base: str, tip: str, env: dict,
                 package_sha: str) -> ClientCall | None:
    """Клиент тени стартует как можно раньше: отправка версий идёт, пока ворота считаются здесь.
    env — среда здешних ворот: из неё задание берёт трейлеры и диапазон, иначе pre-commit
    коробки судит другой предмет."""
    if not (ctx.runner_address and "ворота" in ctx.runner_shadow and "ворота" not in ctx.runner_kinds):
        return None
    return ClientCall(*gates_args(where, base, tip, package_sha), "--тень", stdin=True, env=env)


def abandon_shadow(call: ClientCall) -> None:
    """Ворота не дошли до тени (дерево не развёрнуто, сбой): пары не будет, клиент не должен висеть."""
    if not call.finished:
        feed_shadow(call, [], {})
        wait_shadow(call)


def judge_shadowed(ctx: Context, where: Path, env: dict, same: str, spans: list, report: Report,
                   known: dict, call: ClientCall, plan: Plan | None) -> None:
    """Тень: задание уходит на runner, здешние ворота идут как обычно и решают; runner не ждём."""
    feed_shadow(call, plan.stages if plan else [])
    verdict = {}
    try:
        try:
            judge_locally(ctx, where, env, same, spans, report, known, plan and plan.names)
        except Stop as stop:
            verdict = shadow_verdict(report, stop.code)
            raise
        verdict = shadow_verdict(report, 0)
    finally:
        feed_shadow(call, verdict)
        wait_shadow(call)


def start_settling(ctx: Context) -> ClientCall | None:
    """Начало цикла очереди: законченные пары тени судит клиент, параллельно воротам."""
    return ClientCall("тень-сверить", "--до", str(time.time())) if ctx.runner_address else None


def finish_settling(call: ClientCall | None) -> None:
    """Конец цикла: недолго ждём судью, дольше — он доделает сам (пары ждут следующего цикла)."""
    if call is None:
        return
    try:
        call.proc.wait(timeout=SHADOW_JUDGE_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        return
    call.result()


def judge_locally(ctx: Context, where: Path, env: dict, same: str, spans: list, report: Report,
                  known: dict, picked: list | None = None) -> None:
    """Нынешний путь: pre-commit (если дерево не судил хук), затем выбор здесь."""
    yield_now = lambda: leave_round(ctx)  # noqa: E731
    if same:
        report.fields["ворота_с"] = 0
        report.fields["ворота"] = f"то же дерево {same[:8]}"
    else:
        run_pre_commit(ctx, where, env, report, yield_now=yield_now)
    # Диапазон от master, на который сделан rebase: master идёт вперёд за время ворот, и чужие
    # коммиты иначе попадали бы в выбор ветки.
    try:
        run_selection(where, spans, env, report, ctx.project, lambda: beat(ctx), picked,
                      yield_now, judged_slot(ctx, report), direct_only(ctx))
    except Stop:
        report.fields["красны_на_master"] = learn_master(ctx, where, env, report, known)
        raise
    judge_quarantined(ctx, where, env, report, known)


def judge_in_tree(ctx: Context, where: Path, env: dict, base: str, tip: str, same: str, spans: list,
                  report: Report, known: dict, shadow: ClientCall | None) -> None:
    """Кто судит ворота: runner (RUNNER_KINDS), тень (shadow — клиент уже запущен) или только здесь."""
    on_runner = bool(ctx.runner_address) and "ворота" in ctx.runner_kinds
    plan = remote_plan(ctx, where, spans, same) if on_runner or shadow else None
    if plan and on_runner:
        judge_on_runner(ctx, where, env, base, tip, same, spans, report, known, plan)
    elif shadow:
        judge_shadowed(ctx, where, env, same, spans, report, known, shadow, plan)
    else:
        judge_locally(ctx, where, env, same, spans, report, known)


def carried_to_package(changes: list[tuple[str, str]]) -> list[str]:
    # «Живые» файлы сверка не несёт, но в пакете они лежат образцом (queue.yaml) — след в них тоже след.
    return [path for status, path in changes if status != "D" and compare.место_в_пакете(path)]


def trace_judge(ctx: Context, where: Path) -> list[str]:
    """Судья следов установки — от механизма (HERE), не из дерева ветки: ветка не освободит себя
    своим судьёй. Список файлов от корня where он читает со stdin."""
    return [sys.executable, str(HERE / "check-public-clean.py"), "--файлы", str(where),
            "--проект", str(ctx.project), "--пакет", str(ctx.package)]


def judge_traces(ctx: Context, where: Path, base: str, tip: str, report: Report) -> None:
    """Следы установки в файлах, что ветка несёт в пакет: тот же судья, что замок 6 поезда.
    Левее поезда: грязь в пакете иначе отказывала бы выпуску каждый круг."""
    carried = carried_to_package(branch_changes(ctx, base, tip))
    if not carried:
        return
    judge = subprocess.run(trace_judge(ctx, where), input="\n".join(carried), capture_output=True,
                           text=True, timeout=300)
    if judge.returncode:
        report.fields.update(причина="следы установки", ступень="следы")
        raise Stop(3, "ворота: следы установки в файлах, что едут в пакет:\n"
                      + (judge.stdout + judge.stderr).strip())


@timed("ворота")
def run_gates(ctx: Context, base: str, tip: str, report: Report, spans: list | None = None) -> None:
    """Ворота на вершине ветки во временном дереве: pre-commit-gate, затем выбор по файлам
    диапазонов spans (по умолчанию — ветки, base..tip). Зелёная запись хука на то же дерево
    против текущего master снимает только pre-commit: выбор хук не гонял. Дерево снимается всегда."""
    ctx.refresh_runner_keys()
    beat(ctx)
    same = checked_tree(ctx, tip)
    report.fields["дерево"] = rev(ctx.project, f"{tip}^{{tree}}") or ""
    if ctx.slot_package or ctx.runner_address:
        report.fields["пакет_судили"] = package_view(ctx, base, tip)
        with STATE_LOCK:
            ctx.judged_packages[report.fields["дерево"]] = report.fields["пакет_судили"]
    if ctx.runner_address:
        report.fields["машина"] = "локально"
    with STATE_LOCK:
        number = next(_tree_numbers)
    where = ctx.mq_dir / f"mq-{os.getpid()}-{int(time.time())}-{number}"
    # Не текущий master: гейты pre-commit судят индекс против HEAD, и карточка, записанная
    # в master за время ворот, иначе выглядит потерянной пачкой.
    with TREE_LOCK:
        proc = git(ctx.project, "worktree", "add", "--detach", str(where), base)  # HEAD — base цепочки
    if proc.returncode:
        raise Stop(6, f"временное дерево не создано: {proc.stderr.strip()}")
    env = {k: v for k, v in os.environ.items()
           if k not in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE")}
    env.update(gate_env(ctx.project, base, tip))
    shadow = start_shadow(ctx, where, base, tip, env, report.fields["пакет_судили"])
    try:
        known = master_verdicts(ctx, where)
        checkout = git(where, "read-tree", "--reset", "-u", tip)
        if checkout.returncode:
            report.fields.update(причина="не развёрнута", ступень="pre-commit")
            raise Stop(3, f"ворота не запущены: ветка не развёрнута во временном дереве: "
                          f"{checkout.stderr.strip()}")
        judge_traces(ctx, where, base, tip, report)
        env["HARNESS_GATES_NO_RECHECK"] = "|".join(n for n, v in known.items() if v["красна"])
        start_cut_window(ctx)
        with judged_by_master(ctx, where, env, base, tip, report, lambda: must_yield(ctx) or cancelled()):
            judge_in_tree(ctx, where, env, base, tip, same, spans or [f"{base}..{tip}"], report, known, shadow)
    finally:
        if shadow:
            abandon_shadow(shadow)
        with TREE_LOCK:
            git(ctx.project, "worktree", "remove", "--force", str(where))
        beat(ctx)
