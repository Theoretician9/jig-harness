# Часть scripts/check-pipeline.py: стадия commit-msg: режим хакатона, доли карточек в пачке, трейлер.
# Исполняется в пространстве имён check-pipeline.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции гейта в пробе видна каждой части.


def judge_hackathon(task_id, price) -> int:
    """Режим и запретные файлы. Зовётся ПОСЛЕ общих проверок и только на их «можно»."""
    if not hackathon.active():
        print(f"[пайплайн] {task_id}: режим хакатон выключен (HARNESS_MODE не «хакатон») — "
              f"включается `hackathon.py --включить`")
        return 1
    entries = price._индекс()
    if entries is None:
        print("[пайплайн] индекс не прочитан: git не отдал состав коммита.")
        return 1
    try:
        touched = hackathon.touches_harness_guards([entry["путь"] for entry in entries])
    except RuntimeError as error:
        print(f"[пайплайн] {task_id}: {error} — хакатон без списка запретов не судится")
        return 1
    if touched:
        print(f"[пайплайн] {task_id}: хакатон не трогает сторожей/гейты/хуки харнеса:")
        for path in touched:
            print(f"    {path}")
        return 1
    steps = price.конфиг()["шаги"][hackathon.LEVEL]
    print(f"[пайплайн] {task_id}: хакатон, шаги: " + ", ".join(steps))
    return 0


def _cards_by_id(data):
    """id -> все экземпляры карточки: повтор id не должен прятать хакатон."""
    found = {}

    def walk(node):
        if isinstance(node, dict):
            if "id" in node and "status" in node:
                found.setdefault(node["id"], []).append(node)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(data)
    return found


def _cards_head_and_index():
    """(карточки HEAD, карточки индекса) по id или None: git не отдал карту."""
    was, now = _карта_из("HEAD:"), _карта_из(":")
    if was is None and _git_жив():
        was = {}
    if was is None or now is None:
        return None
    return _база_коммита(was, now, _cards_by_id), _cards_by_id(now)


def _is_hackathon_anywhere(task_id, before, after):
    # Уровень хакатон в HEAD или в индексе: понижение уровня тем же коммитом суд не снимает.
    return any(hackathon.is_hackathon(card)
               for card in before.get(task_id, []) + after.get(task_id, []))


def _only_map_leaves_hackathon(named, maps, price):
    """Дверь выхода: в индексе одна карта, и ни одна названная карточка не осталась хакатоном в wip.

    Без неё карточка, у которой срок вышел, запирала бы сама себя: понижение уровня
    или закрытие — тоже коммит с её трейлером.
    """
    entries = price._индекс()
    if entries is None or [entry["путь"] for entry in entries] != ["dev-map.yaml"]:
        return False
    after = maps[1]
    return all(after.get(task_id) and not any(
        hackathon.is_hackathon(card) and card.get("status") == "wip" for card in after[task_id])
        for task_id in named)


