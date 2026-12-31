# Часть scripts/check-pipeline.py: долги шага «безопасность»: печать, скил, отпечаток, ответы, диапазон ворот.
# Исполняется в пространстве имён check-pipeline.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции гейта в пробе видна каждой части.


SECURITY_PAPER = "безопасность.yaml"
SECURITY_REASONS = {
    "none_read": "изменения задачи не прочитаны: git молчит",
    "no_file": "нет бумаги шага «безопасность»",
    "not_sealed": "файл не запечатан: писан не помощником или правлен после",
    "not_opus": "печать сделана не моделью opus",
    "no_skill": "нет вызова скила security-check тем же помощником",
    "stale": "бумага от прошлого кода: отпечаток не совпал",
    "class_unanswered": "класс задет, ответа нет",
    "where_bad": "место ответа вне задачи",
    "open_major": "находка без closed",
    "closed_foreign": "closed указывает не на коммит этой задачи",
    "too_many_runs": "прогонов больше max_runs_per_task — нужен ответ владельца",
}
_SIBLINGS = {}


def _sibling(имя, *кандидаты):
    """Соседний модуль харнеса по пути: имена с дефисом обычным import не берутся.
    Кандидаты — раскладка проекта и раскладка пакета."""
    if имя not in _SIBLINGS:
        import importlib.util
        здесь = Path(__file__).resolve().parent
        путь = next((здесь / к for к in кандидаты if (здесь / к).is_file()), None)
        if путь is None:
            raise ImportError(f"нет соседа {кандидаты}")
        спец = importlib.util.spec_from_file_location(имя, путь)
        модуль = importlib.util.module_from_spec(спец)
        sys.modules[имя] = модуль
        спец.loader.exec_module(модуль)
        _SIBLINGS[имя] = модуль
    return _SIBLINGS[имя]


def _jsonl(путь) -> list:
    try:
        строки = Path(путь).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    записи = []
    for строка in строки:
        try:
            записи.append(json.loads(строка))
        except ValueError:
            continue
    return записи


def _git_out(корень, *args):
    вывод = subprocess.run(["git", "-C", str(корень), *args], capture_output=True, text=True)
    return вывод.stdout if вывод.returncode == 0 else None


def _paper_fingerprints(корень, относительный) -> dict:
    """{sha256 версии бумаги: её code_fingerprint} по истории git: печать хранит
    только хеш файла, а отпечаток кода — в самой бумаге той версии.

    История — ВСЕХ веток, не только HEAD: очередь судит с HEAD = master, а
    помощник печатает бумагу в своей ветке, которая в master не входит."""
    return paper_versions.fingerprints(корень, относительный)


def _seal_debts(бумага, относительный, журнал):
    """Печать и вызов скила: (признанные печати | None, беды). Файл судится по
    последней печати ЭТОЙ версии бумаги.

    Журнал печатей один на все ветки: помощник неслитой ветки печатает свою
    версию того же пути позже, и «последняя печать файла» судила бы чужое дерево."""
    печати = [з for з in _jsonl(журнал / "artifact-seals.jsonl") if з.get("file") == относительный]
    sha = hashlib.sha256(бумага.read_bytes()).hexdigest()
    последняя = next((п for п in reversed(печати) if п.get("sha256") == sha), None)
    if not последняя or последняя.get("источник") != "хук" or not последняя.get("agent"):
        return None, [SECURITY_REASONS["not_sealed"]]
    guard = _sibling("model_guard", "hooks/model_guard.py", "../hooks/model_guard.py")
    if guard.род(последняя.get("model")) != "opus":
        return None, [SECURITY_REASONS["not_opus"]]
    вызовы = [з for з in _jsonl(журнал / "skills.jsonl")
              if з.get("skill") == "security-check" and з.get("источник") == "хук"
              and з.get("успех") is True and з.get("агент") == последняя["agent"]
              and str(з.get("ts") or "") <= str(последняя.get("ts") or "")]
    if not вызовы:
        return None, [SECURITY_REASONS["no_skill"]]
    # Печать не той модели гейт отвергает — значит, и прогоном она не считается.
    return [п for п in печати if guard.род(п.get("model")) == "opus"], []


def _answers_debts(данные, затронутые, чек_лист, находки_кода):
    беды = []
    классы = данные.get("classes") or {}
    for класс in sorted(затронутые):
        запись = классы.get(класс) or {}
        ответы = {a.get("id") for a in (запись.get("answers") or []) if isinstance(a, dict)}
        нужные = {q["id"] for q in чек_лист["classes"][класс].get("questions") or []}
        if not запись.get("touched") or нужные - ответы:
            беды.append(f"{SECURITY_REASONS['class_unanswered']}: {класс}")
    названные = {(f.get("rule"), f.get("file")) for f in (данные.get("code_findings") or [])
                 if isinstance(f, dict)}
    for находка in находки_кода:
        if (находка["rule"], находка["file"]) not in названные:
            беды.append(f"{SECURITY_REASONS['class_unanswered']}: "
                        f"находка кода {находка['rule']} в {находка['file']} без ответа")
    return беды


