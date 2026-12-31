# Часть scripts/status-report.py: исполняется в его пространстве имён.
# Запуски из журнала вызовов: свежесть, живость, потерянные, задача запуска.


class Cut(NamedTuple):
    """Что считать свежим: since — окно по запуску; mark — метка прошлого статуса (судит конец)."""
    since: datetime
    mark: datetime | None


def lost_threshold(conf: dict) -> timedelta:
    """Порог потери из STATUS_LOST_HOURS; пусто, мусор (nan, inf, 1e20) и неположительное — 2 часа."""
    raw = str(conf.get("STATUS_LOST_HOURS") or "").strip()
    try:
        return timedelta(hours=float(raw)) if float(raw) > 0 else timedelta(hours=DEFAULT_LOST_HOURS)
    except (ValueError, OverflowError):
        return timedelta(hours=DEFAULT_LOST_HOURS)


def last_alive(rows: list) -> dict:
    """Вызов → самая поздняя запись его жизни: свои записи, записи с ним в родителях и всех потомков."""
    parents, seen = {}, []
    for row in rows:
        data = row.get("data")
        if not isinstance(data, dict) or not data.get("вызов"):
            continue
        if row.get("event") == "agent.launch":
            parents[data["вызов"]] = data.get("родитель") or ""
        seen.append((data["вызов"], data.get("родитель") or "", parse_time(row.get("ts"))))
    alive = {}
    for call, parent, moment in seen:
        # Предки идут по цепочке launch; счётчик защищает от петли в битом журнале.
        chain, hops = [call, parent], 0
        step = call
        while step in parents and hops < len(parents):
            step = parents[step]
            chain.append(step)
            hops += 1
        for name in filter(None, chain):
            alive[name] = max(alive.get(name, moment), moment)
    return alive


def real_end(finishes: list, resumes: list) -> datetime | None:
    """Первый конец после последнего возобновления (не возобновляли — первый конец вообще):
    повторный finish без resume — не новый конец. Нет такого конца — запуск идёт."""
    reopened = max(resumes, default=datetime.min.replace(tzinfo=timezone.utc))
    return min((f for f in finishes if f >= reopened), default=None)


def is_fresh(launch: Launch, cut: Cut) -> bool:
    """Идущий свеж всегда (живость окном не судится); законченный — если конец позже метки или начала окна."""
    return not launch.done or launch.finished_at > (cut.mark or cut.since)


def parse_launches(rows, session: str, cut: Cut, lost_after: timedelta) -> dict:
    """Вызов → запуск: удачные запуски нужной сессии. Окно к разбору не применяется: родитель вне окна
    нужен детям для наследования задачи. Возобновление действует, пока оно моложе порога потери или после
    него была работа: хук пишет его до выполнения SendMessage, и соседний хук мог поручение отменить."""
    launches, finishes, resumes = {}, {}, {}
    worked = last_alive([r for r in rows if r.get("event") != "agent.resume"])
    now = datetime.now(timezone.utc)
    for row in rows:
        data = row.get("data")
        if not isinstance(data, dict) or not data.get("вызов"):
            continue
        moment = parse_time(row.get("ts"))
        if row.get("event") == "agent.finish":
            finishes.setdefault(data["вызов"], []).append(moment)
        elif row.get("event") == "agent.resume":
            resumes.setdefault(data["вызов"], []).append(moment)
        elif (row.get("event") == "agent.launch" and row.get("outcome") == "ok"
              and (not session or row.get("session") == session)):
            launches[data["вызов"]] = Launch(row, data)
    for call, launch in launches.items():
        effective = [r for r in resumes.get(call, [])
                     if now - r <= lost_after or worked.get(call, r) > r]
        launch.finished_at = real_end(finishes.get(call, []), effective)
        launch.fresh = is_fresh(launch, cut)
    return launches


def project_folders(project: str) -> set:
    """Каталоги транскриптов проекта: то же кодирование пути, что у сторожей (stall-in-log.py project_transcripts)."""
    base = Path(os.environ.get("CLAUDE_PROJECTS_DIR") or Path.home() / ".claude" / "projects")
    return {base / project.replace("/", "-"), base / re.sub(r"[^a-zA-Z0-9]", "-", project)}


def helper_transcripts(project: str, launches: list) -> dict:
    """Вызов → транскрипт помощника (jsonl рядом с meta, чей toolUseId — этот вызов)."""
    if not project or not launches:
        return {}
    wanted = {n.call for n in launches}
    found = {}
    for folder in project_folders(project):
        for session in {n.session for n in launches if n.session}:
            for meta in (folder / session / "subagents").glob("agent-*.meta.json"):
                try:
                    call = json.loads(meta.read_text(encoding="utf-8")).get("toolUseId")
                except (OSError, ValueError, AttributeError):
                    continue
                if call in wanted:
                    found[call] = meta.with_name(meta.name.replace(".meta.json", ".jsonl"))
    return found


