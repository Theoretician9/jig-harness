# Часть harness/demons/speed_mode.py: что в работе — карта, очереди, занятые и ждущие слияния карточки.
# Исполняется в пространстве имён speed_mode.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции судьи в пробе видна каждой части.


# ───────────────────────── счёт задач (3.2) ─────────────────────────

def read_map() -> dict:
    """Карта одним чтением на проход; разбираются только карточки не из памяти, общей с work-queue.py."""
    path = Path(os.environ.get("HARNESS_DEVMAP") or ROOT / "dev-map.yaml")
    try:
        return yaml_fast.load_map(path.read_text(encoding="utf-8"),
                                  Path(events.log_dir()) / parallel_tasks.CARDS_MEMORY) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise MeasureError(f"карта {path} не читается: {exc}") from exc


def cards_of(tree: dict) -> list:
    return [(line.get("id"), card) for line in tree.get("lines") or []
            for card in line.get("tasks") or [] if isinstance(card, dict)]


def load_queue():
    """Прибор очереди модулем: отдельный процесс прочёл бы карту второй раз."""
    return load_script("work_queue", os.environ.get("WORK_QUEUE_BIN") or "work-queue.py")


def task_of(row: dict, by_call: dict, card_ids: set, depth: int = 0) -> str:
    mark = launch_plan_lib.mark_task(row)
    if mark:
        return mark if mark in card_ids else f"без-карточки:{mark}"
    body = row.get("data") or {}
    parent = body.get("родитель")
    if parent and depth < 3:
        parent_row = by_call.get(parent)
        return task_of(parent_row, by_call, card_ids, depth + 1) if parent_row else f"без-метки:{parent}"
    return f"без-метки:{body['вызов']}"


def count_launches(now: float, data: dict, card_ids: set) -> dict:
    calls = living_helpers.read_calls(Path(events.log_dir()) / f"{living_helpers.JOURNAL}.jsonl",
                                      now - data["открытый_запуск_макс_мин"] * 60)
    helpers, phantoms = living_helpers.living(calls, now, data)
    by_call = {call: known.row for call, known in calls.items() if known.row} | {h.call: h.row for h in helpers}
    tasks, waited_for = {}, set()
    for helper in helpers:
        tasks.setdefault(task_of(helper.row, by_call, card_ids), []).append(helper.call)
        waited_for.add(helper.row["data"].get("родитель"))
    # Управляющий, чей исполнитель идёт, только ждёт его: место занимает исполнитель.
    working = sum(helper.call not in waited_for for helper in helpers)
    return {"tasks": tasks, "phantoms": phantoms, "helpers": working}


# Подкаталоги очереди слияния, где ветка ждёт поезда: заявка, взятая в пачку, удержанная при красном master.
MERGE_WAITING = ("заявки", "взяты", "держатся")
# Тревога «очередь не перенесла ветку» и имя rb-ветки переноса — как их пишет scripts/merge-queue.py.
REBASE_ALERT_SOURCE = "тревога:merge-queue:rebase:"
REBASED_PREFIX, LEGACY_BRANCH_PREFIX = "rb-", "worktree-agent-"
PART_TRAILER = re.compile(r"^Часть:\s*([^\s#]+)", re.M)
SPEC_FOLDER = re.compile(r"\.tasks/([^/]+)/")
WAITING_SHOWN = 5     # ждущих ответа в строке сторожа: длинный список её топит


def waiting_branches() -> list:
    folder = Path(events.log_dir()) / "merge-queue"
    branches = []
    for sub in MERGE_WAITING:
        for request in sorted((folder / sub).glob("*.json")):
            try:
                branches.append(json.loads(request.read_text(encoding="utf-8"))["ветка"])
            except (OSError, ValueError, KeyError):
                continue    # слиятель переложил заявку между списком и чтением
    return branches


