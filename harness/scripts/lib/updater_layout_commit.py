# Часть scripts/update.py: коммит укладки и отката.
# Исполняется в пространстве имён update.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена update.<имя> в пробе видна каждой части.

# left — положено укладкой мимо описи (настройки, скилы), но дверь хука копии этого не признаёт.
LayoutCommit = namedtuple("LayoutCommit", "ok paths edited failure left", defaults=((),))
# Замок обёртки ждёт до 300 с, остальное — хуки копии.
LAYOUT_COMMIT_TIMEOUT_SEC = 900
# Чужой index.lock (git status сессии копии, её коммит) ждём, но не снимаем; срок общий на заготовки
# и коммит. Вышел — отказ назван владельцу, а пути догонит коммит следующей укладки.
INDEX_LOCK_WAIT_SEC, INDEX_LOCK_PAUSE_SEC = 300, 1
_GIT_PLACE_KEYS = ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE")
ROLLBACK_COMMIT_KEY = "HARNESS_LAYOUT_ROLLBACK"
LAYOUT_COMMIT_KEY = "HARNESS_LAYOUT_COMMIT"


def _layout_project() -> tuple:
    """Проект копии и его опись — тот же паспорт, что читает раскладчик."""
    project = Path(конф_модуль.конфиг().get("PROJECT_DIR") or КОРЕНЬ)
    return project, project / layout_manifest.MANIFEST_NAME


def _dirty_paths(project: Path, env: dict) -> tuple:
    """(путь → код статуса, отказ git словами); все грязные разом: список описи — сотни путей.
    Отказ git status — не «коммитить нечего»: dubious ownership и битый индекс иначе молчат.
    Имя не в UTF-8 git отдаёт сырыми байтами: replace, с путём описи оно и так не совпадёт."""
    done = subprocess.run(["git", "-c", "core.quotepath=false", "status", "--porcelain=v1", "-z",
                           "--untracked-files=all", "--no-renames"], cwd=str(project), env=env,
                          capture_output=True, text=True, errors="replace", timeout=120)
    if done.returncode != 0:
        return {}, f"git status: {done.stderr.strip()}"
    return {entry[3:]: entry[:2] for entry in done.stdout.split("\0") if entry}, ""


def _removed_earlier(archive: Path) -> dict:
    """Путь → blob, который снял прошлый прогон этого проекта, если снятие — последнее действие
    по пути (откат вернул — не снят). Ищется в каталоге архивов по форме имён двери: коммит
    прогона с отказом хука оставил снятие ` D`, а журнал следующего прогона его не несёт."""
    named = re.match(layout_journal.ARCHIVE_NAME % ".+", Path(archive).name)
    if not named:
        return {}
    last = {}
    for _, journal, _ in layout_journal._journals(str(Path(archive).parent), named.group(1)):
        for action in (journal.actions if journal else []):
            if action.done:
                last[action.path] = action.was if action.kind == "снят" else None
    return {path: blob for path, blob in last.items() if blob}


def _head_blobs(project: Path, paths: list, env: dict) -> dict:
    if not paths:
        return {}
    listed = subprocess.run(["git", "-c", "core.quotepath=false", "ls-tree", "-z", "HEAD", "--", *paths],
                            cwd=str(project), env=env, capture_output=True, text=True,
                            errors="replace", timeout=120)
    entries = (entry.split("\t", 1) for entry in listed.stdout.split("\0") if "\t" in entry)
    return {path: meta.split()[2] for meta, path in entries}


def _returned_as_committed(project: Path, actions: list, dirty: dict, env: dict) -> set:
    """Свои файлы копии, которые вернул откат, если до укладки в истории лежало ровно это: укладка
    закоммитила поверх них файл выпуска. Незакоммиченная до обновления правка остаётся правкой."""
    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=str(project), env=env, capture_output=True, text=True,
                              errors="replace", timeout=120).stdout.strip()
    real, found = os.path.realpath(str(project)), set()
    for action in actions:
        if (action.kind == "возвращён" and action.done and action.path in dirty
                and layout_manifest.project_blob(str(project), real, action.path) == action.now):
            last = git("rev-list", "-1", "HEAD", "--", action.path)
            if last and git("rev-parse", "--verify", "-q", f"{last}^:{action.path}") == action.now:
                found.add(action.path)
    return found


