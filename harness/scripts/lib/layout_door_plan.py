# Часть scripts/layout-door.py: разбор плана и сличение его с проектом.
# Исполняется в пространстве имён layout-door.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции двери в пробе видна каждой части.


class Entry:
    __slots__ = ("group", "src", "rel", "dst", "state", "blob_new", "blob_old", "mode")

    def __init__(self, group: str, src: str, rel: str, dst: str) -> None:
        self.group, self.src, self.rel, self.dst = group, src, rel, dst
        self.state = "new"
        self.blob_new = ""
        self.blob_old = ""
        self.mode = 0

    @property
    def needs_copy(self) -> bool:
        return self.state == "differs" and self.group != REBUILT_GROUP

    @property
    def writes(self) -> bool:
        return self.state not in ("same", "held")


class Trouble:
    """Беда хода 1: короткая причина для первой строки и подробные строки."""

    def __init__(self, short: str, details: list | None = None) -> None:
        self.short = short
        self.details = details or [short]


def blob(path: str) -> str:
    """То же, что `git hash-object <path>`, без git."""
    return layout_manifest.git_blob(path)


def write_journal_line(fd: int, text: str) -> None:
    """Короткая запись «удаётся» без явной сверки числа байт (замер 19.10)."""
    data = (text + "\n").encode("utf-8")
    try:
        written = os.write(fd, data)
    except OSError as error:
        raise OSError(f"журнал не записан: {os.strerror(error.errno)}") from None
    if written != len(data):
        raise OSError(f"журнал не записан: записано {written} из {len(data)} байт")
    flush_to_disk(fd)


# Стенд самотеста живёт минуты: сброс каждого из тысячи файлов на диск — 18 с из 20 с двери.
# Пробному обрыву он не нужен: SIGKILL не теряет записанного, его теряет отказ питания.
DURABLE = os.environ.get("HARNESS_SELFTEST") != "1"


def flush_to_disk(fd: int) -> None:
    if DURABLE:
        os.fsync(fd)


def copy_to_archive(src: str, dst_in_archive: str) -> str:
    """Копия с режимом и временем; blob считается по ФАЙЛУ копии, не по источнику."""
    os.makedirs(os.path.dirname(dst_in_archive), exist_ok=True)
    shutil.copy2(src, dst_in_archive)
    with open(dst_in_archive, "rb") as copy:
        flush_to_disk(copy.fileno())
    return blob(dst_in_archive)


def is_inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def files_noun(count: int) -> str:
    tail = count % 100
    if tail % 10 == 1 and tail != 11:
        return "файл"
    if 2 <= tail % 10 <= 4 and not 12 <= tail <= 14:
        return "файла"
    return "файлов"


def plural_files(count: int) -> str:
    noun = files_noun(count)
    return f"{count} {noun} {'отличается' if noun == 'файл' else 'отличаются'} от пакета"


def parse_plan(raw: bytes) -> list:
    return [record for record in raw.decode("utf-8").split("\0") if record]


def nearest_existing(path: str) -> str:
    while not os.path.lexists(path):
        path = os.path.dirname(path)
    return path


def classify(record: str, project: str, project_real: str, troubles: list, absent: list,
             unplaced: list):
    """Одна запись плана → Entry или None (беда названа, запись выпала или ушла в absent)."""
    fields = record.split("\t")
    if len(fields) != 3 or "\n" in record:
        troubles.append(Trouble(f"запись плана разобрать нельзя: {record!r}"))
        return None
    group, src, rel = fields
    parts = rel.split("/")
    if rel.startswith("/") or ".." in parts or not rel:
        troubles.append(Trouble(f"за проектом: {rel}"))
        return None
    if src == "-":
        absent.append((group, rel))
        return None
    if os.path.islink(src):
        print(f"источник — ссылка, не положен: {src}")
        unplaced.append(rel)
        return None
    if not os.path.isfile(src):
        troubles.append(Trouble(f"источник не обычный файл: {src}"))
        return None
    dst = os.path.join(project, rel)
    parent = os.path.realpath(nearest_existing(os.path.dirname(dst)))
    if not is_inside(parent, project_real):
        troubles.append(Trouble(f"за проектом: {rel}"))
        return None
    if not os.path.isdir(parent):
        troubles.append(Trouble(f"родитель назначения не каталог: {rel}"))
        return None
    entry = Entry(group, src, rel, dst)
    try:
        readable = read_state(entry, troubles)
    except OSError as error:
        # Код 1 значит «сбой середины»; нечитаемый файл — отказ до записи, проект цел.
        troubles.append(Trouble(f"не читается: {error.filename}: {os.strerror(error.errno)}"))
        return None
    return entry if readable else None


def read_state(entry: Entry, troubles: list) -> bool:
    """Сличает источник с назначением; нечитаемое поднимает OSError. False — беда названа."""
    entry.blob_new = blob(entry.src)
    entry.mode = stat.S_IMODE(os.stat(entry.src).st_mode)
    if not os.path.lexists(entry.dst):
        return True
    if not stat.S_ISREG(os.lstat(entry.dst).st_mode):
        troubles.append(Trouble(f"назначение не обычный файл: {entry.rel}"))
        return False
    entry.blob_old = blob(entry.dst)
    entry.state = "same" if entry.blob_old == entry.blob_new else "differs"
    return True


def check_remnants(destinations: list, troubles: list) -> list:
    """Остаток оборванной раскладки: имя зарезервировано за дверью, данных в нём нет."""
    notes = []
    for dst in destinations:
        leftover = os.path.join(os.path.dirname(dst), f".{os.path.basename(dst)}.layout-tmp")
        if not os.path.lexists(leftover):
            continue
        if not stat.S_ISREG(os.lstat(leftover).st_mode):
            troubles.append(Trouble(f"остаток раскладки не обычный файл: {leftover}"))
            continue
        notes.append(f"остаток оборванной раскладки: {leftover}")
    return notes


def check_duplicates(entries: list, troubles: list) -> None:
    """Второе перекрытие одного пути затёрло бы копию подлинника копией промежуточного."""
    first_group: dict = {}
    for entry in entries:
        if entry.rel in first_group:
            troubles.append(Trouble(f"назначение дважды в плане: {entry.rel} "
                                    f"({first_group[entry.rel]}, {entry.group})"))
        first_group.setdefault(entry.rel, entry.group)
