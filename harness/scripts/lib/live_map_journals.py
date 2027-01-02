# Часть scripts/live-map.py: чтение журналов, токены и машина.
# Исполняется в пространстве имён live-map.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции сборщика в пробе видна каждой части.


# --- чтение журналов ----------------------------------------------------------

def readable(entry):
    return entry.get("kind") not in ("sample", "registry") and entry.get("time_kind") not in (None, "none")


def read_complete(fh, offset):
    """Целые строки с offset → (строки, конец последней целой, прочитано байт).
    Недописанная строка остаётся до следующего раза."""
    fh.seek(offset)
    data = fh.read()
    cut = data.rfind(b"\n") + 1
    return data[:cut].decode("utf-8", "replace").splitlines(), cut, len(data)


def read_journal(name, entry, cursor):
    """Новые строки журнала с курсора (inode, смещение). Журнал без курсора — хвост
    256 КиБ: и в первый запуск, и когда запись добавили к уже большому файлу.
    Смена inode или усечение — чтение с нуля."""
    path = events.journal_file(entry)
    try:
        st = os.stat(path)
    except OSError:
        return None
    ino, offset = cursor.get(name) or (st.st_ino, max(0, st.st_size - FIRST_READ_TAIL))
    if ino != st.st_ino or offset > st.st_size:
        offset = 0
    with open(path, "rb") as fh:
        lines, cut, nbytes = read_complete(fh, offset)
    if name not in cursor and offset > 0:
        lines = lines[1:]      # хвост начался посреди строки
    cursor[name] = (st.st_ino, offset + cut)
    return lines, nbytes


def read_new(journals, cursor):
    found, size, count = [], 0, 0
    for name, entry in journals.items():
        # Токены считает отдельный отсчёт часа, не лента событий; свой журнал
        # запусков мигал бы в channel каждую минуту.
        if not readable(entry) or TOKEN_JOURNAL.fullmatch(name) or name == OWN_JOURNAL:
            continue
        got = read_journal(name, entry, cursor)
        if got is None:
            continue
        lines, nbytes = got
        count += 1
        size += nbytes
        found.extend((name, ev) for ev in events.iter_journal_events(name, entry, lines))
    return found, size, count


def read_day_back(journals, cursor):
    """События из хвоста (DAY_BACK_BYTES) каждого читаемого журнала; курсор журнала
    ставится на конец прочитанных целых строк."""
    found = []
    for name, entry in journals.items():
        if not readable(entry) or TOKEN_JOURNAL.fullmatch(name) or name == OWN_JOURNAL:
            continue
        try:
            path = events.journal_file(entry)
            st = os.stat(path)
            start = max(0, st.st_size - DAY_BACK_BYTES)
            with open(path, "rb") as fh:
                lines, cut, _ = read_complete(fh, start)
        except OSError:
            continue
        if start > 0:
            lines = lines[1:]      # хвост начался посреди строки
        cursor[name] = (st.st_ino, start + cut)
        found.extend((name, ev) for ev in events.iter_journal_events(name, entry, lines))
    return found


# --- токены и машина ----------------------------------------------------------

def month_entry(journals, name, sources):
    """Запись журнала токенов месяца; нет записи, но есть файл — по образцу
    последней записи семейства, чтобы в первый день месяца полоса не гасла."""
    if journals.get(name):
        return journals[name]
    family = sorted(n for n in journals if TOKEN_JOURNAL.fullmatch(n))
    if family and (Path(events.log_dir()) / f"{name}.jsonl").exists():
        sources.append({"имя": name, "беда": f"запись месяца по образцу {family[-1]}"})
        return dict(journals[family[-1]], file=f"{name}.jsonl")
    sources.append({"имя": name, "беда": "нет записи месяца или файла"})
    return None


def token_rows(name, entry, lines):
    """Строки журнала токенов → [время, сумма n_fields]: в состоянии лежит час, не месяц."""
    fields = entry.get("n_fields") or []
    return [[e.time.isoformat(), sum(int(e.data.get(f) or 0) for f in fields)]
            for e in events.iter_journal_events(name, entry, lines)]


def last_hour(rows):
    """Строки за 60 мин до последней, а не до «сейчас»: отставший журнал
    не должен показывать ноль вместо последнего известного расхода."""
    if not rows:
        return rows
    last = max(parse_ts(t) for t, _ in rows)
    return [r for r in rows if last - parse_ts(r[0]) < HOUR]


def read_hour_back(name, entry, fh, size):
    """Первый проход журнала токенов: месяц — десятки МБ, а нужен час. Читает с
    конца блоками по 256 КиБ, пока не встретит строку старше часа от последней.
    → (строки часа, конец последней целой строки, прочитано байт)."""
    pos = max(0, size - FIRST_READ_TAIL)
    fh.seek(pos)
    block = fh.read()
    nbytes, end = len(block), pos + block.rfind(b"\n") + 1
    block, rows = block[:end - pos], []
    while True:
        carry = b""
        if pos > 0:
            carry, _, block = block.partition(b"\n")    # первая строка блока — обрывок
        rows = token_rows(name, entry, block.decode("utf-8", "replace").splitlines()) + rows
        if pos == 0 or len(last_hour(rows)) < len(rows):
            return last_hour(rows), end, nbytes
        start = max(0, pos - FIRST_READ_TAIL)
        fh.seek(start)
        block = fh.read(pos - start) + carry
        nbytes, pos = nbytes + pos - start, start


def same_file(saved, name, st):
    return saved.get("name") == name and saved.get("ino") == st.st_ino and saved.get("offset", 0) <= st.st_size


def busy_slots(total):
    """Занятые места пула тяжёлых прогонов: flock, который держит чужой процесс."""
    busy = 0
    for k in range(1, total + 1):
        path = Path(events.log_dir()) / "heavy-slots" / f"{k}.lock"
        try:
            with open(path, "a") as fh:
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(fh, fcntl.LOCK_UN)
                except OSError:
                    busy += 1
        except OSError:
            pass
    return busy


def machine():
    with open(os.environ.get("LIVE_MAP_LOADAVG") or "/proc/loadavg") as fh:
        load1 = float(fh.read().split()[0])
    total = setting("HEAVY_SLOTS", 4)
    return {"load1": load1, "ядер": os.cpu_count(), "места": {"занято": busy_slots(total), "всего": total}}