def _layout_commit_paths(project: Path, parsed, archive: Path, dirty: dict, env: dict) -> tuple:
    """Что коммитить: тела описи с blob описи и снятые журналом; остальное описи — правлено копией."""
    real = os.path.realpath(str(project))
    chosen = {p for p, (blob, _) in parsed.body.items()
              if p in dirty and layout_manifest.project_blob(str(project), real, p) == blob}
    journal, _ = layout_journal.read_journal(archive)
    for action in (journal.actions if journal else []):
        if (action.kind == "снят" and action.done and action.path in dirty
                and layout_manifest.project_blob(str(project), real, action.path) is None):
            chosen.add(action.path)
    chosen |= _returned_as_committed(project, journal.actions if journal else [], dirty, env)
    # Снятое прошлым прогоном — только если в HEAD лежит ровно снятый blob: удаление своего
    # файла копии под тем же путём — её правка, не укладка.
    earlier = {p: blob for p, blob in _removed_earlier(archive).items()
               if p in dirty and layout_manifest.project_blob(str(project), real, p) is None}
    head = _head_blobs(project, sorted(earlier), env)
    chosen |= {p for p, blob in earlier.items() if head.get(p) == blob}
    # Собранное после раскладки в описи не стоит, и вне коммита оставалось грязным после каждого
    # обновления, а ворота по снимку не находили файла. Правленное копией сборке не равно и остаётся ей.
    chosen |= {p for p, blob in layout_manifest.built_files(project, set(dirty)).items()
               if blob == (layout_manifest.project_blob(str(project), real, p) or "")}
    edited = sorted(p for p in {**parsed.body, **parsed.kept} if p in dirty and p not in chosen)
    return sorted(chosen), edited


def _laid_beside_manifest(path: str) -> bool:
    """Живая настройка или собранный скил: укладка их пишет, а в описи их нет. Записи установки
    (живая проверка, карантин) ведут свои механизмы, у карантина свой коммит."""
    return (path.startswith(("harness/config/", "harness/skills/")) and not path.endswith(".layout-tmp")
            and layout_manifest.forbidden_tier(path) == 1
            and path not in ("harness/config/live-check-state.yaml", "harness/config/gates-quarantine.yaml"))


def _laid_steps(archive: Path, paths: list) -> dict:
    """Путь → {(было, стало)}, записанные укладками этого проекта; «-» — файла не было."""
    named = re.match(layout_journal.ARCHIVE_NAME % ".+", Path(archive).name)
    journals = [layout_journal.read_journal(archive)[0]]
    if named:
        journals += [journal for _, journal, _ in
                     layout_journal._journals(str(Path(archive).parent), named.group(1))]
    steps = {path: set() for path in paths}
    for action in (action for journal in journals if journal for action in journal.actions):
        if action.done and action.path in steps and action.kind in ("перекрыт", "положен-новый"):
            steps[action.path].add((action.was, action.now))
    return steps


def _setting_step_is_layout(project: Path, path: str, was: str, now: str, env: dict) -> bool:
    """Журнал пишет разницу «до → после» и ловит правку, сделанную копией во время укладки. Сама
    укладка либо кладёт версию выпуска, либо дописывает ключи выпуска: шаг повторяется и сверяется
    целиком. Выпуски — новые первыми: догоняемый шаг сделал прежний."""
    import live_settings
    source = пакет() / path
    releases = list(dict.fromkeys(blob for blob, _ in live_settings.versions(source)))
    if now in releases:
        return True

    def text(folder: Path, blob: str) -> str:
        shown = subprocess.run(["git", "cat-file", "blob", blob], cwd=str(folder), env=env,
                               capture_output=True, timeout=120)
        return shown.stdout.decode("utf-8", errors="replace")
    file = project / path
    before = text(project, was)
    after = (file.read_text(encoding="utf-8", errors="replace")
             if layout_manifest.git_blob(str(file)) == now else text(project, now))
    return any(live_settings.appended_from(before, after, text(source.parent, blob)) for blob in releases)


