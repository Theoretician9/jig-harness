# Часть scripts/status-report.py: исполняется в его пространстве имён.
# Источники вне журнала: очередь, метка доставки, коммиты карточек, шаги машины.


def is_open(card_id: str, tasks: dict, taken: set) -> bool:
    """Карточка ждёт работы: есть в карте, не показана выше (taken — семьи показанных) и не сдана."""
    task = tasks.get(card_id)
    return bool(task) and card_id not in taken and task.get("status") not in FINISHED_CARD_STATUSES


def next_cards(queue_text: str, dev_map: dict, taken: set) -> list:
    """Название первой открытой карточки очереди, кроме взятой сейчас («сейчас делаем: <id> — …»).
    Начатая (wip) тоже следующая: её никто не ведёт выше, а первые десять очереди обычно начаты."""
    tasks = card_index(dev_map)
    current = re.search(r"^сейчас делаем:\s*(\S+)\s+—", queue_text, re.MULTILINE)
    skip = current.group(1) if current else ""
    ids = re.findall(r"^\s*\d+\.\s+(\S+)\s+·", queue_text, re.MULTILINE)
    return [clean_desc(short_title(tasks[cid])) for cid in ids
            if cid != skip and is_open(cid, tasks, taken)][:NEXT_MAX]


def next_batch(batches_text: str, dev_map: dict, taken: set) -> list:
    """Первая пачка вывода `work-queue.py --пачки` с открытыми карточками — строкой «пачка из N: <первая>».
    Одиночки пачкой не считаются."""
    tasks = card_index(dev_map)
    for line in batches_text.splitlines():
        head, sep, ids = line.rpartition(": ")
        if not sep or head.startswith(("пачек", "одиночки")):
            continue
        members = [cid for cid in (s.strip() for s in ids.split(",")) if is_open(cid, tasks, taken)]
        if members:
            title = clean_desc(short_title(tasks[members[0]]))
            return [BATCH_LINE.format(count=len(members), title=title)]
    return []


def queue_text_of(given: str | None, map_path: Path, mode: str) -> str | None:
    """Вывод `work-queue.py <карта> <mode>` или файла given; None — недоступен (упал, завис, не читается)."""
    if given:
        try:
            return Path(given).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
    try:
        done = subprocess.run([sys.executable, str(HERE / "work-queue.py"), str(map_path), mode],
                              capture_output=True, text=True, timeout=60)
    except (subprocess.TimeoutExpired, OSError):
        return None
    return done.stdout if done.returncode == 0 else None


def upcoming_lines(args, map_path: Path, dev_map: dict, taken: set) -> tuple:
    """(строки ДАЛЬШЕ, запасная строка): карточка очереди; нет — первая пачка; нет и её — «очередь пуста».
    Очередь из файла без файла пачек — пачек нет: стенд не зовёт настоящую очередь."""
    queue_text = queue_text_of(args.queue, map_path, "--порядок")
    if queue_text is None:
        return [], QUEUE_UNAVAILABLE
    found = next_cards(queue_text, dev_map, taken)
    if not found and (args.batches or not args.queue):
        batches = queue_text_of(args.batches, map_path, "--пачки")
        found = next_batch(batches, dev_map, taken) if batches is not None else []
    return found, QUEUE_EMPTY


