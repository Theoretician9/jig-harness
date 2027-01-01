# Часть scripts/merge-queue.py: предпроверка подачи.
# Исполняется в пространстве имён merge-queue.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции очереди в пробе видна каждой части.

# ───────────────────────────── предпроверка подачи ─────────────────────────────
# Отказы, которые очередь выносит часами (пачка, ворота), — за секунды до заявки: конфликт с master,
# который очередь не снимает сама, карта и пайплайн по трейлеру, тексты мутаций в коде ветки, следы установки
# в файлах для пакета, неотслеживаемые файлы основного дерева на месте новых файлов ветки. Судьи те же,
# что у ворот очереди (pre-commit-gate.sh --devmap-only, mutation-probe.sh --сверить-тексты,
# check-public-clean.py --файлы), а пайплайн — его трейлерная часть; проверки всего дерева — команды
# gates.sh по списку предпроверка_дерева, сверки реестра — по предпроверка_по_входам, если их входы задеты;
# быстрые проверки выбора очереди — quick_findings, долг кода — debt_findings, карточки ветки
# по всей истории — history_findings; «кто зовёт» по паспортам
# и файлам ветки — who_calls_findings. Дерево слияния — git merge-tree, файлы — blob'ами, без
# `git worktree`; судьи идут одновременно, каждый под пределом времени.
# Красное и на master ветку не держит, но называется строкой. Судья без вердикта (упал, снят, не уложился) —
# находка, а не «чисто».

MUTATION_TABLES = (("harness/config/invariants.yaml", "инварианты", "HARNESS_INVARIANTS"),
                   ("harness/config/probe-mutations.yaml", "пробы", "HARNESS_PROBE_MUTATIONS"))
PRESUBMIT_TAIL_LINES = 12
TREE_CHECKS_KEY = "предпроверка_дерева"
# Сверки, которые зовутся, только если их берут дешёвые правила выбора по файлам ветки.
INPUT_CHECKS_KEY = "предпроверка_по_входам"
# Собранные документы, которые дерево предпроверки строит заново перед этими сверками, как очередь после rebase.
REBUILT_KEY = "предпроверка_пересобрать"
WHO_CALLS, PASSPORTS = "scripts/check-who-calls.py", "harness/config/mechanisms.yaml"
CODE_SUFFIXES = (".sh", ".py")
# Данные самих проверок дерева (список исключений судьи) лежат здесь: их правка судится, как правка кода.
JUDGE_DATA = ("harness/config/", ".yaml")
EXPIRED_CODE = 124
TEXTS_DONE = "=== сверка текстов: мутаций "
NO_VERDICT = "проверка не исполнилась"


class Finding(NamedTuple):
    kind: str
    where: str
    todo: str

    def line(self) -> str:
        return f"предпроверка: {self.kind} · {self.where} — {self.todo}"


def say_not_judged(what: str) -> None:
    say(f"предпроверка: не судила · {what}")


def merge_preview(project: Path, master: str, tip: str) -> tuple[str, list[str]]:
    """Дерево слияния ветки с master и конфликтные файлы — без дерева и без индекса (git merge-tree)."""
    proc = git(project, "merge-tree", "--write-tree", "--name-only", "-z", "--no-messages", master, tip)
    if proc.returncode not in (0, 1):
        raise Stop(6, f"предпроверка: git merge-tree отказал: {proc.stderr.strip()}")
    tree, *files = [part for part in proc.stdout.split("\0") if part]
    return tree, files


def run_judge(ctx: Context, where: Path, argv: list, env: dict, given: str = "") -> subprocess.CompletedProcess:
    """Судья под пределом времени; истёк — снята вся его группа, код EXPIRED_CODE. Вывод — в файлы:
    трубу держал бы открытой потомок, ушедший из группы, и предел не действовал бы."""
    with tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        source.write(given.encode())
        source.seek(0)
        proc = subprocess.Popen(argv, cwd=where, env=env, stdin=source, stdout=out, stderr=err,
                                start_new_session=True)
        try:
            code, late = proc.wait(timeout=ctx.judge_seconds), ""
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            code, late = EXPIRED_CODE, f"\nне уложилась в {ctx.judge_seconds:g} с"
        texts = []
        for stream in (out, err):
            stream.seek(0)
            texts.append(stream.read().decode("utf-8", "replace"))
    return subprocess.CompletedProcess(argv, code, texts[0], texts[1] + late)


