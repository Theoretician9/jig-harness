# Часть scripts/acceptance.py: бумага мутаций задачи и её долги.
# Исполняется в пространстве имён acceptance.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции приёмки в пробе видна каждой части.

# ── Мутации — шаг задачи до test (пульт pipeline.yaml, шаги; ключ «шаги_приёмки» — ручка) ──
ИТОГ_ПРИБОРА = re.compile(r"покраснели как надо (\d+), дыр (\d+)(?:, из кэша (\d+))?")
НЕДОГОН_ПРИБОРА = re.compile(r"НЕДОГНАНА: не прогнано (\d+) из")
ТАБЛИЦЫ_МУТАЦИЙ = ("harness/config/probe-mutations.yaml", "harness/config/invariants.yaml")
ПРИБОР_МУТАЦИЙ = ["bash", "scripts/mutation-probe.sh"]
_ПАЙПЛАЙН = []


def шаги_приёмки_карточки(задача: dict, корень: Path):
    """Шаги, отложенные пайплайном до приёмки; None — история не прочитана.

    Судья один — гейт пайплайна. Раскладка без него (стенд демона) пайплайна
    не ведёт, и требовать его шагов там некому.
    """
    if not _ПАЙПЛАЙН:
        путь = Path(__file__).resolve().parent / "check-pipeline.py"
        if not путь.is_file():
            return []
        import importlib.util
        спец = importlib.util.spec_from_file_location("check_pipeline", путь)
        модуль = importlib.util.module_from_spec(спец)
        спец.loader.exec_module(модуль)
        _ПАЙПЛАЙН.append(модуль)
    return _ПАЙПЛАЙН[0].шаги_приёмки_задачи(задача, корень)


def журнал_мутаций(корень: Path, ид: str) -> Path:
    return корень / ".tasks" / ид / "мутации.log"


def mutation_table(корень: Path) -> tuple[set, dict, dict]:
    """Внутри table_cache_scope — кэш по корню: за одну сборку дерево не
    меняется, а следующая сборка открывает новую область и читает заново.
    Тройку вызывающие только читают и не меняют — копии она не получает.

    (механизмы с записями мутаций, файл-доказательство -> его механизмы,
    то же по записям без якоря).

    Поле «механизм» — файл или список: проба судит несколько файлов
    (test_limit_silence.sh — четыре), и её правка — шаг каждого из них.
    Якорь `x.sh#часть` — доказательство в части файла: правка файла вне неё
    механизм не задевает, поэтому шаг задачи тянут только записи без якоря,
    а свежесть бумаги судится по всем."""
    import yaml
    конфиг = корень / "harness" / "config"
    ключ = str(корень)
    if _MUTATION_TABLES is not None and ключ in _MUTATION_TABLES:
        return _MUTATION_TABLES[ключ]

    def load(name: str, key: str):
        путь = конфиг / name
        if not путь.is_file():
            return None
        return (yaml.safe_load(путь.read_text(encoding="utf-8")) or {}).get(key)

    invariants = [e for e in load("invariants.yaml", "инварианты") or [] if e.get("мутация")]
    proofs: dict = {}
    whole: dict = {}
    for п, з in (load("probe-mutations.yaml", "пробы") or {}).items():
        if з and з.get("мутация"):
            мм = dict.fromkeys(з["механизм"] if isinstance(з["механизм"], list) else [з["механизм"]])
            proofs.setdefault(proof_path(п), {}).update(мм)
            if "#" not in п:
                whole.setdefault(proof_path(п), {}).update(мм)
    proofs, whole = ({п: tuple(мм) for п, мм in т.items()} for т in (proofs, whole))
    итог = {e.get("файл") for e in invariants} | {м for мм in proofs.values() for м in мм}, proofs, whole
    if _MUTATION_TABLES is not None:
        _MUTATION_TABLES[ключ] = итог
    return итог


def proof_path(ключ: str) -> str:
    """Файл пробы под ключом таблицы мутаций. Ключ YAML уникален, поэтому вторая
    запись того же файла пишется `scripts/./x.py` или `x.py#якорь`; git и история
    путей знают только сам файл, и ключ как путь давал ложное «бумага судила
    другой код» и слепоту к правке пробы."""
    return os.path.normpath(ключ.split("#", 1)[0])