def parse_iso(text: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(text.strip())
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def read_mark(path: Path) -> datetime | None:
    try:
        return parse_iso(path.read_text(encoding="utf-8"))
    except OSError:
        return None


def write_atomic(path: Path, text: str) -> None:
    """Файл через временный: читатель не увидит половину строки."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # Уникальное имя: два параллельных вызова не топчут общий временный файл.
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def write_mark(path: Path, moment: str) -> None:
    write_atomic(path, moment + "\n")


def read_keys(path: Path) -> set:
    try:
        return set(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return set()


def commit_carry(log_dir: str) -> None:
    """Доставка подтверждена: не влезшие в последнюю сборку задачи становятся несообщёнными до показа.
    Сборки не было — переносить нечего, прежний carry остаётся."""
    pending = Path(log_dir) / PENDING_NAME
    if pending.is_file():
        write_atomic(Path(log_dir) / CARRY_NAME, pending.read_text(encoding="utf-8"))


def card_commits(project: str, since: datetime) -> dict:
    """Карточка → коммиты после среза с её трейлером «Dev-Map: <id>», новые первыми. Коммит без трейлера
    ничьей работой не считается."""
    # Срез — в коде, не в `--since`: git обрывает обход на первом старом коммите, а даты в истории бывают не по порядку.
    log = git_output(project, "log", "--grep=^Dev-Map:", "--name-only", "--format=%x01%ct%x02%s%x02%b%x02")
    found = {}
    for record in log.split("\x01")[1:]:
        stamp, subject, body, files = record.split("\x02", 3)
        # Служебная запись карты (правит один dev-map.yaml) — не работа над задачей.
        if files.split() == [MAP_FILE]:
            continue
        commit = Commit(datetime.fromtimestamp(int(stamp), timezone.utc), human_subject(subject))
        if commit.ts < since:
            continue
        for card_id in DEV_MAP_TRAILER.findall(body):
            found.setdefault(card_id, []).append(commit)
    return found


def family_commits(root: str, cards: dict, commits: dict) -> list:
    """Коммиты всей семьи карточек, новые первыми."""
    every = [c for key, found in commits.items() if family_root(key, cards) == root for c in found]
    return sorted(every, key=lambda c: c.ts, reverse=True)


def human_subject(subject: str) -> str:
    """Тема коммита без id карточки и служебного слова plan: владельцу они ничего не говорят."""
    # Скобки, где был только id, пустеют: «(hr.x)» → «()» читается как обрыв.
    bare = EMPTY_BRACKETS.sub("", re.sub(r"\bplan\b", "", CARD_ID.sub("", subject)))
    return re.sub(r"\s+", " ", bare).strip(" :,-")


def local_clock(moment: datetime) -> str:
    return moment.astimezone().strftime("%H:%M")


def release_steps(build_dir: str, since: datetime) -> list:
    """Теги публичной сборки после среза: тег ставит publish.sh только после отправки ветки."""
    fresh = release_tags.created_tags(build_dir)
    fresh = [(name, moment) for name, moment in fresh if moment > since]
    if not fresh:
        return []
    return [STEP_RELEASE.format(tags=", ".join(name for name, _ in fresh), clock=local_clock(fresh[-1][1]))]


def merged_steps(log_dir: str, since: datetime) -> list:
    """Слитые ветки после среза — события «mq.слито» журнала очереди слияния."""
    count = sum(1 for row in read_rows(Path(log_dir) / MERGE_JOURNAL)
                if row.get("event") == MERGED_EVENT and parse_time(row.get("ts")) > since)
    return [STEP_MERGED.format(count=count)] if count else []


def letter_steps(clone: str, own: str, since: datetime) -> list:
    """Письма, ушедшие копиям после среза: файлы почта/<кому>/…, добавленные коммитами этой копии на main
    общего репозитория (main клона обновляет читатель сети). Входящее и находки — не письма."""
    if not own:
        return []
    log = git_output(clone, "-c", "core.quotepath=off", "log", "refs/remotes/origin/main",
                     "--diff-filter=A", "--name-only", "--format=%x01%ct%x02%an")
    whom = []
    for record in log.split("\x01")[1:]:
        head, _, names = record.partition("\n")
        stamp, _, author = head.partition("\x02")
        if author != own or not stamp.isdigit() or datetime.fromtimestamp(int(stamp), timezone.utc) <= since:
            continue
        for parts in (name.split("/") for name in names.splitlines()):
            if len(parts) > 2 and parts[0] == MAIL_ROOT and parts[1] != own:
                whom.append(parts[1])
    names = ", ".join(dict.fromkeys(sorted(whom)))
    return [STEP_LETTERS.format(count=len(whom), whom=names)] if whom else []


def work_steps(conf: dict, log_dir: str, own: str, since: datetime) -> list:
    """Сделанные шаги машины после среза — выпуск, слияния, письма; по строке на вид."""
    clone = os.path.expanduser(str(conf.get("EVOLUTION_DIR") or "").strip())
    return (release_steps(str(conf.get("PUBLIC_BUILD_DIR") or "").strip(), since)
            + merged_steps(log_dir, since) + letter_steps(clone, own, since))