def judge_tail(proc: subprocess.CompletedProcess) -> str:
    return "\n".join((proc.stdout + proc.stderr).strip().splitlines()[-PRESUBMIT_TAIL_LINES:])


def has_verdict(proc: subprocess.CompletedProcess) -> bool:
    """Вердикт судьи — код 0 или 1; код 1 даёт и упавший python, его выдаёт traceback."""
    crashed = re.search(r"^Traceback \(most recent call last\)", proc.stderr, re.M)
    return proc.returncode == 0 or (proc.returncode == 1 and not crashed)


def is_red(proc: subprocess.CompletedProcess) -> bool:
    return proc.returncode != 0 and has_verdict(proc)


def no_verdict(name: str, proc: subprocess.CompletedProcess) -> Finding:
    return Finding(NO_VERDICT, name, f"вердикта нет, код {proc.returncode}:\n{judge_tail(proc)}")


def read_blobs(where: Path, ref: str, paths: list[str]) -> list[bytes | None]:
    """Файлы ref одним процессом git, в порядке paths; None — файла в ref нет."""
    proc = subprocess.run(["git", "-C", str(where), "cat-file", "--batch"], env=git_env(), capture_output=True,
                          input="".join(f"{ref}:{path}\n" for path in paths).encode())
    if proc.returncode:
        raise Stop(6, f"предпроверка: файлы {ref} не прочитаны: {proc.stderr.decode('utf-8', 'replace').strip()}")
    stream, found = io.BytesIO(proc.stdout), []
    for _ in paths:
        header = stream.readline()
        if header.endswith(b" missing\n"):
            found.append(None)
            continue
        _, kind, size = header.split()
        raw = stream.read(int(size))
        stream.read(1)
        found.append(raw if kind == b"blob" else None)
    return found


def export_blobs(ctx: Context, ref: str, paths, target: Path, package_sha: str | None = None) -> None:
    """Файлы ref (без дерева и индекса) — в каталог target под теми именами, какими их зовут данные.
    Предмет, живущий только в пакете, — из коммита package_sha, как у ворот очереди (package_view):
    незакоммиченное там не судится."""
    own, packaged = {}, {}
    for name in dict.fromkeys(paths):
        path = select_checks.tree_path(name)
        if path is not None:
            own[name] = path
        else:
            packaged[name] = name.removeprefix(select_checks.PACKAGE_ROOT)
    for where, at, names in ((ctx.project, ref, own), (ctx.package, package_sha, packaged)):
        if not (names and at):
            continue
        for name, raw in zip(names, read_blobs(where, at, list(names.values()))):
            if raw is not None:
                (target / name).parent.mkdir(parents=True, exist_ok=True)
                (target / name).write_bytes(raw)


def map_findings(ctx: Context, env: dict, folder: Path, map_raw: bytes, master_map: bytes | None) -> list[Finding]:
    """Карта дерева слияния — судьёй pre-commit (схема и долг хакатона), файлом из blob, без дерева.
    Карта master красна тем же судьёй — беда не ветки."""
    def judged(name: str, raw: bytes) -> subprocess.CompletedProcess:
        (folder / name).write_bytes(raw)
        return run_judge(ctx, ctx.project, ["bash", "scripts/pre-commit-gate.sh", "--devmap-only",
                                            str(folder / name)], env)

    proc = judged("branch-map.yaml", map_raw)
    if proc.returncode == 0:
        return []
    if not has_verdict(proc):
        return [no_verdict("судья карты", proc)]
    if master_map is not None and is_red(judged("master-map.yaml", master_map)):
        say_not_judged(f"{MAP}: красна и на master")
        return []
    return [Finding("карта", MAP, "карта ветки поверх master не проходит судью карты:\n" + judge_tail(proc))]


def card_index(node, found: dict | None = None) -> dict:
    """{id: карточка} любой вложенности карты."""
    found = {} if found is None else found
    if isinstance(node, dict):
        if "id" in node and "status" in node:
            found.setdefault(node["id"], node)
        for value in node.values():
            card_index(value, found)
    elif isinstance(node, list):
        for value in node:
            card_index(value, found)
    return found


