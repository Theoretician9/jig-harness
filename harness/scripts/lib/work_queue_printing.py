# Часть scripts/work-queue.py: печать режимов: порядок, готовые, пачки, проверки, что запустить.
# Исполняется в пространстве имён work-queue.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции прибора в пробе видна каждой части.

def ready_ids(data: dict) -> list[str]:
    """id готовых задач в порядке порядок(), без потолка."""
    settings = настройки()
    places = порядок(data, направление=активное_направление(), настройки=settings,
                     внимание=внимание_владельца(суток=settings["внимание_суток"]),
                     тревоги=тревоги_сторожей(data), без_потолка=True)
    return [place["id"] for place in работа_из_порядка(places)]


def broken_dependencies(data: dict) -> tuple[list[str], int]:
    """(«id → предшественник» зависимостей от карточек, которых в карте нет; всего зависимостей)."""
    cards = [card for line in data.get("lines") or [] for card in line.get("tasks") or []]
    known = {card.get("id") for card in cards}
    links = [(card.get("id"), before) for card in cards for before in dict.fromkeys(зависимости_задачи(card))]
    return [f"{ident} → {before}" for ident, before in links if before not in known], len(links)


def напечатать_готовые(data: dict, ждут: bool = False, битые: bool = False) -> None:
    """`--готовые`: «готовых: N» и id по строке в порядке порядок(), без потолка.

    Читают судья режимов и оркестратор, раздающий работу параллельно, поэтому
    список полный, а не первые десять, как у `--порядок`. `ждут` и `битые`
    добавляют объяснения после id — их строки с пробелами, id без пробелов.
    """
    ид_готовых = ready_ids(data)
    print(f"готовых: {len(ид_готовых)}")
    for ид in ид_готовых:
        print(ид)
    if ждут:
        напр = активное_направление()
        ждущие = невыполненные(data)
        циклы_членов = циклы_ожидания(ждущие)
        в_линии = [t for line in data.get("lines") or []
                   if not напр or line.get("id") == напр
                   for t in line.get("tasks") or []]
        циклы = {}
        for задача in в_линии:
            ид = задача.get("id")
            if not ждёт_зависимость(задача, ждущие):
                continue
            for пред, статус in ждущие[ид]:
                print(f"ждёт: {ид} ← {пред} ({статус})")
            if ид in циклы_членов:
                циклы.setdefault(id(циклы_членов[ид]), циклы_членов[ид])
        for цикл in циклы.values():
            print("цикл зависимостей: " + " → ".join(цикл))
    if битые:
        broken, total = broken_dependencies(data)
        for link in broken:
            print(f"битая зависимость: {link}")
        # Ноль пишем словами: молчание нельзя отличить от «прибор не смотрел».
        print(f"зависимостей в карте: {total}")


def напечатать_пачки(data: dict) -> None:
    """`--пачки`: «пачек: N из M задач», строка на пачку, «одиночки: …»."""
    найденные, одиночки = пачки(data, направление=активное_направление())
    всего = sum(len(п["задачи"]) for п in найденные) + len(одиночки)
    print(f"пачек: {len(найденные)} из {всего} задач")
    for п in найденные:
        print(f"{п['ключ']}: " + ", ".join(п["задачи"]))
    if одиночки:
        print("одиночки: " + ", ".join(одиночки))


def напечатать_проверки(data: dict) -> None:
    """`--проверки`: «проверок: N» и по строке «id ключ-тревоги» на открытую
    тревогу проверки, по всей карте. Читает поток проверок; очередь основной сессии их не видит."""
    места = порядок(data, направление="", настройки=настройки(), без_потолка=True,
                    проверки=True)
    карточки = {t.get("id"): t for line in data.get("lines") or []
                for t in line.get("tasks") or []}
    наст = настройки()
    print(f"проверок: {len(места)}")
    for м in места:
        print(f"{м['id']} {тревога_проверки(карточки[м['id']], наст)}")