def rebase_alerts_in_queue(cards: list, branches: list) -> set:
    """id тревог переноса, чья ветка или её rb-ветка уже ждёт в очереди: перенос сделан и подан,
    а карточка тревоги закроется только следующим прогоном сторожа очереди."""
    waiting = set(branches)
    found = set()
    for _, card in cards:
        source = str(card.get("источник") or "")
        branch = source.removeprefix(REBASE_ALERT_SOURCE)
        if branch != source and {branch, REBASED_PREFIX + branch.removeprefix(LEGACY_BRANCH_PREFIX)} & waiting:
            found.add(card.get("id"))
    return found


def queued_cards(cards: list) -> set:
    """id из трейлеров Dev-Map веток, что ждут в очереди слияния (заявки и взятые в пачку),
    и тревоги переноса, закрытые поданной веткой.

    Работа по ним сделана и ждёт поезда, а карта master ещё говорит plan или wip: без этого
    счёта сторож предлагал их снова, и свежая смена делала поданное второй раз."""
    branches = waiting_branches()
    if not branches:
        return set()
    project = config.конфиг().get("PROJECT_DIR") or str(ROOT)
    done = subprocess.run(["git", "-C", project, "log", "--ignore-missing", "--format=%B", *branches,
                           "--not", "master", "--"], capture_output=True, text=True, timeout=30)
    if done.returncode != 0:
        raise MeasureError(f"git log веток очереди слияния: {done.stderr.strip()[-200:]}")
    # «Часть: <id>#N» — карточка, которую ветка закрывает, когда Dev-Map называет другую
    # (перенос ветки руками несёт Dev-Map перенесённой работы и Часть тревоги переноса).
    parts = set(PART_TRAILER.findall(done.stdout))
    return set(dev_map_ids(done.stdout)) | parts | rebase_alerts_in_queue(cards, branches)


def busy_batches(cards: list, busy: set) -> set:
    """id карточек явной пачки (поле `пачка:`), в которой одну уже ведут: пачку берут целиком,
    и сосед идущей работы — не свободная задача для новой смены."""
    names = {card.get("пачка") for _, card in cards if card.get("пачка") and card.get("id") in busy}
    return {card.get("id") for _, card in cards if card.get("пачка") in names} - busy


def claimed_cards(now: float) -> set:
    """id карточек со свежей заявкой на файл: смену без помощника журнал запусков не видит."""
    window = conf_float("FILE_CLAIM_MIN", 60) * 60
    lines = process_load.read_since(events.log_dir(), "заявки-на-файлы", now - window)
    rows = process_load.jsonl_rows(line for line in lines if '"file.claim"' in line)
    return {r.get("task") for r in rows if r.get("event") == "file.claim" and r.get("outcome") == "ok"
            and 0 <= now - (parse_ts(r.get("ts")) or 0) <= window}


# Пути-данные: коммит, тронувший только их, заводит или описывает задачу, а не ведёт её.
DATA_PATHS = ("dev-map.yaml", ".tasks", "docs/handover", "STATE.md", "память")


def recent_commit_cards(now: float) -> set:
    """id из трейлеров Dev-Map коммитов HEAD моложе FILE_CLAIM_MIN, тронувших код: смену, что
    сама ведёт и коммитит задачу без помощника, не видят ни запуски, ни заявки на файлы.
    Ветки помощников видят запуски, ветки очереди — queued_cards, поэтому только HEAD."""
    project = config.конфиг().get("PROJECT_DIR") or str(ROOT)
    if not (Path(project) / ".git").exists():
        return set()
    window = conf_float("FILE_CLAIM_MIN", 60) * 60
    done = subprocess.run(["git", "-C", project, "log", f"--since=@{int(now - window)}", f"--until=@{int(now)}",
                           "--format=%B", "HEAD", "--", ".", *(f":(exclude){p}" for p in DATA_PATHS)],
                          capture_output=True, text=True, timeout=30)
    if done.returncode != 0:
        raise MeasureError(f"git log свежих коммитов: {done.stderr.strip()[-200:]}")
    return set(dev_map_ids(done.stdout))


