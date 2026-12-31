# Часть scripts/evolution-net.py: читатель --читать: очередь коммитов, замок и проход тика, дерево клона, метка пульса.
# Исполняется в пространстве имён evolution-net.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции или константы в пробе видна каждой части.

# ── читатель --читать ───────────────────────────────────────────────────────

def anchor_sha(cfg: Settings) -> str:
    try:
        value = (cfg.project / "harness" / "config" / "evolution-anchor").read_text(encoding="utf-8").strip()
    except OSError:
        value = ""
    if not SHA_FORM.match(value):
        raise Refusal(NOT_READY, "нет файла якоря harness/config/evolution-anchor")
    return value


def tree_entries(repo: Path, rev: str) -> dict:
    """Путь → (режим, id объекта) всего дерева коммита."""
    raw = git(repo, "ls-tree", "-r", "-z", rev).decode(errors="replace")
    result = {}
    for item in filter(None, raw.split("\0")):
        meta, path = item.split("\t", 1)
        mode, _kind, obj = meta.split()
        result[path] = (mode, obj)
    return result


def tree_blobs(repo: Path, rev: str) -> dict:
    return {path: obj for path, (_mode, obj) in tree_entries(repo, rev).items()}


def is_ancestor(repo: Path, older: str, newer: str) -> bool:
    return git_run(repo, "merge-base", "--is-ancestor", older, newer).returncode == 0


def start_from_anchor(cfg: Settings, anchor: str, trust: str) -> dict:
    """Первый тик: от якоря, если он коммит хозяина (подпись по файлу пакета) и
    предок origin/main; иначе — перепись истории. Пути длиннее потолка в
    состояние не входят."""
    with tempfile.TemporaryDirectory(prefix="evolution-net-") as tmp:
        flag, who = signature(cfg.clone, anchor, host_signers(trust, Path(tmp)))
    if (flag, who) != ("G", trust.split()[0]) or not is_ancestor(cfg.clone, anchor, "refs/remotes/origin/main"):
        alarm(cfg, "перепись истории: якорь не подписан хозяином или не предок origin/main")
        raise Refusal(HISTORY_REWRITTEN, "якорь не принят, суда нет")
    accepted = {p: b for p, b in tree_blobs(cfg.clone, anchor).items() if len(p) <= TEXT_MAX}
    return {"last_seen": anchor, "accepted": accepted, "rejected": [], "carded": {}, "pending": {}}


def judge_queue(cfg: Settings, state: dict, trust: str, cards: bool = True) -> tuple[int, int, int]:
    """Судит коммиты очереди ПО ОДНОМУ против первого родителя: отвергнутый не
    останавливает очередь, а `last_seen` идёт за каждым судимым. `cards=False` —
    догон перед ответом хозяина: принятое растёт, очередь карточек не трогается."""
    queue = git_text(cfg.clone, "rev-list", "--reverse", "--first-parent",
                     f"{state['last_seen']}..refs/remotes/origin/main").split()[:cfg.max_commits]
    judged = taken = 0
    seen = {r["sha"] for r in state["rejected"]}
    for sha in queue:
        parent = git_text(cfg.clone, "rev-list", "--parents", "-n1", sha).split()[1]
        verdict = judge(cfg.clone, parent, sha, state["accepted"], cfg, trust)
        judged += 1
        if verdict.ok:
            taken += 1
            state["accepted"] = apply(state["accepted"], verdict.changes)
            if cards:
                (note_mail if cfg.role == "copy" else note_cards)(cfg, state, verdict, sha)
        elif sha not in seen:
            state["rejected"].append({"sha": sha, "why": verdict.why, "alarmed": False})
            log_line(cfg, f"отвергнут {sha} {verdict.why}")
        state["last_seen"] = sha
    return judged, taken, judged - taken


CLOSED_STATUSES = ("сделано", "дубль")   # спека §3.1 п.6: хозяин закрыл находку полем статус


def needs_card(cfg: Settings, state: dict, path: str, sha: str) -> bool:
    """Нужна ли принятой записи карточка. Находка, закрытая статусом во фронтматтере,
    карточки не получает и помечается обработанной, чтобы не вернуться ни в очередь,
    ни в следующий тик."""
    if not is_card_path(path, cfg.project_name) or path in state["carded"]:
        return False
    blob = state["accepted"].get(path)
    if blob and entry_fields(cfg.clone, blob, cfg.max_entry).get("статус") in CLOSED_STATUSES:
        state["carded"][path] = sha
        return False
    return True