def waiting_reasons(card: dict, unmet: dict, external: dict, cfg: dict) -> list[tuple[str, str]]:
    """[(вид, почему)] для открытой карточки, которую прибор не называет работой."""
    task_id, waits = card.get("id"), parallel_tasks.WAITS
    found = [(waits, f"{before} ({status})") for before, status in unmet.get(task_id, [])]
    if task_id in external:
        found.append((waits, external[task_id]))
    if card_blocker(card):
        found.append((waits, card_blocker(card)))
    if тревога_проверки(card, cfg):
        found.append((parallel_tasks.TAKEN, "тревога проверки: её берёт поток проверок"))
    return found or [(waits, "прибор очереди не считает её работой")]


def print_launchable(map_path: str, limit: int | None, full: bool) -> None:
    """`--запустить`: места порядка и причины ожидания отдаёт прибор, отбирает parallel_tasks."""
    cfg, line = настройки(), активное_направление()
    rules = {**parallel_tasks.DEFAULTS, **(cfg.get("запуск") or {})}
    root = Path(__file__).resolve().parent.parent
    project = Path(конф.конфиг().get("PROJECT_DIR") or root)
    letters = Path(конф.из_файла(конф.путь_harness_conf()).get("EVOLUTION_DIR") or project).expanduser()
    memory = Path(конф.log_dir())
    # Предел ответа — 10 с, а git под нагрузкой медлен: история читается, пока разбирается карта.
    files = parallel_tasks.TaskFiles(project, rules["общие_файлы"], letters, memory / parallel_tasks.MEMORY)
    data = yaml_fast.load_map(Path(map_path).read_text(encoding="utf-8"), memory / parallel_tasks.CARDS_MEMORY) or {}
    cards = [(part.get("id"), card) for part in data.get("lines") or [] for card in part.get("tasks") or []]
    opened = [card for line_id, card in cards if (not line or line_id == line)
              and (card.get("status") in parallel_tasks.OPEN or card.get("провал_проверки"))]
    with ThreadPoolExecutor(1) as pool:
        busy = pool.submit(parallel_tasks.occupied, root, project, cards, rules["общие_файлы"])
        files.read({card["id"]: card for _, card in cards})
        external = внешние_ожидания(data, files)
        busy = busy.result()
    places = работа_из_порядка(порядок(
        data, направление=line, настройки=cfg, внимание=внимание_владельца(суток=cfg["внимание_суток"]),
        тревоги=тревоги_сторожей(data), без_потолка=True, внешние=external))
    ready, unmet, phases, waits = {p["id"] for p in places}, невыполненные(data), фазы_плана(cfg), {}
    for card in opened:
        if card["id"] not in ready:
            waits[card["id"]] = waiting_reasons(card, unmet, external, cfg)
            places.append({"id": card["id"], "ярус": ЯРУС_ОТКРЫТОЙ, "почему": "",
                           "ступень": фаза_карточки(card, cfg, phases)[0]})
    print("\n".join(parallel_tasks.launchable(places, waits, busy, files, rules, work_plan(), limit, full)))


def напечатать(data: dict, с_порядком: bool = False) -> None:
    работа, ждут = разобрать(data)
    print(f"работа: {работа}")
    print("ждут: " + "; ".join(ждут))
    if not с_порядком:
        return
    # Старые две строки печатаются ВСЕГДА и первыми: их читают сторож сессий и
    # осмотр сессии. Порядок идёт следом одним и тем же разбором карты — иначе
    # осмотр разбирал бы файл в 390 КБ дважды.
    наст = настройки()
    напр = активное_направление()
    if not напр:
        print("порядок: направление не выбрано (ACTIVE_LINE пуст) — считаю по всей карте")
    места = порядок(data, направление=напр, настройки=наст,
                    внимание=внимание_владельца(суток=наст["внимание_суток"]),
                    тревоги=тревоги_сторожей(data))
    голова = головные(места)
    if голова:
        print(f"сейчас делаем: {голова[0]['id']} — {голова[0]['почему']}")
    else:
        print("сейчас делаем: очередь пуста")
    for номер, м in enumerate(места[:наст["потолок_строк"]], 1):
        print(f"  {номер}. {м['id']} · {м['вес']} · {м['почему']}")
