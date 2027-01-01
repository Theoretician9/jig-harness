# Часть scripts/layout-door.py: ход 2 — запись файлов, перенос лишнего, возврат из копий.
# Исполняется в пространстве имён layout-door.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции двери в пробе видна каждой части.


def write_temp(src: str, tmp: str, mode: int) -> None:
    # O_NOFOLLOW: остаток под зарезервированным именем не уводит запись по ссылке.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as out, open(src, "rb") as source:
        shutil.copyfileobj(source, out)
        out.flush()
        os.fchmod(out.fileno(), mode)
        flush_to_disk(out.fileno())


class Stop(Exception):
    """Стоп хода 2: дальше ни одной записи."""


def make_copy(entry: Entry, archive: Archive) -> None:
    final = os.path.join(archive.path, "files", entry.rel)
    temp = os.path.join(os.path.dirname(final), f".{os.path.basename(final)}.copy-tmp")
    copy_blob = copy_to_archive(entry.dst, temp)
    if copy_blob != entry.blob_old:
        os.unlink(temp)
        raise Stop(f"копия не совпала с файлом: {entry.rel}")
    os.replace(temp, final)


def replace_file(entry: Entry) -> None:
    """Файл пакета на место назначения: временный рядом, сверка, замена одной записью."""
    os.makedirs(os.path.dirname(entry.dst), exist_ok=True)
    temp = os.path.join(os.path.dirname(entry.dst), f".{os.path.basename(entry.dst)}.layout-tmp")
    write_temp(entry.src, temp, entry.mode)
    if blob(temp) != entry.blob_new:
        os.unlink(temp)
        raise Stop(f"источник изменился во время раскладки: {entry.rel}")
    os.replace(temp, entry.dst)


def lay_file(entry: Entry, archive: Archive | None, kill_after: int, written: list) -> None:
    journaled = archive is not None and entry.group != REBUILT_GROUP
    if journaled and entry.state == "differs":
        archive.log("перекрыт", entry.blob_old, entry.blob_new, entry.rel)
    elif journaled:
        archive.log("положен-новый", "-", entry.blob_new, entry.rel)
    if entry.needs_copy:
        make_copy(entry, archive)
    replace_file(entry)
    written.append(entry.rel)
    if kill_after and len(written) == kill_after:
        os.kill(os.getpid(), signal.SIGKILL)
    if journaled:
        archive.log("готово", "-", "-", entry.rel)


def move_to_archive(src: str, final: str, row_blob: str) -> None:
    """Перенос, а не копия + rm: пока файл не лежит в архиве сверенным, исходник цел."""
    os.makedirs(os.path.dirname(final), exist_ok=True)
    try:
        os.rename(src, final)
        return
    except OSError as error:
        if error.errno != errno.EXDEV:
            raise
    temp = os.path.join(os.path.dirname(final), f".{os.path.basename(final)}.copy-tmp")
    if copy_to_archive(src, temp) != row_blob:
        os.unlink(temp)
        raise Stop(f"копия не совпала с файлом: {src}")
    os.replace(temp, final)
    os.unlink(src)


def prune_empty_dirs(project: str, rel: str) -> None:
    """Пустые каталоги вверх от снятого файла до корня укладки (первый компонент пути)."""
    parts = rel.split("/")[:-1]
    while len(parts) > 1:
        try:
            os.rmdir(os.path.join(project, *parts))
        except OSError:
            return
        parts.pop()


def remove_extra(removals: Removals, archive: Archive, project: str, kill_after: int,
                 written: list) -> None:
    project_real = os.path.realpath(project)
    for rel, row in removals.rows:
        # Ход 1 судил раньше: между ходами файл правят и подменяют каталог ссылкой.
        why = layout_manifest.disk_state(project, project_real, rel, row)
        if why:
            removals.skipped[rel] = why
            continue
        if rel in removals.seeded:
            write_journal_line(archive.fd, SEED_MARK + rel)
        archive.log("снят", row, "-", rel)
        final = os.path.join(archive.path, "files", rel)
        move_to_archive(os.path.join(project, rel), final, row)
        if blob(final) != row:
            raise Stop(f"снятый файл изменился во время раскладки: {rel} — он в архиве {final}")
        written.append(rel)
        if kill_after and len(written) == kill_after:
            os.kill(os.getpid(), signal.SIGKILL)
        archive.log("готово", "-", "-", rel)
        removals.done.add(rel)
        prune_empty_dirs(project, rel)


