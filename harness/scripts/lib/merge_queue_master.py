# Часть scripts/merge-queue.py: сдвиг master: сверка с пакетом, ff-слияние, карта, журналы задач.
# Исполняется в пространстве имён merge-queue.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции очереди в пробе видна каждой части.

def branch_changes(ctx: Context, base: str, tip: str) -> list[tuple[str, str]]:
    """[(статус, путь)] отличий вершины ветки от base — вершины цепочки под ней."""
    raw = git(ctx.project, "diff", "--name-status", "--no-renames", "-z", base, tip).stdout
    tokens = [t for t in raw.split("\0") if t]
    return list(zip(tokens[0::2], tokens[1::2]))


def contents_equal(compare, path: str, left: bytes | None, right: bytes | None) -> bool:
    if left is None or right is None:
        return left is right
    return compare.сравнимое(path, left) == compare.сравнимое(path, right)


def package_targets(ctx: Context, changes: list[tuple[str, str]]) -> list[tuple[str, str, Path]]:
    """[(статус, путь, цель)] изменений, у которых есть место в пакете и которые не живые."""
    skills = compare.скилы_наборов(ctx.package) if ctx.package.is_dir() else set()
    placed = ((status, path, compare.место_в_пакете(path)) for status, path in changes)
    return [(status, path, ctx.package / inside) for status, path, inside in placed
            if inside is not None and not compare.живой(path, skills)]


@timed("пакет")
def package_plan(ctx: Context, tip: str, changes: list[tuple[str, str]],
                 onto: str = "master") -> tuple[list, list]:
    """Сверка ДО слияния: (файлы ветки для пакета [(путь, цель)], удалённые в ветке).
    Правка рабочего файла пакета к onto (состоянию до слияния) обязана входить в правку вершины —
    иначе код 7.
    Файл, уже равный вершине, тоже несётся: его положили в пакет руками, и без коммита
    очереди он лежал бы там незакоммиченным."""
    write, deleted, diverged = [], [], []
    for status, path, target in package_targets(ctx, changes):
        if status == "D":
            deleted.append(path)
            continue
        current = target.read_bytes() if target.exists() else None
        wanted = blob(ctx.project, tip, path)
        versions = (blob(ctx.project, onto, path), current, wanted)
        extras = [] if contents_equal(compare, path, current, wanted) else \
            package_extras(path, *(compare.сравнимое(path, v or b"") for v in versions))
        if extras:
            diverged.append((path, target, current, wanted, extras))
        else:
            write.append((path, target))
    if diverged:
        raise Stop(7, diverged_report(diverged))
    return write, deleted


def not_carried(ctx: Context, changes: list[tuple[str, str]]) -> list[str]:
    """«путь: причина» файлов харнеса ветки, которые в пакет не едут. Молчание очереди о них
    читалось бы как «перенесено»: правка стандартов 11 дней не доходила до копий."""
    skills = compare.скилы_наборов(ctx.package) if ctx.package.is_dir() else set()
    reasons = ((path, compare.почему_не_едет(path, skills)) for _, path in changes)
    return [f"{path}: {reason}" for path, reason in reasons if reason]


def package_extras(path: str, master: bytes, package: bytes, tip: bytes) -> list[str]:
    """Что пакет изменил к master, а вершина нет; пусто — вершина включает пакет.
    Помощники вставляют блоки в общий пакет у одних якорей, и порядок вставок у пакета и у
    сведённой вершины разный: равенство байтов отказывало бы в законном слиянии."""
    texts = [v.decode("utf-8", "replace") for v in (master, package, tip)]
    if not path.endswith((".yaml", ".yml")):
        return line_extras(*(t.splitlines() for t in texts))
    # Комментарии YAML разбор теряет — их судят строками, записи — по значению.
    comments = [[l for l in t.splitlines() if l.lstrip().startswith("#")] for t in texts]
    return record_extras(*texts) + line_extras(*comments)


def line_extras(master: list, package: list, tip: list) -> list[str]:
    """Строки, добавленные (+) или удалённые (-) пакетом и не так же в вершине. Счёт без
    выравнивания diff: при другом порядке вставок diff сдвигает общие строки блоков."""
    before, ours, theirs = Counter(master), Counter(package), Counter(tip)
    extras = [f"+ {line}" for line in ((ours - before) - (theirs - before)).elements()]
    return extras + [f"- {line}" for line in ((before - ours) - (before - theirs)).elements()]


ABSENT = object()