def size_findings(ctx: Context, master: str, tip: str, tree: str, index: dict) -> list[Finding]:
    """Крупная карточка без spec: — той же меркой, что у ворот. Пересборки документов после rebase здесь
    ещё нет: целиком собранные документы цены не добавляют и там, а собранный частично она меняет на строки."""
    env = gate_env(ctx.project, master, tip)
    if pipeline_gate is None or ("HARNESS_PIPELINE_FORCE" in env and "HARNESS_PIPELINE_DOOR_CARDS" not in env):
        return []
    behind_door = env.get("HARNESS_PIPELINE_DOOR_CARDS", "").split()
    named = [task_id for task_id in env["HARNESS_PIPELINE_DEV_MAP"].split() if task_id not in behind_door]
    large = pipeline_gate.large_without_spec(ctx.project, master, tree, tip, index, named)
    if large is None:
        return [Finding(NO_VERDICT, "пайплайн", "git не отдал состав ветки: цену карточек считать не из чего")]
    return [Finding("пайплайн", task_id, f"работа крупная (цена {value}), а поля spec: в карточке нет: привязать "
                    "спеку или открыть честную дверь на коммите") for task_id, value in large.items()]


def pipeline_findings(ctx: Context, master: str, tip: str, tree: str, map_raw: bytes | None) -> list[Finding]:
    """Трейлер Dev-Map ветки против карты ветки поверх master — та часть суда гейта пайплайна
    (scripts/check-pipeline.py: tasks_to_judge, проверить_взятие), дающая больше всего отказов
    «пайплайн»: карточка есть в карте, она не в plan и не в беклоге, глубина не заготовка автомата, — и цена
    работы (size_findings). Бумаги тех же карточек
    судит history_findings, закрытие — ворота."""
    trailers = branch_trailers(ctx.project, tip, master)
    if not trailers:
        return []
    try:
        index = card_index(load_yaml(map_raw))
    except yaml.YAMLError:
        index = {}
    found = []
    for task_id in trailers.split():
        card = index.get(task_id)
        depth = (card or {}).get("глубина")
        if card is None:
            todo = "карточки нет в карте: завести её или поправить трейлер Dev-Map"
        elif card.get("status") in ("plan", "беклог"):
            todo = f"карточка в статусе {card.get('status')}: взять в wip/test с глубиной и spec:, затем подать"
        elif isinstance(depth, dict) and depth.get("кем") == "автомат":
            todo = "глубина — заготовка автомата: переподписать поле «кем» словом «смена»"
        else:
            continue
        found.append(Finding("пайплайн", task_id, todo))
    return found + size_findings(ctx, master, tip, tree, index)


def table_entries(raw: bytes | None, key: str) -> dict | None:
    """{ключ записи: запись} таблицы мутаций; None — таблица не разобрана."""
    try:
        data = (load_yaml(raw) or {}).get(key) if raw else None
    except yaml.YAMLError:
        return None
    if isinstance(data, list):
        return {str(item.get("id")): item for item in data if isinstance(item, dict)}
    return {str(name): item or {} for name, item in data.items()} if isinstance(data, dict) else {}


def entry_files(item: dict) -> list[str]:
    files = item.get("мутация_файл") or item.get("файл", item.get("механизм"))
    return [str(f) for f in (files if isinstance(files, list) else [files]) if f]


class TextTable(NamedTuple):
    """Выбранные записи одной таблицы мутаций: variable — переменная прибора с её путём."""
    variable: str
    key: str
    master: dict
    branch: dict


def texts_moved(project: Path, master: str, tree: str, path: str, item: dict) -> bool:
    """Тронула ли правка файла path текст хоть одной мутации записи: число вхождений меняют только строки
    диффа. Судят их сами выражения, каждое по нетронутой строке; неразобранное и удалённый файл — да, их
    назовёт прибор."""
    texts = item["мутация"] if isinstance(item["мутация"], list) else [item["мутация"]]
    lines = changed_lines(project, master, tree, path)
    if lines is None:
        return True
    # Первая же замена уводит строку к метке: встречные мутации (True → False и обратно) гасили бы друг друга.
    script = [arg for text in texts for arg in ("-e", str(text), "-e", "t hit")]
    done = subprocess.run(["sed", "--sandbox", *script, "-e", "b", "-e", ":hit", "-e", "s/^/+/"], input=lines,
                          capture_output=True, env={**os.environ, "LC_ALL": "C.UTF-8"})
    return done.returncode != 0 or done.stdout != lines


@functools.lru_cache(maxsize=512)
def changed_lines(project: Path, master: str, tree: str, path: str) -> bytes | None:
    """Снятые и добавленные строки файла, без знака диффа; None — файла в tree нет."""
    if rev(project, f"{tree}:{path}") is None:
        return None
    diff = git(project, "diff", "--no-ext-diff", "--no-renames", "--text", "-U0", master, tree, "--", path, binary=True)
    body = diff.stdout.partition(b"\n@@")[2].split(b"\n")
    return b"".join(line[1:] + b"\n" for line in body if line[:1] in (b"+", b"-"))