def механизмы_задачи(ид: str, корень: Path) -> list[str] | None:
    """Механизмы с записями мутаций, которых коснулась задача: сами или их
    файл-доказательство. None — история не прочитана.

    Файл судится, пока в нём живы строки задачи: старый коммит с трейлером, чьи
    строки давно переписала другая задача, иначе тянул в шаг чужие механизмы на
    часы (06.11: 6fb1a932 — session-warden.sh в шаге hr.prikaz-vykata-vopros-i-na-potom)."""
    файлы = файлы_задачи(ид, корень)
    if файлы is None:
        return None
    mechanisms, _, proofs = mutation_table(корень)
    try:
        файлы = [ф for ф in файлы
                 if (ф in mechanisms or ф in proofs) and task_changed_lines(ид, корень, ф)]
    except HistoryUnread:
        if _recorded is not None:
            raise
        return None
    return sorted({ф for ф in файлы if ф in mechanisms}
                  | {м for ф in файлы if ф in proofs for м in proofs[ф]})


def paper_sections(текст: str, mechanisms: list[str]) -> dict[str, str]:
    """Разделы `--- <механизм>` бумаги; раздел кончается следующим разделом или итогом."""
    sections, current = {}, None
    for строка in текст.splitlines():
        if строка.startswith("=== мутации задачи"):
            current = None
        elif строка.startswith("--- ") and строка[4:] in mechanisms:
            current = строка[4:]
            sections[current] = []
        elif current:
            sections[current].append(строка)
    return {к: "\n".join(в) for к, в in sections.items()}


def section_debt(тело: str) -> str | None:
    """Почему раздел одного механизма не зелёный; None — зелёный."""
    итоги = ИТОГ_ПРИБОРА.findall(тело)
    if not итоги:
        return "в разделе нет итога прибора (прибор упал?)"
    if int(итоги[-1][1]):
        return f"дыр {итоги[-1][1]}"
    return "прогон НЕДОГНАН" if "НЕДОГНАНА" in тело else None


def stale_debts(ид: str, корень: Path, sha: str, mechanisms: list[str]) -> list[str]:
    """Правки задачи после sha бумаги в механизмы, их доказательства и таблицы."""
    _, proofs, _ = mutation_table(корень)
    watched = {м: м for м in mechanisms}
    watched.update({п: м for п, мм in proofs.items() for м in мм if м in mechanisms})
    watched.update({т: т for т in ТАБЛИЦЫ_МУТАЦИЙ})
    после = _git_lines(корень, "log", "--format=", "--name-only",
                       f"--grep=^Dev-Map: {ид}$", "--extended-regexp", f"{sha}..HEAD")
    if после is None:
        return ["бумага мутаций: коммиты после неё не прочитаны"]
    return [f"бумага старше правки: после коммита {sha[:9]} задача правила {ф} ({watched[ф]})"
            for ф in dict.fromkeys(после) if ф in watched]


def judged_entries(корень: Path, rev: str, mechanisms: list[str]) -> dict:
    """Записи таблиц мутаций о механизмах в ревизии rev: по ним бумага выбирала мутации."""
    import yaml
    wanted = set(mechanisms)

    def table(name: str, key: str):
        return (yaml.safe_load("\n".join(_git_lines(корень, "show", f"{rev}:{name}") or [])) or {}).get(key)

    probes, invariants = ТАБЛИЦЫ_МУТАЦИЙ
    return {probes: {п: з for п, з in (table(probes, "пробы") or {}).items()
                     if з and wanted & set(з["механизм"] if isinstance(з["механизм"], list)
                                           else [з["механизм"]])},
            invariants: [e for e in table(invariants, "инварианты") or [] if e.get("файл") in wanted]}


def _blobs(корень: Path, rev: str) -> dict[str, str]:
    """Путь -> blob всего дерева ревизии: один git на ревизию, а не два на файл."""
    rows = (line.partition("\t") for line in _git_lines(корень, "ls-tree", "-r", rev) or [])
    return {путь: meta.split()[2] for meta, _, путь in rows}


