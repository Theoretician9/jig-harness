# Часть scripts/acceptance.py: файлы и строки, которые правила сама задача.
# Исполняется в пространстве имён acceptance.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции приёмки в пробе видна каждой части.

def файлы_задачи(ид: str, корень: Path) -> list[str] | None:
    """Существующие файлы из коммитов задачи; None — git молчит."""
    commits = _task_commits(корень, ид)
    if commits is None:
        return None
    laid = _laid_blobs(корень)
    return [и for и in dict.fromkeys(name for commit in commits for name in commit.files)
            if (корень / и).is_file() and laid.get(и) != layout_manifest.git_blob(str(корень / и))]


def _laid_blobs(корень: Path) -> dict:
    """{путь: blob} описи раскладки. Файл в том виде, в каком его положил пакет, задаче не
    принадлежит: коммит раскладки с её меткой приписывал ей весь харнес. Описи нет — пусто."""
    try:
        manifest = layout_manifest.parse_bytes((корень / layout_manifest.MANIFEST_NAME).read_bytes())
    except OSError:
        return {}
    return {} if isinstance(manifest, layout_manifest.ManifestBroken) else {path: row[0] for path, row in manifest.body.items()}


def task_changed_lines(ид: str, корень: Path, файл: str) -> str | None:
    """Номера строк файла (как в рабочем дереве), изменённых задачей, через запятую.
    None — сужать нельзя: файл задача не правила, база не найдена или строк нет.
    Git смолчал — HistoryUnread: «строк нет» сняло бы с задачи механизм, и она стала бы чистой."""
    found = _task_commits(корень, ид, файл)
    if found is None:
        raise HistoryUnread(f"коммиты задачи {ид} по {файл}")
    commits = [commit.sha for commit in reversed(found)]
    if not commits:
        return None
    diff_lines = _git_lines(корень, "diff", "-U0", f"{commits[0]}^", "--", файл)
    # Отказ законен только у корня истории: родителя, то есть базы, у него нет.
    if diff_lines is None and _git_lines(корень, "log", "-1", "--format=%P", commits[0]) != [""]:
        raise HistoryUnread(f"разница {файл} от {commits[0]}^")
    if not diff_lines:
        return None
    # Разница от первого коммита задачи до дерева несёт и правки ДРУГИХ задач,
    # слитые позже в тот же файл: шаг судил задаче чужие строки (16.11:
    # задача по замеру — 35 из 41 строки реестра журналов). Строка остаётся
    # задаче, если blame называет её коммит или правку в работе.
    чьи = _blame_commits(корень, файл)
    своё = set(commits) | {UNCOMMITTED}
    lines = {n for _, _, start, count in map(_hunk, diff_lines) if count
             for n in range(start, start + count) if чьи.get(n, UNCOMMITTED) in своё}
    lines |= _own_deletion_seams(корень, файл, своё)
    lines -= _silent_lines(корень, файл)
    return ",".join(map(str, sorted(lines))) or None


HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _hunk(line: str) -> tuple[int, int, int, int]:
    """(старое начало, старых строк, новое начало, новых строк); не стык — нули."""
    found = HUNK.match(line)
    if not found:
        return 0, 0, 0, 0
    old_start, old_count, new_start, new_count = found.groups()
    return int(old_start), int(old_count or 1), int(new_start), int(new_count or 1)


def _file_steps(корень: Path, файл: str) -> list[tuple[str, list]]:
    """Правки файла по порядку: (коммит, стыки), последней — правка в работе. Git смолчал —
    HistoryUnread: неполный ответ `_once` запомнил бы на все задачи файла."""
    # show по списку, а не log -p: обход всей истории на каждый файл стоил секунды.
    commits = _git_lines(корень, "log", "--reverse", "--format=%H", "--", файл)
    history = _git_lines(корень, "show", "-U0", "--format=COMMIT %H", *commits, "--", файл) \
        if commits else commits
    work = _git_lines(корень, "diff", "-U0", "HEAD", "--", файл)
    if history is None or work is None:
        raise HistoryUnread(f"правки {файл}")
    steps: list[tuple[str, list]] = []
    for line in history:
        if line.startswith("COMMIT "):
            steps.append((line.split()[1], []))
        elif steps and line.startswith("@@"):
            steps[-1][1].append(_hunk(line))
    return steps + [(UNCOMMITTED, [_hunk(line) for line in work if line.startswith("@@")])]


def _own_deletion_seams(корень: Path, файл: str, своё: set) -> set[int]:
    """Строки стыков чистых удалений, сделанных задачей (стык N — строки N и N+1).
    blame удаления не видит, а разница от базы не знает, ЧЕЙ коммит удалял:
    стык чужого удаления уходил задаче (16.11: owner_word.py 37–38 — удалял
    6bc44771). Поэтому идём по коммитам по порядку, сдвигая стыки задачи
    правками после них; правка в работе — последний шаг, она своя. Шаги до первого
    коммита задачи стыков не дают, поэтому история файла одна на все его задачи."""
    seams: set[int] = set()
    for sha, hunks in _once("steps", корень, файл, lambda: _file_steps(корень, файл)):
        seams = {moved for seam in seams if (moved := _shift_seam(seam, hunks)) is not None}
        if sha in своё:
            seams |= {new_start for _, old_count, new_start, new_count in hunks
                      if old_count and not new_count}
    return {n for seam in seams for n in (seam, seam + 1) if n > 0}


def _shift_seam(seam: int, hunks: list) -> int | None:
    """Где стык после строки seam после правки; None — правка заменила его соседей."""
    shift = 0
    for old_start, old_count, _, new_count in hunks:
        # Вставка (old_count 0) идёт ПОСЛЕ строки old_start.
        last = old_start + old_count - 1 if old_count else old_start
        if last <= seam:
            shift += new_count - old_count
        elif old_start <= seam:
            return None
    return seam + shift


SILENT_SUFFIXES = (".sh", ".py", ".yaml", ".yml")


def _silent_lines(корень: Path, файл: str) -> set[int]:
    """Пустые строки и комментарии: поведения не несут, мутировать в них нечего
    (16.11: pre-commit-gate.sh 748 — комментарий, 753 — пустая)."""
    if not файл.endswith(SILENT_SUFFIXES):
        return set()
    try:
        text = (корень / файл).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set()
    return {n for n, line in enumerate(text.splitlines(), 1)
            if not line.strip() or line.lstrip().startswith("#")}


UNCOMMITTED = "0" * 40


def _blame_commits(корень: Path, файл: str) -> dict[int, str]:
    """Номер строки рабочего дерева -> коммит, что её последним менял (нули — в работе)."""
    return _once("blame", корень, файл, lambda: _read_blame(корень, файл))


def _read_blame(корень: Path, файл: str) -> dict[int, str]:
    чьи: dict[int, str] = {}
    for line in _git_lines(корень, "blame", "--line-porcelain", "--", файл) or []:
        head = re.match(r"([0-9a-f]{40}) \d+ (\d+)", line)
        if head:
            чьи[int(head.group(2))] = head.group(1)
    return чьи
