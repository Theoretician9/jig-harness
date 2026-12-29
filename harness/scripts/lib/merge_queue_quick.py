# Часть scripts/merge-queue.py: быстрые проверки выбора до подачи.
# Исполняется в пространстве имён merge-queue.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции очереди в пробе видна каждой части.

# Проверка-читатель судит весь код (реестр /tmp — создателей временных каталогов во всех файлах), и её
# красную ветка узнавала из очереди: секунда проверки стоила круга ворот и деления пачки. Здесь идут
# те проверки, взятые дешёвыми правилами выбора, что по журналу секунд быстры, — тем же судьёй среза, на
# дереве слияния.
QUICK_TITLE = "быстрые проверки"
QUICK_TAIL_LINES = 12
# Ключи кэша зелёных ворота считают по входам всех проверок — минуты на занятой машине, а сами быстрые
# идут секунды: кэш здесь дороже прогона. Места пула не ждём по той же причине.
QUICK_ENV = {"HEAVY_SLOT_HELD": "1", "GATES_AUTO_INPUTS": "0", "GATES_MECHANISMS": "/dev/null"}


def measured_seconds(ctx: Context) -> dict[str, float]:
    """Секунды проверок по последним ходам; замер второго сервера, где судится очередь, главнее здешнего."""
    gates_cache = sys.modules["gates_cache"]
    found = {}
    for journal in (ctx.log_dir / "gates-timing.jsonl", ctx.log_dir / "runner" / "gates-timing.jsonl"):
        if journal.is_file():
            with journal.open("rb") as stream:
                stream.seek(max(0, journal.stat().st_size - gates_cache.DURATIONS_TAIL_BYTES))
                found.update(gates_cache.durations(stream.read().decode("utf-8", "replace").splitlines()))
    return found


def quick_names(ctx: Context, names: list[str], seconds: dict[str, float]) -> list[str]:
    """Что гнать: замер не больше порога, от коротких к длинным, пока сумма не вышла за общий потолок.
    Без замера и не вошедшие в потолок названы."""
    unknown = [name for name in names if name not in seconds]
    if unknown:
        say_not_judged(f"{QUICK_TITLE}, нет замера: {', '.join(unknown)}")
    fast = sorted((name for name in names if seconds.get(name, float("inf")) <= ctx.quick_seconds), key=seconds.get)
    spent = list(itertools.accumulate(seconds[name] for name in fast))
    fits = sum(total <= ctx.quick_total for total in spent)
    if fast[fits:]:
        say_not_judged(f"{QUICK_TITLE}, не вошли в {ctx.quick_total:g} с: {', '.join(fast[fits:])}")
    return fast[:fits]


def quick_copy(ctx: Context, master: str, tree: str, where: Path) -> None:
    """Копия дерева tree, как дерево ворот очереди: HEAD и ветка master — на master, индекс — предмет."""
    checkout_copy(ctx, tree, master, [], where)
    git(where, "update-ref", "--no-deref", "HEAD", master)
    git(where, "update-ref", "refs/heads/master", master)


def run_quick(ctx: Context, where: Path, names: list[str], env: dict,
              package: PackageAt | None) -> subprocess.CompletedProcess:
    """Судья выбора очереди, но без места пула и без кэша зелёных (QUICK_ENV)."""
    desk = where.with_name(f"{where.name}-desk")
    desk.mkdir()
    command, extra = slot_command(where, names, desk / "место", desk / "вывод", package)
    return run_judge(ctx, where, command, {**env, **extra, **QUICK_ENV})


def quick_reds(proc: subprocess.CompletedProcess) -> list[str]:
    unrun = unrun_names(proc.stdout)
    return [name for name in red_names(proc.stdout) if name not in unrun]


def red_block(output: str, name: str) -> str:
    """Строка красной и её вывод: ворота печатают его следом, с отступом."""
    lines = output.splitlines()
    start = next((number for number, line in enumerate(lines) if f"· {name} (код" in line), 0)
    said = itertools.takewhile(lambda line: line.startswith("     "), lines[start + 1:])
    return "\n".join([*lines[start:start + 1], *itertools.islice(said, QUICK_TAIL_LINES)])


def judged_elsewhere(ctx: Context, master: str, changes: list[tuple[str, str]]) -> set[str]:
    """Проверки, которые на том же дереве судит tree_findings."""
    by_code = tree_check_list(ctx.project, master) if any(touches_code(path) for _, path in changes) else []
    return {*(by_code or []), *(tree_check_list(ctx.project, master, INPUT_CHECKS_KEY) or [])}


def pick_quick(ctx: Context, where: Path, changes: list[tuple[str, str]], skip: set[str]) -> list[str]:
    """Быстрые, взятые дешёвыми правилами выбора. Полный выбор (граф вызовов, перепись читателей) — минуты
    на занятой машине, и его всё равно платит очередь. Живые судят машину, а не ветку: их гонит только она."""
    declared = set(declared_checks(where))
    names = declared - skip - select_checks.live_names(where, declared)
    picked = select_checks.picked_cheaply(where, names, [path for _, path in changes],
                                          {path for status, path in changes if status == "A"})
    return quick_names(ctx, picked, measured_seconds(ctx))


