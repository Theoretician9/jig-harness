# Часть scripts/evolution-net.py: двери копии и отправки: --находка, --письмо, --отправить.
# Исполняется в пространстве имён evolution-net.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции или константы в пробе видна каждой части.

# ── дверь --отправить ───────────────────────────────────────────────────────

def inside(path: Path, outer: str) -> bool:
    root = os.path.realpath(os.path.expanduser(outer))
    return str(path) == root or str(path).startswith(root + os.sep)


def clone_refusal(cfg: Settings) -> str | None:
    """Клон, в который дверь вправе толкать: не проект, не пакет, не публичная
    сборка; адрес и конфиг клона (с подключёнными файлами) не перенаправляют
    push; крючков нет."""
    for name, outer in (("проект", str(cfg.project)), ("пакет харнеса", str(cfg.starter)),
                        ("публичная сборка", cfg.public_build)):
        if outer and inside(cfg.clone, outer):
            return f"EVOLUTION_DIR совпадает с каталогом «{name}» или лежит внутри него"
    if git_run(cfg.clone, "config", "--local", "--get", "remote.origin.url").stdout.decode().strip() != cfg.url:
        return "remote.origin.url клона не равен EVOLUTION_REMOTE_URL"
    redirect = redirect_refusal(cfg)
    if redirect:
        return redirect
    hooks = Path(git_text(cfg.clone, "rev-parse", "--absolute-git-dir")) / "hooks"
    if hooks.is_dir() and any(not f.name.endswith(".sample") for f in hooks.iterdir()):
        return "в .git/hooks клона есть крючок"
    return None


def commit_refusal(cfg: Settings, sha: str) -> str | None:
    """Коммит для двери: ровно один родитель = свежий origin/main, подпись хозяина
    по файлу пакета, суд формы, и дерево = accepted читателя + изменения самого
    коммита: на мусорном дереве подпись хозяина узаконила бы отвергнутое."""
    if git_run(cfg.clone, "cat-file", "-e", f"{sha}^{{commit}}").returncode:
        return "такого коммита в клоне нет"
    parents = git_text(cfg.clone, "rev-list", "--parents", "-n1", sha).split()[1:]
    if parents != [git_text(cfg.clone, "rev-parse", "refs/remotes/origin/main")]:
        return "родитель не равен свежему origin/main"
    state, problem = reader_state_problem(cfg)
    if problem:
        return problem
    accepted = state["accepted"]
    verdict = judge(cfg.clone, parents[0], sha, accepted, cfg, host_line(cfg))
    if not verdict.ok:
        return verdict.why
    if not verdict.host:
        return "коммит не хозяина"
    if tree_blobs(cfg.clone, sha) != apply(accepted, verdict.changes):
        return "дерево коммита ≠ принятое читателем + изменения коммита (собрать заново: --якорь)"
    return None


def own_public(cfg: Settings) -> str:
    """«ssh-ed25519 <base64>» ключа этой установки — того, которым она подписывает."""
    try:
        fields = Path(f"{cfg.key}.pub").read_text(encoding="utf-8").split()
    except OSError:
        fields = []
    if len(fields) < 2 or fields[0] != "ssh-ed25519":
        raise Refusal(NOT_READY, f"нет открытого ключа ed25519 {cfg.key}.pub (EVOLUTION_KEY)")
    return " ".join(fields[:2])


APPEND_ONLY = ("правка своей находки — только дописка в конец версии из сети: хозяин мог записать "
               "в неё статус и ответ; возьми её (git -C <EVOLUTION_DIR> show origin/main:<путь>), "
               "допиши и собери заново, или дай находке новое имя")


def finding_refusal(cfg: Settings, change: Change) -> str | None:
    """Копия шлёт только свою находку: новую или дописку в конец своей, форма
    блоба — общая. Дописка, а не любая правка: статус и ответ в находке пишет
    хозяин, и копия с отставшим файлом стёрла бы их из сети."""
    parts = change.path.split("/")
    mine = (len(parts) == 3 and parts[0] == "находки" and parts[1] == cfg.project_name
            and DIR_FORM.fullmatch(cfg.project_name) and FILE_FORM.fullmatch(parts[2]))
    if not mine or change.status not in ("A", "M"):
        return (f"путь {visible(change.path)} ({change.status}): копия шлёт только "
                f"находки/{cfg.project_name}/<ГГГГ-ММ-ДД>-<суть>.md, новую или дописку своей, "
                f"или свежее письмо почта/<адресат>/<ГГГГ-ММ-ДД>-{cfg.project_name}-<суть>.md в чужой ящик")
    problem = form_refusal(cfg.clone, change, False, cfg.max_entry)
    if not problem and change.status == "M" and not appends_only(blob_bytes(cfg.clone, change.old_blob),
                                                                  blob_bytes(cfg.clone, change.new_blob)):
        problem = APPEND_ONLY
    return problem