def touched_tables(project: Path, master: str, tree: str, changed: set[str],
                   conflicts: list[str]) -> tuple[list[TextTable], list[Finding]]:
    """Записи, чьи тексты ветка тронула в коде или которые сама поменяла: только их сверка — дело ветки, все
    сверяют ворота.
    Таблица с маркерами конфликта не читается; сломанная веткой — находка."""
    tables, found = [], []
    for path, key, variable in MUTATION_TABLES:
        if path in conflicts:
            say_not_judged(f"тексты мутаций {path}: конфликт в таблице снимает очередь, тексты сверят ворота")
            continue
        old_raw, new_raw = (blob(project, ref, path) for ref in (master, tree))
        new = table_entries(new_raw, key)
        if new is None and old_raw == new_raw:
            say_not_judged(f"тексты мутаций {path}: таблица не разобрана и на master")
            continue
        if new is None:
            found.append(Finding(NO_VERDICT, "тексты мутаций", f"{path} ветки не разобран: исправить YAML"))
            continue
        old = table_entries(old_raw, key) or {}
        picked = [name for name, item in new.items()
                  if item.get("мутация") and (old.get(name) != item or any(
                      texts_moved(project, master, tree, file, item)
                      for file in changed & set(map(select_checks.tree_path, entry_files(item)))))]
        tables.append(TextTable(variable, key, {n: old[n] for n in picked if n in old}, {n: new[n] for n in picked}))
    return tables, found


def text_failures(ctx: Context, ref: str, env: dict, sides: list[tuple[str, str, dict]], where: Path,
                  package_sha: str | None) -> tuple[set[str], subprocess.CompletedProcess | None]:
    """(строки «ПЛОХО» сверки текстов по записям одной стороны, прогон прибора без строки итога или None).
    sides — [(переменная прибора, ключ таблицы, записи)]. Прибор со своими lib/ и файлы механизмов —
    во временный каталог из ref: прибор судит пути относительно своей рабочей папки."""
    entries = [item for _, _, records in sides for item in records.values()]
    if not entries:
        return set(), None
    lib = git(ctx.project, "ls-tree", "-r", "-z", "--name-only", ref, "scripts/lib/").stdout.split("\0")
    where.mkdir()
    export_blobs(ctx, ref, ["scripts/mutation-probe.sh", *filter(None, lib),
                            *(f for item in entries for f in entry_files(item))], where, package_sha)
    # Корень пакета — сам на себя: прибор найдёт предмет в своей папке под именем из реестра, и строка
    # отказа у обеих сторон одна (иначе беда master не вычлась бы из бед ветки).
    variables = {"MECH_STARTER": select_checks.PACKAGE_ROOT.rstrip("/")}
    for variable, key, records in sides:
        target = where.with_name(f"{where.name}-{variable}.yaml")
        target.write_text(yaml.safe_dump({key: records if key == "пробы" else list(records.values())},
                                         allow_unicode=True), encoding="utf-8")
        variables[variable] = str(target)
    proc = run_judge(ctx, where, ["bash", "scripts/mutation-probe.sh", "--сверить-тексты"], {**env, **variables})
    bad = {line.strip()[len("ПЛОХО "):] for line in proc.stdout.splitlines() if line.strip().startswith("ПЛОХО ")}
    return bad, None if TEXTS_DONE in proc.stdout else proc


def text_advice(line: str, package_only: set[str], package_sha: str | None) -> str:
    if any(name in line for name in package_only):
        return (f"предмет живёт только в пакете, сверено с коммитом пакета {(package_sha or 'нет')[:10]}: "
                "уложить заплату до подачи, а без неё — поправить текст")
    return "текст мутации в probe-mutations.yaml (invariants.yaml) — под код ветки, ровно одно вхождение"


