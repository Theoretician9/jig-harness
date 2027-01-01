# Часть scripts/check-typical-copy.py: версии у копий, старый выпуск на стенде, списки проверок.
# Исполняется в пространстве имён check-typical-copy.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции замка в пробе видна каждой части.


def checks_of(tree: Path, quarantine: Path, depth: str = "полный") -> tuple:
    """(проверки стенда, имена с предметом «данные»): предмет копии и — в полном режиме — главные
    проверки отката из нового выпуска и наш карантин."""
    subject = (yaml.safe_load((tree / "harness" / "config" / "copy-subject-checks.yaml")
                              .read_text(encoding="utf-8")) or {}).get("проверки") or []
    data_checks = {entry["имя"] for entry in subject if entry.get("предмет") == "данные"}
    if depth == "короткий":
        return list(dict.fromkeys(entry["имя"] for entry in subject)), data_checks
    rollback = tree / "harness" / "config" / "update-rollback.yaml"
    main_checks = ((yaml.safe_load(rollback.read_text(encoding="utf-8")) or {}).get("главные") or []
                   if rollback.is_file() else [])
    held = ((yaml.safe_load(quarantine.read_text(encoding="utf-8")) or {}).get("карантин") or []
            if quarantine.is_file() else [])
    names = [entry["имя"] for entry in subject + main_checks] + [entry["гейт"] for entry in held]
    return list(dict.fromkeys(names)), data_checks


def convergence_checks(tree: Path) -> list:
    """Проверки «пакет сходится сам с собой» нового выпуска. Судят всегда новую сборку, поэтому
    список обязан быть: без него выпуск, красный сам с собой, прошёл бы молча."""
    registry = tree / "harness" / "config" / "copy-subject-checks.yaml"
    listed = (yaml.safe_load(registry.read_text(encoding="utf-8")) or {}).get("сходимость")
    if not listed:
        raise ValueError(f"в новой сборке нет списка «сходимость» или он пуст ({registry.name})")
    return [entry["имя"] for entry in listed]


def default_servers() -> Path | None:
    """Страницы копий сети эволюции: EVOLUTION_DIR/серверы этой установки; ключа нет — None."""
    root = config.конфиг(config.путь_harness_conf()).get("EVOLUTION_DIR", "")
    return Path(os.path.expanduser(root)) / "серверы" if root else None


def copy_versions(servers: Path) -> list:
    """(копия, текст версии) из фронтматтера серверы/<копия>.md; страница без поля — не копия."""
    found = []
    for page in sorted(servers.glob("*.md")):
        head = re.match(r"---\n(.*?)\n---\n", page.read_text(encoding="utf-8", errors="replace"), re.S)
        try:
            fields = yaml.safe_load(head.group(1)) if head else {}
        except yaml.YAMLError:
            fields = {VERSION_FIELD: "фронтматтер не читается"}
        version = fields.get(VERSION_FIELD) if isinstance(fields, dict) else None
        if version:
            found.append((page.stem, " ".join(str(version).split())[:FOREIGN_TEXT_CAP]))
    return found