def git_lines(project: str, *args: str, given: str | None = None) -> str:
    done = subprocess.run(["git", "-C", project, *args], input=given, capture_output=True, text=True, timeout=60)
    if done.returncode != 0:
        raise MeasureError(f"git {args[0]} слитого: {done.stderr.strip()[-200:]}")
    return done.stdout


# Что тронул коммит, не меняется никогда: история спрашивается один раз, дальше — только новые коммиты.
# Ответ целиком зависит только от вершин веток: пока они те же, git историю не обходит.
COMMITS_MEMORY = Path(parallel_tasks.CARDS_MEMORY).with_name("commits.json")


def commit_facts(project: str, commits: list, known: dict) -> dict:
    """sha → [ключ, id карточек…] коммита кода; пустой список — тронул одни данные или карточки не назвал.
    Ключ — время автора и заголовок: перенос очереди меняет sha, не их. known — уже известное."""
    new = [sha for sha in commits if sha not in known]
    known = {sha: known.get(sha, []) for sha in commits}
    if not new:
        return known
    text = git_lines(project, "log", "--no-walk=unsorted", "--ignore-missing", "--stdin", "--format=%x1e%H%x1f%at %s%x1f%B",
                     "--", ".", *(f":(exclude){p}" for p in DATA_PATHS), given="\n".join(new))
    for row in text.split("\x1e")[1:]:
        sha, key, body = row.split("\x1f", 2)
        if ids := dev_map_ids(body):
            known[sha] = [key, *ids]
    return known


def code_commits(project: str) -> tuple[dict, dict]:
    """(слитое, неслитое в ветках): id карточки → ключи её коммитов кода."""
    refs = git_lines(project, "for-each-ref", "--format=%(objectname) %(refname)", "refs/heads")
    tips = hashlib.sha256(f"{project}\n{refs}".encode()).hexdigest()
    path = Path(events.log_dir()) / COMMITS_MEMORY
    memory = read_state(path) or {}
    if memory.get("data_paths") != list(DATA_PATHS):
        memory = {}
    if memory.get("tips") != tips:
        merged = git_lines(project, "rev-list", "master").split()
        unmerged = git_lines(project, "rev-list", "--branches", "--not", "master").split()
        facts = commit_facts(project, merged + unmerged, memory.get("commits") or {})
        memory = {"data_paths": DATA_PATHS, "tips": tips, "merged": keys_by_card(facts, merged),
                  "unmerged": keys_by_card(facts, unmerged), "commits": facts}
        path.parent.mkdir(parents=True, exist_ok=True)
        write_state(path, memory, indent=None)
    return tuple({task: set(keys) for task, keys in memory[part].items()} for part in ("merged", "unmerged"))


def keys_by_card(facts: dict, commits: list) -> dict:
    found = {}
    for key, *ids in filter(None, map(facts.get, commits)):
        for task_id in ids:
            found.setdefault(task_id, []).append(key)
    return found


def merged_idle_cards(cards: list, busy: set) -> set:
    """id wip, чей код слит в master, а идущей работы не видно: ни помощника (busy), ни неслитого
    коммита в ветках, ни открытого пункта чек-листа. Слитость не значит «сделано» — часть могла
    остаться только в прозе, поэтому такая карточка не занимает места, но остаётся к взятию."""
    idle = {card.get("id") for _, card in cards if card.get("status") == "wip"
            and all(item.get("done") for item in card.get("checklist") or [])} - busy
    project = config.конфиг().get("PROJECT_DIR") or str(ROOT)
    if not idle or not (Path(project) / ".git").exists():
        return set()
    merged, unmerged = code_commits(project)
    return {i for i in idle & set(merged) if unmerged.get(i, set()) <= merged[i]}


