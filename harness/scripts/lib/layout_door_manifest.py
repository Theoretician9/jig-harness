# Часть scripts/layout-door.py: опись после укладки и отката, предел снятия.
# Исполняется в пространстве имён layout-door.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции двери в пробе видна каждой части.


def removal_limit() -> str | None:
    """Сырое значение порога, %; None — ключа нет. Число ли оно, судит модуль описи."""
    return config.конфиг(config.путь_harness_conf()).get(LIMIT_KEY, "").strip() or None


def read_crontab() -> tuple:
    """(текст, причина отказа): «нет расписания» — это пустой текст, а не отказ."""
    try:
        done = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=10,
                              check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        return "", str(error)
    if done.returncode == 0:
        return done.stdout, ""
    if done.returncode == 1 and "no crontab" in done.stderr:
        return "", ""
    return "", (done.stderr.strip().splitlines() or [f"код {done.returncode}"])[0]


def schedule_lines(removed: list, project: str) -> list:
    """Строки расписания пользователя, где назван снятый файл: он перестал существовать."""
    if not removed:
        return []
    text, refusal = read_crontab()
    if refusal:
        return [f"расписание не прочитано: {refusal}"]
    roots = {project, os.path.realpath(project)}
    return [f"в расписании строка на снятый файл: {rel}" for rel in removed
            if any(re.search(re.escape(os.path.join(root, rel)) + r"(?![\w./-])", line)
                   for root in roots for line in text.splitlines())]


def after_removal_lines(removals: Removals, project: str, lift: str) -> list:
    lines = []
    done = sorted(removals.done)
    if lift and set(done) - removals.seeded:
        lines.append(f"снято сверх порога по доводу: {lift}")
    by_history = [rel for rel in done if rel in removals.seeded]
    if by_history:
        lines.append(f"снято по истории пакета: {', '.join(by_history)}")
    lines += [f"не снято: {rel} — {why}" for rel, why in sorted(removals.skipped.items())]
    return lines + schedule_lines(done, project)


def manifest_plan(entries: list) -> set:
    """Что попадёт в тело описи: (путь, blob, группа) без пересобираемой группы и яруса 1."""
    return {(e.rel, e.blob_new, e.group) for e in entries
            if e.group != REBUILT_GROUP and layout_manifest.forbidden_tier(e.rel) != 1}


def judge_manifest(ready: Prepared, overwritten: int, package: str):
    """Новая опись и строки для печати; None вместо описи — прежнюю не трогать."""
    prior, plan = ready.prior, manifest_plan(ready.entries)
    if prior.raw is None:
        manifest = layout_manifest.Manifest(package, {p: (b, g) for p, b, g in plan}, {})
        return manifest, [f"опись заведена: {len(plan)} строк; "
                          "лишнее начну считать со следующей раскладки"]
    if prior.broken and not prior.sheltered:
        why = (f"архив недоступен ({prior.unavailable})" if prior.copyable
               else "копию снять нельзя")
        return None, [f"опись нечитаема ({prior.reason}), {why} — прежняя опись оставлена"]
    if prior.broken:
        manifest = layout_manifest.Manifest(package, {p: (b, g) for p, b, g in plan}, {})
        return manifest, [f"опись нечитаема ({prior.reason}), копия: {prior.sheltered}",
                          f"опись заведена: {len(plan)} строк; "
                          "лишнее начну считать со следующей раскладки"]
    verdict, removed, held = ready.verdict, ready.removals.done, ready.held
    # Удержанный уходит из тела в «оставлено» с blob прошлой описи: следующая раскладка снова
    # сличит диск с ним и удержит, пока копия не сдаст правку.
    body = {p: row for p, row in verdict.body_after(removed).items() if p not in held}
    kept = verdict.kept_after(ready.removals.skipped)
    kept.update({p: (b, layout_manifest.REASON_COPY_EDIT) for p, b in held.items()})
    manifest = layout_manifest.Manifest(package, body, kept, verdict.deferred_after())
    lines = verdict.summary_lines(removed - ready.removals.seeded, overwritten)
    if held:
        lines.append(f"опись: удержано {len(held)} (правка копии): {', '.join(sorted(held))}")
    return manifest, lines