def _settings_and_skills(project: Path, archive: Path, dirty: dict, env: dict) -> tuple:
    """Грязные настройки и скилы → (положенное укладкой, правленное копией).

    Своё укладки — версия выпуска либо путь от HEAD до диска из одних её шагов: правка копии, бывшая до укладки, этот
    путь рвёт, а оставленное прошлой укладкой догоняется."""
    real = os.path.realpath(str(project))
    paths = sorted(path for path in dirty if _laid_beside_manifest(path))
    head, steps, laid = _head_blobs(project, paths, env), _laid_steps(archive, paths), []
    for path in paths:
        disk = layout_manifest.project_blob(str(project), real, path)
        reached = [head.get(path, "-")]
        for blob in reached:
            reached += [now for was, now in sorted(steps[path]) if was == blob and now not in reached and (
                path.startswith("harness/skills/") or _setting_step_is_layout(project, path, was, now, env))]
        # Равное выпуску — его и есть, чья бы укладка его ни положила: архивы старых укладок уборка снимает.
        if disk is not None and (disk in reached or layout_journal.released_setting(пакет(), project, path, disk)):
            laid.append(path)
    return laid, [path for path in paths if path not in laid]


def _door_accepts(project: Path, archive: Path, path: str) -> bool:
    """Признаёт ли хук этот путь укладкой: один непризнанный гонит полными гейтами весь коммит, а они
    дольше LAYOUT_COMMIT_TIMEOUT_SEC."""
    blob = layout_manifest.git_blob(str(project / path))
    return (layout_journal.released_setting(пакет(), project, path, blob)
            or not layout_journal.layout_commit_refusal(str(archive), {}, [("M", blob, path)]))


def _run_layout_commit(project: Path, paths: list, dirty: dict, message: str, env: dict):
    """Коммит только дверью копии; неотслеженные — через intent-to-add (без него `commit -- путь`
    их не знает), при отказе заготовки снимаются: пустой blob в индексе краснит ворота по снимку
    на каждом коммите копии (письмо sample-35 05.12)."""
    new = [p for p in paths if dirty[p] == "??"]
    deadline = time.monotonic() + INDEX_LOCK_WAIT_SEC
    if new:
        # Молчаливый отказ add -N выходил ложным «pathspec … did not match» (снимок sample-35 09.12).
        added = _past_index_lock(deadline, lambda: subprocess.run(
            ["git", "add", "-N", "--", *new], cwd=str(project), env=env,
            capture_output=True, text=True, errors="replace", timeout=120))
        if added.returncode != 0:
            return subprocess.CompletedProcess(added.args, added.returncode, "",
                                               f"git add -N: {added.stderr.strip()}")
    done = _past_index_lock(deadline, lambda: _commit_through_door(project, paths, message, env))
    if new and done.returncode not in (0, 3):
        # Свой срок: замок, из-за которого отказал коммит, отказал бы и снятию.
        dropped = _past_index_lock(time.monotonic() + INDEX_LOCK_WAIT_SEC, lambda: subprocess.run(
            ["git", "rm", "--cached", "-q", "--", *new], cwd=str(project), env=env,
            capture_output=True, text=True, errors="replace", timeout=120))
        if dropped.returncode != 0:
            done.stderr = f"{done.stderr or done.stdout}\nв индексе остались пустые заготовки: {', '.join(new)}"
    return done


def _past_index_lock(deadline: float, step):
    """Итог шага git; отказ из-за чужого index.lock повторяется до срока, прочий отдаётся сразу."""
    while True:
        done = step()
        if done.returncode == 0 or "index.lock" not in (done.stderr or "") or time.monotonic() >= deadline:
            return done
        time.sleep(INDEX_LOCK_PAUSE_SEC)


