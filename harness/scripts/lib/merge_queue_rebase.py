# Часть scripts/merge-queue.py: перенос ветки на master: собранные документы, реестры по записям, rebase.
# Исполняется в пространстве имён merge-queue.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции очереди в пробе видна каждой части.

# ───────────────────────────── шаги слияния ─────────────────────────────

def built_files(where: Path, onto: str) -> dict[str, str]:
    """{собранный документ: его генератор} — записи реестра с полем `собирает:`, как их находит
    update.py. Реестр читается из onto, а не из дерева посреди rebase: там он сам может быть
    в конфликте."""
    return record_merge.built_docs(blob(where, onto, record_merge.MECHANISMS))


# Знаков вывода упавшего генератора в отказе и журнале: последние строки трассы с самой ошибкой.
GENERATOR_TAIL = 1500


def run_generator(where: Path, generator: str, *args: str) -> str:
    """Пусто — удалось; иначе код и хвост вывода под маской."""
    try:
        proc = subprocess.run([sys.executable, str(where / generator), *args], cwd=where,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=GENERATOR_TIMEOUT_SECONDS)
        ended, output = f"код {proc.returncode}", proc.stdout
    except subprocess.TimeoutExpired as late:
        ended, output = f"не кончил за {GENERATOR_TIMEOUT_SECONDS} с", late.stdout
    else:
        if proc.returncode == 0:
            return ""
    # Маска — до обреза: от разрезанного секрета она остаток не узнает.
    said = events.mask_secrets((output or b"").decode("utf-8", "replace")).strip()
    return f"{ended}: {said[-GENERATOR_TAIL:] or 'вывода нет'}"


def note_failed_rebuild(why: str) -> str:
    """Причина — и в журнал: дерево цепочки уберут, и повторить сбой будет не на чем."""
    events.emit(SRC, "mq.пересборка-упала", "error", journal=MQ_JOURNAL, data={"почему": why})
    return why


def rebuild_doc(where: Path, generator: str) -> str:
    """Собрать документ и сверить его с данными. Пусто — сошёлся; иначе какой шаг упал и почему."""
    for args in ((), ("--проверить",)):
        why = run_generator(where, generator, *args)
        if why:
            return note_failed_rebuild(f"{' '.join((generator, *args))} — {why}")
    return ""


@timed("пересборка")
def rebuild_built(where: Path, onto: str, files: list[str]) -> bool:
    """Конфликтные файлы — все собранные: сторона любая, документ строится заново по данным
    дерева, где обе стороны уже сошлись. Любой сбой — False, и rebase снимается как при
    обычном конфликте."""
    generators = built_files(where, onto)
    if not files or not set(files) <= generators.keys():
        return False
    for path in files:
        # Ветка могла удалить собранный документ: «theirs» тогда нет, и молча идти дальше нельзя.
        if git(where, "checkout", "--theirs", "--", path).returncode:
            return False
    for generator in dict.fromkeys(generators[path] for path in files):
        why = rebuild_doc(where, generator)
        if why:
            say(f"пересборка: {why}")
            return False
    marked = [path for path in files if b"<<<<<<<" in (where / path).read_bytes()]
    if marked:
        why = note_failed_rebuild(f"метки конфликта остались в {', '.join(marked)}: сборщик их не пишет заново, "
                                  "снять в коммите ветки")
        say(f"пересборка: {why}")
        return False
    return git(where, "add", "--", *files).returncode == 0


def conflicted_files(where: Path) -> list[str]:
    # По NUL: путь с управляющим знаком git закавычивает и при quotepath=off.
    listed = git(where, "diff", "--name-only", "-z", "--diff-filter=U").stdout
    return [path for path in listed.split("\0") if path]


class UniqueKeyLoader(yaml.SafeLoader):
    """Повторный ключ — отказ: обе стороны правили одну строку, и объединение дало два ключа,
    из которых yaml молча оставляет последний (вклад другой стороны пропал бы)."""

    def construct_mapping(self, node, deep=False):
        keys = [self.construct_object(key, deep=True) for key, _ in node.value]
        if len(set(map(repr, keys))) != len(keys):
            raise yaml.YAMLError("повторный ключ")
        return super().construct_mapping(node, deep)