def transcript_heard(project: str, silent: list) -> dict:
    """Вызов → последняя запись транскрипта помощника (mtime jsonl рядом с meta по toolUseId).
    Долгий прогон помощника молчит в журнале вызовов часами, а транскрипт пишется, пока он жив."""
    heard = {}
    for call, body in helper_transcripts(project, silent).items():
        try:
            heard[call] = datetime.fromtimestamp(body.stat().st_mtime, timezone.utc)
        except OSError:
            continue
    return heard


def orchestrator_alive(project: str, sessions: set, lost_after: timedelta) -> bool:
    """Оркестратор сам сливает, выпускает и зовёт помощников — в журнале вызовов его нет; признак жизни —
    транскрипт его сессии моложе порога потери."""
    if not project:
        return False
    folders = project_folders(project)
    now = datetime.now(timezone.utc)
    for folder in folders:
        for session in sessions:
            try:
                heard = datetime.fromtimestamp((folder / f"{session}.jsonl").stat().st_mtime, timezone.utc)
            except OSError:
                continue
            if now - heard <= lost_after:
                return True
    return False


def split_lost(launches: dict, rows: list, cut: Cut, lost_after: timedelta, project: str) -> tuple:
    """(потерянные для показа, их вызовы): без конца и без жизни дольше порога — ни в журнале, ни в
    транскрипте. С меткой потерянный показывается, если запущен в окне или жил после метки."""
    alive = last_alive(rows)
    now = datetime.now(timezone.utc)
    silent = [n for c, n in launches.items() if not n.done and now - alive.get(c, n.ts) > lost_after]
    for call, moment in transcript_heard(project, silent).items():
        alive[call] = max(alive.get(call, moment), moment)
    gone = {c for c, n in launches.items() if not n.done and now - alive.get(c, n.ts) > lost_after}
    shown = [launches[c] for c in gone
             if launches[c].ts >= cut.since or (cut.mark is not None and alive.get(c, launches[c].ts) > cut.mark)]
    return sorted(shown, key=lambda n: (n.ts, n.call)), gone


def descends_from(launch: Launch, ancestor: str, launches: dict) -> bool:
    """Запуск — потомок вызова ancestor по цепочке родителей; счётчик защищает от петли."""
    step, hops = launch.parent, 0
    while step and hops <= len(launches):
        if step == ancestor:
            return True
        step = launches[step].parent if step in launches else ""
        hops += 1
    return False


def continued_by_other(lost: Launch, launches: dict) -> bool:
    """После оборванного задачу взял другой: позже запущен запуск той же задачи, не его потомок.
    Свой ребёнок оборванного работу не продолжает: он часть той же брошенной работы."""
    return bool(lost.key) and any(m.key == lost.key and m.ts > lost.ts and not descends_from(m, lost.call, launches)
                                  for m in launches.values())


def task_key(launch: Launch, launches: dict) -> str:
    """Метка «Часть:» ближайшего предка (или своя); без меток — самый верхний запуск цепочки с русским
    описанием; иначе пусто. Счётчик шагов защищает от петли в битом журнале."""
    chain = [launch]
    while len(chain) <= len(launches) and chain[-1].parent in launches:
        chain.append(launches[chain[-1].parent])
    marked = next((n.task for n in chain if n.task), "")
    return marked or next((f"{SYNTHETIC_PREFIX}{n.call}" for n in reversed(chain) if russian_only(n.desc)), "")


def assign_keys(launches: dict) -> None:
    for launch in launches.values():
        launch.key = task_key(launch, launches)


def container_keys(launches: dict) -> dict:
    """Вызов → ключи задач его детей, если сам он без метки, а дети с меткой: он только ведёт эти задачи."""
    keys = {}
    for child in launches.values():
        parent = launches.get(child.parent)
        if child.task and parent is not None and not parent.task:
            keys.setdefault(parent.call, set()).add(child.key)
    return keys


def group_by_task(launches: dict, containers: dict) -> tuple:
    """(задачи: ключ → запуски по времени, запуски без задачи). Потерянные тоже тут — название берётся
    со всех; контейнеры не тут — их присоединяет attach_containers."""
    tasks, loose = {}, []
    for launch in sorted(launches.values(), key=lambda n: n.ts):
        if launch.call in containers:
            continue
        (tasks.setdefault(launch.key, []) if launch.key else loose).append(launch)
    return tasks, loose


def attach_containers(tasks: dict, launches: dict, containers: dict) -> None:
    """Идущий контейнер «ведёт» задачи своих детей; законченный в отчёт не входит."""
    for call, keys in containers.items():
        if not launches[call].done:
            for key in keys:
                tasks[key].append(launches[call])
                tasks[key].sort(key=lambda n: n.ts)
