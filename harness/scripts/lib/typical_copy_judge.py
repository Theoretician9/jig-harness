# Часть scripts/check-typical-copy.py: самопроверка укладки, обновление на стенде, решение.
# Исполняется в пространстве имён check-typical-copy.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции замка в пробе видна каждой части.


LAYOUT_RED = "самотест раскладчика"  # имя проверки ворот: по нему повтор красных гонит её на новой сборке
LAYOUT_GREEN = "SELFTEST: зелёный"  # это же слово ждёт USTANOVIT.sh, шаг 7-а
LAYOUT_BAD = ("ПЛОХО", "SELFTEST:")


LAYOUT_GREENS = "layout-selftest-green.map"  # отпечаток входов → выпуск и время зелёной самопроверки
LAYOUT_CALL = re.compile(r"\$\{?(?:HERE|PROJECT_DIR|T/proj)\}?\"?/((?:harness/)?[\w./-]+\.\w+)")
MODULE_IMPORT = re.compile(r"^\s*(?:from|import) (\w+)", re.M)
DATA_NAME = re.compile(r"[\"']([\w-]+\.(?:yaml|json))[\"']")


def layout_inputs(root: Path) -> list:
    """Файлы пакета (от harness/), от которых зависит самопроверка: раскладчик, файлы, что он и его
    shell-модули называют путём, модули Python, что те импортируют, части разрезанных файлов и таблицы
    модулей раскладки.
    Реестры, которые читает update.py, не входы: они меняются каждым выпуском, а укладку не решают."""
    queue, found = ["razlozhit-harnes.sh"], set()
    while queue:
        rel = queue.pop()
        if rel in found or not (root / rel).is_file():
            continue
        found.add(rel)
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
        if rel.endswith(".sh"):
            queue += [name.removeprefix("harness/") for name in LAYOUT_CALL.findall(text)]
        if rel.endswith(".py"):
            queue += [f"{folder}/{name}.py" for name in MODULE_IMPORT.findall(text)
                      for folder in ("scripts/lib", Path(rel).parent.as_posix())]
            queue += split_proof.loaded(rel, text.encode())
        if Path(rel).name.startswith("layout"):
            queue += [f"config/{name}" for name in DATA_NAME.findall(text)]
    return sorted(found)


def layout_digest(new: Path) -> str:
    """Отпечаток входов и состава каталогов: файлы раскладчик берёт масками, а новый каталог — нет."""
    root = new / "harness"
    total = hashlib.sha256()
    for rel in layout_inputs(root):
        total.update(f"{rel}\0{hashlib.sha256((root / rel).read_bytes()).hexdigest()}\n".encode())
    folders = sorted(path.relative_to(root).as_posix() for path in root.rglob("*")
                     if path.is_dir() and not path.is_symlink() and path.name != "__pycache__")
    total.update("\n".join(folders).encode())
    return total.hexdigest()


def layout_greens() -> tuple:
    """(файл зелёных, его содержимое); не прочитан — пусто: без сведений самопроверка гонится.
    Расширение не .json: *.json этого каталога — вердикты стенда, их берут повтор красных и классы."""
    path = Path(config.log_dir()) / VERDICTS_DIR / LAYOUT_GREENS
    try:
        known = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        known = {}
    return path, known if isinstance(known, dict) else {}


def remember_layout_green(digest: str, new: Path) -> None:
    path, known = layout_greens()
    version = new / "VERSION"
    known[digest] = {"выпуск": version.read_text(encoding="utf-8").strip() if version.is_file() else "без номера",
                     "время": datetime.datetime.now().astimezone().isoformat(timespec="seconds")}
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}")
    temp.write_text(json.dumps(known, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, path)


def layout_selftest(new: Path, base: Path) -> str:
    """Самопроверка раскладчика сборки, как её зовёт установщик, → причина красной; пусто — зелёная.
    Судится копия: самопроверка не смеет оставить следов в сборке, которую опубликуют."""
    tree, home = base / "сборка-раскладчика", base / "дом-раскладчика"
    shutil.copytree(new, tree, symlinks=True)
    home.mkdir()
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(home), "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
           "PYTHONDONTWRITEBYTECODE": "1"}
    done = run(["bash", str(tree / "harness" / "razlozhit-harnes.sh"), "--selftest"], env)
    said = (done.stdout + done.stderr).splitlines()
    if done.returncode == 0 and any(LAYOUT_GREEN in line for line in said):
        return ""
    bad = [line.strip() for line in said if line.strip().startswith(LAYOUT_BAD)]
    return f"код {done.returncode}, строк «ПЛОХО» {sum('ПЛОХО' in line for line in bad)}: " \
           + " | ".join((bad or said)[:5])


def judge(previous: Path, new: Path, quarantine: Path, servers: Path | None, base: Path,
          base_mode: str = "нет", depth: str = "полный", toy: str = "вместе") -> int:
    """Стенд обновления и рядом — самопроверка раскладчика: красная любого — отказ."""
    if toy == "только":
        return judge_toy(previous, new, servers, base)
    digest = layout_digest(new)
    green = layout_greens()[1].get(digest)
    if green:
        print(f"типовая копия: самопроверка раскладчика: входы прежние, зелёная выпуска {green['выпуск']} "
              f"от {green['время']} — не гонится")
        return judge_update(previous, new, quarantine, servers, base, base_mode, depth, toy)
    with concurrent.futures.ThreadPoolExecutor(1) as beside:
        layout = beside.submit(layout_selftest, new, base)
        code = judge_update(previous, new, quarantine, servers, base, base_mode, depth, toy)
        try:
            with step("самопроверка раскладчика (остаток после стенда)"):
                reason = layout.result()
        except (OSError, subprocess.SubprocessError, shutil.Error) as trouble:
            print(f"типовая копия: самопроверка раскладчика не дошла до итога — {trouble}")
            return code or 2
    if reason:
        print(f"типовая копия: новая красная «{LAYOUT_RED}»: {reason}")
        return 1
    remember_layout_green(digest, new)
    print("типовая копия: самопроверка раскладчика сборки зелёная")
    return code


