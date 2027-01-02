# Часть scripts/update.py: правка копии, с которой выпуск не встаёт.
# Исполняется в пространстве имён update.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена update.<имя> в пробе видна каждой части.

def _layout_group(manifest, path: str) -> str:
    """Группа укладки файла — та же, что у соседей по каталогу: строка «оставлено» её не несёт."""
    folder = os.path.dirname(path)
    while folder:
        groups = Counter(group for near, (_, group) in manifest.body.items() if os.path.dirname(near) == folder)
        if groups:
            return groups.most_common(1)[0][0]
        folder = os.path.dirname(folder)
    return "scripts"


def _live_code() -> set:
    """Файлы, без которых хуки и службы проекта не работают."""
    import copy_alive
    try:
        return copy_alive.code_closure(Path(КОРЕНЬ))[1]
    except (OSError, LookupError, ValueError, subprocess.SubprocessError) as trouble:
        print(f"[обновление] код хуков не разобран: {trouble}")
        return set()


def _held_judged(held: list, reds: dict, select) -> dict:
    """Удержанный файл → новые красные, которые его судят; прочих удержанных в ответе нет."""
    machine = {name: reds[name] for name in machine_sections() if name in reds}
    # Судья машины выбору по файлам не виден: его предмет — код хуков и служб, его и спрашиваем.
    live_code = _live_code() if held and machine else set()
    if not held or not (set(select(held)) & set(reds) or live_code & set(held)):
        return {}
    judged = {path: {**{name: reds[name] for name in select([path]) if name in reds},
                     **(machine if path in live_code else {})} for path in held}
    return {path: names for path, names in judged.items() if names}