def release_commit(build: Path, text: str) -> str | None:
    """Публичный коммит, который называет текст версии копии: метка выпуска, хэш коммита или
    хэш пакета из заголовка сборки. Нет в истории сборки — None: версия не выдумывается."""
    for ref in [f"refs/tags/v{number}" for number in RELEASE_NUMBER.findall(text)] + HEX.findall(text):
        commit = git_answer(build, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
        if commit:
            return commit
    titles = git_answer(build, "log", "--all", "--format=%H %s") or ""
    for token in HEX.findall(text):
        for line in titles.splitlines():
            commit, _, subject = line.partition(" ")
            built = ЗАГОЛОВОК_РЕЛИЗА.fullmatch(subject)
            if built and (built.group(1).startswith(token) or token.startswith(built.group(1))):
                return commit
    return None


def copy_releases(build: Path, servers: Path | None) -> tuple:
    """→ (узнанные версии копий [(копия, коммит)] от самой старой, строки о неузнанных)."""
    if servers is None or not servers.is_dir():
        return [], [f"типовая копия: страниц копий нет ({servers or 'EVOLUTION_DIR пуст'})"]
    known, lines = [], []
    for copy, text in copy_versions(servers):
        commit = release_commit(build, text)
        if commit is None:
            lines.append(f"типовая копия: версия копии «{copy}» не узнана в истории выпусков: «{text}»")
        else:
            known.append((int(git_answer(build, "log", "-1", "--format=%ct", commit) or 0), copy, commit))
    return [(copy, commit) for _, copy, commit in sorted(known)], lines


def extracted(build: Path, commit: str, into: Path) -> Path:
    into.mkdir(parents=True)
    archive = subprocess.run(["git", "-C", str(build), "archive", commit], capture_output=True, check=True,
                             timeout=STEP_TIMEOUT, stdin=subprocess.DEVNULL)
    subprocess.run(["tar", "-x", "-C", str(into)], input=archive.stdout, capture_output=True, check=True,
                   timeout=STEP_TIMEOUT)
    return into


def installed_stand(previous: Path, build: Path, servers: Path | None, base: Path) -> tuple:
    """Стенд с поставленным старым выпуском → (стенд, старое дерево, откуда словами) | (None, None, None).

    Старое — самая старая версия у копий. Версию, которую стенд с нуля не ставит (раскладчик или
    доустановка того выпуска не идут в стенде), названа, и берётся следующая по старшинству;
    последним — прошлый выпуск. Так стенд один, пока самая старая ставится."""
    releases, lines = copy_releases(build, servers)
    print("\n".join(lines))
    candidates = [(f"версии копии «{copy}» {commit[:7]}", copy, commit) for copy, commit in releases]
    candidates.append(("прошлого выпуска", "", ""))
    for number, (source, copy, commit) in enumerate(candidates):
        tree = extracted(build, commit, base / f"старое-{number}") if commit else previous
        stand = Stand(base / f"стенд-{number}", tree / "harness" / "config" / "harness.conf")
        try:
            stand.release(tree, "прежний выпуск")
        except RuntimeError as trouble:
            print(f"типовая копия: с {source} стенд не ставится — {trouble}")
            continue
        if not commit:
            print(f"типовая копия: старое — прошлый выпуск "
                  f"({'версий копий не узнано' if not releases else 'версии копий стенд не ставит'})")
        elif number == 0:
            print(f"типовая копия: старое — самая старая версия у копий: {copy} {commit[:7]}")
        else:
            print(f"типовая копия: старое — самая старая из ставящихся версий у копий: {copy} {commit[:7]}")
        return stand, tree, source
    return None, None, None


def default_quarantine() -> Path:
    # Проект кладёт конфиги в harness/config, пакет (судья в harness/scripts) — в config.
    for folder in (HERE.parent / "harness" / "config", HERE.parent / "config"):
        if (folder / "gates-quarantine.yaml").is_file():
            return folder / "gates-quarantine.yaml"
    return HERE.parent / "harness" / "config" / "gates-quarantine.yaml"


def new_updater(tree: Path):
    """update.py нового выпуска: его разбор красных — тот же, что у самопроверки, и его
    команда перехода — та, что агент харнеса шлёт копии со старым обновлятором."""
    spec = importlib.util.spec_from_file_location("typical_copy_update", tree / "harness" / "scripts" / "update.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def docker_has(image: str) -> bool:
    if not shutil.which("docker"):
        return False
    return subprocess.run(["docker", "image", "inspect", image], capture_output=True, timeout=60,
                          stdin=subprocess.DEVNULL).returncode == 0


def full_deploys(stand: Stand) -> list:
    """Выкат целиком дважды: живой, затем с мёртвым health — откат на образ первого. Строки журнала выката стенда."""
    first = stand.deploy()
    said = first.stdout + first.stderr
    if first.returncode != 0 or "health 200 — выкат жив" not in said:
        return [f"типовая копия: новая красная «{TOY_RED}»: выкат код {first.returncode}: " + said.strip()[-300:]]
    (stand.base / "product" / "второй-выкат.txt").write_text("второй выкат\n", encoding="utf-8")
    git(stand.base / "product", "add", "-A")
    git(stand.base / "product", "commit", "-q", "-m", "второй выкат")
    (stand.base / "health-down").touch()
    second = stand.deploy()
    said = second.stdout + second.stderr
    if second.returncode == 0 or "откат жив" not in said or "ВЫКАТ ПРОВАЛЕН" not in said:
        return [f"типовая копия: новая красная «{TOY_RED}»: второй выкат без отката, код {second.returncode}: "
                + said.strip()[-300:]]
    journal = (stand.base / "журналы" / "deploy.log").read_text(encoding="utf-8").splitlines()
    return [f"{TOY_LINE}журнал выката: {line.strip()}" for line in journal
            if re.search(r"сборка|health|откат|тег", line)]
