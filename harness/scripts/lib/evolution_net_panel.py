# Часть scripts/evolution-net.py: снимок переписки серверов для экрана панели.
# Исполняется в пространстве имён evolution-net.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции или константы в пробе видна каждой части.

# ── переписка для панели ────────────────────────────────────────────────────
#
# Служба панели домашнего каталога не видит, поэтому письма ей кладёт тик читателя. Тексты едут как есть:
# секреты и адреса закрывает сама панель, одной маской на все свои ответы.

PANEL_LETTERS = "server-letters.json"
PANEL_LETTERS_SEAL = "panel-letters-seal.json"
PANEL_LETTERS_MAX = 6000        # новейшие; сколько осталось за ними, снимок называет
EVERYONE = "все"
LETTER_TITLE_MAX = 160
SECONDS_IN_DAY = 86400


def read_blobs(repo: Path, wanted: list) -> dict:
    """{объект: байты} одним вызовом: писем тысячи, вызов на каждое — минуты."""
    raw, result, at = git(repo, "cat-file", "--batch", input="".join(f"{obj}\n" for obj in wanted).encode()), {}, 0
    for obj in wanted:
        end = raw.index(b"\n", at)
        size = int(raw[at:end].split()[2])
        result[obj] = raw[end + 1:end + 1 + size]
        at = end + 1 + size + 1
    return result


def letter_history(cfg: Settings) -> dict:
    """{путь: секунда коммита, который его добавил} в порядке прихода. Порядок держит история, а не часы отправителя."""
    log = git_text(cfg.clone, "log", "--reverse", "--first-parent", "--diff-filter=A", "--no-renames", "--name-only",
                   "--format=%x00%ct", "refs/remotes/origin/main", "--", "почта", "находки", "рассылка", config=("core.quotepath=false",))
    history = {}
    for part in filter(None, log.split("\0")):
        stamp, *paths = part.splitlines()
        for path in filter(None, paths):
            history.pop(path, None)         # путь удалили и добавили заново: его место — новое
            history[path] = int(stamp)
    return history


def readable(data: bytes) -> str:
    """То же, что visible, но со строками и на мегабайтах: негодные знаки ищутся в наборе знаков письма, а не в каждой букве."""
    text = "\n".join(data.decode(errors="replace").replace("\t", "    ").splitlines())
    return text.translate({ord(ch): None for ch in set(text) - {"\n"} if not visible(ch)})


def shown_text(data: bytes) -> tuple[str, str, str]:
    """(тема, текст, ответ получателя) без управляющих знаков: письмо пишет другой сервер."""
    fields, body = split_entry(data) or ([], data)
    lines = readable(body).split("\n")
    heading = next((line for line in lines if line.startswith("# ")), None)
    if heading:
        lines.remove(heading)
    title = (heading or "")[2:].strip() or next((line.strip(" *_>-") for line in lines if line.strip(" *_>-") and not line.startswith("#")), "")
    answer, inside = [], False
    for line in readable(b"\n".join(fields)).split("\n"):
        inside = line.startswith("ответ:") or inside and line.startswith((" ", "\t"))
        if inside:
            answer.append(line.removeprefix("ответ:").strip().strip("\"'|>"))
    if len(title) > LETTER_TITLE_MAX:        # по слову: половину ключа маска панели не узнала бы
        title = title[:LETTER_TITLE_MAX].rsplit(" ", 1)[0]
    return title, "\n".join(lines).strip(), " ".join(filter(None, answer))


def letter_place(path: str, sender_of, names: set, host: str) -> tuple | None:
    """(вид, от, кому) записи сети; патч, пустой держатель и имя не по форме — None. Ящик без страницы сервера — хозяйский."""
    root, *middle, name = path.split("/")
    if root == "почта" and len(middle) == 1 and MAIL_FORM.fullmatch(name):
        sender = sender_of(name[11:])
        return "письмо", host if sender == HOST_BOX else sender, middle[0] if middle[0] in names else host
    if root == "находки" and len(middle) == 1 and FILE_FORM.fullmatch(name):
        return "отчёт" if UPDATER_FINDING.match(name) else "находка", middle[0], host
    if root == "рассылка" and not middle and name.endswith(".md"):
        return "рассылка", host, EVERYONE
    return None