def text_findings(ctx: Context, master: str, tree: str, tables: list[TextTable], env: dict,
                  folder: Path) -> list[Finding]:
    # Один коммит пакета на обе стороны: коммит посреди сверки читался бы как беда ветки.
    package_sha = rev(ctx.package, "HEAD")
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        on_master = pool.submit(text_failures, ctx, master, env, [(t.variable, t.key, t.master) for t in tables],
                                folder / "texts-master", package_sha)
        on_branch = pool.submit(text_failures, ctx, tree, env, [(t.variable, t.key, t.branch) for t in tables],
                                folder / "texts-branch", package_sha)
        (known, master_broken), (bad, broken) = on_master.result(), on_branch.result()
    if broken:
        return [no_verdict("тексты мутаций", broken)]
    if master_broken:
        say_not_judged("тексты мутаций master: прибор там не дошёл до итога, из бед ветки ничего не вычтено")
    for line in sorted(bad & known):
        say_not_judged(f"текст мутации стоит и на master: {line}")
    package_only = {name for table in tables for item in table.branch.values() for name in entry_files(item)
                    if select_checks.tree_path(name) is None}
    return [Finding("мутации стоят", line, text_advice(line, package_only, package_sha))
            for line in sorted(bad - known)]


def checkout_copy(ctx: Context, tree: str, tip: str, conflicts: list[str], where: Path) -> None:
    """Дерево tree файлами в where — свой репозиторий на объектах проекта: проверки зовут git ls-files,
    а список деревьев проекта и его замки не тронуты. Реестр с маркерами конфликта — с вершины ветки."""
    objects = git_out(ctx.project, "rev-parse", "--path-format=absolute", "--git-path", "objects")
    git(ctx.project, "init", "-q", str(where))
    (where / ".git/objects/info/alternates").write_text(objects + "\n", encoding="utf-8")
    steps = [("read-tree", "--reset", "-u", tree), *([("checkout", tip, "--", *conflicts)] if conflicts else [])]
    for step in steps:
        proc = git(where, *step)
        if proc.returncode:
            raise Stop(6, f"предпроверка: дерево для проверок не собрано: {proc.stderr.strip()}")


def tree_check_list(project: Path, ref: str, key: str = TREE_CHECKS_KEY) -> list[str] | None:
    """Имена списка key в ref; ключа нет — пусто; None — ключ есть, а списка из него не вышло."""
    raw = blob(project, ref, TRAIN)
    try:
        data = (load_yaml(raw) or {}) if raw else {}
    except yaml.YAMLError:
        return None
    listed = data.get(key, []) if isinstance(data, dict) else None
    return [str(name) for name in listed] if isinstance(listed, list) else None


def declared_checks(where: Path) -> dict[str, str]:
    gates = where / select_checks.GATES
    return {check.name: check.text for check in
            select_checks.parse_checks(gates.read_text(encoding="utf-8") if gates.is_file() else "")}


def run_tree_checks(ctx: Context, where: Path, names: list[str], env: dict) -> dict[str, subprocess.CompletedProcess]:
    """{имя: прогон} проверок, объявленных в gates.sh самого дерева; все одновременно."""
    declared = declared_checks(where)
    names = [name for name in names if name in declared]
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(names) or 1) as pool:
        return dict(zip(names, pool.map(lambda name: run_judge(ctx, where, ["bash", "-c", declared[name]], env),
                                        names)))


def missing_findings(missing: list[str], branch_list: list[str] | None, key: str = TREE_CHECKS_KEY) -> list[Finding]:
    """Имени из списка key нет в gates.sh ветки. Снятое веткой и из списка — переименование или вывод проверки."""
    found = []
    for name in missing:
        if branch_list is not None and name not in branch_list:
            say_not_judged(f"{name}: ветка сняла проверку и в {select_checks.GATES}, и в {key}")
        else:
            found.append(Finding("проверка дерева", name, f"проверки нет в {select_checks.GATES}, "
                                 f"а {key} ({TRAIN}) её называет"))
    return found


def touches_code(path: str) -> bool:
    return path.endswith(CODE_SUFFIXES) or (path.startswith(JUDGE_DATA[0]) and path.endswith(JUDGE_DATA[1]))


def rebuild_for_checks(ctx: Context, where: Path, tree: str, docs: list[str]) -> None:
    """Собранные документы docs — заново генератором в дереве where: сверки по входам судят и их, а в дереве
    слияния документ отстаёт от данных обеих сторон, пока его не пересоберёт очередь. Сбой генератора
    скажет сама сверка."""
    generators = built_files(ctx.project, tree)
    for generator in dict.fromkeys(generators[doc] for doc in docs if doc in generators):
        run_generator(where, generator)