def _fallback_identity(project: Path, env: dict) -> dict:
    """Имя коммита харнеса, если у копии своего нет. Установщик user.name/email не ставит, и
    git commit отказывал кодом 128 до хуков: укладка оставалась вне HEAD, дверь секретов резала
    tg_send.sh (типовая копия поезда 17.12, канал sample-35 16.12). Своё имя копии не перекрывается."""
    known = subprocess.run(["git", "var", "GIT_COMMITTER_IDENT"], cwd=str(project), env=env,
                           capture_output=True, text=True, errors="replace", timeout=60)
    if known.returncode == 0:
        return {}
    return {"GIT_AUTHOR_NAME": "harness", "GIT_AUTHOR_EMAIL": "harness@local",
            "GIT_COMMITTER_NAME": "harness", "GIT_COMMITTER_EMAIL": "harness@local"}


def _commit_through_door(project: Path, paths: list, message: str, env: dict, base: str = ""):
    # Без путей коммитится индекс из env, собранный от base: обёртка откажет, если HEAD ушёл.
    what = ["--", *paths] if paths else ["--base", base]
    # Укладка — не работа задачи: у рабочей копии wip всегда больше одной, и без двери гейт
    # пайплайна отказывает каждой укладке (письмо sample-35 04.12). Дверь — только этому коммиту.
    env = {**env, **_fallback_identity(project, env), "HARNESS_PIPELINE_FORCE": "1",
           "HARNESS_PIPELINE_WHY": message}
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".txt", delete=False) as handle:
        handle.write(message + "\n")
    try:
        # Своя группа: по пределу снимаются обёртка, git и хуки разом, иначе git дожидается
        # хука, держит index.lock и кладёт коммит уже после слов «не удался».
        proc = subprocess.Popen(["bash", str(project / "scripts" / "git-commit-locked.sh"),
                                 "-F", handle.name, *what], cwd=str(project), env=env,
                                # хук копии печатает что угодно, его байты — не повод для исключения
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace",
                                start_new_session=True)
        try:
            out, err = proc.communicate(timeout=LAYOUT_COMMIT_TIMEOUT_SEC)
        except subprocess.TimeoutExpired:
            _stop_group(proc)
            return subprocess.CompletedProcess(proc.args, 124, "", f"предел {LAYOUT_COMMIT_TIMEOUT_SEC} с "
                                               f"истёк — обёртка, git и хуки сняты, коммита нет")
        return subprocess.CompletedProcess(proc.args, proc.returncode, out, err)
    finally:
        os.unlink(handle.name)


def _stop_group(proc) -> None:
    """TERM первым: git на нём снимает свой index.lock; KILL — тому, кто TERM не слышит."""
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGTERM)
    try:
        proc.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()


def commit_layout(project, manifest, archive, message, rollback=False, only=None) -> LayoutCommit:
    """Коммит укладки: пути описи с blob описи и снятые журналом этого прогона.
    Отказ — в failure, не исключением: исключение в _разложить_и_проверить = откат,
    а отказ коммита откатывать нельзя. Сама опись не коммитится: она в .git/info/exclude.
    Коммит отката называет хуку свой архив: откат возвращает прежнее, гейты чистоты его
    не блокируют, если журнал архива покрывает весь коммит (pre-commit-gate.sh). Коммит
    укладки называет свой: пути из описи и журнала хук судит одними секретами — полный
    набор на сотнях путей шёл дольше LAYOUT_COMMIT_TIMEOUT_SEC."""
    project = Path(project)
    env = _git_env()
    env[ROLLBACK_COMMIT_KEY if rollback else LAYOUT_COMMIT_KEY] = str(archive)
    try:
        parsed = layout_manifest.parse_bytes(Path(manifest).read_bytes())
    except OSError as trouble:
        return LayoutCommit(False, [], [], f"опись не прочитана: {trouble}")
    if isinstance(parsed, layout_manifest.ManifestBroken):
        return LayoutCommit(False, [], [], f"опись не прочитана: {parsed.reason}")
    try:
        dirty, refused = _dirty_paths(project, env)
        if refused:
            return LayoutCommit(False, [], [], refused)
        paths, edited = _layout_commit_paths(project, parsed, archive, dirty, env)
        laid, own = _settings_and_skills(project, archive, dirty, env)
        # Откат возвращает настройки по журналу, их отобрал _returned_as_committed.
        accepted = [] if rollback else [path for path in laid if _door_accepts(project, archive, path)]
        paths = sorted({*paths, *accepted})
        edited = sorted({*edited, *own} - {*paths})
        left = sorted({*laid} - {*paths})
        if only is not None:
            paths = [path for path in paths if only(path)]
        if not paths:
            return LayoutCommit(True, [], edited, "", left)
        with _systemctl_without_units(env) if rollback else contextlib.nullcontext(env) as commit_env:
            done = _run_layout_commit(project, paths, dirty, message, commit_env)
    except (OSError, subprocess.SubprocessError) as trouble:
        return LayoutCommit(False, [], [], f"коммит не запущен: {trouble}")
    if done.returncode in (0, 3):   # 3 — коммит в истории, сообщение не то: историю не правим
        return LayoutCommit(True, paths, edited, "" if done.returncode == 0 else done.stderr.strip(), left)
    tail = "\n".join((done.stderr or done.stdout).strip().splitlines()[-20:])
    return LayoutCommit(False, paths, edited, f"код {done.returncode}: {tail}", left)


