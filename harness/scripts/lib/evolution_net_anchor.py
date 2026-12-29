# Часть scripts/evolution-net.py: писатель --якорь: сборка, чистка и подпись коммита хозяина.
# Исполняется в пространстве имён evolution-net.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции или константы в пробе видна каждой части.

# ── писатель --якорь ────────────────────────────────────────────────────────

def reader_state_problem(cfg: Settings) -> tuple[dict, str | None]:
    """Состояние читателя, догнавшее свежий origin/main, и причина отказа строкой
    (как fetch_problem). Дерево коммита хозяина строится из его `accepted`
    (§3.1 п.6): отставшее стёрло бы принятое позже, а без состояния взять
    принятое неоткуда."""
    state = load_state(cfg)
    if not state.get("last_seen") or "accepted" not in state:
        return state, "нет состояния читателя: сначала evolution-net.py --читать"
    if state["last_seen"] != git_text(cfg.clone, "rev-parse", "refs/remotes/origin/main"):
        return state, "состояние читателя отстаёт от origin/main: сначала evolution-net.py --читать"
    return state, None


def reader_state(cfg: Settings) -> dict:
    state, problem = reader_state_problem(cfg)
    if problem:
        raise Refusal(NOT_READY, problem)
    return state


def base_tree(cfg: Settings, accepted: dict) -> tuple[dict, list]:
    """Основа коммита хозяина — `accepted`, без путей `.git*`, длиннее потолка и
    блобов больше потолка. Regex имён тут не судит (README, `.gitkeep`,
    серверы/<X>.md — законные пути хозяина)."""
    kept, dropped = {}, []
    for path, blob in accepted.items():
        problem = path_refusal(path, True) or len(path) > TEXT_MAX or blob_size(cfg.clone, blob) > blob_limit(cfg, path)
        if problem:
            dropped.append(path)
        else:
            kept[path] = blob
    return kept, dropped


def cleaned_paths(cfg: Settings, base: dict) -> list:
    """Пути, где origin/main ≠ основа: лишний, чужой блоб или недостающий принятый.
    Коммит хозяина возвращает их к принятому — и это печатается."""
    main = tree_blobs(cfg.clone, "refs/remotes/origin/main")
    return sorted(p for p in set(main) | set(base) if main.get(p) != base.get(p))


def build_host_commit(cfg: Settings, base: dict, edits: dict, message: str) -> str:
    """Подписанный коммит хозяина БЕЗ рабочего дерева: индекс строится из `base`,
    а не из origin/main, поэтому дерево = base + правки по построению. Автор задан
    явно: без глобального конфига у git его нет, а имя сервера в общий репозиторий
    уходить не должно. `commit-tree` не слушает commit.gpgsign — `-S` явно."""
    entries = dict(base)
    for path, data in edits.items():
        entries[path] = git_text(cfg.clone, "hash-object", "-w", "--stdin", input=data)
    return signed_commit(cfg, tree_of(cfg, entries), message)


def tree_of(cfg: Settings, entries: dict) -> str:
    """Дерево из «путь → блоб» во временном индексе: индекс клона не трогается.
    Все 100644 — иные режимы отвергает суд (mode_refusal)."""
    with tempfile.TemporaryDirectory(prefix="evolution-net-") as tmp:
        index = Path(tmp) / "index"
        git(cfg.clone, "read-tree", "--empty", index=index)
        listing = "".join(f"100644 {blob}\t{path}\0" for path, blob in entries.items()).encode()
        git(cfg.clone, "update-index", "-z", "--add", "--index-info", input=listing, index=index)
        return git_text(cfg.clone, "write-tree", index=index)


def signed_commit(cfg: Settings, tree: str, message: str) -> str:
    identity = (f"user.name={cfg.project_name}", f"user.email={cfg.project_name}@harness-evolution",
                "gpg.format=ssh", f"user.signingkey={cfg.key}.pub")
    return git_text(cfg.clone, "commit-tree", "-S", tree, "-p", "refs/remotes/origin/main",
                    "-m", message, config=identity)


def read_edits(folder: Path) -> dict:
    """Правки — только обычные файлы: симлинк унёс бы под подпись хозяина
    содержимое цели (ключ, секрет)."""
    edits = {}
    for path in sorted(folder.rglob("*")):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise Refusal(DOOR_REFUSED, f"правка {visible(str(path.relative_to(folder)))[:TEXT_MAX]}: "
                                        "не обычный файл (симлинк или особый)")
        if path.is_file():
            edits[str(path.relative_to(folder))] = path.read_bytes()
    return edits


def network_names(base: dict, project_name: str) -> set:
    """Имена копий сети: страницы серверы/<имя>.md принятой основы и имя этого
    сервера (его страницы в основе может ещё не быть)."""
    names = {path.removeprefix("серверы/").removesuffix(".md") for path in base
             if path.startswith("серверы/") and path.endswith(".md") and path.count("/") == 1}
    return {name for name in names | {project_name} if DIR_FORM.fullmatch(name)}


