# Часть scripts/acceptance.py: долг строителя проверок и «сделано, но не заявлено».
# Исполняется в пространстве имён acceptance.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции приёмки в пробе видна каждой части.

def пометка_долга(задача: dict) -> str | None:
    """Пометка приёмки, за которую отвечает СТРОИТЕЛЬ проверок.

    Их ставит `применить`, и они называют путь к сохранённому выводу. Без такой
    задачи в работе строителя обещание не починит никто: разработчику отдавать
    нечего — механизм-то здоров.
    """
    for поле in ПОМЕТКИ_СТРОИТЕЛЯ:
        если_есть = задача.get(поле)
        if если_есть:
            return f"проверка не сходится с выводом команды — {если_есть}"
    return None


def нет_инструкции(задача: dict) -> str | None:
    """Пометка «может только владелец» без шагов для него — тоже долг строителя.

    Поставив `проверить_владельцу`, строитель эту задачу больше не берёт, и
    поле `как_проверить` не появится никогда: владелец получит объяснение, чего
    не смогла машина, вместо ответа на свой вопрос 27.09.2026 — «что мне нужно
    проверит и как».
    """
    if задача.get("проверить_владельцу") and not задача.get("как_проверить"):
        return ("владельцу нужны ШАГИ: допиши «как_проверить» — что открыть, "
                "что нажать, что он должен увидеть")
    return None


def долг_строителя(карта: dict, направление: str | None = None,
                   candidates: set | frozenset = frozenset()) -> list[tuple[str, str, str]]:
    """Задачи, которые обязан взять строитель: `(id, title, почему)`.

    Отдельно от печати — чтобы проба могла судить ОТБОР, а не текст на экране:
    прежде этот путь не покрывала ни одна из 60 проб судьи, и две мутации в нём
    оставались зелёными (находка G-11 ревью 27.09.2026).

    Направление приходит АРГУМЕНТОМ, а живая настройка — лишь умолчание: пока
    его спрашивали только у конфига, стенд пробы играл на производстве: живое
    направление сменилось, карточек этой линии в стенде нет — и пять путей
    отбора покраснели на верном коде.

    `candidates` — id «сделано, но не заявлено» (`closing_candidates`): им
    проверку строят заранее, чтобы к переводу в `test` она была готова.
    """
    активное = направление if направление is not None else активное_направление()
    итог = []
    for з in карточки(карта, направление=активное or None):
        if з.get("status") != "test" and з.get("id") not in candidates:
            continue
        # Причины СКЛАДЫВАЮТСЯ: у задачи с пометкой «может только владелец»
        # проверка тоже может врать, и тогда её не чинил никто — число
        # владельцу шлётся, а строителю задача не отдаётся (находка G-04).
        # Саму проверку для помеченной задачи строитель не пишет: её ищет
        # только `нет_инструкции`, поэтому за той же порцией он каждую ночь не
        # платит (находка C5 ревью 11.09.2026).
        if з.get("проверить_владельцу"):
            беда = нет_инструкции(з) or пометка_долга(з)
        else:
            беда = негодна_почему(з) or пометка_долга(з)
        if беда:
            итог.append((з.get("id", "?"), str(з.get("title", ""))[:90], беда))
    return итог


# Окно кандидата «сделано, но не заявлено»: коммит задачи был за последние
# CANDIDATE_DAYS суток, и ни одного — за последние QUIET_HOURS часов (работа
# по ней не идёт прямо сейчас).
CANDIDATE_DAYS = 14
QUIET_HOURS = 6
CANDIDATE_STATUSES = ("plan", "wip")


def dev_map_commit_times(root: Path, days: int) -> dict[str, list[float]] | None:
    """Времена коммитов по трейлеру `Dev-Map: <id>` за последние `days`.

    Один вызов git на всю карту. Git не ответил — None: «не прочитали» не
    равно «коммитов нет», и кандидатов тогда не называем вовсе.
    """
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "log", f"--since={days} days ago",
             "--format=%ct%x00%B%x1e"],
            capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    found: dict[str, list[float]] = {}
    for record in result.stdout.split("\x1e"):
        stamp, _, body = record.strip().partition("\x00")
        if not stamp.isdigit():
            continue
        for task_id in разбор_карточки.dev_map_ids(body):
            found.setdefault(task_id, []).append(float(stamp))
    return found


def done_but_unclaimed(cards: list[dict], commit_times: dict[str, list[float]], now: float,
                       days: int = CANDIDATE_DAYS, quiet_hours: int = QUIET_HOURS) -> list[str]:
    """id карточек `plan`/`wip`, где вся РАБОТА закрыта, а по задаче затихли коммиты.

    Только список: заявить «сделано» (перевести в `test`) — решение смены,
    машина по косвенному признаку готовность не объявляет (И-4).
    """
    found = []
    for card in cards:
        if card.get("status") not in CANDIDATE_STATUSES:
            continue
        work = формы.work_items(card.get("checklist"))
        if not work or not all(item.get("done") for item in work):
            continue
        recent = [t for t in commit_times.get(card.get("id"), []) if now - t <= days * 86400]
        if recent and now - max(recent) >= quiet_hours * 3600:
            found.append(card["id"])
    return found


def closing_candidates(dev_map: dict) -> list[str] | None:
    """Живые кандидаты активного направления; None — git не прочитан."""
    commit_times = dev_map_commit_times(КОРЕНЬ, CANDIDATE_DAYS)
    if commit_times is None:
        return None
    return done_but_unclaimed(карточки(dev_map, направление=активное_направление() or None),
                              commit_times, time.time())


def _print_closing_candidates() -> int:
    """`id :: title :: подсказка`, последней строкой — «к закрытию: N»."""
    import yaml
    dev_map = yaml.safe_load(КАРТА.read_text(encoding="utf-8"))
    candidates = closing_candidates(dev_map)
    if candidates is None:
        print("к закрытию: ? — git не прочитан, кандидатов не назвать")
        return 1
    titles = {card.get("id"): str(card.get("title", ""))[:90] for card in карточки(dev_map)}
    for task_id in candidates:
        print(f"{task_id} :: {titles.get(task_id, '')} :: переведи в test и впиши «проверка»")
    print(f"к закрытию: {len(candidates)}")
    return 0


def _печать_долга(порция: int = 0) -> int:
    """Печать долга строителя: `id :: title :: почему`, порция сверху."""
    import yaml
    карта = yaml.safe_load(КАРТА.read_text(encoding="utf-8"))
    candidates = set(closing_candidates(карта) or ())
    for номер, (ид, имя, беда) in enumerate(долг_строителя(карта, candidates=candidates), 1):
        print(f"{ид} :: {имя} :: {беда}")
        if порция and номер >= порция:
            break
    return 0