def _map_absent():
    """True, если git жив и dev-map.yaml нет ни в индексе, ни в HEAD (карточек хакатона нет)."""
    def _out(*args):
        try:
            done = subprocess.run(["git", "-C", str(КОРЕНЬ), *args], capture_output=True,
                                  text=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            return None
        return done.stdout if done.returncode == 0 else None
    in_index = _out("ls-files", "--", "dev-map.yaml")
    if _out("rev-parse", "-q", "--verify", "HEAD") is None:
        in_head = ""
    else:
        in_head = _out("ls-tree", "HEAD", "--", "dev-map.yaml")
    return in_index == "" and in_head == ""


def commit_msg_gate(message_path):
    """Стадия commit-msg: трейлер «Dev-Map: <id>» хакатона -> суд хакатона по индексу.

    Сообщение коммита на стадии pre-commit ещё не написано, поэтому трейлер
    читается только здесь; общие проверки при единственной wip хакатона
    pre-commit отложил сюда, остальные уже отработал.
    """
    try:
        text = Path(message_path).read_text(encoding="utf-8")
    except OSError as error:
        print(f"[пайплайн] сообщение коммита не прочитано ({error}): трейлер Dev-Map неизвестен.")
        return 1
    ids = cards.dev_map_ids(text)
    code = judge_by_trailer(ids)
    if code:
        return code
    # Без трейлера и без включённого режима суду хакатона нечего делать: карту не читаем.
    if not ids and not hackathon.active():
        return 0
    if _map_absent():
        return 0
    maps = _cards_head_and_index()
    if maps is None:
        print("[пайплайн] карта не прочитана: git не отдал dev-map.yaml — судить нечем.")
        return 1
    named = [task_id for task_id in dict.fromkeys(ids) if _is_hackathon_anywhere(task_id, *maps)]
    if not ids and not _trailer_present_or_door(maps):
        return 1
    price = _модуль_цены()
    # Чей коммит, знает только трейлер: общие проверки единственной wip хакатона
    # pre-commit отложил сюда, и шагами хакатона они судят лишь коммит с его трейлером.
    wip_id, wip_card = wip_task_in_index()
    if hackathon.is_hackathon(wip_card):
        code = run_checks(price, wip_id in ids)
        if code:
            return code
    if not named:
        return 0
    if _only_map_leaves_hackathon(named, maps, price):
        return 0
    return judge_hackathon(", ".join(named), price)


def rename_sides(path):
    """(прежнее имя, имя после) пути numstat: «a/{b => c}/d», «b => c»; без переименования — оба одно."""
    if " => " not in path:
        return path, path
    head, brace, rest = path.partition("{")
    if not brace:
        return tuple(path.split(" => ", 1))
    middle, _, tail = rest.partition("}")
    return tuple((head + side + tail).replace("//", "/") for side in middle.split(" => ", 1))


def follow_renames(commits):
    """[(ids, {путь: добавлено})] под последними именами файлов: строки, дописанные до
    переименования, числятся за новым именем — под ним их показывает индекс."""
    followed = []
    for ids, entries in commits:
        for before, after in (rename_sides(path) for path, _lines in entries):
            for _ids, added in followed:
                if before != after and before in added:
                    added[after] = added.get(after, 0) + added.pop(before)
        followed.append((ids, {rename_sides(path)[1]: lines for path, lines in entries}))
    return followed


def commits_of_range(price, git_range, root=None, known=None):
    """[(id карточек трейлеров, [(путь, добавлено)])] коммитов диапазона, старые первыми;
    None — git диапазон не прочитал. id, которого нет в карте индекса, — не карточка:
    иначе выдуманные трейлеры дробили бы крупную работу на мелкие доли. known — карточки
    другой карты: у предпроверки подачи карта ветки не в индексе."""
    history = price.история_задач(root, git_range)
    if history is None:
        return None
    known = _статусы(_карта_из(":") or {}) if known is None else known
    return [([task_id for task_id in cards.dev_map_ids(body) if task_id in known], price.записи_счёта(numstat))
            for _sha, _date, body, numstat in reversed(history)]


def built_at(base, root=None):
    """Целиком собранные документы по реестру основания: пересобирает их очередь, а не карточка.
    Собранный частично остаётся в цене: рукописное в нём пересборка не стирает.
    Реестр ветки не читается — иначе она объявила бы собранным свой код."""
    return record_merge.built_docs(_git_out(root or КОРЕНЬ, "show", f"{base}:{record_merge.MECHANISMS}"), whole=True)


def card_shares(price, staged, commits, named, built=()):
    """{id: признаки} — объём каждой названной карточки в общем индексе пачки.

    Карточке принадлежат коммиты с её трейлером: коммит с двумя трейлерами — каждой
    целиком (делить объём — занижать цену обеих). Ничьё — коммиты без карточки и строки
    индекса, которых нет ни в одном коммите, — вменено каждой карточке: иначе работа
    уходила бы из суда вместе с трейлером. Мерка — итог в индексе: переписанный заново
    файл строк не прибавляет, и карточка, одна в диапазоне, стоит ровно свой индекс.
    Собранные документы (built) цены не добавляют никому, чей бы коммит их ни принёс."""
    shares = {task_id: [] for task_id in named}
    commits = follow_renames(commits)
    for entry in staged:
        if entry["путь"] in built:
            continue
        path = rename_sides(entry["путь"])[1]
        touching = [(ids, added[path]) for ids, added in commits if path in added]
        unseen = entry["добавлено"] - sum(lines for _ids, lines in touching)
        if unseen > 0 or not touching:
            touching.append(([], unseen))
        # Создатель — первый, кто вписал строки: пустой файл чужой рукой цены не снимает.
        creators = next((ids for ids, lines in touching if lines), touching[0][0])
        for task_id, entries in shares.items():
            own = [lines for ids, lines in touching if not ids or task_id in ids]
            if own:
                entries.append({"путь": entry["путь"], "добавлено": min(sum(own), entry["добавлено"]),
                                "новый": entry["новый"] and (not creators or task_id in creators)})
    return {task_id: price.признаки_коммита(entries) for task_id, entries in shares.items()}


def shares_of_batch(price, named):
    """Доли карточек пачки, когда ворота судят диапазон (HARNESS_GATE_RANGE ставит очередь
    слияния). None — диапазона нет или он не прочитан: судится весь индекс целиком."""
    git_range = os.environ.get("HARNESS_GATE_RANGE")
    if not git_range or not named:
        return None
    commits, staged = commits_of_range(price, git_range), price._индекс()
    if commits is None or staged is None:
        print(f"[пайплайн] диапазон {git_range} не прочитан — каждой карточке вменён весь индекс")
        return None
    built = built_at(git_range.partition("..")[0])
    orphans = sum(not ids and any(path not in built for path, _lines in added) for ids, added in commits)
    if orphans:
        print(f"[пайплайн] коммитов без трейлера Dev-Map на карточку карты: {orphans} — "
              f"вменены каждой карточке: {', '.join(named)}")
    return card_shares(price, staged, commits, named, built)


def large_without_spec(root, base, tree, tip, by_id, named):
    """{id: цена} карточек ветки, которым ворота очереди откажут за крупную работу без spec:, —
    мерка ворот до слияния (предпроверка подачи). None — git не ответил. Бумаги по spec: и
    закрытие судят только ворота."""
    price = _модуль_цены()
    settings = price.конфиг()
    commits = commits_of_range(price, f"{base}..{tip}", root, by_id)
    staged = price._индекс(root, base, tree)
    if commits is None or staged is None:
        return None
    if _no_card_work_commit(staged):
        return {}
    watershed = (settings.get("строгость") or {}).get("водораздел")
    judged = [task_id for task_id in named
              if (card := by_id.get(task_id) or {}).get("status") == "wip" and not card.get("spec")
              and not hackathon.is_hackathon(card) and not старше_водораздела(card, watershed)
              and "спека" in шаги_под_состояние(settings, card)]
    shares = card_shares(price, staged, commits, judged, built_at(base, root))
    prices = {task_id: price.цена(share, settings["веса"]) for task_id, share in shares.items()}
    return {task_id: value for task_id, value in prices.items()
            if price.уровень(value, settings["пороги"]) == "крупная"}


def shares_of_branch(price, ids):
    """То же на commit-msg: коммиты ветки от merge-base с master и сам коммит из индекса."""
    base = price.база_ветки()
    if not base or not ids:
        return None
    commits, staged, own = commits_of_range(price, f"{base}..HEAD"), price._индекс(None, base), price._индекс()
    if commits is None or staged is None or own is None:
        return None
    commits.append((ids, [(entry["путь"], entry["добавлено"]) for entry in own]))
    return card_shares(price, staged, commits, ids, built_at(base))


def judge_by_trailer(ids):
    """Суд крупной работы на commit-msg — меркой ворот очереди: вся ветка от merge-base
    с master вместе с индексом, задача — по трейлеру (он есть лишь здесь).

    Мерка коммита пропускала задачу, набранную мелкими коммитами, и очередь
    краснела через часы (13.12). Одна wip и крупный сам коммит — pre-commit
    уже судил ту же работу, второй суд не нужен."""
    карта = _карта_из(":")
    price = _модуль_цены()
    настройки = price.конфиг()

    def крупная(признаки):
        return price.уровень(price.цена(признаки, настройки["веса"]), настройки["пороги"]) == "крупная"

    признаки = price.признаки_ветки()
    if признаки is None:
        return 0           # pre-commit уже отказал на этом же «индекс не прочитан»
    if not крупная(признаки):
        return 0
    if len(_wip_cards(карта)) < 2 and крупная(price.признаки_коммита() or {}):
        return 0
    return run_checks(price, False, ids, признаки, shares_of_branch(price, ids))


def подсказать_перевод_в_wip(путь):
    """Коммит прошёл, а трейлер называет карточку не в работе: подсказка, не отказ.

    Сам гейт карточку в wip не переводит: карту пишет один писатель
    (оркестратор), а взятие в работу требует глубины, которую назначает он, —
    помощник, поправивший карту сам, получал отказ «взята без глубины» (13.12).
    """
    карта = _карта_из(":")
    if not карта:
        return
    ids = cards.dev_map_ids(Path(путь).read_text(encoding="utf-8"))
    for карточка in названные_не_в_работе(ids, карта):
        print(f"[пайплайн] {карточка}: работа по ней идёт, а карточка "
              "не в wip — попроси оркестратора перевести её в wip с глубиной; "
              "крупную работу без этого ворота очереди отклонят")


def записать_дверь_в_сообщение(путь):
    """Дверь, открытая на коммите, уходит в его сообщение трейлером «Pipeline-Door: <почему>».

    Окружение коммита до ворот очереди не доходит: 13.12 десять веток прошли
    локально дверью и были отказаны очередью. Трейлер несёт дверь в истории,
    очередь находит его в коммитах ветки (merge-queue.gate_env).
    """
    if not os.environ.get("HARNESS_PIPELINE_FORCE"):
        return
    причина = " ".join((os.environ.get("HARNESS_PIPELINE_WHY") or "").split())
    if not причина:
        return
    готово = subprocess.run(["git", "interpret-trailers", "--in-place", "--if-exists",
                             "addIfDifferent", "--trailer", f"Pipeline-Door: {причина}", str(путь)],
                            capture_output=True, text=True, timeout=30)
    if готово.returncode:
        print(f"[пайплайн] трейлер Pipeline-Door не записан ({готово.stderr.strip()}): "
              "ворота очереди двери не увидят")


def _trailer_present_or_door(maps):
    """Коммит без трейлера Dev-Map при активном режиме: пускает только дверь с причиной."""
    mode_cards = [task_id for task_id in dict.fromkeys([*maps[0], *maps[1]])
                  if _is_hackathon_anywhere(task_id, *maps)]
    if not mode_cards or not hackathon.active() or _no_card_work_commit():
        return True
    if дверь_открыта(", ".join(mode_cards), "коммит без трейлера Dev-Map при режиме хакатон"):
        return True
    print("[пайплайн] режим хакатон активен, а в сообщении нет трейлера Dev-Map: суд "
          "хакатона по трейлеру, без него он молчит. Добавь строку:")
    for task_id in mode_cards:
        print(f"    Dev-Map: {task_id}")
    print("    Честная дверь: HARNESS_PIPELINE_FORCE=1 и HARNESS_PIPELINE_WHY='почему'.")
    return False


# Пути, правка которых не работа карточки: память, передача смены и сама карта с
# архивом. Трейлер нужен суду хакатона, чтобы знать, чью работу судить; здесь
# судить нечего, а служебному писателю (devmap-selfheal, передача смены) назвать
# некого — 18.12.2026 оба шли в отказ или в дверь. Каталог — со слешем на конце.
# Взятие в работу судит pre-commit по самой карте. Передача смены — ещё STATE.md и
# журналы с итогами проверок в .tasks/: их цена копии стоила двери на каждом рубеже.
NO_CARD_WORK = ("память/", "docs/handover/", ".tasks/", "STATE.md", "dev-map.yaml", "docs/dev-map-archive.yaml")
# Только записи: код, положенный в те же каталоги, — работа. Незнакомое расширение — тоже.
RECORD_EXTS = {".md", ".yaml", ".yml", ".json", ".jsonl", ".txt", ".log", ".msg", ".patch", ".diff",
               ".png", ".jpg", ".pdf", ".tsv"}


def _is_daemon_mark(path):
    """Отметка разбора прямо в память/ без расширения (.tasks-triaged): её коммитит демон
    memory-commit, трейлера он не ставит. Судит вид имени, а не ключ DAEMON_OWNED_PATHS: у копии
    стоит прежний короткий ключ, обновление его не меняет, и демон встал бы. «.sh» — код."""
    mark = re.fullmatch(r"память/(\.[^./]+)", path)
    return bool(mark) and mark[1].lower() not in _sibling("file_names", "check-file-names.py").расширения_кода()


def _is_record(path):
    listed = any(path == prefix or (prefix.endswith("/") and path.startswith(prefix)) for prefix in NO_CARD_WORK)
    return listed and (Path(path).suffix.lower() in RECORD_EXTS or _is_daemon_mark(path))


def _no_card_work_commit(staged=None):
    """Весь индекс — записи из NO_CARD_WORK; у переноса судятся обе стороны. Один файл
    кода рядом — и коммит судится целиком, как прежде. Индекс не прочитан — работа."""
    staged = _модуль_цены()._индекс() if staged is None else staged
    return bool(staged) and all(_is_record(side) for entry in staged for side in rename_sides(entry["путь"]))