def restore_file(rollback: Rollback, rel: str, want: str, archive: Archive, project: str,
                 kill_after: int, written: list) -> None:
    """Возврат своего файла из копии прямого прогона. Пишет только на то, что видел суд хода 1:
    чужое на пути — «занято», а не перезапись."""
    src, dst = os.path.join(rollback.files, rel), os.path.join(project, rel)
    expected = rollback.expected[rel]
    if blob(src) != want:
        raise Stop(f"копия в архиве прямого прогона изменилась: {rel}")
    archive.log("возвращён", expected or "-", want, rel)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    temp = os.path.join(os.path.dirname(dst), f".{os.path.basename(dst)}.layout-tmp")
    write_temp(src, temp, stat.S_IMODE(os.stat(src).st_mode))
    if blob(temp) != want:
        os.unlink(temp)
        raise Stop(f"копия изменилась во время возврата: {rel}")
    if project_blob(project, os.path.realpath(project), rel) != expected:
        os.unlink(temp)
        rollback.kept[rel] = OCCUPIED
        return
    os.replace(temp, dst)
    written.append(rel)
    if kill_after and len(written) == kill_after:
        os.kill(os.getpid(), signal.SIGKILL)
    archive.log("готово", "-", "-", rel)
    rollback.restored.add(rel)


def record_kept(rollback: Rollback, removals: Removals, archive: Archive) -> None:
    """Всё, что откат оставил, — в журнал отката по одной строке с причиной."""
    for rel, why in removals.skipped.items():
        rollback.kept[rel] = KEPT_WORDS.get(why, why)
    for rel, reason in sorted(rollback.kept.items(), key=lambda item: item[0].encode("utf-8")):
        write_journal_line(archive.fd, f"{layout_journal.KEPT_PREFIX}{reason}\t{rel}")


def laying_order(entries: list) -> list:
    """Порядок плана, но обновлятор последним, и точка входа — за своими частями: её замена
    одной записью переводит проект с запаса прежней сборки на новую, уже лежащую целиком.
    Всякая разрезанная точка входа — тоже за частями: канал, очередь и сторож работают, пока выпуск ложится,
    и при обрыве остаются прежними цельными. Сторож с запасом частей ложится раньше всех (layout_shelter.stage_guard)."""
    return sorted(entries, key=lambda entry: (entry.rel.startswith(UPDATER_PARTS), entry.rel in SPLIT_ENTRIES))


def pass_two(ready: Prepared, project: str, kill_after: int) -> int:
    entries, archive = ready.entries, ready.archive
    written: list = []
    try:
        layout_shelter.keep_updater(project, entries, copy_to_archive)
        guard = layout_shelter.stage_guard(project, entries, copy_to_archive)
        if guard is not None:
            lay_file(guard, archive, kill_after, written)
        for entry in laying_order(entries):
            if entry.writes and entry is not guard:
                lay_file(entry, archive, kill_after, written)
        remove_extra(ready.removals, archive, project, kill_after, written)
        if ready.rollback is not None:
            for rel, want in sorted(ready.rollback.decisions.restore.items()):
                restore_file(ready.rollback, rel, want, archive, project, kill_after, written)
            record_kept(ready.rollback, ready.removals, archive)
        layout_shelter.drop_all(project)
        if archive is not None:
            write_journal_line(archive.fd, f"итог\t-\t-\t{archive.actions}")
    except (Stop, OSError) as failure:
        print(f"дверь укладки: сбой середины, дальше не пишу: {failure}", file=sys.stderr)
        return EXIT_FAILED
    overwritten = sum(1 for e in entries if e.needs_copy)
    fresh = sum(1 for e in entries if e.state == "new")
    untouched = sum(1 for e in entries if e.state == "same")
    held = sum(1 for e in entries if e.state == "held")
    where = f", архив {archive.path}" if archive is not None else ""
    print(f"дверь укладки: перекрыто {overwritten}, новых {fresh}, не тронуто {untouched}, "
          f"удержано {held}{where}")
    return 0