def record_extras(master: str, package: str, tip: str) -> list[str]:
    try:
        theirs = registry_records(tip)
    except yaml.YAMLError:
        # Непарсящийся YAML вершины — дело ворот (они до ff красные): сверка до ворот иначе
        # отвечала бы кодом 7 вместо честного кода 3. Строками — чтобы правка пакета, которой
        # нет в вершине, всё равно не затёрлась.
        return line_extras(*(t.splitlines() for t in (master, package, tip)))
    try:
        before, ours = registry_records(master), registry_records(package)
    except yaml.YAMLError as exc:
        return [f"YAML не разобран: {str(exc).splitlines()[0]}"]
    extras = []
    for key in [k for k in ours if ours[k] != before.get(k, ABSENT)] + \
            [k for k in before if k not in ours]:
        value = ours.get(key, ABSENT)
        if theirs.get(key, ABSENT) != value:
            gone = " (удалена в пакете)" if value is ABSENT else ""
            extras.append(f"запись {' → '.join(key)}{gone}")
    return extras


# Двух больших реестров по три версии: у следующей ветки пачки две из трёх — те же тексты.
@functools.lru_cache(maxsize=6)
def registry_records(text: str) -> dict:
    """Записи по тексту реестра; словарь общий у всех спросивших — только читать."""
    return records(load_yaml(text))


def records(doc) -> dict:
    """Записи реестра: под ключом верхнего уровня — ключ словаря или элемент списка
    (элемент со словом «файл», как в mechanisms.yaml, — по нему)."""
    found: dict = {}
    for top, value in (doc.items() if isinstance(doc, dict) else [("", doc)]):
        if isinstance(value, dict):
            found.update({(str(top), str(k)): v for k, v in value.items()})
        elif isinstance(value, list):
            found.update({(str(top), record_id(v)): v for v in value})
        else:
            found[(str(top),)] = value
    return found


def record_id(item) -> str:
    if isinstance(item, dict) and "файл" in item:
        return str(item["файл"])
    return json.dumps(item, ensure_ascii=False, sort_keys=True, default=str)


def diverged_report(diverged: list) -> str:
    lines = ["в пакете есть правки, которых нет в вершине ветки, ничего не тронуто:"]
    for path, target, current, wanted, extras in diverged:
        lines.append(f"  {path} ↔ {target}")
        lines += [f"    {extra}" for extra in extras[:40]]
        old = (current or b"").decode("utf-8", "replace").splitlines()
        new = (wanted or b"").decode("utf-8", "replace").splitlines()
        lines += list(difflib.unified_diff(old, new, "пакет", "вершина", lineterm=""))[:40]
    return "\n".join(lines)


def merge_under_map_lock(ctx: Context, branch: str) -> subprocess.CompletedProcess:
    """git merge меняет карту основного дерева, значит он её писатель: мимо лока карты другой
    писатель, прочитавший её до слияния, клал поверх старый снимок (22.12, карточка исчезла).
    Чистоту карты под локом сверяет сам git: грязную он не тронет («would be overwritten»)."""
    map_lock = cards.map_lock(cards.lock_path(), ctx.map_lock_wait)
    try:
        with map_lock:
            return git(ctx.project, "merge", "--ff-only", branch)
    except cards.LockBusy:
        say(f"слияние отложено: лок карты занят дольше {ctx.map_lock_wait:g} с")
        raise


def holds_open(proc: Path, target: os.stat_result) -> bool:
    for fd in (proc / "fd").iterdir():
        with contextlib.suppress(FileNotFoundError):    # закрыт, пока смотрели
            if os.path.samestat(fd.stat(), target):
                return True
    return False


def foreign_process(proc: Path) -> bool:
    """Файлы процесса не прочитать. Чужой пользователь — сомнение; свой — кончается: /proc отдаёт
    файлы такого процесса root'у."""
    return proc.stat().st_uid != os.getuid()


def index_lock_holders(lock: Path) -> list[str]:
    """pid держателей замка индекса. Пока замок пуст, git держит его открытым; git чужого
    пользователя, чьи файлы не видны, — тоже держатель: обратного не доказать."""
    target, held = lock.stat(), []
    for proc in Path("/proc").glob("[0-9]*"):
        with contextlib.suppress(FileNotFoundError, ProcessLookupError):    # процесс кончился
            try:
                found = holds_open(proc, target)
            except PermissionError:
                found = (proc / "comm").read_text().startswith("git") and foreign_process(proc)
            if found:
                held.append(proc.name)
    return held


def lock_mark(st: os.stat_result) -> list[int]:
    """Чем один замок отличается от другого. Освободившийся inode ext4 отдаёт сразу: замок, взятый
    заново, выдают время и размер."""
    return [st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size]


def process_name(proc: Path) -> str:
    return (proc / "comm").read_text().strip()


def git_cwd(proc: Path) -> str:
    return os.readlink(proc / "cwd")


def index_owner_alive(ctx: Context, lock: Path) -> bool:
    """Жив ли git, взявший замок. Непустой он держит закрытым, пока идут хуки, и виден лишь рабочим
    каталогом: git встаёт в корень дерева. Чужой каталог не прочитать — хозяин жив: обратного не доказать."""
    if index_lock_holders(lock):
        return True
    root = str(ctx.project.resolve())
    for proc in Path("/proc").glob("[0-9]*"):
        with contextlib.suppress(FileNotFoundError, ProcessLookupError):    # процесс кончился
            if not process_name(proc).startswith("git"):
                continue
            try:
                if git_cwd(proc) == root:
                    return True
            except PermissionError:
                if foreign_process(proc):
                    return True
    return False