def on_main(cfg: Settings, path: str) -> bool:
    return git_run(cfg.clone, "cat-file", "-e", f"refs/remotes/origin/main:{path}").returncode == 0


def fresh_letter(cfg: Settings, change: Change) -> bool:
    """Новое письмо этой копии в чужой ящик: путь A, которого нет на origin/main
    (иначе A поверх отвергнутого шага узаконило бы подмену)."""
    parts = change.path.split("/")
    return (change.status == "A" and len(parts) == 3 and parts[0] == "почта"
            and DIR_FORM.fullmatch(parts[1]) is not None and parts[1] != cfg.project_name
            and sent_form(cfg.project_name, ".md").match(parts[2]) is not None
            and not on_main(cfg, change.path))


def outgoing_refusal(cfg: Settings, change: Change) -> str | None:
    """Копия шлёт находку или свежее письмо; форма блоба — общая."""
    if fresh_letter(cfg, change):
        return form_refusal(cfg.clone, change, False, cfg.max_entry)
    return finding_refusal(cfg, change)


def appends_only(old: bytes, new: bytes) -> bool:
    return len(new) > len(old) and new.startswith(old)


def network_knows(cfg: Settings) -> bool:
    """Знает ли сеть эту копию: страница серверы/<имя>.md и строка её ключа в
    списке подписантов на origin/main. Без них хозяин отвергнет коммит по U и
    владельца о ключе не спросит (вопрос — только копии с принятой страницей)."""
    tree = tree_blobs(cfg.clone, "refs/remotes/origin/main")
    listed = tree.get(SIGNERS_PATH)
    lines = blob_bytes(cfg.clone, listed).decode(errors="replace").splitlines() if listed else []
    key = own_public(cfg)
    has_key = any(SIGNER_LINE.match(line) and line.split()[0] == cfg.project_name and line.endswith(key)
                  for line in lines)
    return has_key and f"серверы/{cfg.project_name}.md" in tree


UNKNOWN_COPY = ("внимание: хозяин ещё не знает эту копию (нет серверы/{name}.md или строки её ключа в "
                "серверы/allowed_signers на origin/main): находка будет ждать, пока хозяин занесёт "
                "страницу и ключ, — скажи владельцу")


def trace_refusal(cfg: Settings, edits: dict) -> str | None:
    """Судья следов установки — тот же, что у якоря хозяина: находку читают все
    серверы, а след в истории общего репозитория убирается только переписью."""
    problem = clean_refusal(cfg, edits, tree_blobs(cfg.clone, "refs/remotes/origin/main"))
    return problem and f"{problem}; убери из находки пути, имена и адреса этой установки"


def copy_commit_refusal(cfg: Settings, sha: str) -> str | None:
    """Коммит копии для двери — УЖЕ суда хозяина: ровно один родитель = свежий
    origin/main, подпись ключом ЭТОЙ установки (не любым ключом списка сети:
    иначе агент копии шлёт от имени соседа) и только свои находки и свежие письма. Состояние
    читателя копии не нужно: что войдёт в сеть, решает суд хозяина у себя."""
    if git_run(cfg.clone, "cat-file", "-e", f"{sha}^{{commit}}").returncode:
        return "такого коммита в клоне нет"
    parents = git_text(cfg.clone, "rev-list", "--parents", "-n1", sha).split()[1:]
    if parents != [git_text(cfg.clone, "rev-parse", "refs/remotes/origin/main")]:
        return "родитель не равен свежему origin/main (собрать заново: --находка)"
    with tempfile.TemporaryDirectory(prefix="evolution-net-") as tmp:
        signers = Path(tmp) / "own-signers"
        signers.write_text(f'{cfg.project_name} namespaces="git" {own_public(cfg)}\n', encoding="utf-8")
        flag, who = signature(cfg.clone, sha, signers)
    if (flag, who) != ("G", cfg.project_name):
        return f"подпись {visible(flag)}: коммит не подписан ключом этой копии ({cfg.key}.pub)"
    changes = raw_changes(cfg.clone, parents[0], sha)
    if not changes or len(changes) > cfg.max_files:
        return f"файлов {len(changes)}: нужно от 1 до {cfg.max_files}"
    problem = next(filter(None, (outgoing_refusal(cfg, change) for change in changes)), None)
    return problem or trace_refusal(cfg, {c.path: blob_bytes(cfg.clone, c.new_blob) for c in changes})


