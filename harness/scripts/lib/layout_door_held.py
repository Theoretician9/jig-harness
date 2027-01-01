# Часть scripts/layout-door.py: история пакета, затравка, удержанные правки копии и ход 1.
# Исполняется в пространстве имён layout-door.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции двери в пробе видна каждой части.


class PackageHistory:
    """История пакета читается лениво и один раз: чистая установка git не зовёт."""

    def __init__(self, root: str) -> None:
        self.root = root
        self._found = None
        self._own = None
        self._rules = None

    def get(self):
        if self._found is None:
            self._found = self._read()
        return self._found

    def _read(self):
        if self.root == "-":
            return layout_history.NoHistory("пакет без истории")
        table = Path(self.root, *HISTORY_RULES)
        try:
            rules = layout_history.load_rules(table)
        except (OSError, yaml.YAMLError, AttributeError) as error:
            return layout_history.NoHistory(f"таблица перевода не прочитана: {table}: {error}")
        self._rules = rules
        return layout_history.read_history(self.root, rules)

    def own(self):
        """Своё копии: множество путей проекта или NoHistory; git зовётся один раз."""
        if self._own is None:
            found = self.get()
            self._own = found if isinstance(found, layout_history.NoHistory) else (
                layout_history.own_paths(self.root, self._rules))
        return self._own


def history_ours(history: PackageHistory, project: str):
    """ours для суда описи: blob диска, если правка — прежняя версия нашего файла."""
    project_real = os.path.realpath(project)

    def ours(rel: str):
        found = history.get()
        if isinstance(found, layout_history.NoHistory):
            return None
        disk = project_blob(project, project_real, rel)
        if disk in (None, layout_journal.NOT_A_FILE):
            return None
        return disk if layout_history.ours(found, rel, disk) is True else None

    return ours


def judge_prior(prior: PriorManifest, entries: list, absent: list, project: str, lift: str,
                ours=None, own=frozenset()):
    """Суд о лишнем по читаемой прежней описи; None — судить не по чему."""
    if prior.parsed is None:
        return None, Removals([])
    verdict = layout_manifest.judge_extra(prior.parsed, manifest_plan(entries), absent, project,
                                          removal_limit(), lift=bool(lift),
                                          lift_only=prior.parsed.deferred, ours=ours,
                                          own=own)
    removals = Removals([(rel, verdict.seeded.get(rel) or row_blob(prior.parsed, rel))
                         for rel in sorted(verdict.would_remove)])
    removals.seeded = set(verdict.seeded) & verdict.would_remove
    return verdict, removals


# Машинная строка для update.py: список путей без разбора человеческой строки по «, ».
SEED_LIST_PREFIX = "список затравки: "


def unreadable_consent(reason: str) -> list:
    return [f"согласие не прочитано ({reason}) — по истории не снимаю"]


def seed_consent(candidates: dict, selftest: bool):
    """(согласованные {путь: blob}, строки): «да, убрать» после вопроса, назвавшего путь."""
    try:
        log_dir = config.log_dir()
    except KeyError:
        return {}, unreadable_consent("LOG_DIR не задан")
    if selftest and not selftest_target_ok(Path(log_dir)):
        return {}, unreadable_consent("самотест целится в живой LOG_DIR")
    question = layout_history.last_question(log_dir)
    if question is None:
        return {}, []
    if isinstance(question, layout_history.Unreadable):
        return {}, unreadable_consent(question.reason)
    consent = layout_history.consent_after(question)
    if isinstance(consent, layout_history.Unreadable):
        return {}, unreadable_consent(consent.reason)
    if consent is None:
        return {}, [f"вопрос о затравке задан {question.ts:%Y-%m-%d %H:%M}, "
                    "«да, убрать» после него нет"]
    return {rel: blob for rel, blob in candidates.items() if rel in set(question.paths)}, []


def seed_summary(seed, shallow: bool) -> list:
    lines = ["история пакета неполная (shallow) — затравка называет только найденное"] if shallow else []
    lines += [f"не наш по содержимому: {rel}" for rel in sorted(seed.foreign)]
    if seed.strangers:
        lines.append(f"чужих вне описи {seed.strangers} — история пакета их не знает")
    if seed.empty:
        lines.append(f"пустых вне описи {seed.empty} — затравка их не судит")
    if seed.outside:
        lines.append(f"вне корней по истории: {seed.outside} (харнес/) — не снимаются")
    return lines