def waiting_everywhere(cfg: Settings, servers: set, read, history: dict) -> dict:
    """{путь: день} писем, которые ждут ответа своего получателя: тот же счёт, что у --без-ответа, от имени каждого сервера."""
    since = time.time() - LETTER_OLD_DAYS * SECONDS_IN_DAY
    order = {path: number for number, (path, stamp) in enumerate(history.items(), 1) if stamp >= since}
    found = {}
    for name in servers:
        as_server = cfg if name == cfg.project_name else cfg._replace(project_name=name, role="copy")
        found.update({path: day for day, _sender, path, outside in waiting_letters(as_server, read, order) if not outside})
    return found


def panel_letters(cfg: Settings, accepted: dict) -> dict:
    """Снимок: серверы и принятые судом письма по порядку прихода. Ждать ответа можно от сервера с действующим ключом и от
    хозяина: переименованная копия своего прежнего ящика не читает."""
    blobs = {path: obj for path, obj in accepted.items() if path.startswith(("почта/", "находки/", "рассылка/"))}
    pages = {Path(path).stem for path in accepted if path.startswith("серверы/") and path.endswith(".md")}
    hosts = host_names(cfg, accepted, pages)
    host = cfg.project_name if cfg.role == "host" else next(iter(hosts)) if len(hosts) == 1 else HOST_BOX
    sender_of = sender_judge(pages | hosts)
    history, texts = letter_history(cfg), read_blobs(cfg.clone, sorted(set(blobs.values())))
    main = tree_blobs(cfg.clone, "refs/remotes/origin/main")
    read = lambda path: texts[main[path]] if main[path] in texts else blob_bytes(cfg.clone, main[path])  # noqa: E731
    waiting = waiting_everywhere(cfg, pages - hosts | {cfg.project_name}, read, history)
    border = (datetime.date.today() - datetime.timedelta(days=LETTER_OLD_DAYS)).isoformat()
    place_in_time = {path: number for number, path in enumerate(history)}
    letters, now = [], int(time.time())
    for path in sorted(blobs, key=lambda path: (place_in_time.get(path, -1), path)):
        place = letter_place(path, sender_of, pages, host)
        if place is None:
            continue
        title, text, answer = shown_text(texts[blobs[path]])
        kind, sender, box = place
        letters.append({"id": hashlib.sha256(path.encode()).hexdigest()[:16], "вид": kind, "от": sender, "кому": box,
                        "когда": min(history.get(path, now), now), "тема": title, "текст": text, "ответ": answer,
                        "ждёт": None if path not in waiting else "давно" if waiting[path] < border else "сейчас"})
    kept = letters[-PANEL_LETTERS_MAX:]
    return {"я": cfg.project_name, "серверы": sorted(pages | {host}), "старше": len(letters) - len(kept), "письма": kept}


def show_letters(cfg: Settings) -> None:
    """Снимок пересобирается, когда сменились письма, день или код; иначе обновляется только его время — по нему панель
    видит, что читатель жив. Нет каталога панели — некому показывать. Сбой снимка тика не роняет."""
    target = Path(panel_state_dir()) / PANEL_LETTERS
    if not target.parent.is_dir():
        return
    seal_file = cfg.state.parent / PANEL_LETTERS_SEAL
    try:
        accepted = load_state(cfg)["accepted"]
        seal = hashlib.sha256(json.dumps([git_text(cfg.clone, "rev-parse", "refs/remotes/origin/main"), sorted(accepted.items()),
                                          datetime.date.today().isoformat(), cfg.role, cfg.project_name,
                                          *PART_TEXTS.values()]).encode()).hexdigest()
        # В каталог пишет и учётка панели: ссылка или её файл вместо снимка собираются заново.
        own = target.is_file() and not target.is_symlink() and target.lstat().st_uid == os.getuid()
        if own and paper_versions.read_json(seal_file).get("seal") == seal:
            os.utime(target, follow_symlinks=False)
            return
        events.atomic_write(str(target), json.dumps(panel_letters(cfg, accepted), ensure_ascii=False), 0o640)
        paper_versions.write_json(seal_file, {"seal": seal})
    except (GitError, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        log_line(cfg, f"переписка для панели не собрана: {type(error).__name__}: {visible(str(error))[:TEXT_MAX]}")