def tree_findings(ctx: Context, master: str, tip: str, tree: str, conflicts: list[str], env: dict,
                  folder: Path, changes: list[tuple[str, str]]) -> list[Finding]:
    """Дешёвые проверки всего дерева кода по дереву слияния: очередь находила их красными через час ворот.
    Проверки дерева — при правке кода или данных судей; сверки по входам — те, что берут дешёвые правила
    выбора (данные выбора — дерева слияния). Красная и на master — беда не ветки. Списки — из master:
    ветка не снимает с себя проверку."""
    lists = {key: tree_check_list(ctx.project, master, key) for key in (TREE_CHECKS_KEY, INPUT_CHECKS_KEY, REBUILT_KEY)}
    broken = [key for key, names in lists.items() if names is None]
    if broken:
        return [Finding(NO_VERDICT, "проверки дерева", f"{broken[0]} в {TRAIN} на master — не список имён")]
    changed = [path for _, path in changes]
    listed = lists[TREE_CHECKS_KEY] if any(touches_code(path) for path in changed) else []
    by_inputs = lists[INPUT_CHECKS_KEY]
    if not listed and not by_inputs:
        return []
    checkout_copy(ctx, tree, tip, conflicts, folder / "tree")
    declared = declared_checks(folder / "tree")
    picked = select_checks.picked_cheaply(folder / "tree", by_inputs, changed,
                                          {path for status, path in changes if status == "A"}) if by_inputs else []
    if picked:
        rebuild_for_checks(ctx, folder / "tree", tree, lists[REBUILT_KEY])
    runs = run_tree_checks(ctx, folder / "tree", listed + [name for name in picked if name not in listed], env)
    found = missing_findings([name for name in listed if name not in runs], tree_check_list(ctx.project, tree))
    found += missing_findings([name for name in by_inputs if name not in declared],
                              tree_check_list(ctx.project, tree, INPUT_CHECKS_KEY), INPUT_CHECKS_KEY)
    found += [no_verdict(name, proc) for name, proc in runs.items() if not has_verdict(proc)]
    red = {name: judge_tail(proc) for name, proc in runs.items() if is_red(proc)}
    if red:
        checkout_copy(ctx, master, master, [], folder / "master-tree")
        on_master = run_tree_checks(ctx, folder / "master-tree", list(red), env)
        for name in [name for name, proc in on_master.items() if is_red(proc)]:
            say_not_judged(f"{name}: красна и на master")
            del red[name]
    return found + [Finding("проверка дерева", name, "красна на ветке поверх master:\n" + tail)
                    for name, tail in red.items()]


def merged_passports(ctx: Context, master: str, tip: str) -> bytes | None:
    """Реестр механизмов, каким его сведёт очередь; None — записи спорят, и очередь его не снимет."""
    sides = [as_text(blob(ctx.project, ref, PASSPORTS))
             for ref in (git_out(ctx.project, "merge-base", master, tip), master, tip)]
    try:
        return record_merge.merge(PASSPORTS, *sides).encode("utf-8", "surrogateescape")
    except record_merge.Conflict:
        return None


def who_calls_findings(ctx: Context, master: str, tip: str, tree: str, conflicts: list[str], env: dict,
                       folder: Path, changes: list[tuple[str, str]]) -> list[Finding]:
    """Паспорта ветки без вызова — судьёй pre-commit (--коммит): полный суд в gates.sh идёт минуты.
    На master судятся мёртвые ветки: его беда и его сбой — не её вина."""
    if rev(ctx.project, f"{master}:{WHO_CALLS}") is None:
        return []
    merged = merged_passports(ctx, master, tip) if PASSPORTS in conflicts else None
    if PASSPORTS in conflicts and merged is None:
        say_not_judged(f"кто зовёт: записи {PASSPORTS} спорят с master, слияние решит очередь")
        return []
    base = folder / "passports-base.yaml"
    base.write_bytes(blob(ctx.project, master, PASSPORTS) or b"")

    def judged(where: Path, files: list[str]) -> tuple[subprocess.CompletedProcess, dict[str, str]]:
        proc = run_judge(ctx, where, ["python3", WHO_CALLS, "--коммит", str(base)], env, "\n".join(files))
        lines = [line.strip() for line in proc.stdout.splitlines() if line.startswith("  ✗ ")]
        return proc, {line.removeprefix("✗ ").partition(" — ")[0]: line for line in lines}

    checkout_copy(ctx, tree, tip, conflicts, folder / "who-calls")
    if merged is not None:
        (folder / "who-calls" / PASSPORTS).write_bytes(merged)
    proc, dead = judged(folder / "who-calls", [path for status, path in changes if status != "D"])
    if proc.returncode == 0:
        return []
    if not has_verdict(proc) or not dead:
        return [no_verdict("кто зовёт", proc)]
    checkout_copy(ctx, master, master, [], folder / "who-calls-master")
    on_master, known = judged(folder / "who-calls-master", list(dead))
    if not has_verdict(on_master):
        broken = no_verdict("кто зовёт на master", on_master)
        return [broken._replace(todo="\n".join([broken.todo, "на ветке красно, чья беда — не ясно:", *dead.values()]))]
    for line in known.values():
        say_not_judged(f"кто зовёт, красно и на master: {line}")
    return [Finding("кто зовёт", path, f"{line}: позвать (ворота, pre-commit, расписание) или снять паспорт")
            for path, line in dead.items() if path not in known]


