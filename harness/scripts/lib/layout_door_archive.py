# Часть scripts/layout-door.py: архив прогона и прежняя опись.
# Исполняется в пространстве имён layout-door.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции двери в пробе видна каждой части.


class Archive:
    def __init__(self, path: str, fd: int) -> None:
        self.path = path
        self.fd = fd
        self.actions = 0

    def log(self, action: str, was: str, now: str, rel: str) -> None:
        write_journal_line(self.fd, f"{action}\t{was}\t{now}\t{rel}")
        if action in ("перекрыт", "положен-новый", "снят", "возвращён"):
            self.actions += 1


def archive_path(backups: Path, explicit: str, project_name: str, troubles: list):
    """Путь архива: заданный обязан лежать внутри <копии>/раскладка (граница §0)."""
    root = os.path.realpath(backups / "раскладка")
    if explicit:
        if not is_inside(os.path.realpath(explicit), root) or os.path.realpath(explicit) == root:
            troubles.append(Trouble(f"архив вне каталога копий: {explicit}"))
            return None
        return explicit
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    return str(Path(root) / f"{project_name}-{stamp}-{os.getpid()}")


def selftest_target_ok(backups: Path) -> bool:
    """Самотест не пишет в живое: каталог копий — внутри каталога паспорта стенда."""
    conf = os.environ.get("HARNESS_INSTALL_CONF")
    if not conf:
        return False
    stand = os.path.realpath(os.path.dirname(conf))
    if stand == os.path.realpath(config.корень_машины()):
        return False
    return is_inside(os.path.realpath(backups), stand)


def no_room_trouble(overwrites: list, path: str, error_number: int) -> Trouble:
    short = (plural_files(len(overwrites)) + ", а копию снять некуда (ключ BACKUP_DIR)"
             if overwrites else "журнал обновления вести негде (ключ BACKUP_DIR)")
    reason = f"копию снять некуда: {path}: {os.strerror(error_number)}"
    lines = [f"{e.rel} отличается от пакета, {reason}" for e in overwrites] or [reason]
    return Trouble(short, lines)


def removal_room_trouble(removals: list, path: str, error_number: int) -> Trouble:
    short = (f"{len(removals)} {files_noun(len(removals))} прежней версии к снятию, "
             "а архив недоступен (ключ BACKUP_DIR)")
    reason = os.strerror(error_number)
    return Trouble(short, [f"{rel} к снятию, архив недоступен: {path}: {reason}"
                           for rel in removals])


def archive_troubles(overwrites: list, removals: list, path: str, error_number: int) -> list:
    """Беда архива по тому, ради чего он нужен: перекрытие, снятие, оба. Только журнал —
    «вести негде»."""
    found = []
    if overwrites or not removals:
        found.append(no_room_trouble(overwrites, path, error_number))
    if removals:
        found.append(removal_room_trouble(removals, path, error_number))
    return found


def plan_archive(overwrites: list, removals: list, selftest: bool, troubles: list):
    """Все беды архива до первой записи: путь или None. Ничего не создаёт.
    removals — пути (от проекта), которые уйдут в files/ архива."""
    explicit = os.environ.get("HARNESS_LAYOUT_ARCHIVE", "")
    try:
        backups = config.backup_dir()
    except LookupError as refusal:
        troubles.append(Trouble(str(refusal)))
        return None
    if selftest and not selftest_target_ok(backups):
        troubles.append(Trouble(f"самотест целится в живой каталог копий: {backups}"))
        return None
    name = ""
    if not explicit:
        install_conf = config.путь_install_conf()
        name = config.конфиг(install_conf).get("PROJECT_NAME", "")
        if not name:
            troubles.append(Trouble(f"PROJECT_NAME пуст в {install_conf}"))
            return None
    path = archive_path(backups, explicit, name, troubles)
    if path is None:
        return None
    wanted = [e.rel for e in overwrites] + list(removals)
    troubles.extend(Trouble(f"копия уже есть в архиве: {rel}") for rel in wanted
                    if os.path.lexists(os.path.join(path, "files", rel)))
    anchor = nearest_existing(path)
    if not os.path.isdir(anchor):
        troubles.extend(archive_troubles(overwrites, removals, path, errno.ENOTDIR))
    elif not os.access(anchor, os.W_OK | os.X_OK):
        troubles.extend(archive_troubles(overwrites, removals, path, errno.EACCES))
    return path