def write_manifest(project: str, data: bytes) -> None:
    """Временный файл с зарезервированным именем и os.replace: прежняя опись цела при сбое."""
    target = os.path.join(project, layout_manifest.MANIFEST_NAME)
    temp = os.path.join(project, f".{layout_manifest.MANIFEST_NAME}.layout-tmp")
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            flush_to_disk(out.fileno())
        os.replace(temp, target)
    except OSError as error:
        # Файлы уже легли: код 1 запустил бы откат обновления из-за одной описи.
        try:
            os.unlink(temp)
        except OSError:
            pass
        print(f"опись не записана: {os.strerror(error.errno)} — прежняя опись оставлена")


def settle_manifest(ready: Prepared, package: str, project: str, after: list) -> None:
    overwritten = sum(1 for e in ready.entries if e.needs_copy)
    manifest, lines = judge_manifest(ready, overwritten, package)
    for line in lines + after:
        print(line)
    if manifest is None:
        return
    text = layout_manifest.render(manifest)
    if ready.prior.raw != text.encode("utf-8"):
        write_manifest(project, text.encode("utf-8"))


def rollback_line(rollback: Rollback, removals: Removals) -> str:
    kept = sorted(rollback.kept, key=lambda rel: rel.encode("utf-8"))
    return (f"откат по журналу {rollback.given}: снято {len(removals.done)}, "
            f"возвращено {len(rollback.restored)}, оставлено {len(kept)}"
            + (": " + ", ".join(kept) if kept else "")
            + f"; строк без «готово» {rollback.decisions.undone}")


def left_behind_rows(rollback: Rollback, project: str) -> dict:
    """Новые файлы версии, правленные после обновления: откат их оставил, и из описи они не должны
    выпасть (иначе ни одна сводка о них больше не скажет)."""
    rows = {}
    for rel, reason in rollback.kept.items():
        if reason == "правлен после обновления":
            current = project_blob(project, os.path.realpath(project), rel)
            if current not in (None, layout_journal.NOT_A_FILE):
                rows[rel] = (current, "правлен здесь")
    return rows


def prior_copy(rollback: Rollback) -> bytes | None:
    """Прежняя опись из копии прямого прогона, если журнал на неё указывает и blob сошёлся."""
    wanted = rollback.journal.manifest_copy
    if not wanted:
        return None
    copy = os.path.join(rollback.files, layout_manifest.MANIFEST_NAME)
    try:
        # lstat до open: FIFO без писателя вешает open, ссылка на /dev/zero читается вечно.
        # Размер судится по lstat ДО чтения: разреженный файл больше предела
        # иначе читался бы целиком, пока не дойдёт до проверки.
        info = os.lstat(copy)
        if not stat.S_ISREG(info.st_mode) or info.st_size > layout_journal.JOURNAL_LIMIT:
            return None
        with open(copy, "rb") as handle:
            raw = handle.read(layout_journal.JOURNAL_LIMIT + 1)
    except OSError:
        return None
    if len(raw) > layout_journal.JOURNAL_LIMIT:
        return None
    return raw if blob_of_bytes(raw) == wanted else None


def rollback_manifest(rollback: Rollback, ready: Prepared, package: str, project: str):
    """(байты описи или None — не трогать, строка для печати). Опись после отката — опись ДО
    обновления; прежней не было — опись по плану A, как первая."""
    if not rollback.journal_exists:
        return None, ""
    extra = left_behind_rows(rollback, project)
    raw = prior_copy(rollback)
    if raw is not None:
        parsed = layout_manifest.parse_bytes(raw)
        fresh = {rel: row for rel, row in extra.items() if isinstance(parsed, layout_manifest.Manifest)
                 and rel not in parsed.body and rel not in parsed.kept
                 and rel not in parsed.deferred}
        if fresh:
            parsed.kept.update(fresh)
            raw = layout_manifest.render(parsed).encode("utf-8")
        return raw, "опись возвращена к состоянию до обновления"
    plan = manifest_plan(ready.entries)
    manifest = layout_manifest.Manifest(package, {p: (b, g) for p, b, g in plan}, extra)
    missing = rollback.journal.manifest_missing
    why = (f"копия описи до обновления не снята: {missing}" if missing
           else "прежней описи в архиве нет")
    return (layout_manifest.render(manifest).encode("utf-8"),
            f"{why}: опись заведена по плану A, {len(plan)} строк")