def release_held_edits(archive, reds: dict, select, kept_guard: dict) -> dict:
    """Снять удержание с правок копии, которые судит новая красная главная: файл — выпуска, правка — в
    архиве прогона → {путь: {красная: причины}}; пусто — снимать нечего или не вышло.

    Удержанный файл рядом с новой проверкой краснел и откатывал каждый следующий выпуск. Правка уходит
    в журнал прямого прогона: любой откат этой постановки вернёт её на место.
    Сторож команд не снимается: в его правке бывает защита живой базы копии. Судимые файлы сторожа — в
    kept_guard {путь: {красная: причины}}, для причины отката."""
    project, manifest_path = _layout_project()
    try:
        manifest = layout_manifest.parse_bytes(manifest_path.read_bytes())
    except OSError:
        return {}
    if isinstance(manifest, layout_manifest.ManifestBroken):
        return {}
    held = sorted(p for p, (_, why) in manifest.kept.items() if why == layout_manifest.REASON_COPY_EDIT)
    try:
        judged = _held_judged(held, reds, select)
    except LookupError as trouble:
        print(f"[обновление] какие проверки судят удержанные файлы, не узнать: {trouble}")
        return {}
    guard_parts = _соседний("layout_door", "layout-door.py").GUARD_PARTS
    kept_guard.update({path: names for path, names in judged.items() if path.startswith(guard_parts)})
    package_place = _соседний("compare_with_package", "compare-with-package.py").место_в_пакете
    plan = {path: пакет() / (package_place(path) or "") for path in judged if path not in kept_guard}
    plan = {path: source for path, source in plan.items() if source.is_file()}
    if not plan:
        return {}
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".plan") as rows:
        rows.write("".join(f"{_layout_group(manifest, path)}\t{source}\t{path}\0" for path, source in plan.items()))
        rows.flush()
        try:
            done = subprocess.run([sys.executable, str(КОРЕНЬ / "scripts" / "layout-door.py"), "--plan", rows.name,
                                   "--project", str(project), "--release-held", str(archive)],
                                  capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as trouble:
            # Исключение назвало бы причиной отката себя, а не красную; начатое вернёт журнал.
            print(f"[обновление] удержание не снято: {trouble}", file=sys.stderr)
            return {}
    _напечатать_строки_описи(done.stdout)
    if done.returncode != 0:
        print(f"[обновление] удержание не снято (код {done.returncode}): {done.stderr.strip()}", file=sys.stderr)
        return {}
    return {path: judged[path] for path in plan}


def _put_back(copy: Path, place: Path, blob: str) -> str:
    """Правка из архива на место, с её правами → пусто или беда словами. Испорченная копия не ложится."""
    draft = place.with_name(f".{place.name}.return-tmp")
    try:
        shutil.copy2(copy, draft)
        if layout_manifest.git_blob(str(draft)) != blob:
            raise OSError("копия в архиве испорчена")
        os.replace(draft, place)
    except OSError as trouble:
        with contextlib.suppress(OSError):
            draft.unlink()
        return str(trouble)
    return ""


def return_released_edits(archive, rollback) -> str:
    """Снятые и заменённые укладкой правки копии, которых откат не вернул, — из архива на место → слова владельцу.

    Раскладчик прежней версии может не уметь откат по журналу: он кладёт свой файл, и правка осталась бы
    только в архиве. Файл, который сменили уже после снятия, не трогаем. Правка, которой нет на диске,
    названа всегда. Снятое знает журнал: откат по слову и после обрыва идёт другим процессом."""
    journal, reason = layout_journal.read_journal(archive)
    if journal is None:
        return f" Снятые правки копии не проверены ({reason}), архив: {Path(archive) / 'files'}." if reason else ""
    project = _layout_project()[0]
    package_place = _соседний("compare_with_package", "compare-with-package.py").место_в_пакете
    returned, lost = [], []

    def package_blob(path: str) -> str | None:
        previous = пакет() / (package_place(path) or "")
        return layout_manifest.git_blob(str(previous)) if previous.is_file() else None
    known: dict = {}
    for action in journal.actions:
        known.setdefault(action.path, set()).update((action.was, action.now))
    # Прерванный откат повторяют в новый архив: сменённое после выпуска мог убрать первый.
    backs = dict.fromkeys((Path(archive).with_name(Path(archive).name + ROLLBACK_SUFFIX), Path(rollback)))
    later = [str(back / "files" / action.path) for back in backs
             for action in getattr(layout_journal.read_journal(back)[0], "actions", ())
             if action.kind == "перекрыт" and action.path in known
             and action.was not in known[action.path] | {package_blob(action.path)}]
    replaced = _replaced_paths(archive)
    for action in journal.released + [a for a in journal.actions if a.kind == "перекрыт" and a.path in replaced]:
        place, copy = project / action.path, Path(archive) / "files" / action.path
        ours = {action.now, package_blob(action.path)} - {None}
        disk = layout_manifest.project_blob(str(project), os.path.realpath(project), action.path)
        if disk == action.was:
            continue
        trouble = _put_back(copy, place, action.was) if disk in ours else "файл сменили после снятия"
        if trouble:
            print(f"[обновление] правка копии {action.path} не возвращена: {trouble}", file=sys.stderr)
        (lost if trouble else returned).append(str(copy) if trouble else action.path)
    return ((f" Правки копии возвращены из архива: {_named(returned)}." if returned else "")
            + (f" Правки копии не возвращены, они лежат здесь: {_named(lost)}." if lost else "")
            + (f" Файл правили и после выпуска, откат снял эту правку, она здесь: {_named(later)}." if later else "")
            + _replaced_words(rollback))


def _kept_guard_words(kept_guard: dict, reds: dict) -> str:
    """Для причины отката: удержанные файлы сторожа, которые судят оставшиеся красные."""
    paths = [path for path, names in kept_guard.items() if set(names) & set(reds)]
    return f"; удержан сторож команд копии, выпуск его не заменяет: {', '.join(paths)}" if paths else ""


def _released_words(released: dict, previous: str, new: str, archive: Path) -> str:
    """Весть владельцу о снятых правках копии и находка хозяину харнеса."""
    if not released:
        return ""
    lines = [f"{path} — файл судит новая красная {', '.join(names)}" for path, names in released.items()]
    reasons = {name: why for names in released.values() for name, why in names.items()}
    sent = _послать_находку(
        f"# Обновление {previous[:7]} → {new[:7]}: правку копии удержать нельзя\n\n"
        + "".join(f"- {line}\n" for line in lines)
        + f"\nСтоит файл выпуска; прежний — в архиве раскладки, каталог files.\n\nПричины: {слова_о_причинах(reasons)}\n",
        new, archive, "ok", "held-edits")
    return (f" Правку копии удержать нельзя: {'; '.join(lines)}. Стоит файл выпуска, правка — в "
            f"{archive / 'files'}. Правка ещё нужна — верните файл оттуда и закоммитьте: следующее обновление "
            f"снова его удержит." + (f" {sent}." if sent else ""))