def drop_dead_index_lock(lock: Path) -> bool:
    """Брошенный убитым git замок (пуст, стар, без держателя) снят. Непустой не трогается: git уже
    писал в него индекс и держит его закрытым, пока идут хуки."""
    seen = lock.stat()
    age = time.time() - seen.st_mtime
    if seen.st_size or age < INDEX_LOCK_STALE_SECONDS or index_lock_holders(lock):
        return False
    if lock_mark(seen) != lock_mark(lock.stat()):
        return False
    lock.unlink()
    events.emit(SRC, "mq.замок-индекса-снят", "ok", journal=MQ_JOURNAL,
                data={"файл": str(lock), "возраст_с": round(age)})
    say(f"снят брошенный замок индекса {lock}: пуст, {age:.0f} с, держателя нет")
    return True


def index_lock_path(ctx: Context) -> Path:
    return ctx.project / git_out(ctx.project, "rev-parse", "--git-path", "index.lock")


def clear_dead_index_lock(ctx: Context) -> None:
    """До ворот: брошенный замок снят. Живой коммит за время ворот обычно кончается — его ждёт
    слияние, а не пачка."""
    lock = index_lock_path(ctx)
    with contextlib.suppress(FileNotFoundError):
        if not drop_dead_index_lock(lock):
            say(f"индекс основного дерева занят ({lock}): ворота идут, слияние подождёт")


def index_busy(ctx: Context, why: str, cure: str) -> IndexBusy:
    return IndexBusy(6, f"основное дерево занято: {index_lock_path(ctx)} {why}. Ветка цела, заявка лежит в "
                        f"{HELD}/: {cure} — и подать ветку той же командой")


def index_overdue(ctx: Context) -> IndexBusy:
    return index_busy(ctx, f"держится дольше {ctx.index_lock_wait:g} с", "дождаться конца коммита")


def wait_index_free(ctx: Context, deadline: float) -> None:
    """Индекс основного дерева свободен — или IndexBusy: после deadline, а у замка без хозяина сразу.
    Такой снимает человек: в непустом лежит чужой недоделанный коммит."""
    lock, orphan = index_lock_path(ctx), None
    while True:
        try:
            if drop_dead_index_lock(lock):
                return
            # Пустой без держателя через минуту снимет drop_dead_index_lock.
            seen = lock.stat()
            ownerless = lock_mark(seen) if seen.st_size and not index_owner_alive(ctx, lock) else None
        except FileNotFoundError:
            return
        # Второй взгляд: хозяин мог кончиться между обходом процессов и снятием своего замка.
        if ownerless and ownerless == orphan:
            raise index_busy(ctx, "остался от убитого: git убит посреди коммита", "снять файл руками")
        orphan = ownerless
        if time.monotonic() > deadline:
            raise index_overdue(ctx)
        beat(ctx)
        time.sleep(LOCK_RETRY_SECONDS)


INDEX_LOCK_KEY = "merge-queue:index-lock"


def index_lock_mark(ctx: Context) -> list[int] | None:
    try:
        return lock_mark(index_lock_path(ctx).stat())
    except FileNotFoundError:
        return None


def alarmed_lock_file(ctx: Context) -> Path:
    return ctx.queue_dir / "индекс-занят.json"


def alarmed_lock(ctx: Context) -> list[int] | None:
    """Замок, о котором тревога уже поднята: одна на случай, а не на каждую пачку."""
    try:
        return json.loads(alarmed_lock_file(ctx).read_text(encoding="utf-8"))["замок"]
    except (FileNotFoundError, ValueError, KeyError):
        return None


def alarm_index_lock(ctx: Context, text: str) -> None:
    mark = index_lock_mark(ctx)
    if mark and mark != alarmed_lock(ctx):
        write_alarm(ctx, INDEX_LOCK_KEY, "Очередь слияния: основное дерево занято, слияния стоят", text)
        write_json_atomic(alarmed_lock_file(ctx), {"замок": mark})


def watch_index_lock(ctx: Context) -> None:
    """Дежурный: замка, о котором тревога, больше нет — тревога гасится."""
    known = alarmed_lock(ctx)
    if not known or known == index_lock_mark(ctx) or not (ctx.project / "scripts" / "alert-task.py").is_file():
        return
    alarm_file(ctx, INDEX_LOCK_KEY).unlink(missing_ok=True)
    # None — зов за пределом ожидания доходит сам.
    if call_alert(ctx, [f"--resolve={INDEX_LOCK_KEY}"]) in (0, None):
        alarmed_lock_file(ctx).unlink(missing_ok=True)


