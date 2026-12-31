# Часть scripts/work-queue.py: пачки однотипных задач: ключ, общие файлы, потолок.
# Исполняется в пространстве имён work-queue.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции прибора в пробе видна каждой части.

ПУТЬ_В_КОМАНДЕ = re.compile(r"(?:scripts|harness|docs|panel|skills|\.claude)/[\w./-]+")
ПАЧКА_ПО_УМОЛЧАНИЮ = {"задач": 6, "помощников": 3}


def ключ_пачки(задача: dict) -> str | None:
    """Ключ группы однотипных задач или None (одиночка).

    Явное `пачка:` ставит человек или разбор и перебивает выведенное. Выведенный
    ключ несёт характер и уровень: у пачки одни шаги пайплайна. summary в ключ
    не идёт: в нём указатели на документы, а не предмет правки.
    """
    if задача.get("пачка"):
        return str(задача["пачка"])
    глубина = задача.get("глубина") or {}
    начало = f"{глубина.get('характер') or '-'}/{глубина.get('уровень') or '-'}"
    источник = str(задача.get("источник") or "")
    if источник.startswith(карточки_общие.ALERT_SOURCE_PREFIX):
        return f"{начало}/тревога:{источник.split(':')[1]}"
    путь = ПУТЬ_В_КОМАНДЕ.search(str((задача.get("проверка") or {}).get("команда") or ""))
    return f"{начало}/{путь.group(0)}" if путь else None


# docs/ не в счёт: в тексте карточки это указатели на спеки и описи, а не предмет
# правки, и общий указатель склеивал бы несвязанные задачи.
ПУТЬ_КОДА = re.compile(r"(?:scripts|harness|panel|skills|\.claude)/[\w./-]+")
ПОЛЯ_С_ФАЙЛАМИ = ("title", "summary", "проверка", "как_проверить", "checklist")


def правимые_файлы(задача: dict) -> set[str]:
    """Пути кода, названные в тексте карточки.

    Источник — сама карточка: на 15.11 пути кода есть у 71 из 177 карточек работы,
    коммиты с Dev-Map — у 49, pretask.yaml — у 4, заявки на файлы пишутся по
    помощнику, а не по карточке, и есть только у идущей работы.
    """
    текст = " ".join(str(задача.get(поле) or "") for поле in ПОЛЯ_С_ФАЙЛАМИ)
    return {путь.rstrip(".,/") for путь in ПУТЬ_КОДА.findall(текст)}


def ключи_по_файлам(задачи: list[dict], потолок: int) -> dict[str, str]:
    """{id: «файлы:<общие>»} для карточек, связанных общими правимыми файлами.

    Связные компоненты: карточка с x и y склеивает x-группу с y-группой. Ключ —
    файлы, общие хотя бы двум карточкам компоненты. Явное `пачка:` и файл без
    пары в ключ не попадают — такие карточки идут по ключ_пачки(). Файл, который
    называют больше карточек, чем вмещает пачка, связью не считается: так пишут
    указатель («заведена КОДОМ (scripts/map-from-message.py)» — в 13 карточках
    15.11), и через него вся карта слипалась в одну компоненту.
    """
    родитель: dict[str, str] = {}

    def корень(узел: str) -> str:
        while родитель.setdefault(узел, узел) != узел:
            узел = родитель[узел]
        return узел

    файлы = {з["id"]: правимые_файлы(з) for з in задачи if not з.get("пачка")}
    всего = Counter(путь for свои in файлы.values() for путь in свои)
    файлы = {ид: {п for п in свои if всего[п] <= потолок} for ид, свои in файлы.items()}
    for ид, свои in файлы.items():
        for путь in свои:
            родитель[корень("ф:" + путь)] = корень(ид)
    компоненты: dict[str, list[str]] = {}
    for ид in файлы:
        компоненты.setdefault(корень(ид), []).append(ид)
    ключи = {}
    for члены in компоненты.values():
        счёт = Counter(путь for ид in члены for путь in файлы[ид])
        общие = sorted(путь for путь, раз in счёт.items() if раз > 1)
        if len(члены) > 1:
            ключи.update({ид: "файлы:" + ",".join(общие) for ид in члены})
    return ключи