def without_network_names(path: str, data: bytes, names: set) -> bytes:
    """Строки фронтматтера `от:`/`кому:`, чьё значение целиком — имя копии сети, судье
    не подаются: формат записи требует имя сервера в этих полях, это не след установки.
    Любое другое значение (с добавкой, в других полях и в теле) остаётся.
    В списке подписантов снимается целая строка ключа копии сети: ключ соседа — не след
    установки, а запись о доверии, и судья без этого отвергал бы занесение ключа копии."""
    if path == SIGNERS_PATH:
        def is_peer_key(line: bytes) -> bool:
            found = SIGNER_LINE.fullmatch(line.rstrip(b"\n").decode(errors="replace"))
            return bool(found) and found.group(1) in names
        return b"".join(x for x in data.splitlines(keepends=True) if not is_peer_key(x))
    parsed = split_entry(data)
    if not parsed:
        return data
    address = re.compile(r"^(?:от|кому):[ \t]*(\S+)[ \t]*\r?$")

    def is_address(line: bytes) -> bool:
        found = address.match(line.decode(errors="replace"))
        return bool(found) and found.group(1) in names

    front = [x for x in parsed[0] if not is_address(x)]
    return b"\n".join([b"---", *front, b"---", parsed[1]])


def changed_part(cfg: Settings, base: dict, path: str, data: bytes) -> bytes:
    """Что в правке новое: файл вне принятой основы — целиком, иначе только
    добавленные и изменённые строки против принятого блоба. Неизменённое тело
    чужой записи хозяин не пишет и под свою подпись не берёт."""
    data = without_network_names(path, data, network_names(base, cfg.project_name))
    if path not in base:
        return data
    old = blob_bytes(cfg.clone, base[path]).splitlines(keepends=True)
    new = data.splitlines(keepends=True)
    kept = []
    for tag, _i1, _i2, j1, j2 in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag in ("replace", "insert"):
            kept.extend(new[j1:j2])
    return b"".join(kept)


def clean_refusal(cfg: Settings, edits: dict, base: dict) -> str | None:
    """Правки судит судья следов установки check-public-clean.py, как замок 6
    publish.sh. Он судит только собранное дерево с меткой, поэтому изменённое
    (`changed_part`) раскладывается во временный каталог с меткой; свежесть пакета
    не судится — правки не собраны из пакета. Имена копий сети не судятся: письма
    и ответы сети адресованы копиям по именам, замок имён нужен только сборке."""
    with tempfile.TemporaryDirectory(prefix="evolution-net-edits-") as tmp:
        root = Path(tmp)
        (root / ".публичная-сборка").write_text("правки evolution-net.py --якорь\n", encoding="utf-8")
        for rel, data in edits.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_bytes(changed_part(cfg, base, rel, data))
        done = subprocess.run([sys.executable, str(HERE / "check-public-clean.py"), str(root),
                               "--свежесть-не-судить", "--без-имён-копий", "--пакет", str(cfg.starter),
                               "--проект", str(cfg.project)],
                              capture_output=True, text=True, timeout=300)
    if done.returncode:
        return "судья следов установки check-public-clean.py отказал (образцы — в его выводе, не здесь)"
    return None


def first_state_problem(cfg: Settings) -> str | None:
    """Первый якорь — только на пустой истории: файл якоря или состояние читателя
    значат, что хозяин уже что-то заверил, и сырое origin/main перекрыло бы это."""
    anchor = cfg.project / "harness" / "config" / "evolution-anchor"
    if anchor.exists():
        return f"файл {anchor.name} уже есть: первый якорь возможен только до него"
    if cfg.state.exists() and not load_state(cfg).get("first"):
        return "состояние читателя уже есть: первый якорь возможен только до него"
    return None


def first_repeat_problem(cfg: Settings) -> str | None:
    """Повтор после отказа двери (push не было): состояние от --первый и last_seen
    ровно на origin/main. Зовётся после fetch: по устаревшей ссылке сверка
    пропустила бы сдвинувшийся origin, и повтор заверил бы чужое."""
    if cfg.state.exists() and load_state(cfg).get("last_seen") != \
            git_text(cfg.clone, "rev-parse", "refs/remotes/origin/main"):
        return "origin/main ушёл вперёд после первого якоря: повтор --первый запрещён"
    return None