def umbrella_cards(cards: list) -> set:
    """id зонтиков: у карточки есть открытые дети — карточки, чья spec лежит в .tasks/<её id>/.
    Работу ведут дети; зонтик места не занимает и в работу не предлагается.
    Правило семьи то же, что status-report.py:family_root (не своя мать, папка — id из карты)."""
    ids = {card.get("id") for _, card in cards}
    found = set()
    for _, card in cards:
        folder = SPEC_FOLDER.search(str(card.get("spec") or ""))
        if (folder and card.get("status") in ("plan", "wip") and folder.group(1) != card.get("id")
                and folder.group(1) in ids):
            found.add(folder.group(1))
    return found


def gather(now: float, data: dict, want_ready: bool = True) -> dict:
    tree, queue = read_map(), load_queue()
    cards = cards_of(tree)
    line = config.активная_линия()
    mine = [card for line_id, card in cards if not line or line_id == line]
    status = {card.get("id"): card.get("status") for card in mine}
    launches = count_launches(now, data, {card.get("id") for _, card in cards})
    approval = load_script("spec_approval", "spec_approval.py")
    partial = approval.уровень() == approval.ЧАСТИЧНЫЙ
    records = approval.записи() if partial else []
    # Один записи() на проход; судья журнал одобрений только читает (3.1).
    waiting = {i for i in status if partial and approval.отправлена(i, records)
               and not approval.одобрена(i, records)}
    launched = set(launches["tasks"])
    # В работе — то, что ведёт живой помощник: статус wip без помощника — брошенная карточка,
    # и счёт по статусам при 3 живых велел смене при ультра не брать новых.
    work = sorted(launched)
    # Начатые — wip активной линии: с помощником или брошенные недоделанными. Новое берут, только пока их мало.
    # Поданное, заявленное или закоммиченное сменой, поздняя фаза плана и зонтик (работу ведут
    # дети) — не свободная работа: их не предлагают. Ждущее ответа места не занимает.
    queued = queued_cards(cards) & set(status)
    claimed = (claimed_cards(now) | recent_commit_cards(now)) & {i for i, st in status.items() if st in ("plan", "wip")}
    blocked = {card.get("id") for _, card in cards if queue.card_blocker(card)}
    umbrellas = umbrella_cards(cards)
    later = queue.later_phase_cards({card.get("id"): card.get("status") for _, card in cards} | dict.fromkeys(queued, "test"))
    own = {i: st for i, st in status.items() if i not in umbrellas}
    started = sorted(i for i, st in own.items() if st == "wip" and i not in queued | claimed | blocked | later)
    idle_waiting = waiting - launched
    snap = {"in_work": work, "started": started, "launched": launches["tasks"], "phantoms": launches["phantoms"],
            "helpers": launches["helpers"], "blocked": sorted(blocked & set(status)),
            "no_label": sum(1 for i in work if i.startswith("без-метки:")),
            "waiting_count": sum(1 for i in idle_waiting if status.get(i) not in OPEN_STATUSES_OFF),
            "queued": sorted(queued), "claimed": sorted(claimed), "waiting_answer": queue.waiting_answer(mine),
            "take": [], "broken": [], "deps": 0, "spec_limit": False}
    if not want_ready:
        return snap
    snap["started"] = sorted(set(started) - merged_idle_cards(cards, launched))
    ready = queue.ready_ids(tree)
    snap["broken"], snap["deps"] = queue.broken_dependencies(tree)
    led = launched | claimed | {i for i, st in status.items() if st == "wip"}
    bound = busy_batches(cards, led) | queue.not_own_work([card for _, card in cards], led | queued)
    # Код харнеса у копии чинит строитель харнеса (alert-task.py for_builder): смене копии брать нечего.
    foreign = {card.get("id") for _, card in cards if card.get("исполнитель") == "строитель"}
    take = [i for i in ready if i not in umbrellas and i not in foreign
            and i not in work and i not in idle_waiting and i not in queued | claimed | later | bound]
    snap["spec_limit"] = partial and snap["waiting_count"] >= data["спек_ждут_владельца_максимум"]
    if snap["spec_limit"]:
        take = [i for i in take if not (status.get(i) == "plan" and approval.одобрена(i, records) is None)]
    snap["take"] = take
    return snap