def настройки_пачки(путь: str | Path | None = None) -> dict:
    """Блок `пачка:` из pipeline.yaml; нет файла или блока — умолчания.

    Читается при каждом вызове: потолок правят в конфиге, перезапуск не нужен.
    """
    файл = Path(путь) if путь else (Path(__file__).resolve().parent.parent
                                    / "harness" / "config" / "pipeline.yaml")
    try:
        блок = (yaml_fast.load(файл.read_text(encoding="utf-8")) or {}).get("пачка")
    except (OSError, yaml.YAMLError):
        блок = None
    return {**ПАЧКА_ПО_УМОЛЧАНИЮ, **(блок or {})}


def пачки(data: dict, направление: str | None = None,
          потолок: int | None = None) -> tuple[list[dict], list[str]]:
    """([{ключ, задачи}], [id одиночек]) среди той же работы, что видит `--готовые`.

    Общие правимые файлы собирают пачку первыми (ключи_по_файлам), остальное —
    по ключ_пачки(). Группа режется подряд в порядке порядок(): пачка из одной
    задачи — не пачка, её хвост уходит в одиночки.
    """
    потолок = потолок or настройки_пачки()["задач"]
    наст = настройки()
    места = порядок(data, направление=направление, настройки=наст,
                    внимание=внимание_владельца(суток=наст["внимание_суток"]),
                    тревоги=тревоги_сторожей(data), без_потолка=True)
    по_ид = {t.get("id"): t for line in data.get("lines") or [] for t in line.get("tasks") or []}
    работа = [по_ид[место["id"]] for место in работа_из_порядка(места)]
    по_файлам = ключи_по_файлам(работа, потолок)
    группы: dict[str | None, list[str]] = {}
    for задача in работа:
        ключ = по_файлам.get(задача["id"]) or ключ_пачки(задача)
        группы.setdefault(ключ, []).append(задача["id"])
    найденные, одиночки = [], []
    for ключ, ид_группы in группы.items():
        for с in range(0, len(ид_группы), потолок):
            кусок = ид_группы[с:с + потолок]
            if ключ is not None and len(кусок) > 1:
                найденные.append({"ключ": ключ, "задачи": кусок})
            else:
                одиночки += кусок
    return найденные, одиночки


# Тревоги сторожа сессий гаснут по состоянию смены: работы по их карточке нет.
WARDEN_ALERT_SOURCE = карточки_общие.ALERT_SOURCE_PREFIX + "session-warden:"
MESSAGE_CARD_WRITER = "scripts/map-from-message.py"
MESSAGE_ID = re.compile(r"inbox:\d+\.\d+")
WAITING_WHY_MAX = 60      # причина ожидания в строке сторожа скорости


def not_own_work(cards: list[dict], busy: set) -> set:
    """id карточек, которые брать незачем: тревогу снимет сам сторож сессий, а сообщение, из которого
    автомат завёл карточку, уже называет идущая (busy). Карточки автомата по одному сообщению —
    разные просьбы, друг друга они не закрывают."""
    led = {found for card in cards if card.get("id") in busy and card.get("завёл") != MESSAGE_CARD_WRITER
           for found in MESSAGE_ID.findall(str(card))}
    taken = set()
    for card in cards:
        source = str(card.get("источник") or "")
        named = set(MESSAGE_ID.findall(source)) if card.get("завёл") == MESSAGE_CARD_WRITER else set()
        if source.startswith(WARDEN_ALERT_SOURCE) or (named and named <= led):
            taken.add(card.get("id"))
    return taken


def waiting_answer(cards: list[dict]) -> list[str]:
    """«id — причина» открытых карточек, что ждут ответа: блокер без свободного пункта."""
    return sorted(f"{card.get('id')} — {str(card_blocker(card))[:WAITING_WHY_MAX]}" for card in cards
                  if card_blocker(card) and card.get("status") in ("plan", "wip") and not свободные_пункты(card))


def later_phase_cards(status: dict) -> set:
    """id фаз план_работ после первой открытой: план идёт фазами, а не весом."""
    plan = план_работ(os.environ.get("SPEED_WORK_PLAN"))
    later, open_seen = set(), False
    for phase in plan:
        ids = phase.get("задачи") or []
        if open_seen:
            later.update(ids)
        open_seen = open_seen or any(status.get(i) in ("plan", "wip") for i in ids)
    return later