def _git_env() -> dict:
    return {k: v for k, v in os.environ.items()
            if k not in (*_GIT_PLACE_KEYS, ROLLBACK_COMMIT_KEY, LAYOUT_COMMIT_KEY)}


# Запись в том виде, в каком её пишет _запись_карантина; карточку заводит писатель тревог ключом
# update:quarantine:<sha7>. Записи копии и свои, перестроенные ею, под образец не подходят и не разбираются.
OWN_QUARANTINE_ENTRY = re.compile(
    r'^  - гейт: (".*")\n'
    r'    карточка: \S+\.alert-update-quarantine-[0-9a-f]{7}(?:-\d+)?\n'
    r'    заведено: ".*"\n    срок: ".*"\n    причина: ".*"\n(?!    )', re.MULTILINE)


def _with_own_quarantine(committed: str, on_disk: str) -> str:
    """Текст карантина из HEAD плюс записи обновлений, которых в нём нет; прочее с диска не берётся."""
    known = {entry.get("гейт") for entry in (yaml.safe_load(committed) or {}).get("карантин") or []}
    own = "".join(entry[0] for entry in OWN_QUARANTINE_ENTRY.finditer(on_disk) if json.loads(entry[1]) not in known)
    return _вставить_в_карантин(committed, own) if own else committed


def commit_quarantine(new_commit: str) -> str:
    """Коммит записей карантина, внесённых обновлениями, → пусто или почему они не закоммичены.
    Пишутся они после коммита укладки, по красным ворот; вне HEAD их не видят ворота по снимку, а
    грязный файл держит коммиты копии. Текст строится от HEAD: правка копии остаётся на диске, а
    запись, чей коммит отказал, догоняет следующая постановка."""
    project, _ = _layout_project()
    env = _git_env()

    def git(*args: str, **kw):
        return subprocess.run(["git", *args], cwd=str(project), env={**env, **kw.pop("extra", {})},
                              capture_output=True, text=True, errors="replace", timeout=120, **kw)
    try:
        path = _файл_карантина().resolve()
        if not path.is_file() or not path.is_relative_to(project.resolve()):
            return ""
        rel = path.relative_to(project.resolve()).as_posix()
        base = git("rev-parse", "HEAD").stdout.strip()
        shown = git("show", f"{base}:{rel}")
        committed = shown.stdout if shown.returncode == 0 else "карантин: []\n"
        text = _with_own_quarantine(committed, path.read_text(encoding="utf-8"))
        if text == committed:
            return ""
        blob = git("hash-object", "-w", "--stdin", input=text).stdout.strip()
        with tempfile.TemporaryDirectory(prefix="quarantine-commit-") as folder:
            private = {"GIT_INDEX_FILE": os.path.join(folder, "index")}
            for step in (("read-tree", base), ("update-index", "--add", "--cacheinfo", f"100644,{blob},{rel}")):
                done = git(*step, extra=private)
                if done.returncode != 0:
                    return f"git {step[0]}: {done.stderr.strip()}"
            done = _commit_through_door(project, [], f"Карантин ворот: новые красные обновления {new_commit[:7]}",
                                        {**env, **private}, base)
        if done.returncode not in (0, 3):
            return _first_line(done.stderr or done.stdout)
    # AttributeError — карантин в HEAD не той формы (список, строки): обновление уже стоит, срывать нечего.
    except (OSError, ValueError, AttributeError, yaml.YAMLError, subprocess.SubprocessError) as trouble:
        return f"коммит не запущен: {' '.join(str(trouble).split())}"
    return ""