def trace_findings(ctx: Context, tree: str, carried: list[str], env: dict, folder: Path) -> list[Finding]:
    """Следы установки в файлах для пакета — судьёй judge_traces. Master не вычитается: очередь его
    здесь тоже не вычитает."""
    where = folder / "carried"
    where.mkdir()
    # Рядом с файлами ветки — данные самого судьи: что сборка подменяет и чьи id карточек законны.
    export_blobs(ctx, tree, [*carried, "harness/config/public-build.yaml", "harness/dev-map.yaml"], where)
    proc = run_judge(ctx, where, trace_judge(ctx, where), env, "\n".join(carried))
    if proc.returncode == 0:
        return []
    if not has_verdict(proc):
        return [no_verdict("следы установки", proc)]
    return [Finding("следы установки", "файлы, что едут в пакет", "убрать имена карточек:\n" + judge_tail(proc))]


def untracked_findings(ctx: Context, tree: str, changes: list[tuple[str, str]]) -> list[Finding]:
    """Новые файлы ветки, которые уже лежат неотслеживаемыми в основном дереве: git merge поверх них не
    пишет, и отказ приходил после ворот. Журнал задачи очередь коммитит сама (commit_journals)."""
    fresh = [path for status, path in changes
             if status == "A" and not task_journal(path) and os.path.lexists(ctx.project / path)]
    if not fresh:
        return []
    listing = git(ctx.project, "--literal-pathspecs", "ls-files", "--others", "--exclude-standard", "-z", "--", *fresh)
    if listing.returncode:
        raise Stop(6, f"предпроверка: неотслеживаемые файлы не прочитаны: {listing.stderr.strip()}")
    lying = [path for path in fresh if path in listing.stdout.split("\0")]
    same = [(ctx.project / path).is_file() and (ctx.project / path).read_bytes() == raw
            for path, raw in zip(lying, read_blobs(ctx.project, tree, lying))]
    return [Finding("мешает слиянию", path, "лежит неотслеживаемым в основном дереве, с файлом ветки "
                    + ("одинаковы: убрать оттуда до подачи" if equal else "разные: сверить и убрать оттуда до подачи"))
            for path, equal in zip(lying, same)]


def preview_findings(ctx: Context, master: str, tip: str, tree: str, conflicts: list[str]) -> list[Finding]:
    """Судьи ветки по дереву слияния, без `git worktree`: файлы — blob'ами из дерева слияния во временный
    каталог. Реестр, конфликт которого снимает очередь, в дереве слияния с маркерами — карта берётся
    с вершины ветки, таблица мутаций не судится, следы ищутся в обеих сторонах. Собранный документ
    с маркерами очередь строит заново — следов в нём не ищут."""
    changes = branch_changes(ctx, master, tree)
    changed = {path for _, path in changes}
    carried = [path for path in carried_to_package(changes) if path not in conflicts or path in UNION_REGISTRIES]
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE")}
    map_raw = blob(ctx.project, tip if MAP in conflicts else tree, MAP)
    with tempfile.TemporaryDirectory(prefix="mq-presubmit-") as raw, \
            concurrent.futures.ThreadPoolExecutor(max_workers=9) as pool:
        folder = Path(raw)
        jobs = []
        if MAP in changed and MAP not in conflicts and map_raw is not None \
                and (ctx.project / "scripts/pre-commit-gate.sh").is_file():
            jobs.append(pool.submit(map_findings, ctx, env, folder, map_raw, blob(ctx.project, master, MAP)))
        jobs.append(pool.submit(tree_findings, ctx, master, tip, tree, conflicts, env, folder, changes))
        jobs.append(pool.submit(quick_findings, ctx, master, tip, tree, conflicts, env, folder, changes))
        jobs.append(pool.submit(debt_findings, ctx, master, tip, tree, conflicts, env, folder))
        jobs.append(pool.submit(history_findings, ctx, master, tip, tree, conflicts, env, folder))
        jobs.append(pool.submit(who_calls_findings, ctx, master, tip, tree, conflicts, env, folder, changes))
        if carried:
            jobs.append(pool.submit(trace_findings, ctx, tree, carried, env, folder))
        # Таблицы — до разбора карты: два разбора YAML в одном процессе идут по очереди, а прибор ждёт таблиц.
        tables, found = touched_tables(ctx.project, master, tree, changed, conflicts)
        found += untracked_findings(ctx, tree, changes)
        if any(table.branch for table in tables):
            jobs.append(pool.submit(text_findings, ctx, master, tree, tables, env, folder))
        jobs.append(pool.submit(pipeline_findings, ctx, master, tip, tree, map_raw))
        return [finding for job in jobs for finding in job.result()] + found