@timed("слияние")
def fast_forward(ctx: Context, branch: str) -> bool:
    """True — слито; False — master ушёл (круг заново). Занятый index.lock — повторы.
    Лок карты к commit_dirty_map уже отпущен: он берёт тот же лок сам."""
    index_deadline = None
    for attempt in range(LOCK_RETRY_TIMES + 1):
        settle_index(ctx)
        proc = merge_under_map_lock(ctx, branch)
        text = proc.stdout + proc.stderr
        if proc.returncode == 0:
            return True
        if "would be overwritten" in text:
            blocking = [line.strip() for line in text.splitlines() if line.startswith("\t")]
            journals = [path for path in blocking if task_journal(path)]
            if not set(blocking) - set(journals) <= set(cards.MAP_FILES):
                raise Stop(4, "правки основного дерева мешают слиянию:\n" + text.strip(), blocking)
            # Занятый лок карты пробрасывается: пачка не виновата, run_pack повторит круг без ворот.
            refusal = commit_dirty_map(ctx, branch) or commit_journals(ctx, branch, journals)
            if refusal:
                raise Stop(4, refusal, blocking)
            return False                    # записи легли в master: rebase и круг заново
        if "index.lock" in text and attempt < LOCK_RETRY_TIMES:
            # Предел один на все повторы: иначе череда коммитов держала бы замок очереди часами.
            index_deadline = index_deadline or time.monotonic() + ctx.index_lock_wait
            wait_index_free(ctx, index_deadline)
            time.sleep(LOCK_RETRY_SECONDS)
            continue
        if "index.lock" in text:
            raise index_overdue(ctx)
        if "fast-forward" in text or "diverging" in text.lower():
            return False
        raise Stop(6, f"слияние не удалось: {text.strip()}")
    return False


# Писатель, пачкающий карту быстрее коммита, крутил бы пачку без конца: сверх предела сдвиги
# своими коммитами снова тратят обычные повторы.
OWN_SHIFTS_MAX = 20


def moved_only_by_queue(ctx: Context, base: str) -> bool:
    """master после base — только коммиты записей, сделанные этой очередью (и хоть один есть)."""
    moved = git_out(ctx.project, "rev-list", f"{base}..master").split()
    return bool(moved) and set(moved) <= ctx.own_commits


def writers_file(path: str) -> bool:
    """Файл записей писателей карты: его коммит судит свой гейт, а не ворота ветки."""
    return path in cards.MAP_FILES or path == WEED_DETAILS or task_journal(path)


def merge_chain(ctx: Context, chain: list) -> bool:
    """ff судимой цепочки. Записи писателей, которые очередь закоммитила перед самым слиянием,
    ложатся под цепочку без нового круга: сборка с воротами дольше, чем пауза между записями."""
    for _ in range(OWN_SHIFTS_MAX):
        expect_package(ctx, chain)
        if fast_forward(ctx, chain[-1].tip):
            return True
        beat(ctx)
        if not carry_over_records(ctx, chain):
            return False
    return False


def carry_over_records(ctx: Context, chain: list) -> bool:
    """Цепочка поверх master, ушедшего только коммитами записей этой очереди: к судимым деревьям
    добавлены эти записи и ничего больше. False — сдвиг иной, правки спорят или сведённая
    карта красная: цепочка не тронута, судит полный круг."""
    base, master = chain[0].before, rev(ctx.project, "master")
    shift = shift_paths(ctx.project, base, master)
    if not shift or not all(map(writers_file, shift)) or not moved_only_by_queue(ctx, base):
        return False
    moved = {base: master}
    for sha in git_out(ctx.project, "rev-list", "--reverse", f"{base}..{chain[-1].tip}").split():
        parent = rev(ctx.project, f"{sha}^")
        tree = git(ctx.project, "merge-tree", "--write-tree", f"--merge-base={parent}", moved[parent], sha)
        if tree.returncode:
            return False
        moved[sha] = recommit(ctx.project, sha, tree.stdout.strip(), moved[parent])
    if any(path == MAP for entry in chain for _, path in entry.changes):
        with tempfile.NamedTemporaryFile(prefix="mq-map-", suffix=".yaml") as merged:
            merged.write(blob(ctx.project, moved[chain[-1].tip], MAP) or b"")
            merged.flush()
            try:
                check_branch_map(ctx.project, merged.name)
            except Stop:
                return False
    for entry in chain:
        judged = rev(ctx.project, f"{entry.tip}^{{tree}}")
        entry.before, entry.tip = moved[entry.before], moved[entry.tip]
        entry.report.fields["дерево"] = tree_sha = rev(ctx.project, f"{entry.tip}^{{tree}}")
        if judged in ctx.judged_packages:
            ctx.judged_packages[tree_sha] = ctx.judged_packages[judged]
    say("записи писателей карты легли под цепочку: круг не повторяю")
    return True