def judge_seed(ready: Prepared, project: str, history: PackageHistory, selftest: bool):
    """Затравка по истории пакета: (строки для печати, согласованные {путь: blob}).
    Неизвестные файлы ищутся, только если опись читаема: иначе все её строки стали бы чужими."""
    prior = ready.prior
    if prior.broken:
        return ([] if history.root == "-" else ["затравки нет: опись нечитаема"]), {}
    known = {e.rel for e in ready.entries} | set(ready.unplaced)
    if prior.parsed is not None:
        known |= set(prior.parsed.body) | set(prior.parsed.kept) | set(prior.parsed.deferred)
    unknown = layout_history.unknown_files(project, known, ready.absent)
    if not unknown:
        return [], {}
    found = history.get()
    if isinstance(found, layout_history.NoHistory):
        return [f"затравки нет: {found.reason}"], {}
    seed = layout_history.seed_verdict(project, unknown, found)
    lines, approved = [], {}
    if seed.would_remove:
        approved, lines = seed_consent(seed.would_remove, selftest)
    waiting = sorted(set(seed.would_remove) - set(approved))
    if waiting:
        lines.insert(0, f"по истории пакета снял бы {len(waiting)}: {', '.join(waiting)}; "
                        "ждёт «да, убрать»")
        lines.insert(1, f"{SEED_LIST_PREFIX}{json.dumps(waiting, ensure_ascii=False)}")
    return lines + seed_summary(seed, found.shallow), approved


def recorded_blob(parsed, rel: str) -> str | None:
    """blob, который прошлая раскладка записала за путём: тело или прежнее удержание."""
    if rel in parsed.body:
        return parsed.body[rel][0]
    row = parsed.kept.get(rel)
    return row[0] if row and row[1] == layout_manifest.REASON_COPY_EDIT else None


def package_version(history: PackageHistory, rel: str, disk: str) -> bool:
    """Диск — прежняя версия нашего же файла (оборванная раскладка), а не правка копии."""
    found = history.get()
    if isinstance(found, layout_history.NoHistory):
        return False
    return layout_history.ours(found, rel, disk) is True


def carried_registries() -> frozenset:
    """Реестры, чьи свои записи обновление ТОЛЬКО ЧТО перенесло в слой копии (update.py,
    carry_project_records). Прочие пути переменная не отпускает: удержание правки копии ей не снять."""
    named = os.environ.get("HARNESS_LAYOUT_CARRIED", "").split("\n")
    return frozenset(p for p in named if re.fullmatch(r"harness/config/[a-z0-9-]+\.yaml", p))


def layered_paths() -> frozenset:
    """Пути таблицы «слой_установки»: своё копии в них раскладчик уже перенёс в слой установки.
    Таблица лежит рядом с дверью: в пакете — harness/config, в проекте — harness/config от корня."""
    base = Path(__file__).resolve().parent.parent
    for folder in (base / "config", base / "harness" / "config"):
        table = folder.joinpath(*HISTORY_RULES[2:])
        if table.is_file():
            listed = (yaml.safe_load(table.read_text(encoding="utf-8")) or {}).get("слой_установки") or ()
            return frozenset(listed) | carried_registries()
    return frozenset()


def is_split_guard(path: str) -> bool:
    """Лежит ли по пути точка входа сторожа с частями; цельному прежнему сторожу части не нужны."""
    try:
        return "guard_{_part}.py" in Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def hold_copy_edits(prior: PriorManifest, entries: list, history: PackageHistory,
                    replaced: list) -> dict:
    """Файл, чей диск разошёлся и с прошлой описью, и с пакетом, копия правила после прошлой
    раскладки: молча затереть её правку нельзя. Без описи судить не по чему — кладётся как раньше.
    Правку пересобираемой группы и путей слоя установки несёт не файл: их не удерживать.
    Обновлятор — точка входа и части одной сборки: удержанная часть рядом с новыми не запускается,
    поэтому он ложится целиком, правка уходит в архив, а её путь — в replaced."""
    if prior.parsed is None:
        return {}
    held, layered = {}, layered_paths()
    split_guard = any(entry.rel == GUARD and is_split_guard(entry.dst) for entry in entries)
    for entry in entries:
        if entry.state != "differs" or entry.group == REBUILT_GROUP or entry.rel in layered:
            continue
        recorded = recorded_blob(prior.parsed, entry.rel)
        if recorded is None or recorded == entry.blob_old:
            continue
        if package_version(history, entry.rel, entry.blob_old):
            continue
        if entry.rel.startswith(UPDATER_PARTS) or split_guard and entry.rel.startswith(GUARD_PARTS):
            replaced.append(entry.rel)
            continue
        entry.state = "held"
        held[entry.rel] = recorded
    return held