def note_cards(cfg: Settings, state: dict, verdict: Verdict, sha: str) -> None:
    """Очередь карточек живёт в состоянии: остаток сверх потолка тика не теряется."""
    pending = state["pending"]
    for change in verdict.changes:
        if change.status == "D":
            pending.pop(change.path, None)
        elif change.status == "M" and change.path in state["carded"] and not verdict.host:
            note_addition(cfg, state, change, sha)
        elif needs_card(cfg, state, change.path, sha):
            pending.setdefault(change.path, [sha, verdict.signer])


def queue_uncarded(cfg: Settings, state: dict) -> None:
    """Принятая находка без карточки получает её, откуда бы она ни взялась в
    `accepted` (дерево якоря, первый якорь, пропущенный тик): карточки заводятся
    по состоянию, а не только по диффу очередного коммита."""
    for path in state["accepted"]:
        if needs_card(cfg, state, path, state["last_seen"]):
            state["pending"].setdefault(path, [state["last_seen"], "?"])


def raise_alarm_once(cfg: Settings, state: dict) -> None:
    """Сводная тревога тика: одна строка на все новые отказы, а не по строке на sha."""
    fresh = [r for r in state["rejected"] if not r["alarmed"]]
    if fresh:
        alarm(cfg, f"отвергнуто новых коммитов: {len(fresh)} ({', '.join(r['sha'][:12] for r in fresh)}), "
                   "причины и полные sha — в журнале evolution-net.log")
        for record in fresh:
            record["alarmed"] = True


def poll_jitter() -> None:
    """Случайный сон в начале тика: копии с одним кроном не бьют по хостингу в одну секунду."""
    top = float(os.environ.get("EVOLUTION_POLL_JITTER_MAX_S", "12"))
    if top > 0:
        time.sleep(random.uniform(0, top))


def take_tick_lock(cfg: Settings) -> tuple:
    """(замок, занят). Замок тика без ожидания: при минутном кроне медленный тик иначе
    копил бы процессы. Дескриптор с O_CLOEXEC (умолчание Python) в git-потомков не утекает.
    Каталог состояния создаётся до замка: первый тик установки без него шёл бы без замка,
    и следующий минутный тик наложился бы на его долгий первый fetch."""
    ensure_state_dir(cfg)   # до замка: замку нужен свой каталог
    handle = open(cfg.state.parent / "evolution-net.lock", "w")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None, True
    return handle, False


def read_tick(cfg: Settings) -> int:
    """Тик; занесённый на «Да» ключ даёт второй проход: якорь хозяина принимается и
    карточки на перечитанное заводятся сразу, а не следующим тиком."""
    require_ready(cfg, ("host", "copy"))
    lock, busy = take_tick_lock(cfg)   # держится до выхода из функции
    if busy:
        return OK
    poll_jitter()
    code, entered = read_pass(cfg)
    if code == OK and entered:
        code, _ = judge_pass(cfg, host_line(cfg), load_state(cfg))
    if code == OK:
        show_letters(cfg)
        touch_mark()
    return code


def remote_sha(cfg: Settings) -> str:
    """Голова main на хостинге одним лёгким запросом; пусто — не узнали (тогда идёт полный fetch,
    и он сам назовёт причину)."""
    try:
        done = git_run(cfg.clone, "ls-remote", cfg.url, "refs/heads/main",
                       timeout=cfg.fetch_timeout, config=net_config(cfg))
    except subprocess.TimeoutExpired:
        return ""
    fields = done.stdout.decode(errors="replace").split()
    return fields[0] if done.returncode == 0 and fields else ""


def read_pass(cfg: Settings) -> tuple[int, bool]:
    trust = host_line(cfg)
    state = load_state(cfg)
    refuse_redirect(cfg)   # ls-remote читает тот же конфиг клона: подмена адреса ловится до него
    # Без сдвига sha тяжёлый fetch не нужен; остальное (очередь, ответы владельца, толчки)
    # живёт от состояния, а не от новых коммитов, и идёт своим чередом.
    moved = not (state.get("last_seen") and remote_sha(cfg) == state["last_seen"])
    return judge_pass(cfg, trust, state, moved)