def _first_line(text: str) -> str:
    """Канал — итог и числа: хвост хука до 20 строк уходит в находку и итог, не в сообщение.
    Отказ ворот назван их сводкой: первая строка вывода — сведения первого гейта, не отказ."""
    text = (text or "").strip()
    gates = re.findall(r"^\s+- (\S+)$", text.partition("КОММИТ ОСТАНОВЛЕН")[2], re.M)
    return f"красные гейты: {', '.join(gates)}" if gates else text.split("\n", 1)[0]


def _edited_words(edited: list) -> str:
    return f" Правлены здесь и не закоммичены: {_named(edited)}." if edited else ""


def _layout_commit_words(commit, new_commit: str, archive: Path) -> str:
    """Слова владельцу о коммите укладки; при отказе — ещё находка в сеть."""
    if commit is None:
        return ""
    words = _edited_words(commit.edited)
    if commit.left:
        words += f" Положены обновлением и не закоммичены: {_named(commit.left)}."
    if commit.ok:
        return words
    count = len(commit.paths)
    words += (f" Коммит укладки не удался: {_first_line(commit.failure)}; незакоммичено {count} "
              f"{_plural_ru(count, 'файл', 'файла', 'файлов')} — догонит следующая постановка.")
    sent = _послать_находку(f"# Коммит укладки {new_commit[:7]} не удался\n\n{commit.failure}\n",
                            new_commit, archive, "ok", "layout-commit")
    return words + (f" {sent}." if sent else "")


def _layout_commit_summary(commit) -> dict:
    if commit is None:
        return {"ок": False, "закоммичено": [], "незакоммичено": 0, "правлены копией": [],
                "беда": "коммит укладки не запускался"}
    return {"ок": commit.ok, "закоммичено": commit.paths if commit.ok else [],
            "незакоммичено": len(commit.left) + (0 if commit.ok else len(commit.paths)),
            "правлены копией": commit.edited, "беда": commit.failure}


def _commit_rollback(new_commit: str, previous: str, archive: Path, laid=None) -> str:
    """Откат — новым коммитом поверх укладки, историю не переписываем → слова владельцу.
    `laid` — пути, что коммит укладки этой постановки унёс в историю: откат возвращает только их.
    Не было коммита укладки — HEAD и так прежний, а неотслеженный свой файл копии из её коммита
    пакета коммит отката унёс бы в историю под гейт имён (CF 10.12.2026). None — пути не известны
    (откат по слову в другом процессе): судит опись."""
    project, manifest = _layout_project()
    subject = f"Откат укладки {new_commit[:7]} → {previous[:7]}"

    documents = layout_manifest.document_builders()

    def commit_part(message: str, built: bool) -> LayoutCommit:
        return commit_layout(project, manifest, archive, message, rollback=True, only=lambda path: (
            (path in documents or path.startswith((layout_manifest.CARDS_FOLDER + "/", layout_manifest.SKILL_LINKS + "/")))
            == built and (laid is None or path in laid)))
    commit = commit_part(subject, built=False)
    if not commit.ok:
        print(f"[обновление] коммит отката не удался: {commit.failure}", file=sys.stderr)
    # Собранное — своим коммитом: журнал отката его не несёт, и хук прежней версии на коммите с ним
    # гонит полные гейты; отказ не должен оставить без коммита сам откат.
    built = commit_part(f"{subject}: карточки и документы", built=True)
    if not built.ok:
        print(f"[обновление] карточки и документы после отката не закоммичены: {built.failure}", file=sys.stderr)
    failed = "" if commit.ok else f" Коммит отката не удался: {_first_line(commit.failure)}."
    return _edited_words(commit.edited) + failed