def held_lines(held: dict, entries: list) -> list:
    disk = {e.rel: e.blob_old for e in entries}
    return [f"удержан: {rel} (правка копии, blob диска {disk[rel][:8]} ≠ описи {recorded[:8]})"
            for rel, recorded in sorted(held.items())]


def replaced_lines(ready: Prepared) -> list:
    """Начало «опись» — договор: строки с ним печатает в журнал и обновлятор прежних выпусков."""
    return [f"опись: правка копии в {'стороже команд' if rel.startswith(GUARD_PARTS) else 'обновляторе'} заменена, "
            f"он ложится только целиком: {rel}; "
            f"прежний файл — {os.path.join(ready.archive.path, 'files', rel)}" for rel in ready.replaced]


def row_blob(parsed, rel: str) -> str:
    """blob строки описи: из тела, а строка «оставлено», ставшая кандидатом, — оттуда."""
    return (parsed.body[rel] if rel in parsed.body else parsed.kept[rel])[0]


def pass_one(plan_raw: bytes, project: str, selftest: bool, lift: str,
             rollback_of: str = "", history: PackageHistory | None = None) -> Prepared:
    """Ход 1: в проект не пишет."""
    ready = Prepared()
    history = history or PackageHistory("-")
    project_real = os.path.realpath(project)
    troubles = ready.troubles
    ready.entries = [e for e in (classify(r, project, project_real, troubles, ready.absent,
                                          ready.unplaced)
                                 for r in parse_plan(plan_raw)) if e is not None]
    entries = ready.entries
    check_duplicates(entries, troubles)
    ready.notes = check_remnants([e.dst for e in entries], troubles)
    explicit = os.environ.get("HARNESS_LAYOUT_ARCHIVE")
    if rollback_of:
        # Судить о лишнем по описи и порогу здесь нечем: снимается ровно то, что назвал журнал.
        ready.rollback = judge_rollback(rollback_of, entries, project, troubles, ready.notes)
        if ready.rollback is not None:
            ready.removals = Removals(sorted(ready.rollback.decisions.remove.items()))
            # Правку копии прямой прогон удержал и в журнал не внёс: укладка A поверх неё
            # затёрла бы её, и откат не вернул бы проект к «до». Пути журнала судит журнал.
            journaled = {action.path for action in ready.rollback.journal.actions}
            ready.held = hold_copy_edits(read_prior(project),
                                         [e for e in entries if e.rel not in journaled], history,
                                         ready.replaced)
            ready.notes.extend(held_lines(ready.held, entries))
        archive_needed = True       # шапка «откат» отличает раскладчика с Ф-г от прежнего
        if history.root != "-":
            ready.seed_lines = ["затравки нет: режим отката"]
    else:
        ready.prior = read_prior(project)
        ready.held = hold_copy_edits(ready.prior, entries, history, ready.replaced)
        ready.notes.extend(held_lines(ready.held, entries))
        own = history.own() if ready.prior.parsed is not None else frozenset()
        unchecked = own.reason if isinstance(own, layout_history.NoHistory) else ""
        ready.verdict, ready.removals = judge_prior(
            ready.prior, entries, ready.absent, project, lift, history_ours(history, project),
            frozenset() if unchecked else own)
        if unchecked and ready.removals.rows:
            ready.notes.append(f"своё копии не проверено: {unchecked}")
        ready.seed_lines, approved = judge_seed(ready, project, history, selftest)
        ready.removals.add_seeded(approved)
        archive_needed = bool(ready.removals.rows) or any(
            e.needs_copy or (explicit and e.writes) for e in entries)
    # Беды архива считаются вместе с остальными (все беды списком), а каталог и шапка
    # журнала создаются, только когда бед нет: журнал без «итог» читается как оборванный прогон.
    if archive_needed:
        overwrites = [e for e in entries if e.needs_copy]
        path = plan_archive(overwrites, ready.removals.paths, selftest, troubles)
        if path is not None and not troubles:
            ready.archive = open_archive(path, entries, overwrites, ready.removals.paths,
                                         lift, troubles, rollback_of)
    prior = ready.prior
    if prior is not None and prior.copyable and (prior.broken or explicit) and not troubles:
        ready.archive = shelter_prior(prior, ready.archive, entries, selftest)
        if not prior.broken and not prior.sheltered:
            ready.notes.append(f"копия прежней описи не снята: {prior.unavailable}")
    return ready


def refuse(troubles: list) -> int:
    print(MARKER + troubles[0].short + (f" (и ещё бед: {len(troubles) - 1})"
                                        if len(troubles) > 1 else ""), file=sys.stderr)
    for trouble in troubles:
        for line in trouble.details:
            print(f"  - {line}", file=sys.stderr)
    return EXIT_REFUSED