def mark_findings(ctx: Context, master: str, tip: str) -> list[Finding]:
    """Метки конфликта, внесённые коммитом ветки. Судится каждый коммит, а не вершина: rebase идёт по ним,
    и метки промежуточного роняют пересборку документа, хотя следующий их снял."""
    shown = git(ctx.project, "log", "-p", "-U0", "--no-color", "--no-ext-diff", "--no-renames", "--format=commit %H",
                "-G^(<<<<<<<|>>>>>>>)( |$)", f"{master}..{tip}")
    commit, path, places = "", "", {}
    for line in shown.stdout.split("\n"):
        if line.startswith("commit "):
            commit = line.split()[1][:10]
        elif line.startswith("+++ b/"):
            path = line.removeprefix("+++ b/").rstrip("\t")
        elif re.match(r"\+(<<<<<<<|>>>>>>>)( |$)", line):
            places[f"{commit} {path}"] = None
    return [Finding("метки конфликта", place, "снять метки в этом коммите ветки и подать снова") for place in places]


def presubmit_findings(ctx: Context, tip: str) -> tuple[list[Finding], list[str]]:
    """(находки, конфликтные файлы ветки). Конфликт, который очередь не снимает сама, судится первым:
    дерева слияния без него нет, и прочих судей звать не на чем."""
    master = rev(ctx.project, "master")
    if is_ancestor(ctx.project, tip, master):
        return [], []
    marked = mark_findings(ctx, master, tip)
    if marked:
        return marked, []
    tree, conflicts = merge_preview(ctx.project, master, tip)
    # Разбор мегабайтного реестра ради собранных документов — секунды: без конфликта он не нужен.
    removable = {*built_files(ctx.project, master), *UNION_REGISTRIES} if conflicts else set()
    # Файл, удалённый веткой, очередь не снимет: ни собрать его, ни объединить не из чего.
    own = [path for path in conflicts if path not in removable or rev(ctx.project, f"{tip}:{path}") is None]
    if own:
        return [Finding("конфликт с master", path, "rebase на master в своём дереве, снять конфликт, подать "
                        "снова") for path in own], own
    return preview_findings(ctx, master, tip, tree, conflicts), []


def presubmit(ctx: Context, branch: str, report: Report, skip_reason: str | None) -> None:
    """Предпроверка перед заявкой: находки — отказ QueueStop без заявки (конфликт — код 1, прочее — 3).
    Дверь skip_reason — для ошибок самой предпроверки: строка в журнал с причиной."""
    if skip_reason is not None:
        events.emit(SRC, "mq.предпроверка-обход", "skipped", journal=MQ_JOURNAL,
                    data={"ветка": branch, "причина_обхода": skip_reason})
        return
    if not ctx.presubmit:
        return
    say_last_refusal(ctx, branch)
    started = time.monotonic()
    found, conflicts = presubmit_findings(ctx, rev(ctx.project, f"refs/heads/{branch}"))
    report.fields["предпроверка_с"] = round(time.monotonic() - started, 1)
    if not found:
        return
    for finding in found:
        say(finding.line())
    raise QueueStop(1 if conflicts else 3, "заявка не поставлена: предпроверка подачи. Ошибается — "
                    "--без-предпроверки '<почему>'",
                    {"причина": "предпроверка", "без_ворот": True, "конфликт": conflicts,
                     "предпроверка": [{"класс": f.kind, "где": f.where, "что_делать": f.todo} for f in found]})