def toy_lines(new: Path, old: Path) -> list:
    return toy_product_lines(new, old / "harness" / "config" / "harness.conf",
                             os.environ.get("TYPICAL_COPY_TOY_IMAGE") or TOY_BASE)


def judge_toy(previous: Path, new: Path, servers: Path | None, base: Path) -> int:
    """Только игрушка: старое дерево выбирает та же установка, что у стенда обновления, — образец конфига тот же."""
    try:
        with step("игрушка: выбор прошлого выпуска"):
            old = installed_stand(previous, new, servers, base)[1]
    except (RuntimeError, OSError, subprocess.SubprocessError) as trouble:
        print(f"типовая копия: стенд не собрался — {trouble}")
        return 2
    if old is None:
        print("типовая копия: стенд не собрался — ни один старый выпуск не ставится")
        return 2
    with step("продукт-игрушка"):
        lines = toy_lines(new, old)
    print("\n".join(lines))
    return int(any("новая красная" in line for line in lines))


def judge_update(previous: Path, new: Path, quarantine: Path, servers: Path | None, base: Path,
                 base_mode: str, depth: str, toy_mode: str = "вместе") -> int:
    try:
        checks, data_checks = checks_of(new, quarantine, depth)
        converge = convergence_checks(new)
        print(f"типовая копия: режим 6г: {depth}; проверок {len(checks)}: {' | '.join(checks)}")
        print(f"типовая копия: проверок сходимости {len(converge)}: {' | '.join(converge)}")
        with step("установка прошлого выпуска"):
            stand, old, source = installed_stand(previous, new, servers, base)
        if stand is None:
            print("типовая копия: стенд не собрался — ни один старый выпуск не ставится")
            return 2
        updater = new_updater(new)
        if depth == "короткий":
            stand.narrow()
        if base_mode == "нет":
            (stand.base / TAIL_UNJUDGED).touch()
        stand.own_process()
        if base_mode == "есть":
            with step("основа"):
                stand.base_reds = updater.красные_из_вывода(stand.make_base(checks))
        stand.owner_says_during_update(*OWNER_LATE)
        stand.publish(new, "новый выпуск")
        bridge = None if stand.relaunches() else getattr(updater, "КОМАНДА_ПЕРЕХОДА", None)
        if bridge is not None:
            print(BRIDGE_LINE)
        with step("постановка"):
            done = stand.update(checks, bridge)
        installed, reason, update_lines = update_verdict(done)
        if installed:  # выборка с карантином хозяина — вне стены: замок судит карантин, а не набор S обновлятора
            with step("ворота стенда после"):
                stand.own_after = stand.run_selection(list(dict.fromkeys([*checks, *converge])))
        before, after = stand.before_after(updater.красные_из_вывода)
        gaps = stand.own_code_gaps()
        with step("канал копии"):
            channel = stand.channel_gaps() if installed else []
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError, KeyError) as trouble:
        print(f"типовая копия: стенд не собрался — {trouble}")
        return 2
    print("\n".join(update_lines))
    to_message = stand.wall_to_message()
    print("\n".join(timing_lines(stand.wall if to_message is None else to_message, stand.gate_calls(), base_mode,
                                 None if to_message is None else stand.wall)))
    if not installed and reason == "нового нет":
        print("типовая копия: стенд не собрался — update.py не увидел нового выпуска")
        return 2
    if installed and (before is None or after is None):
        print(unread_message(before, after, *stand.read_texts))
        return 2
    if not installed:
        print(f"типовая копия: update.py --поставить не поставил: {reason}")
    fresh = []
    if before is not None and after is not None:
        for name in sorted(name for name in after if name in data_checks):
            print(f"типовая копия: красная в данных копии «{name}» (откат её не снимает — обновление встанет и "
                  f"назовёт): {' | '.join(after.причины.get(name, [])) or 'вывода нет'}")
        fresh = sorted({name for name in after - before if name not in data_checks} | set(after) & set(converge))
        for name in fresh:
            origin = "красна на сборке сама с собой: " if name in converge else ""
            print(f"типовая копия: новая красная «{name}»: {origin}"
                  f"{' | '.join(after.причины.get(name, [])) or 'вывода нет'}")
    for gap in channel:
        print(CHANNEL_LINE + gap)
    if gaps:
        print(f"типовая копия: новая красная «свой код копии»: после постановки нет — {', '.join(gaps)}")
    else:
        print(f"типовая копия: свой код копии цел: коммит проекта {stand.own_commit[:7]}, строка crontab "
              f"typical-backup, {OWN_SCRIPT}, {OWN_TMUX}, {OWN_PRODUCT}")
    if toy_mode == "нет":
        toy = [f"{TOY_LINE}судится отдельным зовом, на машине с docker"]
    else:
        with step("продукт-игрушка"):
            toy = toy_lines(new, old)
    print("\n".join(toy))
    if not installed or fresh or gaps or channel or any("новая красная" in line for line in toy):
        return 1
    print(f"типовая копия: update.py --поставить с {source} встал, новых красных нет (харнеса; проверок "
          f"{len(checks)}, красных до {sum(before.values())}, после {sum(after.values())})")
    return 0