def merge_commit(ctx: Context, master: str, tip: str, tree: str) -> str:
    """Коммит слияния: выбор, вид пакета и суд истории идут по коммитам, а у дерева слияния их нет."""
    return git_out(ctx.project, "-c", "user.name=merge-queue", "-c", "user.email=merge-queue@localhost",
                   "commit-tree", tree, "-p", master, "-p", tip, "-m", "дерево слияния для предпроверки")


def quick_findings(ctx: Context, master: str, tip: str, tree: str, conflicts: list[str], env: dict,
                   folder: Path, changes: list[tuple[str, str]]) -> list[Finding]:
    """Красная быстрая проверка — отказ до заявки; красная и на master ветку не держит. Прогон без
    вердикта (предел, сбой судьи) — не отказ: те же проверки судит очередь."""
    if not ctx.quick_seconds:
        return []
    if conflicts:
        say_not_judged(f"{QUICK_TITLE}: конфликт в {', '.join(conflicts)} снимает очередь, дерева без маркеров нет")
        return []
    where = folder / "quick"
    try:
        merged = merge_commit(ctx, master, tip, tree)
        quick_copy(ctx, master, tree, where)
        span = f"{master}..{merged}"
        names = pick_quick(ctx, where, changes, judged_elsewhere(ctx, master, changes))
        if not names:
            return []
        package = ctx.slot_package and ctx.slot_package._replace(sha=package_view(ctx, master, merged))
        proc = run_quick(ctx, where, names, {**env, **gate_env(ctx.project, master, tip),
                                             "HARNESS_GATE_RANGE": span}, package)
    except (LookupError, Stop, yaml.YAMLError) as refused:
        say_not_judged(f"{QUICK_TITLE}: {refused}")
        return []
    reds = quick_reds(proc)
    if proc.returncode and not reds:
        say_not_judged(f"{QUICK_TITLE}, вердикта нет, код {proc.returncode}: {', '.join(names)}\n{judge_tail(proc)}")
    if not reds:
        return []
    quick_copy(ctx, master, master, folder / "quick-master")
    known = quick_reds(run_quick(ctx, folder / "quick-master", reds, {
        **env, "HARNESS_GATE_RANGE": f"{master}..{master}", "HARNESS_GATES_NO_RECHECK": "|".join(reds)},
        ctx.slot_package))
    for name in known:
        say_not_judged(f"{name}: красна и на master")
    return [Finding("быстрая проверка", name, "красна на ветке поверх master:\n" + red_block(proc.stdout, name))
            for name in reds if name not in known]


DEBT_JUDGE, DEBT_MARKS = "scripts/check-code-debt.py", "docs/code-debt.yaml"


def debt_findings(ctx: Context, master: str, tip: str, tree: str, conflicts: list[str], env: dict,
                  folder: Path) -> list[Finding]:
    """Долг кода — гейтом коммита: в gates.sh его нет, и быстрые проверки его не берут. Судится индекс дерева
    слияния против master, поэтому беда самого master сюда не попадает."""
    if rev(ctx.project, f"{master}:{DEBT_JUDGE}") is None:
        return []
    where = folder / "debt"
    checkout_copy(ctx, tree, tip, conflicts, where)

    def judged() -> subprocess.CompletedProcess:
        git(where, "update-ref", "--no-deref", "HEAD", master)
        return run_judge(ctx, where, ["python3", DEBT_JUDGE], env)

    proc = judged()
    if is_red(proc):
        # Отставшие отметки очередь после rebase пересобирает сама. Сборщик сверяет их с HEAD: у чистого rebase
        # это вершина ветки, у конфликта — master. Всегда master — и отметка, поднятая рукой, была бы скрыта.
        git(where, "update-ref", "--no-deref", "HEAD", master if DEBT_MARKS in conflicts else tip)
        rebuild_for_checks(ctx, where, tree, [DEBT_MARKS])
        git(where, "add", "--all", "--", DEBT_MARKS)
        proc = judged()
    if not has_verdict(proc):
        return [no_verdict("долг кода", proc)]
    return [Finding("долг кода", "ветка поверх master", judge_tail(proc))] if proc.returncode else []


HISTORY_JUDGE = "scripts/check-pipeline.py"


def history_findings(ctx: Context, master: str, tip: str, tree: str, conflicts: list[str], env: dict,
                     folder: Path) -> list[Finding]:
    """Цена и бумаги карточек ветки по всей их истории вместе с веткой: по отдельности коммиты малы, а сумму
    видел только поезд. Судятся лишь карточки трейлеров — вся карта стоит минуты. Долг, что есть и на master,
    тоже отказ: ветка его растит, а поезд с ним не поедет."""
    named = branch_trailers(ctx.project, tip, master).split()
    if not named or rev(ctx.project, f"{master}:{HISTORY_JUDGE}") is None:
        return []
    where = folder / "history"
    checkout_copy(ctx, tree, tip, conflicts, where)
    merged = merge_commit(ctx, master, tip, tree)
    git(where, "update-ref", "--no-deref", "HEAD", merged)
    proc = run_judge(ctx, where, ["python3", HISTORY_JUDGE, "--по-истории", "--карточки", *named],
                     {**env, "HARNESS_GATE_RANGE": f"{master}..{merged}"})
    if not has_verdict(proc):
        return [no_verdict("пайплайн-история", proc)]
    return [Finding("пайплайн-история", ", ".join(named), judge_tail(proc))] if proc.returncode else []