def _same_blob(корень: Path, sha: str, путь: str) -> bool:
    then, now = (_once("blobs", корень, rev, lambda rev=rev: _blobs(корень, rev)).get(путь)
                 for rev in (sha, "HEAD"))
    return then is not None and then == now


def paper_code_debts(корень: Path, sha: str, mechanisms: list[str]) -> list[str]:
    """Бумага вне истории HEAD годна, если судила тот же код: механизмы, их
    доказательства и их записи мутаций в sha те же, что в HEAD. Очередь слияния
    перебазирует ветку — sha меняются, содержимое нет; сверка содержимого
    переживает и rebase, и squash, а сверка sha валила неизменный код (22.11)."""
    if _git_lines(корень, "cat-file", "-e", f"{sha}^{{commit}}") is None:
        return [f"мутации: коммит бумаги {sha[:9]} не найден в репозитории"]
    _, proofs, _ = mutation_table(корень)
    files = list(mechanisms) + sorted(п for п, мм in proofs.items() if set(мм) & set(mechanisms))
    debts = [f"мутации: бумага судила другой код: {ф} изменился после коммита бумаги {sha[:9]}"
             for ф in dict.fromkeys(files) if not _same_blob(корень, sha, ф)]
    then, now = (judged_entries(корень, rev, mechanisms) for rev in (sha, "HEAD"))
    return debts + [f"мутации: бумага судила другие записи мутаций: {т} изменилась после "
                    f"коммита бумаги {sha[:9]}" for т in ТАБЛИЦЫ_МУТАЦИЙ if then[т] != now[т]]


def mutation_paper_debts(ид: str, корень: Path) -> list[str] | None:
    """Долги шага «мутации»: пусто — шаг пройден или не требуется; None — история
    не прочитана. Судит бумагу по коммиту, а не по времени файла."""
    mechanisms = механизмы_задачи(ид, корень)
    if not mechanisms:
        return mechanisms
    журнал = журнал_мутаций(корень, ид)
    if not журнал.is_file():
        return [f"мутации: нет .tasks/{ид}/мутации.log; механизмы: {', '.join(mechanisms)}"]
    текст = журнал.read_text(encoding="utf-8", errors="replace")
    шапка = re.match(r"коммит ([0-9a-f]{7,40})$", текст.splitlines()[0] if текст else "")
    if not шапка:
        return ["мутации: в шапке бумаги нет «коммит <sha>»"]
    sha = шапка.group(1)
    if _git_lines(корень, "merge-base", "--is-ancestor", sha, "HEAD") is None:
        since = paper_code_debts(корень, sha, mechanisms)
    else:
        since = stale_debts(ид, корень, sha, mechanisms)
    sections = paper_sections(текст, mechanisms)
    debts = []
    for м in mechanisms:
        беда = section_debt(sections[м]) if м in sections else "нет раздела в бумаге"
        if беда:
            debts.append(f"мутации: {м}: {беда}")
    return debts + since


def долг_мутаций(ид: str, корень: Path, отложенные) -> str | None:
    """Почему мутации задачи не закрыты; None — долга нет (или шаг не отложен)."""
    if "мутации" not in (отложенные or ()):
        return None
    debts = mutation_paper_debts(ид, корень)
    if debts is None:
        return "мутации: история задачи не прочитана (git молчит)"
    return "; ".join(debts) or None


@functools.cache
def _хакатон():
    import importlib.util
    спец = importlib.util.spec_from_file_location(
        "hackathon_acceptance", Path(__file__).resolve().parent / "hackathon.py")
    модуль = importlib.util.module_from_spec(спец)
    спец.loader.exec_module(модуль)
    return модуль


def долг_мутаций_задачи(задача: dict, корень: Path) -> str | None:
    """Долг мутаций карточки. История задачи — в репозитории харнеса (КОРЕНЬ),
    журнал — там, где судятся её проверки (корень)."""
    ид = задача.get("id", "?")
    if _хакатон().is_hackathon(задача):
        return None  # мутации хакатона — долг карточки <id>-prod-debt
    отложенные = шаги_приёмки_карточки(задача, КОРЕНЬ)
    if отложенные is None:
        return "мутации: история задачи не прочитана (git молчит) — долг не судим"
    if "мутации" not in отложенные:
        return None
    return долг_мутаций(ид, корень, отложенные)
