# Часть scripts/layout-door.py: суд отката по журналу прямого прогона.
# Исполняется в пространстве имён layout-door.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции двери в пробе видна каждой части.


class Removals:
    """Что снять по прежней описи и что вышло: rows — (путь, blob описи) в порядке пути."""

    def __init__(self, rows: list) -> None:
        self.rows = rows
        self.done: set = set()
        self.skipped: dict = {}
        self.seeded: set = set()

    def add_seeded(self, approved: dict) -> None:
        """Согласованное по истории: blob — диска, порог их не судит (владелец назвал их поимённо)."""
        self.rows = sorted(self.rows + list(approved.items()))
        self.seeded |= set(approved)

    @property
    def paths(self) -> list:
        return [rel for rel, _blob in self.rows]


class Prepared:
    """Итог хода 1: всё, что нужно ходу 2 и описи."""

    def __init__(self) -> None:
        self.entries: list = []
        self.archive: Archive | None = None
        self.notes: list = []
        self.troubles: list = []
        self.absent: list = []
        self.unplaced: list = []
        self.seed_lines: list = []
        self.prior: PriorManifest | None = None
        self.verdict = None
        self.removals = Removals([])
        self.rollback: Rollback | None = None
        self.held: dict = {}                # путь → blob прошлой описи: правка копии удержана
        self.replaced: list = []            # правки копии в обновляторе: он ложится только целиком


class Rollback:
    """Откат, как его решил ход 1: журнал прямого прогона и что с каждым путём."""

    def __init__(self, given: str, real: str, journal, decisions, expected: dict,
                 journal_exists: bool) -> None:
        self.given = given                  # как назван в доводе: так он и ложится в шапку журнала
        self.real = real
        self.journal = journal
        self.decisions = decisions
        self.expected = expected            # путь → blob на диске, поверх которого пишет возврат
        self.journal_exists = journal_exists
        self.kept = dict(decisions.keep)    # путь → причина; пополняется ходом 2
        self.restored: set = set()

    @property
    def files(self) -> str:
        return os.path.join(self.real, "files")


project_blob = layout_manifest.project_blob


def archive_copy_blob(files_root: str, rel: str) -> str | None:
    full = os.path.join(files_root, rel)
    try:
        if not stat.S_ISREG(os.lstat(full).st_mode):
            return None
        if not is_inside(os.path.realpath(full), os.path.realpath(files_root)):
            return None
        return blob(full)
    except OSError:
        return None


def read_forward_journal(archive: str, troubles: list):
    """(журнал, есть ли он на диске). Нет файла — прямой прогон ничего не писал: пустой журнал."""
    path = os.path.join(archive, "journal.tsv")
    if not os.path.lexists(path):
        return layout_journal.Journal(), False
    try:
        journal = layout_journal.parse_journal(layout_journal.read_journal_text(path))
    except layout_journal.JournalBroken as broken:
        troubles.append(Trouble(f"журнал прямого прогона не читается: {broken.reason}"))
        return None, True
    except (OSError, UnicodeDecodeError) as error:
        reason = os.strerror(error.errno) if isinstance(error, OSError) and error.errno else str(error)
        troubles.append(Trouble(f"журнал прямого прогона не читается: {reason}"))
        return None, True
    if journal.mode == "откат":
        troubles.append(Trouble("журнал прямого прогона не читается: это журнал отката"))
        return None, True
    return journal, True


def judge_rollback(given: str, entries: list, project: str, troubles: list, notes: list):
    """Ход 1 отката: что делать с каждым путём журнала. В проект не пишет."""
    try:
        backups = config.backup_dir()
    except LookupError:
        return None         # ту же беду называет plan_archive, дважды её не пишем
    install_conf = config.путь_install_conf()
    name = config.конфиг(install_conf).get("PROJECT_NAME", "")
    if not name:
        troubles.append(Trouble(f"PROJECT_NAME пуст в {install_conf}"))
        return None
    real, root = os.path.realpath(given), os.path.realpath(backups / "раскладка")
    if (not is_inside(real, root) or real == root
            or not layout_journal.archive_name_pattern(name).match(os.path.basename(real))):
        troubles.append(Trouble(f"архив прямого прогона вне каталога копий: {given}"))
        return None
    journal, exists = read_forward_journal(real, troubles)
    if journal is None:
        return None
    plan_a = {e.rel: e.blob_new for e in entries}
    project_real = os.path.realpath(project)
    files_root = os.path.join(real, "files")

    def disk(rel: str):
        return plan_a[rel] if rel in plan_a else project_blob(project, project_real, rel)

    plan_modes = {e.rel: e.mode for e in entries}

    def mode_differs(rel: str) -> bool:
        try:
            copy_mode = stat.S_IMODE(os.lstat(os.path.join(files_root, rel)).st_mode)
        except OSError:
            return False
        return rel in plan_modes and copy_mode != plan_modes[rel]

    decisions = layout_journal.rollback_decisions(
        journal, plan_a, disk, lambda rel: archive_copy_blob(files_root, rel), mode_differs)
    outside_plan = sorted({a.path for a in journal.actions if a.path not in plan_a})
    notes.extend(check_remnants([os.path.join(project, rel) for rel in outside_plan], troubles))
    notes.extend(f"положен укладкой A, до обновления не было: {rel}"
                 for rel in sorted(decisions.relaid_new))
    return Rollback(given, real, journal, decisions,
                    {rel: disk(rel) for rel in decisions.restore}, exists)