def node_count(node) -> int:
    """Число узлов дерева yaml: счёт результата объединения должен сойтись с суммой добавленного
    сторонами, иначе объединение что-то потеряло (повторный ключ yaml молча затирает)."""
    if isinstance(node, dict):
        return 1 + sum(1 + node_count(value) for value in node.values())
    if isinstance(node, list):
        return 1 + sum(node_count(value) for value in node)
    return 1


def merge_registry(where: Path, path: str) -> bool:
    """Конфликт реестра снимается слиянием по записям: одну запись по-разному тронули обе стороны —
    False, дерево не тронуто."""
    stages = [git(where, "show", f":{n}:{path}", binary=True) for n in (1, 2, 3)]
    if any(stage.returncode for stage in stages):
        return False
    try:
        merged = record_merge.merge(path, *(as_text(stage.stdout) for stage in stages))
    except record_merge.Conflict as conflict:
        say(f"{path}: {conflict}")
        return False
    (where / path).write_bytes(merged.encode("utf-8", "surrogateescape"))
    return git(where, "add", "--", path).returncode == 0


def as_text(data: bytes | None) -> str:
    return (data or b"").decode("utf-8", "surrogateescape")


def union_registry(where: Path, path: str) -> bool:
    """Конфликт реестра снимается объединением сторон, если результат читается yaml и узлов в нём
    ровно столько, сколько добавили обе стороны. Иначе False, дерево не тронуто."""
    stages = [git(where, "show", f":{n}:{path}", binary=True) for n in (1, 2, 3)]
    if any(stage.returncode for stage in stages):
        return False
    base, ours, theirs = (stage.stdout for stage in stages)
    with tempfile.TemporaryDirectory() as raw:
        files = []
        for name, text in (("ours", ours), ("base", base), ("theirs", theirs)):
            (Path(raw) / name).write_bytes(text)
            files.append(str(Path(raw) / name))
        merged = subprocess.run(["git", "merge-file", "-p", "--union", *files],
                                capture_output=True, env=git_env())
    # Код merge-file — число конфликтов (0…127); ошибка — отрицательный или больше.
    if not 0 <= merged.returncode <= 127:
        return False
    try:
        counts = [node_count(yaml.load(text, Loader=UniqueKeyLoader))  # noqa: S506 — SafeLoader
                  for text in (base, ours, theirs, merged.stdout)]
    except yaml.YAMLError:
        return False
    if counts[3] != counts[1] + counts[2] - counts[0]:
        return False
    (where / path).write_bytes(merged.stdout)
    return git(where, "add", "--", path).returncode == 0


def cards_kept(where: Path) -> bool:
    """После сведения карты или архива каждая карточка на месте: не в обоих файлах сразу и не ни в одном,
    не под чужим направлением и не закрыта поверх чужой правки.
    Второй файл git мог слить и сам, поэтому итог читается из индекса."""
    sides = [{path: as_text(git(where, "show", f"{ref}:{path}", binary=True).stdout) for path in record_merge.CARD_FILES}
             for ref in ("REBASE_HEAD^", "HEAD", "REBASE_HEAD", "")]
    adrift = record_merge.cards_adrift(*sides)
    if adrift:
        say("карта и архив: карточка потеряна, повторена или не в своём направлении: " + ", ".join(adrift))
    closed = record_merge.closed_over_edit(*sides[:3], cards.CLOSED_STATUSES)
    if closed:
        say("карта и архив: одна сторона закрыла карточку, другая её правила: " + ", ".join(closed))
    return not adrift and not closed


def merge_cards(where: Path, path: str) -> bool:
    """Карта и архив — по карточкам; спор вне карточек или за одну из них решает объединение строк."""
    return merge_registry(where, path) or union_registry(where, path)


def resolve_conflicts(where: Path, onto: str, files: list[str], union: tuple) -> bool:
    """Конфликт шага rebase снимает очередь сама: собранные документы — генератором, реестры из
    union — слиянием записей. Иное или сбой — False."""
    registries = [path for path in files if path in union]
    if not all((merge_registry if path in PACK_REGISTRIES else merge_cards)(where, path) for path in registries):
        return False
    if not set(registries).isdisjoint(record_merge.CARD_FILES) and not cards_kept(where):
        return False
    rest = [path for path in files if path not in registries]
    return not rest or rebuild_built(where, onto, rest)