def first_tree(cfg: Settings) -> tuple[dict, list]:
    """Дерево origin/main, отсеянное по форме: `.git*` (кроме `.gitkeep`), режим
    не 100644, блоб больше потолка, путь с управляющим знаком, список подписантов
    (до якоря его пишет кто угодно; законный — только из правок хозяина). Путь →
    блоб и список выкинутых путей. Сырых путей больше потолка — отказ до суда."""
    raw = git(cfg.clone, "ls-tree", "-r", "-z", "--name-only", "refs/remotes/origin/main")
    count = raw.count(b"\0")
    if count > cfg.max_anchor_paths:
        raise Refusal(NOT_READY, f"в дереве origin/main {count} путей, больше потолка EVOLUTION_MAX_ANCHOR_PATHS "
                                 f"({cfg.max_anchor_paths}): первый якорь не строится")
    kept, dropped = {}, []
    for path, (mode, obj) in tree_entries(cfg.clone, "refs/remotes/origin/main").items():
        if (path == SIGNERS_PATH or visible(path) != path or path_refusal(path, True) or len(path) > TEXT_MAX
                or mode_refusal(mode) or blob_size(cfg.clone, obj) > blob_limit(cfg, path)):
            dropped.append(path)
        else:
            kept[path] = obj
    return kept, dropped


def first_state(cfg: Settings, accepted: dict) -> dict:
    return {"last_seen": git_text(cfg.clone, "rev-parse", "refs/remotes/origin/main"), "accepted": accepted,
            "rejected": [], "carded": {}, "pending": {}, "first": True}


def host_catchup(cfg: Settings, state: dict, trust: str, problem: str) -> dict:
    """Читатель отстал от origin/main, но в очереди только коммиты хозяина по
    цепочке от last_seen: судим их без карточек и очереди — ответ хозяина не должен
    ждать `--читать`, которое завело бы карточки на закрываемые находки. Любой
    другой отстаток (коммит копии, чужая история) — прежний отказ `problem`."""
    last = state.get("last_seen")
    if not last or "accepted" not in state or not is_ancestor(cfg.clone, last, "refs/remotes/origin/main"):
        raise Refusal(NOT_READY, problem)
    queue = git_text(cfg.clone, "rev-list", "--first-parent", f"{last}..refs/remotes/origin/main").split()
    if not all(signed_by(cfg.clone, sha, state["accepted"], cfg, trust).host for sha in queue):
        raise Refusal(NOT_READY, problem)
    state.setdefault("pending", {})
    judge_queue(cfg, state, trust, cards=False)
    if state["last_seen"] != git_text(cfg.clone, "rev-parse", "refs/remotes/origin/main"):
        raise Refusal(NOT_READY, problem)
    return state


def anchor_message(edits: dict) -> str:
    """Тема коммита хозяина: по ней видно, что в коммите, а не одна строка на все якоря."""
    names = [visible(Path(path).name)[:40] for path in edits]
    rest = f" и ещё {len(names) - 2}" if len(names) > 2 else ""
    return f"Якорь хозяина: правок {len(names)}: {', '.join(names[:2])}{rest}"


def anchor_command(cfg: Settings, edits_dir: str, first: bool) -> int:
    require_ready(cfg)
    problem = first_state_problem(cfg) if first else None
    if problem:
        raise Refusal(NOT_READY, problem)
    if first:
        ensure_state_dir(cfg)
    print(sign_edits(cfg, read_edits(Path(edits_dir)), first))
    return OK


def sign_edits(cfg: Settings, edits: dict, first: bool) -> str:
    """Подписанный коммит хозяина с правками `edits` поверх принятого; sha, не отправлен."""
    caught_up = False
    for path, data in edits.items():
        problem = path_refusal(path, True) or ("блоб больше потолка" if len(data) > cfg.max_entry else None)
        if problem:
            raise Refusal(DOOR_REFUSED, f"правка {visible(path)[:TEXT_MAX]} не подписывается: {problem}")
    fetch(cfg)
    problem = first_repeat_problem(cfg) if first else None
    if problem:
        raise Refusal(NOT_READY, problem)
    if first:
        accepted, thrown = first_tree(cfg)
        state = first_state(cfg, accepted)
        for path in thrown:
            print(f"выкинут из дерева origin/main: {visible(path)[:TEXT_MAX]}")
    else:
        state, problem = reader_state_problem(cfg)
        caught_up = bool(problem)
        if problem:
            state = host_catchup(cfg, state, host_line(cfg), problem)
    base, dropped = base_tree(cfg, state["accepted"])
    problem = clean_refusal(cfg, edits, base)
    if problem:
        raise Refusal(DOOR_REFUSED, f"правки не подписываются: {problem}")
    for path in dropped:
        print(f"выкинут из основы: {visible(path)[:TEXT_MAX]}")
    for path in [] if first else cleaned_paths(cfg, base):
        print(f"очищен до принятого: {visible(path)[:TEXT_MAX]}")
    sha = build_host_commit(cfg, base, edits, anchor_message(edits))
    if first or caught_up:
        save_state(cfg, state)
    return sha