def _where_debts(данные, корень, файлы, ревизия=""):
    """Места ответов бумаги обязаны существовать; пустая ревизия — индекс."""
    места = [a.get("where") for e in (данные.get("classes") or {}).values()
             for a in (e.get("answers") or []) if isinstance(a, dict)]
    места += [f.get("location") for f in (данные.get("findings") or []) if isinstance(f, dict)]
    беды = []
    for место in filter(None, места):
        файл, _, номер = str(место).rpartition(":")
        текст = _git_out(корень, "show", f"{ревизия}:{файл}") if файл in файлы else None
        if текст is None or not номер.isdigit() or not 1 <= int(номер) <= len(текст.splitlines()):
            беды.append(f"{SECURITY_REASONS['where_bad']}: {место}")
    return беды


def _findings_debts(данные, корень, id_задачи):
    беды = []
    for находка in данные.get("findings") or []:
        if not isinstance(находка, dict) or находка.get("severity") not in ("critical", "major"):
            continue
        закрыто = str(находка.get("closed") or "")
        if not закрыто:
            беды.append(f"{SECURITY_REASONS['open_major']}: {находка.get('finding_id')}")
            continue
        файл = str(находка.get("location") or "").rpartition(":")[0]
        сообщение = _git_out(корень, "log", "-1", "--format=%B", закрыто)
        файлы = _git_out(корень, "show", "--name-only", "--format=", закрыто)
        свой = сообщение is not None and id_задачи in cards.dev_map_ids(сообщение)
        if not (свой and файлы is not None and файл in файлы.split()):
            беды.append(f"{SECURITY_REASONS['closed_foreign']}: {находка.get('finding_id')}")
    return беды


def gate_range() -> tuple:
    """(основа, вершина) диапазона ворот HARNESS_GATE_RANGE; пустые — диапазона нет."""
    base, _, tip = (os.environ.get("HARNESS_GATE_RANGE") or "").partition("..")
    return (base, tip) if base and tip else ("", "")


def history_of_range(корень):
    """(вершина, коммиты без карточки) диапазона ворот очереди слияния; None — судить индекс.

    В индексе дерева ворот лежит вся пачка, а в суде версией master файлы суда — из неё: отпечаток бумаги
    по нему не сходится, хотя код карточки тот же. Есть в индексе правка вне вершины — судится индекс."""
    base, tip = gate_range()
    if not tip:
        return None
    off_tip, changed = (_git_out(корень, "diff", "--cached", "--name-only", "--no-renames", "-z", ref)
                        for ref in (tip, "HEAD"))
    unowned = _sibling("check_security", "check-security.py").unowned_commits(
        корень, f"{base}..{tip}", _статусы(_карта_из(":") or {}))
    if None in (off_tip, changed, unowned) or set(filter(None, off_tip.split("\0"))) & set(changed.split("\0")):
        return None
    return tip, unowned


def security_debts(карточка, корень=БУМАГИ, staged=True, closing=False) -> list:
    """Долги шага «безопасность» — по истории вершины в воротах очереди, иначе как велит staged."""
    judged = history_of_range(корень) if staged else None
    if judged is None:
        return _security_debts(карточка, корень, staged, closing)
    with _sibling("check_security", "check-security.py").history_at(*judged):
        return _security_debts(карточка, корень, staged=False, closing=closing)


def range_security_debts(price, settings, root=None) -> list:
    """[(id, беда)] опасных коммитов диапазона ворот, которых не судит гейт закрытия: коммит уже закрытой
    карточки (перехода статуса у неё нет) и коммит без карточки карты (id пуст)."""
    base, tip = gate_range()
    if not tip:
        return []
    root, span, sec = root or БУМАГИ, f"{base}..{tip}", _sibling("check_security", "check-security.py")
    by_task, ranged, now = sec.commits_by_task(root, span), history_of_range(root), _карта_из(":")
    if by_task is None or now is None:
        return [("", SECURITY_REASONS["none_read"])]
    known, debts = _статусы(now), []
    try:
        checklist = sec.load_checklist()
        debts += [("", f"коммит {sha[:12]} задел класс безопасности, а карточки карты у него нет: нужен трейлер "
                       "Dev-Map с одним id") for sha in (ranged[1] if ranged else ())
                  if sec.commits_touch_class("-", [sha], root, checklist)]
        for task_id, commits in by_task.items():
            card = known.get(task_id) or {}
            if card.get("status") not in CLOSING_STATUSES or причина_полем(card) \
                    or not sec.commits_touch_class(task_id, commits, root, checklist):
                continue
            history = price.история_задач(root, tip, f"--grep=^Dev-Map: {task_id}$", "--extended-regexp")
            if history is None:
                raise sec.Unreadable(SECURITY_REASONS["none_read"])
            own = price.признаки_задачи(task_id, коммиты_задачи=price.коммиты_по_задачам(history))
            if "безопасность" in шаги_закрытия(price, settings, own, card, root)[1]:
                with sec.history_at(tip):    # ничьи коммиты названы выше сами: бумаги карточки они не старят
                    debts += [(task_id, f"{task_id} закрыта, новый коммит задел класс безопасности: {debt}")
                              for debt in _security_debts(card, root, staged=False)]
    except sec.Unreadable as err:
        return [*debts, ("", str(err))]
    return debts