def settle_rollback_manifest(rollback: Rollback, ready: Prepared, package: str, project: str) -> None:
    data, line = rollback_manifest(rollback, ready, package, project)
    if data is None:
        return
    print(line)
    target = os.path.join(project, layout_manifest.MANIFEST_NAME)
    try:
        current = Path(target).read_bytes()
    except OSError:
        current = None
    if current != data:
        write_manifest(project, data)


def append_resolved(journal_path: str, by: str) -> None:
    """«Разобран» в конец чужого журнала. Недописанная последняя строка (убитый прогон) без
    этого склеилась бы с новой: её байты остаются, но комментарием."""
    try:
        with open(journal_path, "rb") as handle:
            data = handle.read()
        cut = data.rfind(b"\n") + 1
        fd = os.open(journal_path, os.O_WRONLY | os.O_APPEND)
        try:
            if cut < len(data):
                os.ftruncate(fd, cut)
                tail = data[cut:].decode("utf-8", "replace")
                write_journal_line(fd, f"# оборвана запись: {tail}")
            write_journal_line(fd, f"разобран\t-\t-\t{by}")
        finally:
            os.close(fd)
    except OSError as error:
        print(f"разобран не дописан: {journal_path}: {os.strerror(error.errno) if error.errno else error}")


def read_orphans(by: str, exclude: set, forward: str, selftest: bool) -> None:
    """Оборванные журналы своего проекта называются: следующая раскладка — единственная, кто про
    них скажет. Код прогона это не меняет."""
    try:
        backups = config.backup_dir()
    except LookupError as refusal:
        print(f"оборванные журналы не искал: {refusal}")
        return
    if selftest and not selftest_target_ok(backups):
        print(f"оборванные журналы не искал: самотест целится в живой каталог копий: {backups}")
        return
    install_conf = config.путь_install_conf()
    name = config.конфиг(install_conf).get("PROJECT_NAME", "")
    if not name:
        print(f"оборванные журналы не искал: PROJECT_NAME пуст в {install_conf}")
        return
    for archive, undone, reason in layout_journal.find_orphans(str(backups / "раскладка"), name, exclude):
        if undone is None:
            print(f"журнал не прочитан: {archive}: {reason}")
            continue
        print(f"оборванная раскладка {archive}: {undone} строк без «готово»")
        append_resolved(os.path.join(archive, "journal.tsv"), by)
    if forward:
        journal, _ = layout_journal.read_journal(forward)
        if journal is not None and not journal.has_total:
            append_resolved(os.path.join(forward, "journal.tsv"), by)


def lift_troubles(argv: list, options: dict) -> list:
    """Довод снятия сверх порога попадает в журнал строкой: пустая причина или перевод
    строки в ней ломают формат, а довод без значения dict(zip) выбросил бы молча."""
    found = []
    if len(argv) % 2:
        found.append(Trouble(f"довод без значения: {argv[-1]}"))
    if LIFT_ARG in options:
        reason = options[LIFT_ARG]
        if not reason.strip():
            found.append(Trouble(f"{LIFT_ARG} без причины"))
        elif "\n" in reason or "\t" in reason:
            found.append(Trouble(f"{LIFT_ARG}: причина с переводом строки или табом"))
    if ROLLBACK_ARG in options and not options[ROLLBACK_ARG].strip():
        found.append(Trouble(f"{ROLLBACK_ARG} без пути"))
    if ROLLBACK_ARG in options and LIFT_ARG in options:
        found.append(Trouble(f"{ROLLBACK_ARG} и {LIFT_ARG} несовместимы: у отката порога нет"))
    return found