def recommit(project: Path, sha: str, tree: str, parent: str) -> str:
    """Тот же коммит (автор, даты, текст) с другим деревом и родителем."""
    raw = git(project, "cat-file", "commit", sha, binary=True).stdout
    raw = re.sub(rb"\Atree \w+\nparent \w+\n", f"tree {tree}\nparent {parent}\n".encode(), raw)
    return subprocess.run(["git", "hash-object", "-t", "commit", "-w", "--stdin"], cwd=project,
                          env=git_env(), input=raw, capture_output=True, check=True).stdout.decode().strip()


def shift_paths(project: Path, judged_tip: str, tip: str) -> list[str] | None:
    """Чем сливаемое дерево отличается от уже судимого: сдвиг master, склейки, пересборка.
    Обе стороны — неизменные sha после build_chain: коммит, легший в master позже, сюда не
    попадёт, а ff его не пропустит. None — разность не прочитана, судят полные ворота."""
    proc = git(project, "diff", "--name-only", "--no-renames", "-z", judged_tip, tip)
    return [path for path in proc.stdout.split("\0") if path] if proc.returncode == 0 else None


def train_patterns(project: Path, ref: str, key: str) -> list[str]:
    """Шаблоны списка key из release-train.yaml в ref. Пусто — ключа нет, он не список или
    файл не разобран."""
    raw = blob(project, ref, TRAIN)
    try:
        listed = (yaml.safe_load(raw) or {}).get(key) if raw else None
    except (yaml.YAMLError, AttributeError):
        return []
    return [str(pattern) for pattern in listed] if isinstance(listed, list) else []


def rules_moved(project: Path, refs: tuple, shift: list) -> bool:
    """Сдвиг задел сами правила выбора (gates.sh, mechanisms.yaml, судью): судить его выбором по
    старому смыслу нельзя. Список — объединение из base и прошлой вершины: сдвиг, вынесший путь
    из списка и тут же поменявший правило, всё равно виден; ветка так может путь лишь добавить."""
    # Пустой список — правила выбора могли измениться: полный круг.
    groups = [train_patterns(project, ref, "выбор_входы") for ref in refs]
    if not all(groups):
        return True
    return any(fnmatch.fnmatchcase(path, pattern)
               for path in shift for group in groups for pattern in group)