@timed("rebase")
def rebase_onto(where: Path, onto: str, union: tuple = ()) -> list[str]:
    """Rebase на sha onto (в дереве цепочки), а не на имя master: имя читается заново и могло
    уйти вперёд, тогда диапазон выбора втянул бы чужие коммиты. Конфликт только в собранных
    документах очередь разрешает сама на каждом коммите (шагов не больше коммитов ветки);
    возврат — пересобранные пути. Иной конфликт: rebase снят, ветка помощника не затронута,
    Stop(1) несёт файлы и ханки."""
    steps = int(git_out(where, "rev-list", "--count", f"{onto}..HEAD") or 0)
    proc, rebuilt = git(where, "rebase", onto), []
    while proc.returncode and steps:
        files = conflicted_files(where)
        if not resolve_conflicts(where, onto, files, union):
            break
        rebuilt += [path for path in files if path not in rebuilt]
        steps -= 1
        # GIT_EDITOR из окружения сильнее core.editor, поэтому глушим редактор им же.
        proc = git(where, "rebase", "--continue", extra_env={"GIT_EDITOR": "true"})
    if proc.returncode == 0:
        return rebuilt
    files = conflicted_files(where)
    hunks = git(where, "diff").stdout.splitlines()[:HUNK_LINES]
    git(where, "rebase", "--abort")
    detail = "\n".join(hunks) if files else proc.stderr.strip()
    # Собранный документ рядом с чужим конфликтом — не забота помощника: документ строит очередь.
    # Если конфликт ТОЛЬКО в собранных, то rebuild_built не смог их собрать (сбой генератора) —
    # это уже поломка, которую увидит помощник, и «пересоберёт очередь» было бы неправдой.
    generators = built_files(where, onto)
    auto = {} if set(files) <= generators.keys() else {p: generators[p] for p in files if p in generators}
    own = [path for path in files if path not in auto]
    note = "".join(f"\nсобранные документы {path} — сторона любая, пересоберёт очередь (генератор: {generator})"
                   for path, generator in auto.items())
    raise Stop(1, "конфликт rebase, файлы:\n" + "\n".join(own) + note + "\n" + detail, own, auto)


@timed("пересборка")
def rebuild_after_rebase(where: Path, onto: str) -> list[str]:
    """Чистый rebase не гарантирует свежих собранных документов: обе стороны правили данные
    в разных местах, документ слился без конфликта, но не равен сборке. Разошедшийся документ
    пересобирается и уходит коммитом очереди поверх ветки (ветка помощника не тронута: дерево
    цепочки временное). Возврат — пересобранные пути. Сбой генератора или документ, не
    сошедшийся и после пересборки, — Stop(3): влить такое значило бы уронить ворота master."""
    generators = built_files(where, onto)
    unique = list(dict.fromkeys(generators.values()))
    # Сверки только читают дерево и друг друга не ждут: подряд они стоили полторы минуты на ветку.
    with concurrent.futures.ThreadPoolExecutor() as pool:
        apart = list(pool.map(lambda generator: run_generator(where, generator, "--проверить"), unique))
    stale = [generator for generator, why in zip(unique, apart) if why]
    for generator in stale:
        why = rebuild_doc(where, generator)
        if why:
            git(where, "reset", "--hard", "HEAD")  # следующая ветка цепочки встаёт на чистое дерево
            raise Stop(3, f"пересборка: {generator} не сошлась с реестром после rebase\n{why}")
    paths = [path for path, generator in generators.items() if generator in stale]
    if not paths or git(where, "add", "--", *paths).returncode:
        return []
    changed = [p for p in git_out(where, "diff", "--cached", "--name-only", "-z").split("\0") if p]
    if not changed:
        return []
    message = "Очередь слияния: пересборка собранных документов после rebase\n"
    # commit-tree, а не commit: хуки pre-commit дерева цепочки не про коммит очереди.
    commit = git_out(where, "commit-tree", git_out(where, "write-tree"), "-p", "HEAD", "-m", message)
    git(where, "update-ref", "--no-deref", "HEAD", commit)
    return changed