def judge_pass(cfg: Settings, trust: str, state: dict, moved: bool = False) -> tuple[int, bool]:
    """Суд и хвост прохода; moved — на хостинге сдвиг, нужен fetch. Второй проход тика
    зовёт её без fetch: первый только что получил всё."""
    anchor = "" if state.get("last_seen") else anchor_sha(cfg)
    if moved:
        fetch(cfg)
    if anchor:
        state = start_from_anchor(cfg, anchor, trust)
    elif not is_ancestor(cfg.clone, state["last_seen"], "refs/remotes/origin/main"):
        alarm(cfg, "перепись истории: last_seen не предок origin/main, чтение остановлено")
        return HISTORY_REWRITTEN, False
    state.setdefault("pending", {})
    judged, taken, refused = judge_queue(cfg, state, trust)
    if cfg.role == "copy":
        return finish_copy_pass(cfg, state, (judged, taken, refused))
    rejudge_listed(cfg, state, trust)
    ask_about_keys(cfg, state)
    queue_uncarded(cfg, state)
    # Ждущий путь мог уйти из accepted мимо note_cards: догон хозяина судит без очереди.
    waiting = {p: v for p, v in state["pending"].items() if p not in state["carded"] and p in state["accepted"]}
    batch = dict(list(waiting.items())[:cfg.max_cards])
    try:
        made = write_cards(cfg, batch, state["accepted"]) if batch else 0
    except cards.LockBusy as busy:
        log_line(cfg, f"карточки ждут следующего тика: лок карты занят ({busy})")
        made, batch = 0, {}
    state["carded"].update({p: v[0] for p, v in batch.items()})
    state["pending"] = {p: v for p, v in waiting.items() if p not in batch}
    report_additions(cfg, state)
    raise_alarm_once(cfg, state)
    state["checked_at"] = now_stamp()
    state.pop("first", None)   # читатель принял своё: --первый больше не повторить
    save_state(cfg, state)
    entered = enter_approved_keys(cfg, state, trust)
    if entered:
        save_state(cfg, state)
    lay_tree_or_alarm(cfg, state["accepted"])
    print(f"evolution-net --читать: судимо {judged}, принято {taken}, отвергнуто {refused}, карточек {made}")
    return OK, entered


def lay_accepted_tree(cfg: Settings, accepted: dict) -> None:
    """Рабочее дерево клона = принятое. Читающие (check-typical-copy, check-public-clean,
    люди) берут файлы из дерева, а fetch двигает только refs/remotes/origin/main; голый
    checkout origin/main положил бы рядом с принятым и отвергнутые коммиты, поэтому
    индекс строится из `accepted`, как в build_host_commit. Отслеживавшееся раньше,
    но не принятое, убирается; неотслеживаемое не трогаем. refs/heads/main не двигаем.
    filter.* в конфиге клона (исполнил бы чужой код при выкладке) отвергает read_pass до суда.
    Крон зовёт это раз в минуту: `read-tree -m` сохраняет stat у путей с тем же блобом, а
    `checkout-index -u` пишет свежий stat, поэтому неизменные файлы не переписываются."""
    before = git(cfg.clone, "ls-files", "-z").decode(errors="surrogateescape").split("\0")
    git(cfg.clone, "read-tree", "-m", tree_of(cfg, accepted))
    git(cfg.clone, "checkout-index", "-a", "-f", "-u")
    for path in filter(None, before):
        if path not in accepted:
            (cfg.clone / path).unlink(missing_ok=True)


def lay_tree_or_alarm(cfg: Settings, accepted: dict) -> None:
    """Неудачная выкладка не роняет проход: суд и состояние уже сохранены."""
    try:
        lay_accepted_tree(cfg, accepted)
    except (GitError, OSError) as error:
        alarm(cfg, f"дерево клона не выложено: {error}")


def finish_copy_pass(cfg: Settings, state: dict, counts: tuple) -> tuple[int, bool]:
    """Хвост тика копии: входящие и толчок; карточек, вопросов о ключах и дописок нет."""
    delivered = deliver_mail(cfg, state)
    report_letters(cfg, state)
    raise_alarm_once(cfg, state)
    state["checked_at"] = now_stamp()
    state.pop("first", None)
    save_state(cfg, state)
    lay_tree_or_alarm(cfg, state["accepted"])
    call_hooks(cfg, state.get("letter_hook") or [], lambda: save_state(cfg, state))
    print("evolution-net --читать: судимо {}, принято {}, отвергнуто {}, писем {}".format(*counts, delivered))
    return OK, False


def touch_mark() -> None:
    """Метка пульса «тик прошёл»: задание evolution-net-reader стоит в расписании,
    и без метки его смерть не видел бы сторож меток. Ставится только удачным
    тиком — отказ подряд и есть та смерть, о которой сторож должен сказать."""
    try:
        directory = Path(heartbeat_dir())
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "evolution-net").touch()
    except OSError:
        pass   # пульс не вправе ронять тик, уже сохранивший состояние