def check_branch_map(where: Path, path: str = MAP) -> None:
    """Сверка одной карты (path) ветки, сведённой с master, — тем же валидатором, что pre-commit:
    склейка двух правок карты может дать дубль id, которого не было ни в одной."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE")}
    proc = subprocess.run(["bash", "scripts/pre-commit-gate.sh", "--devmap-only", path],
                          cwd=where, env=env, capture_output=True, text=True, errors="replace")
    if proc.returncode:
        say("\n".join((proc.stdout + proc.stderr).splitlines()[-40:]))
        raise Stop(3, "карта ветки после rebase на master красная")


@timed("карта")
def commit_dirty_map(ctx: Context, branch: str) -> str | None:
    """Грязная карта основного — отдельным коммитом, под общим локом писателей карты.
    None — карта чиста или закоммичена; строка — почему не коммитим; лок не дан за
    COMMIT_LOCK_WAIT_SEC — cards.LockBusy (не отказ: круг повторится).

    Писатели карты (строитель проверок, map-from-message и др.) пишут её под локом и
    не всегда коммитят; грязная карта держала очередь кодом 4 (16.11 трижды за час)."""
    dirty = cards.dirty_map_files(ctx.project)
    if not dirty:
        return None
    try:
        with cards.map_lock(cards.lock_path(), ctx.map_lock_wait):
            return commit_map_locked(ctx, branch, dirty)
    except cards.LockBusy:
        say(f"карта не закоммичена: лок карты занят дольше {ctx.map_lock_wait:g} с")
        raise


def commit_map_locked(ctx: Context, branch: str, files: list[str]) -> str | None:
    """Под локом карта на диске не меняется: проверенное и закоммиченное — одни байты.
    Личный индекс от HEAD плюс файлы карты: чужие staged-пути общего индекса не уходят."""
    # Прополка копией проекта, не очереди (HERE): копия в дереве помощника прополола бы чужую карту.
    # Без неё писатели оставляют summary длиннее потолка, и гейт «прополка карты» отказывает коммит.
    # Проект без weed-the-map.py (стенд проб, чужой проект с очередью) карту не полет: гейта прополки там нет.
    if (ctx.project / "scripts" / "weed-the-map.py").exists():
        weed = subprocess.run([sys.executable, str(ctx.project / "scripts" / "weed-the-map.py"), "--прополоть"],
                              cwd=ctx.project, capture_output=True, text=True)
        if weed.returncode:
            tail = (weed.stderr.strip().splitlines() or weed.stdout.strip().splitlines() or ["?"])[-1]
            return f"карта не прополота: {tail}"
        if WEED_DETAILS not in files and git_out(ctx.project, "status", "--porcelain", "--", WEED_DETAILS):
            files = [*files, WEED_DETAILS]
    for path in files:
        refusal = onto_head(ctx.project, path) if path in cards.MAP_FILES else None
        if refusal:
            return refusal
        try:
            cards.parse_map((ctx.project / path).read_text(encoding="utf-8"))
        except yaml.YAMLError as error:
            return StuckMap(f"{path} невалидна (yaml.safe_load), не коммичу: {error}")
    return commit_main_files(ctx, branch, files, "карта", (
        f"Карта: записи писателей карты — коммит очереди слияния перед {branch}\n\n"
        f"Писатели карты записали её под локом и не закоммитили; грязная карта\n"
        f"основного дерева мешала слиянию, очередь коммитит её под тем же локом.\n"))


def moved_to_archive(project: Path, written: str, head: str) -> dict[str, bytes]:
    """{id: блок в архиве} карточек HEAD, которых в карте писателя нет, а в архиве на диске они есть: их
    пропажу объясняет перенос, а не чтение старой ревизии."""
    gone = {card for card, *_ in cards.блоки(head)} - {card for card, *_ in cards.блоки(written)}
    path = cards.MAP_FILES[1]
    if not gone or not (project / path).exists():
        return {}
    text = (project / path).read_text(encoding="utf-8")
    moved = {card: block.encode() for card, block, *_ in cards.блоки(text) if card in gone}
    # Карточку, которую master вернул из архива в карту, держит и старый снимок архива: сочти её
    # перенесённой — пропадёт из обоих мест. Судит архив, пересчитанный поверх HEAD.
    archived = blob(project, "HEAD", path) or b""
    fresh = [card for card in moved if not card_spans(archived, [card])]
    revisions = git_out(project, "log", f"-{WRITER_BASE_DEPTH}", "--format=%H", "HEAD", "--", path).split()
    if fresh and card_spans(revision_batch(project, path, revisions), fresh):
        kept = card_spans(rebased_map(project, path, text).encode(), moved)
        moved = {card: block for card, block in moved.items() if card in kept}
    return moved


def card_spans(raw: bytes, ids) -> dict[str, tuple[int, int]]:
    """{id: (начало, конец)} блоков названных карточек. Поиском по байтам, а не cards.блоки: полный
    разбор карты — полсекунды, а ревизий до WRITER_BASE_DEPTH."""
    spans = {}
    for card in ids:
        mark = f" - id: {card}\n".encode()
        at = raw.find(mark)
        # Та же запись внутри строки чужого текста — не карточка.
        while at >= 0 and raw[raw.rfind(b"\n", 0, at) + 1:at].strip():
            at = raw.find(mark, at + 1)
        if at < 0:
            continue
        start = raw.rfind(b"\n", 0, at) + 1
        after = re.compile(rb"^[ \t]{0,%d}\S" % (at + 1 - start), re.M).search(raw, raw.index(b"\n", at) + 1)
        spans[card] = (start, after.start() if after else len(raw))
    return spans


def archive_gap(raw: bytes, moved: dict[str, bytes]) -> int:
    """Сколько строк отличает карточки moved этой ревизии от их блоков в архиве."""
    spans = card_spans(raw, moved)
    return sum(len(({*raw[slice(*spans.get(card, (0, 0)))].splitlines()} ^ {*block.splitlines()}) - {b""})
               for card, block in moved.items())


def without_cards(raw: bytes, ids) -> bytes:
    """Карта без блоков названных карточек."""
    kept, place = [], 0
    for start, end in sorted(card_spans(raw, ids).values()):
        kept.append(raw[place:start])
        place = end
    return b"".join([*kept, raw[place:]])


def revision_distances(project: Path, path: str, revisions: list[str], written: Path,
                       moved: dict[str, bytes]) -> list[float]:
    """Сколько строк отделяет каждую ревизию без карточек moved от файла written. Бесконечность —
    ревизия базой быть не может: файла в ней нет либо среди таких же есть ближе к архиву."""
    if moved:
        sides = stripped_revisions(project, path, revisions, written.parent, moved)
        diff, right = ["diff", "--no-index", "--numstat"], str(written)
    else:
        sides = [f"{sha}:{path}" for sha in revisions]
        diff, right = ["diff", "--numstat"], git_out(project, "hash-object", "-w", "--no-filters", str(written))
    distances = []
    for side in sides:
        proc = git(project, *diff, side, right) if side else None
        added, deleted, *_ = (proc.stdout.split() if proc else []) or ["0", "0"]
        # --no-index отвечает кодом 1 на саму разницу.
        distances.append(int(added) + int(deleted) if proc and proc.returncode in (0, 1) else float("inf"))
    return distances


def revision_batch(project: Path, path: str, revisions: list[str]) -> bytes:
    """Файл path во всех ревизиях одним вызовом: вывод `git cat-file --batch`."""
    names = "".join(f"{sha}:{path}\n" for sha in revisions).encode()
    return subprocess.run(["git", "cat-file", "--batch"], cwd=project, env=git_env(), input=names,
                          capture_output=True, check=True).stdout


def stripped_revisions(project: Path, path: str, revisions: list[str], folder: Path,
                       moved: dict[str, bytes]) -> list[str | None]:
    """Файлы ревизий без карточек moved; None — ревизия без файла или повтор. Из одинаковых остаётся та,
    чьи карточки moved ближе к архиву, при ничьей старшая: правка карточки в HEAD, которой писатель
    не видел, уйдёт в отказ, а не уступит архиву молча."""
    out = revision_batch(project, path, revisions)
    sides, kept, at = [], {}, 0
    for sha in revisions:
        head_end = out.index(b"\n", at)
        kind = out[at:head_end].split()
        at = head_end + 1
        if kind[-1] == b"missing":
            sides.append(None)
            continue
        raw = out[at:at + int(kind[-1])]
        at += int(kind[-1]) + 1
        text, gap = without_cards(raw, moved), archive_gap(raw, moved)
        newer, newer_gap = kept.get(text, (None, gap))
        if gap > newer_gap:
            sides.append(None)
            continue
        if newer is not None:
            sides[newer] = None
        kept[text] = (len(sides), gap)
        (folder / sha).write_bytes(text)
        sides.append(str(folder / sha))
    return sides


def writer_base(project: Path, path: str, written: Path, moved: dict[str, bytes]) -> str | None:
    """Коммит ревизии файла, от которой писатель читал: из последних ревизий HEAD — ближайшая
    к тексту писателя (файл written), не считая карточек moved. Ничья — старшая: спорная строка уйдёт
    в отказ, а не в молчаливый откат; из одинаковых без moved — ближайшая к архиву.
    None — писатель читал ревизию HEAD (или файла в HEAD нет): его разница — весь файл."""
    revisions = git_out(project, "log", f"-{WRITER_BASE_DEPTH}", "--format=%H", "HEAD", "--", path).split()
    if not revisions:
        return None
    distances = revision_distances(project, path, revisions, written, moved)
    nearest = max(range(len(revisions)), key=lambda i: (-distances[i], i))
    return revisions[nearest] if nearest else None


class MapDisputed(Exception):
    """Разница писателя поверх HEAD не ложится; текст — отказ для человека."""


class StuckMap(str):
    """Отказ коммита карты, который повторится, пока её не поправит писатель: спор или нечитаемый yaml."""


def onto_head(project: Path, path: str) -> str | None:
    """Файл карты на диске — разница писателя от ревизии, которую он читал, а не вся карта:
    старый снимок целиком откатил бы коммиты карты, легшие в master после чтения (2e72b0bac
    13.12 откатил c01add559). Трёхстороннее слияние кладёт поверх HEAD только разницу.
    Редактор правит карту без лока: сменил её до записи — слияние заново от новой.
    None — файл на диске пересчитан поверх HEAD; строка — отказ с карточками спора."""
    try:
        cards.update_map(project / path, lambda text: rebased_map(project, path, text))
    except MapDisputed as dispute:
        return StuckMap(dispute)
    except cards.MapChanged as changed:
        return f"карта не закоммичена: {changed}"
    return None


def rebased_map(project: Path, path: str, text: str) -> str:
    """Текст карты писателя, пересчитанный поверх HEAD; от HEAD и писан — он же."""
    with tempfile.TemporaryDirectory(prefix="mq-map-merge-") as tmp:
        ours, old, mine = (Path(tmp) / name for name in ("head", "base", "writer"))
        mine.write_text(text, encoding="utf-8")
        head = blob(project, "HEAD", path) or b""
        moved = moved_to_archive(project, text, head.decode("utf-8")) if path == MAP else {}
        base = writer_base(project, path, mine, moved)
        if base is None:
            return text
        read = blob(project, base, path) or b""
        # Карточка, которой писатель не читал, а архив уже держит, из HEAD вернулась бы в карту.
        unread = [card for card in moved if f" - id: {card}\n".encode() not in read]
        edited = [card for card in unread if archive_gap(head, {card: moved[card]})]
        if edited:
            raise MapDisputed(f"карта не закоммичена: в HEAD и в архиве разные карточки {', '.join(edited)}, "
                              f"писатель их не читал (база {base[:12]}) — откатила бы master")
        ours.write_bytes(without_cards(head, unread))
        old.write_bytes(read)
        merged = git(project, "merge-file", "-p", "-L", "HEAD", "-L", "база", "-L", "писатель",
                     str(ours), str(old), str(mine), binary=True)
    if merged.returncode < 0 or merged.returncode > 127:
        raise MapDisputed(f"{path}: слияние с HEAD не удалось (git merge-file, код {merged.returncode})")
    if merged.returncode:
        disputed = conflict_cards(merged.stdout.decode("utf-8", "replace"))
        raise MapDisputed(f"карта не закоммичена: {path} писателя спорит с HEAD в карточках "
                          f"{', '.join(disputed) or '?'} (база {base[:12]}) — откатила бы master")
    say(f"{path}: разница писателей от {base[:12]} кладётся поверх HEAD")
    return merged.stdout.decode("utf-8")


def conflict_cards(text: str) -> list[str]:
    """id карточек, в которых стоят метки конфликта: ближайший `id:` выше метки."""
    found, current = [], None
    for line in text.splitlines():
        hit = MAP_ID_LINE.match(line)
        if hit:
            current = hit.group(1)
        elif line.startswith("<<<<<<<") and current and current not in found:
            found.append(current)
    return found


def task_journal(path: str) -> bool:
    """`.tasks/<id>/журнал.md` — только дописывается и сливается union (.gitattributes)."""
    parts = path.split("/")
    return len(parts) == 3 and parts[0] == ".tasks" and parts[2] == "журнал.md"


def commit_journals(ctx: Context, branch: str, files: list[str]) -> str | None:
    """Журналы задач главного дерева, мешающие ff: их записи не теряются — union склеит их с
    записями ветки на rebase (01.12 23:27 такой журнал отказал пачку из 3 веток кодом 4)."""
    return commit_main_files(ctx, branch, files, "запись журналов задач", (
        f"Журналы задач: записи главного дерева — коммит очереди слияния перед {branch}\n\n"
        f"Незакоммиченный журнал задачи мешал слиянию; журнал только дописывается,\n"
        f"union склеит его с записями ветки.\n")) if files else None


def settle_index(ctx: Context) -> None:
    """Общий индекс держит прежний блоб закоммиченного очередью: без сброса ff-слияние отказало бы.
    Индекс занят чужим коммитом — путь остаётся в списке, сброс повторит слияние."""
    for path in sorted(ctx.unindexed):
        entry = f"100644,{rev(ctx.project, f'HEAD:{path}')},{path}"
        if git(ctx.project, "update-index", "--add", "--cacheinfo", entry).returncode == 0:
            ctx.unindexed.discard(path)


def commit_main_files(ctx: Context, branch: str, files: list[str], what: str, message: str) -> str | None:
    """Личный индекс от HEAD плюс файлы с диска: чужие staged-пути общего индекса не уходят."""
    base = rev(ctx.project, "HEAD")
    blobs = {path: git_out(ctx.project, "hash-object", "-w", "--", path) for path in files}
    with tempfile.TemporaryDirectory(prefix="mq-map-") as tmp:
        # Суд хакатона требует трейлер Dev-Map, а механический коммит записей писателей не
        # принадлежит одной карточке: законная дверь check-pipeline с причиной оставляет след в журнале.
        env = {**git_env(), "GIT_INDEX_FILE": os.path.join(tmp, "index"),
               "HARNESS_PIPELINE_FORCE": "1",
               "HARNESS_PIPELINE_WHY": f"очередь слияния: механический коммит {what} перед {branch}",
               # Лёгкий путь pre-commit (карта, архив, подробности, журналы задач): полный набор шёл
               # 8–10 мин, и писатели успевали снова запачкать карту до слияния. Хук берёт ключ, только
               # когда в индексе нет ничего, кроме этих файлов.
               "HARNESS_COMMIT_MAP_ONLY": "1"}
        subprocess.run(["git", "read-tree", base], cwd=ctx.project, env=env, check=True)
        for path, blob_sha in blobs.items():
            subprocess.run(["git", "update-index", "--add", "--cacheinfo",
                            f"100644,{blob_sha},{path}"], cwd=ctx.project, env=env, check=True)
        done = subprocess.run(["bash", str(COMMIT_WRAPPER), "--base", base, "-F", "-"],
                              cwd=ctx.project, env=env, input=message, capture_output=True,
                              text=True)
    if done.returncode:
        tail = (done.stderr.strip().splitlines() or ["?"])[-1]
        return f"{what} не закоммичена (обёртка, код {done.returncode}): {tail}"
    ctx.unindexed.update(blobs)
    settle_index(ctx)
    sha = rev(ctx.project, "HEAD")
    ctx.own_commits.add(sha)
    say(f"{what} закоммичена очередью: {sha}")
    return None


def write_atomic(target: Path, data: bytes, executable: bool) -> None:
    """Через временный файл и замену: читатель пакета не увидит половину файла."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=target.parent, prefix=".mq-")
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
    os.chmod(temp, 0o755 if executable else 0o644)
    os.replace(temp, target)


def package_message(ctx: Context, branch: str, before: str, tip: str) -> str:
    """Сообщение ветки: заголовок вершины, ниже — прочие коммиты ветки и метка очереди."""
    subjects = git(ctx.project, "log", "--reverse", "--format=%s", f"{before}..{tip}").stdout.splitlines()
    others = [f"- {s}" for s in subjects[:-1]]
    body = (["Коммиты ветки:", *others, ""] if others else []) + [f"Очередь слияния: {branch} {tip[:12]}"]
    return "\n".join([subjects[-1] if subjects else branch, "", *body]) + "\n"
