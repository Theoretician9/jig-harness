# Часть scripts/merge-queue.py: git, замок очереди, деревья помощников и их уборка.
# Исполняется в пространстве имён merge-queue.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции очереди в пробе видна каждой части.

def git_env() -> dict:
    """Среда без унаследованных GIT_*: вызов из хука иначе судил бы чужой индекс."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE")}
    env["LC_ALL"] = "C"
    return env


def git(where: Path, *args: str, binary: bool = False,
        extra_env: dict | None = None) -> subprocess.CompletedProcess:
    """quotepath=off — путь уходит в вывод подачи и в журнал UTF-8, а не восьмеричными escape."""
    env = {**git_env(), **(extra_env or {})}
    extra = {} if binary else {"text": True, "encoding": "utf-8", "errors": "surrogateescape"}
    return subprocess.run(["git", "-c", "core.quotepath=off", "-C", str(where), *args],
                          capture_output=True, env=env, **extra)


def git_out(where: Path, *args: str) -> str:
    return git(where, *args).stdout.strip()


def rev(where: Path, ref: str) -> str | None:
    proc = git(where, "rev-parse", "--verify", "-q", ref)
    return proc.stdout.strip() if proc.returncode == 0 else None


def blob(where: Path, ref: str, path: str) -> bytes | None:
    proc = git(where, "cat-file", "blob", f"{ref}:{path}", binary=True)
    return proc.stdout if proc.returncode == 0 else None


def load_yaml(raw: bytes | None):
    """Разбор YAML C-загрузчиком: карта и реестры — мегабайты, чистый разбор тянет десятки секунд."""
    return yaml.load(raw, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader)) if raw else None


# ───────────────────────────── замок очереди ─────────────────────────────

def take_lock(ctx: Context):
    """Замок на весь прогон; (файл замка, секунд ожидания). Не взят за предел — код 8."""
    try:
        return queue_lock.take(ctx.log_dir, ctx.wait_seconds)
    except queue_lock.Busy as busy:
        refusal = Stop(8, f"замок очереди занят дольше {ctx.wait_seconds / 60:g} мин")
        refusal.waited = busy.waited
        raise refusal


# ───────────────────────────── деревья ─────────────────────────────

def list_trees(ctx: Context) -> list[dict]:
    """Деревья из `worktree list --porcelain`: {path, head, branch, locked}."""
    trees: list[dict] = []
    for block in git_out(ctx.project, "worktree", "list", "--porcelain").split("\n\n"):
        tree: dict = {"path": None, "head": None, "branch": None, "locked": False}
        for line in block.splitlines():
            key, _, value = line.partition(" ")
            if key == "worktree":
                tree["path"] = Path(value)
            elif key == "HEAD":
                tree["head"] = value
            elif key == "branch":
                tree["branch"] = value.removeprefix("refs/heads/")
            elif key == "locked":
                tree["locked"] = True
        if tree["path"]:
            trees.append(tree)
    return trees


def find_tree(ctx: Context, target: str) -> dict:
    """Дерево помощника по имени ветки или по пути. Ветка есть, а дерева нет — дерево с путём
    None: его убрала уборка или сам помощник, коммиты лежат в ветке. Нет и ветки — код 2."""
    # Имя ветки не начинается с точки, а «.» — своё дерево подающего: цель разбирает подача,
    # у слиятеля cwd другой.
    here = Path(target).resolve() if "/" in target or target.startswith(".") else None
    for tree in list_trees(ctx):
        if tree["path"] == ctx.project or tree["branch"] in (None, "master"):
            continue
        if tree["branch"] == target or (here and tree["path"].resolve() == here):
            return tree
    if here is None and target != "master" and rev(ctx.project, f"refs/heads/{target}"):
        return {"path": None, "branch": target, "locked": False}
    raise Stop(2, f"нет ветки или дерева помощника: {target}")


def require_main_on_master(ctx: Context) -> None:
    head = git_out(ctx.project, "symbolic-ref", "--short", "-q", "HEAD")
    if head != "master":
        raise Stop(2, f"основное дерево не на master (на «{head or 'detached'}»)")


def require_clean(tree: dict) -> None:
    if tree["path"] is None:  # дерева нет: незакоммиченному негде лежать
        return
    # git_out кода возврата не смотрит: у пропавшего каталога пустой stdout сошёл бы за «чисто».
    if not tree["path"].is_dir():
        raise Stop(5, f"дерева {tree['path'].name} нет на месте")
    dirty = git_out(tree["path"], "status", "--porcelain")
    if dirty:
        raise Stop(5, f"в дереве {tree['path'].name} есть незакоммиченное:\n{dirty}")


def merged_branches(ctx: Context) -> set[str]:
    return set(git_out(ctx.project, "branch", "--merged", "master",
                       "--format=%(refname:short)").splitlines())


def helper_worked(ctx: Context, tree: dict) -> bool:
    """Дерево можно убирать: помощник коммитил (в журнале ссылок ветки больше одной
    записи) либо ветка создана и индекс дерева не трогали дольше WORKTREE_IDLE_H.
    Условие «И»: помощник, недавно тронувший индекс, работает. Нет журнала ссылок —
    время создания неизвестно, дерево остаётся."""
    created = git_out(ctx.project, "reflog", "show", "--date=unix", "--format=%gd",
                      f"refs/heads/{tree['branch']}").split()
    if len(created) > 1:
        return True
    index = git_out(tree["path"], "rev-parse", "--path-format=absolute", "--git-path", "index")
    if not created or not index or not Path(index).is_file():
        return False
    limit = time.time() - ctx.idle_seconds
    return int(created[0].rsplit("@{", 1)[1].rstrip("}")) < limit and Path(index).stat().st_mtime < limit


def queued_trees(ctx: Context) -> set[Path]:
    """Деревья из поля «дерево» висящих заявок очереди тяжёлых прогонов, и ожидающих, и
    взятых в заход. Читается без замка записи: файл пишется целиком и атомарно."""
    try:
        state = json.loads((ctx.log_dir / "очередь-мутаций" / "очередь.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    return {Path(request["дерево"]).resolve() for request in state.get("заявки", []) if request.get("дерево")}


def remove_tree(ctx: Context, tree: dict, force: bool = False) -> str | None:
    """Снять дерево и слитую ветку; текст отказа или None. --force — только для своих mq-*."""
    args = ["worktree", "remove", *(["--force"] if force else []), str(tree["path"])]
    proc = git(ctx.project, *args)
    if proc.returncode:
        return proc.stderr.strip()
    if tree["branch"] and not force:
        proc = git(ctx.project, "branch", "-d", tree["branch"])
        return proc.stderr.strip() if proc.returncode else None
    return None


def clean_helper_tree(ctx: Context, tree: dict) -> str | None:
    """Слитое чистое дерево без замка — снять. Возврат: причина, почему оставлено, или None."""
    if tree["locked"]:
        return f"{tree['path'].name}: {CC_LOCK_NOTE}"
    if git_out(tree["path"], "status", "--porcelain"):
        return f"{tree['path'].name}: {DIRTY_NOTE}"
    if tree["path"].resolve() in queued_trees(ctx):
        return f"{tree['path'].name}: {QUEUED_NOTE}"
    failure = remove_tree(ctx, tree)
    return f"{tree['path'].name}: {failure}" if failure else None


def tree_mark(tree: dict) -> list | None:
    """Вершина и mtime индекса — без единого вызова git; None — индекс не прочитан."""
    try:
        gitdir = (tree["path"] / ".git").read_text(encoding="utf-8").strip().removeprefix("gitdir: ")
        return [tree["head"], (tree["path"] / gitdir / "index").stat().st_mtime_ns]
    except OSError:
        return None


class DirtyMemory:
    """Слитые деревья, где уборка уже видела незакоммиченное: их сотни, и `git status` в каждом
    перед каждой пачкой держал замок очереди минутами. Ошибка памяти безопасна: дерево лишь
    остаётся лежать, снимает его только свежий `git status`."""

    def __init__(self, ctx: Context):
        self.path = ctx.log_dir / "mq-sweep-dirty.json"
        try:
            known = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            known = {}
        self.old = known if isinstance(known, dict) else {}
        self.kept: dict = {}

    def knows(self, tree: dict) -> bool:
        name = tree["path"].name
        seen = self.old.get(name)
        if not seen or seen["метка"] != tree_mark(tree) or time.time() - seen["с"] > SWEEP_DIRTY_HOURS * HOUR_SECONDS:
            return False
        self.kept[name] = seen
        return True

    def remember(self, tree: dict) -> None:
        # После status: он сам мог обновить индекс.
        mark = tree_mark(tree)
        if mark:
            self.kept[tree["path"].name] = {"метка": mark, "с": time.time()}

    def save(self) -> None:
        if self.kept != self.old:
            write_json_atomic(self.path, self.kept)


def sweep_before_pack(ctx: Context) -> None:
    """Уборка перед пачкой: с памятью о грязных и пределом взглядов. Полная — `--убрать`."""
    memory = DirtyMemory(ctx)
    cleanup(ctx, queued_branches(ctx), memory, SWEEP_LOOKS)
    memory.save()


def cleanup(ctx: Context, skip_branches: frozenset | set = frozenset(),
            memory: DirtyMemory | None = None, looks: float = float("inf")) -> dict:
    """Уборка: слитые agent-* без замка, оборванные mq-* старше часа; неслитое не трогается.
    Ветки заявок очереди пропускаются: слитая ветка, ждущая своей очереди, иначе пришла бы
    без дерева. memory и looks сокращают только осмотр слитых деревьев помощников."""
    merged = merged_branches(ctx)
    removed, left, unmerged = [], [], []
    for tree in list_trees(ctx):
        name = tree["path"].name
        if tree["path"].parent != ctx.mq_dir or tree["branch"] in skip_branches:
            continue
        if name.startswith("mq-"):
            if not tree["path"].exists():
                continue
            if time.time() - tree["path"].stat().st_mtime > STALE_TEMP_SECONDS:
                remove_tree(ctx, tree, force=True)
                removed.append(name)
        elif name.startswith("agent-") and tree["branch"]:
            if tree["branch"] not in merged:
                unmerged.append(tree["branch"])
            elif memory and not tree["locked"] and (memory.knows(tree) or looks <= 0):
                continue
            elif not helper_worked(ctx, tree):
                left.append(f"{name}: {IDLE_NOTE}")
            else:
                looks -= not tree["locked"]
                reason = clean_helper_tree(ctx, tree)
                if memory and reason and reason.endswith(DIRTY_NOTE):
                    memory.remember(tree)
                (left if reason else removed).append(reason or name)
    return {"убрано": removed, "оставлено": left, "неслитых": unmerged}