def open_archive(path: str, entries: list, overwrites: list, removals: list, lift: str,
                 troubles: list, rollback_of: str = ""):
    """Каталог архива и журнал с шапкой: зовётся, когда ход 2 точно начнётся."""
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as error:
        troubles.extend(archive_troubles(overwrites, removals, path, error.errno))
        return None
    try:
        fd = os.open(os.path.join(path, "journal.tsv"),
                     os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        mode = "обновление" if os.environ.get("HARNESS_LAYOUT_ARCHIVE") else "раскладка"
        if rollback_of:
            mode = "откат"
        write_journal_line(fd, f"# прогон {os.getpid()} {mode} план={len(entries)} "
                               f"перекрыть={len(overwrites)}"
                               + (f" по={rollback_of}" if rollback_of else ""))
        if lift:
            write_journal_line(fd, f"# снять сверх порога: {lift}")
    except OSError as error:
        troubles.append(Trouble(str(error) if str(error).startswith("журнал не записан")
                                else f"журнал не открыт: {path}: {os.strerror(error.errno)}"))
        return None
    return Archive(path, fd)


class PriorManifest:
    """Прежняя опись, как её нашёл ход 1.

    raw None — описи нет. parsed None при raw — нечитаема (reason); copyable —
    содержимое прочлось и его можно снять копией в архив; sheltered — путь копии,
    unavailable — почему копию снять не вышло."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.raw: bytes | None = None
        self.parsed = None
        self.reason = ""
        self.copyable = False
        self.sheltered = ""
        self.unavailable = ""

    @property
    def broken(self) -> bool:
        return self.raw is not None and self.parsed is None


def read_prior(project: str) -> PriorManifest:
    prior = PriorManifest(os.path.join(project, layout_manifest.MANIFEST_NAME))
    try:
        mode = os.lstat(prior.path).st_mode
    except FileNotFoundError:
        return prior
    except OSError as error:
        prior.raw, prior.reason = b"", os.strerror(error.errno)
        return prior
    if not stat.S_ISREG(mode):
        prior.raw, prior.reason = b"", "не обычный файл"
        return prior
    try:
        prior.raw = Path(prior.path).read_bytes()
    except OSError as error:
        prior.raw, prior.reason = b"", os.strerror(error.errno)
        return prior
    parsed = layout_manifest.parse_bytes(prior.raw)
    prior.copyable = True
    if isinstance(parsed, layout_manifest.ManifestBroken):
        prior.reason = parsed.reason
    else:
        prior.parsed = parsed
    return prior


def fail_shelter(prior: PriorManifest, archive: Archive, reason: str) -> Archive:
    """Копия описи не снята: причина идёт и в журнал, чтобы откат сказал «не снята», а не «описи не было»."""
    prior.unavailable = reason
    try:
        write_journal_line(archive.fd, layout_journal.MANIFEST_MISSING_PREFIX
                           + reason.replace("\t", " ").replace("\n", " "))
    except OSError:
        pass
    return archive


def shelter_prior(prior: PriorManifest, archive: Archive | None, entries: list,
                  selftest: bool) -> Archive | None:
    """Копия прежней описи в архив прогона до замены: нечитаемой — чтобы не пропала, читаемой
    при обновлении — чтобы откат вернул опись «до». Архива ради неё может не быть: тогда он
    открывается здесь, по тем же правилам, что и ради файлов."""
    if archive is None:
        local: list = []
        path = plan_archive([], [], selftest, local)
        if path is None or local:
            prior.unavailable = local[0].short if local else "архив не определён"
            return None
        if os.path.lexists(os.path.join(path, "files", layout_manifest.MANIFEST_NAME)):
            prior.unavailable = "копия уже есть в архиве"
            return None
        archive = open_archive(path, entries, [], [], "", local)
        if archive is None:
            prior.unavailable = local[0].short
            return None
    copy = os.path.join(archive.path, "files", layout_manifest.MANIFEST_NAME)
    if os.path.lexists(copy):
        return fail_shelter(prior, archive, "копия уже есть в архиве")
    try:
        copy_blob = copy_to_archive(prior.path, copy)
    except OSError as error:
        return fail_shelter(prior, archive, f"{error.filename or copy}: {os.strerror(error.errno)}")
    if copy_blob != blob_of_bytes(prior.raw):
        os.unlink(copy)
        return fail_shelter(prior, archive, "копия не совпала с описью")
    # Строки о копии пишутся после сверки: журнал, назвавший копию, которой нет, увёл бы откат
    # к «описи не было», а не «не снята».
    try:
        if prior.broken:
            write_journal_line(archive.fd,
                               f"# опись нечитаема: files/{layout_manifest.MANIFEST_NAME}")
        write_journal_line(archive.fd, layout_journal.MANIFEST_COPY_PREFIX
                           + blob_of_bytes(prior.raw))
    except OSError as error:
        prior.unavailable = f"журнал: {os.strerror(error.errno)}"
        return archive
    prior.sheltered = copy
    return archive


def blob_of_bytes(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
