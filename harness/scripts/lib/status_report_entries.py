# Часть scripts/status-report.py: исполняется в его пространстве имён.
# Строки задач: коммиты и этапы из git и бумаг задачи.


def git_output(project: str, *args: str) -> str:
    """Вывод git в корне проекта; нет git, репозитория или корня — пусто."""
    if not project:   # `git -C ""` молча берёт текущий каталог — чужой репозиторий
        return ""
    try:
        done = subprocess.run(["git", "-C", project, *args], capture_output=True, text=True,
                              timeout=GIT_TIMEOUT)
    except FileNotFoundError:
        return ""
    return done.stdout if done.returncode == 0 else ""


def dev_map_grep(task_id: str) -> str:
    return "--grep=^Dev-Map: " + task_id.replace(".", r"\.") + "$"


def task_commits(project: str, task_id: str) -> str:
    """Темы и файлы коммитов со строкой «Dev-Map: <id>» целиком — по ней же видно «test_»."""
    return git_output(project, "log", "-E", dev_map_grep(task_id), "--name-only", "--format=%s")


def task_finished(launch: Launch, cards: dict, project: str, umbrellas_done: set) -> bool:
    """Задача оборванного запуска уже сделана: карточка в test/done/принято, она зонтик семьи, показанной
    сданной, или после запуска есть её коммит."""
    if not launch.key or launch.key.startswith(SYNTHETIC_PREFIX):
        return False
    # Сданный ребёнок закрывает работу зонтика, но не брата: у брата своя карточка и своя тревога.
    if launch.key in umbrellas_done:
        return True
    if (cards.get(launch.key) or {}).get("status") in FINISHED_CARD_STATUSES:
        return True
    return bool(git_output(project, "log", "-E", dev_map_grep(launch.key),
                           f"--since={launch.ts.isoformat()}", "--format=%H").strip())


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def done_stages(task: Task, project: str) -> str:
    """Сделанные этапы по порядку: бумаги задачи, коммит и законченные запуски с ролями «код», «проверка».
    У задачи «дело:…» карточки нет — ни бумаг, ни коммитов."""
    card = bool(project) and not task.key.startswith(SYNTHETIC_PREFIX)
    folder = Path(project) / ".tasks" / task.key if card else None
    commits = task_commits(project, task.key) if card else ""
    journal = read_text(folder / "журнал.md") if folder else ""
    finished_roles = {m.role for m in task.members if m.done}
    stages = {
        "тест": "test_" in journal or "test_" in commits,
        "код": bool(commits) or "код" in finished_roles,
        "проверка": "проверка" in finished_roles or bool(folder and (folder / "harness-code-review.md").is_file()),
        "мутации": bool(folder and (folder / "мутации.log").is_file()),
        "коммит": bool(commits),
    }
    return " ".join(f"{name} ✔" for name, ok in stages.items() if ok)


def commit_note(commits: list) -> list:
    # Тема коммита бывает в сотни знаков; примечания не режутся Section, потому режем тут.
    note = COMMITS_NOTE.format(count=len(commits), subject=commits[0].subject) if commits else ""
    return [clip(note, LINE_MAX - NOTE_INDENT)] if note else []


def who_notes(verb: str, members: list, labels: dict) -> list:
    return [f"{verb}: {who_line(members, labels)}"] if members else []


def done_entry(task: Task, titles: dict, labels: dict, project: str, commits: list) -> Entry:
    stages = done_stages(task, project)
    notes = who_notes("делали", task.window, labels) + ([f"этапы: {stages}"] if stages else [])
    return Entry(task.key, titles[task.key], notes + commit_note(commits))


def doing_entry(task: Task, titles: dict, labels: dict, commits: list, orchestrating: bool = False) -> Entry:
    """«делают» — только идущие; кто уже закончил, — строкой «делали»; идущих нет — «сейчас никто не работает»."""
    notes = who_notes("делали", [m for m in task.window if m.done], labels)
    if task.running:
        notes += [f"делают: {who_line(task.running, labels)}", f"этап: {STAGE_OF_ROLE[task.running[-1].role]}"]
    else:
        notes.append(ORCHESTRATOR_NOTE if orchestrating else NOBODY_NOTE)
    return Entry(task.key, titles[task.key], notes + commit_note(commits))