def read_finding(path: Path, limit: int) -> bytes:
    """Байты находки одним дескриптором: O_NOFOLLOW — не симлинк, fstat того же
    дескриптора — обычный файл с одной ссылкой (жёсткая ссылка унесла бы в сеть
    любой читаемый файл: ключ, секрет) и не больше потолка."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as err:
        raise Refusal(DOOR_REFUSED, f"отказ: находка не открывается как обычный файл ({err.strerror})")
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise Refusal(DOOR_REFUSED, "отказ: находка — обычный файл с одной ссылкой (не каталог, "
                                        "не устройство, не жёсткая ссылка)")
        data = handle.read(limit + 1)      # по прочитанному, не по st_size: файл может расти
    if len(data) > limit:
        raise Refusal(DOOR_REFUSED, f"отказ: находка больше потолка {limit} байт")
    return data


def copy_entry(cfg: Settings, file: str, what: str) -> tuple[Path, bytes]:
    """Вход --находка и --письмо: роль копии, форма имени, файл как находка, свой
    ключ, чистый клон и свежий origin/main. (путь, байты файла)."""
    require_ready(cfg, ("copy",))
    path = Path(file)
    if not FILE_FORM.fullmatch(path.name):
        raise Refusal(DOOR_REFUSED, f"отказ: имя {what} — <ГГГГ-ММ-ДД>-<суть>.md, а не {visible(path.name)[:80]}")
    if not DIR_FORM.fullmatch(cfg.project_name):
        raise Refusal(NOT_READY, f"отказ: PROJECT_NAME {visible(cfg.project_name)[:80]} не годится в имя "
                                 "каталога сети (латиница, цифры, _ и -)")
    data = read_finding(path, cfg.max_entry)
    own_public(cfg)
    problem = clone_refusal(cfg)
    if problem:
        raise Refusal(DOOR_REFUSED, f"отказ: {problem}")
    fetch(cfg)
    return path, data


def one_file_commit(cfg: Settings, target: str, data: bytes, message: str) -> str:
    """Подписанный коммит: дерево свежего origin/main + один файл `target`; sha.
    Судья следов установки стоит здесь: ни находка, ни письмо мимо него не уходят."""
    problem = trace_refusal(cfg, {target: data})
    if problem:
        raise Refusal(DOOR_REFUSED, f"отказ: {problem}")
    # Индекс — из самого origin/main, не из списка блобов: режимы чужих путей те же,
    # и коммит меняет ровно один путь.
    with tempfile.TemporaryDirectory(prefix="evolution-net-") as tmp:
        index = Path(tmp) / "index"
        git(cfg.clone, "read-tree", "refs/remotes/origin/main", index=index)
        blob = git_text(cfg.clone, "hash-object", "-w", "--stdin", input=data)
        entry = f"100644 {blob}\t{target}\0".encode()
        git(cfg.clone, "update-index", "-z", "--add", "--index-info", input=entry, index=index)
        tree = git_text(cfg.clone, "write-tree", index=index)
    sha = signed_commit(cfg, tree, message)
    git(cfg.clone, "update-ref", UNSENT + hashlib.sha1(target.encode()).hexdigest(), sha)
    return sha


# Собранные подряд коммиты — соседи на origin/main, а не цепочка: без ссылки прежний теряется
# молча. Ссылка одна на путь: новая сборка того же файла заменяет прежнюю.
UNSENT = "refs/evolution/unsent/"


def unsent(cfg: Settings) -> list:
    return git_text(cfg.clone, "for-each-ref", "--sort=creatordate", "--format=%(objectname)",
                    "--no-merged=refs/remotes/origin/main", UNSENT).splitlines()


def on_fresh_main(cfg: Settings, sha: str) -> str:
    """Чем слать `sha` на свежий origin/main: им самим, пересобранным неотправленным или ничем
    ('') — его файлы уже в сети. Чужой отставший коммит не трогаем: ему откажет дверь."""
    if git_run(cfg.clone, "cat-file", "-e", f"{sha}^").returncode:
        return sha
    changes, tree = raw_changes(cfg.clone, f"{sha}^", sha), tree_blobs(cfg.clone, "refs/remotes/origin/main")
    if changes and all(tree.get(change.path) == change.new_blob for change in changes):
        return ""
    if sha not in unsent(cfg) or is_ancestor(cfg.clone, "refs/remotes/origin/main", sha):
        return sha
    return one_file_commit(cfg, changes[0].path, blob_bytes(cfg.clone, changes[0].new_blob),
                           git_text(cfg.clone, "log", "-1", "--format=%B", sha))


def finding_command(cfg: Settings, file: str) -> int:
    """Подписанный коммит копии: дерево свежего origin/main + один файл в
    находки/<эта копия>/<имя файла>. Печатает sha; не отправляет."""
    path, data = copy_entry(cfg, file, "находки")
    target = f"находки/{cfg.project_name}/{path.name}"
    sent = git_run(cfg.clone, "cat-file", "blob", f"refs/remotes/origin/main:{target}")
    if sent.returncode == 0 and not appends_only(sent.stdout, data):
        raise Refusal(DOOR_REFUSED, f"отказ: {APPEND_ONLY}")
    print(one_file_commit(cfg, target, data, f"Находка {cfg.project_name}: {path.name}"))
    return OK


COURTESY_CONFIG = "letter-courtesy.yaml"


def words_of(text: str) -> list:
    """Слова строки: без регистра, знаки препинания — пробелы."""
    return re.sub(r"[^\w]+", " ", text.lower()).split()


def courtesy_refusal(cfg: Settings, data: bytes) -> str:
    """Отказ письму, чья первая или последняя строка тела начинается с оборота вежливости
    (список — harness/config/letter-courtesy.yaml): лишние токены. Середина не судится."""
    spec = yaml.safe_load((cfg.project / "harness" / "config" / COURTESY_CONFIG).read_text(encoding="utf-8"))
    phrases = [words_of(x) for x in spec["обороты"]]
    parsed = split_entry(data)
    body = parsed[1] if parsed else data
    lines = [x.strip() for x in body.decode(errors="replace").splitlines()]
    lines = [x for x in lines if x and not x.startswith("#")]
    for line in lines[:1] + lines[-1:]:
        words = words_of(line)
        for phrase in phrases:
            if words[:len(phrase)] == phrase:
                return (f"отказ: письмо между серверами — без приветствий и благодарностей, "
                        f"сразу суть; строка начинается с «{' '.join(phrase)}»")
    return ""


def letter_command(cfg: Settings, to: str, file: str) -> int:
    """Подписанный коммит письма: дерево свежего origin/main + один новый файл
    почта/<адресат>/<ГГГГ-ММ-ДД>-<эта копия>-<суть>.md. Печатает sha; не отправляет.
    Без приветствий и благодарностей — сразу суть."""
    path, data = copy_entry(cfg, file, "письма")
    problem = courtesy_refusal(cfg, data)
    if problem:
        raise Refusal(DOOR_REFUSED, problem)
    if not DIR_FORM.fullmatch(to) or to == cfg.project_name:
        raise Refusal(DOOR_REFUSED, f"отказ: адресат {visible(to)[:80]} — имя другой копии "
                                    "(латиница, цифры, _ и -), не эта копия")
    day, gist = path.name[:10], path.name[11:]
    target = f"почта/{to}/{day}-{cfg.project_name}-{gist}"
    if on_main(cfg, target):
        raise Refusal(DOOR_REFUSED, f"отказ: письмо {target} уже отправлено: отправленное не переписывается, "
                                    "дай письму новое имя")
    print(one_file_commit(cfg, target, data, f"Письмо {cfg.project_name} → {to}: {path.name}"))
    return OK


def send_command(cfg: Settings, sha: str) -> int:
    """Названный коммит, у копии за ним — всё неотправленное. Отказ названному останавливает,
    отказ соседу — нет: он назван, ссылка цела, остальные уходят."""
    require_ready(cfg, ("host", "copy"))
    sent = push_commit(cfg, sha)
    waiting = [kept for kept in unsent(cfg) if kept != sent] if cfg.role == "copy" else []
    code = OK
    for kept in waiting:
        try:
            push_commit(cfg, kept)
        except Refusal as refusal:
            subject = visible(git_text(cfg.clone, "log", "-1", "--format=%s", kept))[:TEXT_MAX]
            print(f"не отправлено, ждёт следующего --отправить: {subject}: {refusal.text}", file=sys.stderr)
            code = refusal.code
    return code


def push_commit(cfg: Settings, sha: str) -> str:
    """Одна отправка через дверь; sha, с которым коммит ушёл."""
    problem = clone_refusal(cfg) or fetch_problem(cfg)
    if not problem and cfg.role == "copy":
        fresh = on_fresh_main(cfg, sha)
        if not fresh:
            print(f"evolution-net --отправить: {sha} уже в сети")
            return sha
        sha = fresh
    if not problem:
        problem = commit_refusal(cfg, sha) if cfg.role == "host" else copy_commit_refusal(cfg, sha)
    if problem:
        raise Refusal(DOOR_REFUSED, f"отказ двери: {problem}")
    # по адресу, а не по имени `origin`: pushurl и прочие перенаправления по имени не действуют
    done = git_run(cfg.clone, "push", "-q", cfg.url, f"{sha}:refs/heads/main",
                   config=net_config(cfg), timeout=cfg.fetch_timeout)
    if done.returncode:
        last = done.stderr.decode(errors="replace").strip().splitlines()[-1:] or ["?"]
        raise Refusal(PUSH_REJECTED, f"push отвергнут: {visible(last[0])[:200]}")
    if cfg.role == "copy" and not network_knows(cfg):
        print(UNKNOWN_COPY.format(name=cfg.project_name))
    print(f"evolution-net --отправить: main = {sha}")
    hook_sent(cfg, sha)
    return sha