def _security_debts(карточка, корень, staged, closing=False) -> list:
    """Долги шага «безопасность» (9 проверок): пусто — шаг пройден.

    staged=False — без индекса: индекс принадлежит коммиту, который делается сейчас,
    а не каждой задаче истории (дерево ворот очереди держит в индексе всю ветку).
    closing — задача ещё не закрыта: подпись обязана сойтись с нынешним кодом, как спросит закрывающий коммит.

    Задача без задетых классов бумаги не требует; «git молчит» — красный, а не
    «классов нет». Первые пять проверок файла (есть, печать, модель, скил,
    отпечаток) останавливают суд: всё остальное читает бумагу, которой уже
    нельзя верить.
    """
    import yaml
    id_задачи = (карточка or {}).get("id") or "-"
    корень = Path(корень)
    sec = _sibling("check_security", "check-security.py")
    try:
        чек_лист = sec.load_checklist()
    except sec.Unreadable as err:
        return [str(err)]
    журнал = Path(os.environ.get("LOG_DIR") or конф.log_dir())
    строки = sec.added_lines(id_задачи, корень, staged, None if staged else журнал)
    if строки is None:
        return [SECURITY_REASONS["none_read"]]
    # Правила идут ДО решения «бумага не нужна»: находка правила задевает свой
    # класс, и пустой список затронутых без них терял бы находки молча.
    try:
        находки_кода, _ = sec.run_rules(id_задачи, корень, чек_лист, staged, строки)
    except sec.Unreadable as err:
        return [f"правила кода не прочитаны: {err}"]
    затронутые = sec.touched_classes(строки, чек_лист, находки_кода)
    if not затронутые:
        return []
    относительный = f".tasks/{id_задачи}/{SECURITY_PAPER}"
    бумага = корень / относительный
    if not бумага.is_file():
        return [f"{SECURITY_REASONS['no_file']}: ожидается {относительный}"]
    печати, беды = _seal_debts(бумага, относительный, журнал)
    if беды:
        return беды
    try:
        данные = yaml.safe_load(бумага.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError:
        return [SECURITY_REASONS["not_sealed"]]
    # Бумага без fingerprint_version подписана формулой 1 (blob файла целиком): судится ею.
    try:
        версия = int(данные.get("fingerprint_version") or 1)
    except (TypeError, ValueError):
        версия = 0
    источник = "index" if staged else "head"
    подписан = str(данные.get("code_fingerprint"))
    # Коммит судит код, который ложится сейчас; история — тот, который подписан. Подпись
    # спрашивается первой: её ответ помнится, а отпечаток по HEAD — blame каждого файла.
    верна = (not staged and not closing and версия in (1, 2)
             and sec.signature_holds(id_задачи, корень, относительный, подписан, версия, журнал))
    отпечаток = (подписан if верна else
                 sec.code_fingerprint(id_задачи, корень, источник, версия, журнал) if версия in (1, 2) else "")
    if отпечаток is None or (верна is None and подписан != отпечаток):
        return [SECURITY_REASONS["none_read"]]
    if подписан != отпечаток:
        return [SECURITY_REASONS["stale"]]
    файлы = {f for f in sec.task_files(id_задачи, корень, источник) or []
             if not sec.is_excluded(f, чек_лист)}
    беды = _answers_debts(данные, затронутые, чек_лист, находки_кода)
    # Номера строк — на день подписи: чужая правка файла их сдвигает и укорачивает его.
    беды += _where_debts(данные, корень, файлы,
                         "" if staged else sec.signing_commit(корень, относительный) or "HEAD")
    беды += _findings_debts(данные, корень, id_задачи)
    # Печать ставится на КАЖДЫЙ Write/Edit: прогон — это помощник, а не запись.
    # Помощник, чья последняя печать легла на бумагу ДРУГОГО отпечатка, перепечатал
    # устаревшую бумагу (код сдвинули чужие задачи), а не прошёл круг «находка →
    # правка». Отпечаток неизвестен (версии нет в истории) — прогон.
    последние = {п.get("agent"): п.get("sha256") for п in печати}
    предел = int(чек_лист.get("max_runs_per_task") or 3)
    if len(последние) > предел:      # иначе и прогонов не больше, а история всех веток дорога
        отпечатки = _paper_fingerprints(корень, относительный)
        if sum(отпечатки.get(sha, отпечаток) == отпечаток for sha in последние.values()) > предел:
            беды.append(SECURITY_REASONS["too_many_runs"])
    return беды
