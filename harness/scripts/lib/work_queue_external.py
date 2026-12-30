# Часть scripts/work-queue.py: ожидание внешнего: повтор приёмки, кнопка владельца, выпуск, очередь мутаций.
# Исполняется в пространстве имён work-queue.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции прибора в пробе видна каждой части.

# Карточка, которая ждёт не смену, а внешнее, — не работа: сторож скорости
# толкает смену взять её, смена отвечает «ждёт», и толчок повторяется впустую.
# Каждый носитель — журнал того, кого ждут; карта таких полей не несёт.
ОЧЕРЕДЬ_МУТАЦИЙ = "очередь-мутаций"
ВИД_ВЫПУСКА = "публикация"
ДВЕРЬ_ВЫПУСКА = b"scripts/publish.sh"
RETESTS_MEMORY = Path(parallel_tasks.CARDS_MEMORY).with_name("retests.json")


def _git(корень: str, *доводы: str) -> str:
    """Вывод git; отказ — исключение: «не ответил» и «коммитов нет» — разные ответы."""
    return subprocess.run(["git", "-C", корень, *доводы], capture_output=True, text=True, timeout=10, check=True).stdout


def _git_после(корень: str, после: float, *доводы: str) -> list[str]:
    return _git(корень, "log", f"--since=@{int(после)}", *доводы).split("\x02")


def повтор_приёмки(задача: dict, журналы: Path, корень: str, history=None) -> str | None:
    """Провал приёмки, после которого карточку или её пробу правили коммитом.

    Починка уже сделана — нужна новая приёмка, а не помощник. Время провала —
    у файла вывода, который приёмка пишет при провале. history (parallel_tasks.TaskFiles) —
    уже прочитанные коммиты: с ними git не зовётся.
    """
    ид = задача.get("id")
    try:
        провал = (журналы / "priyomka" / f"{ид}.вывод").stat().st_mtime
    except OSError:
        return None
    if history is not None:
        команда = str((задача.get("проверка") or {}).get("команда") or "")
        found = history.changed_after(ид, ПУТЬ_В_КОМАНДЕ.findall(команда), провал)
        return found and f"повтор приёмки: после провала коммит {found} — помощник не нужен"
    for тело in _git_после(корень, провал, "--fixed-strings", f"--grep={ид}", "--format=%h%x01%B%x02"):
        sha, _, текст = тело.strip().partition("\x01")
        if any(с.startswith("Dev-Map:") and ид in с for с in текст.splitlines()):
            return f"повтор приёмки: после провала коммит {sha} по карточке — помощник не нужен"
    пути = ПУТЬ_В_КОМАНДЕ.findall(str((задача.get("проверка") or {}).get("команда") or ""))
    if пути:
        sha = (_git_после(корень, провал, "--format=%h", "-1", "--", *пути) or [""])[0].strip()
        if sha:
            return f"повтор приёмки: после провала коммит {sha} в пробу — помощник не нужен"
    return None


def retests(failed: list[dict], logs: Path, root: str, history=None) -> dict[str, str]:
    """{id: причина} провалов, после которых карточку или её пробу правили.

    На карточку до двух `git log`, а хук конца хода спрашивает это каждый раз. Ответ помнится,
    пока те же HEAD, время провала и команда; отказ git не запоминается.
    """
    def ask(card: dict) -> str | None:
        return повтор_приёмки(card, logs, root, history)

    if history is not None:
        return {card.get("id"): why for card in failed if (why := ask(card))}

    def question(card: dict) -> list:
        try:
            moment = (logs / "priyomka" / f"{card.get('id')}.вывод").stat().st_mtime
        except OSError:
            moment = None
        return [moment, str((card.get("проверка") or {}).get("команда") or "")]

    def answered(card: dict) -> list | None:
        asked = question(card)
        try:
            return [asked, ask(card)]
        except (OSError, subprocess.SubprocessError):
            return None

    try:
        head = _git(root, "rev-parse", "HEAD").strip()
    except (OSError, subprocess.SubprocessError):
        return {}
    kept = paper_versions.read_json(logs / RETESTS_MEMORY)
    answers = kept["answers"] if kept.get("head") == head else {}
    new = [card for card in failed if answers.get(card["id"], [None])[0] != question(card)]
    if new:
        for card in new:
            answers.pop(card["id"], None)
        with ThreadPoolExecutor(8) as pool:
            answers.update({card["id"]: answer for card, answer in zip(new, pool.map(answered, new)) if answer})
        with contextlib.suppress(OSError):      # память ускоряет, для ответа не нужна
            paper_versions.write_json(logs / RETESTS_MEMORY, {"head": head, "answers": answers})
    return {card["id"]: answers[card["id"]][1] for card in failed if answers.get(card["id"], [0, None])[1]}


def _конверты(путь: Path) -> list[dict]:
    try:
        строки = путь.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    итог = []
    for строка in строки:
        try:
            запись = json.loads(строка)
        except ValueError:
            continue
        if isinstance(запись, dict) and isinstance(запись.get("data"), dict):
            итог.append(запись)
    return итог


def _возраст_мин(ts: object) -> float | None:
    try:
        момент = datetime.datetime.fromisoformat(str(ts))
    except ValueError:
        return None
    if момент.tzinfo is None:
        return None
    return (datetime.datetime.now(datetime.timezone.utc) - момент).total_seconds() / 60


def выпуск_идёт() -> bool:
    for cmdline in Path(os.environ.get("WORK_QUEUE_PROC_DIR") or "/proc").glob("[0-9]*/cmdline"):
        try:
            if ДВЕРЬ_ВЫПУСКА in cmdline.read_bytes():
                return True
        except OSError:
            continue
    return False


def ждут_кнопки(журналы: Path) -> dict[str, str]:
    """{id: причина} по последнему запросу согласия карточки: кнопка не нажата
    и срок её не вышел — ждём владельца; «да» на выпуск и publish.sh идёт — ждём выпуск."""
    import owner_word
    решено = {з["data"].get("nonce"): з.get("event")
              for з in _конверты(журналы / "consent-buttons.jsonl")
              if з.get("event") in ("consent.yes", "consent.no")}
    последний = {}
    for з in _конверты(журналы / "consent-requests.jsonl"):
        if з.get("event") == "consent.request":
            for ид in str(з.get("task") or "").split(","):
                if ид.strip():
                    последний[ид.strip()] = з
    итог, идёт = {}, None
    for ид, з in последний.items():
        вид = з["data"].get("вид", owner_word.ВИД_ПО_УМОЛЧАНИЮ)
        решение = решено.get(з["data"].get("nonce"))
        возраст = _возраст_мин(з.get("ts"))
        if решение is None and возраст is not None and возраст <= owner_word.срок_кнопки_мин(вид):
            итог[ид] = f"ждёт кнопку владельца («{вид}»)"
        elif решение == "consent.yes" and вид == ВИД_ВЫПУСКА:
            идёт = выпуск_идёт() if идёт is None else идёт
            if идёт:
                итог[ид] = "идёт выпуск (publish.sh) — помощник не нужен"
    return итог


def ждут_мутаций(журналы: Path) -> dict[str, str]:
    try:
        очередь = json.loads((журналы / ОЧЕРЕДЬ_МУТАЦИЙ / "очередь.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {ид: "ждёт бумагу мутаций (очередь среза)"
            for заявка in очередь.get("заявки") or [] for ид in заявка.get("ids") or []}


ALERT_CHECK = re.compile(r"alert-task\.py --is-green (\S+)")


def stale_alert_failures(failed: list[dict], logs: Path) -> dict[str, str]:
    """{id: причина} карточек, чей провал приёмки устарел: проверка — «зелёная ли тревога», а журнал
    тревог уже отвечает «зелёное» или «нет». Отметку снимет приёмка, помощнику чинить нечего."""
    keys = {card.get("id"): found[1] for card in failed
            if (found := ALERT_CHECK.search(str((card.get("проверка") or {}).get("команда") or "")))}
    try:
        lines = (logs / карточки_общие.JOURNAL_NAME).read_text(encoding="utf-8").splitlines() if keys else []
    except OSError:
        return {}
    said = {"зелёное": "повтор приёмки: тревога {} уже зелёная", "нет": "судить нечего: тревоги {} в журнале нет"}
    states = {card_id: карточки_общие.key_state([x for x in lines if key in x], key) for card_id, key in keys.items()}
    return {card_id: said[state].format(keys[card_id]) for card_id, state in states.items() if state in said}


def внешние_ожидания(data: dict, history=None) -> dict[str, str]:
    """{id: причина} карточек, которые ждут внешнего: повтор приёмки, кнопку
    владельца, идущий выпуск, очередь мутаций."""
    журналы = Path(конф.log_dir())
    корень = str(конф.конфиг().get("PROJECT_DIR") or Path(__file__).resolve().parent.parent)
    итог = {**ждут_мутаций(журналы), **ждут_кнопки(журналы)}
    провалы = [задача for line in data.get("lines") or [] for задача in line.get("tasks") or []
               if задача.get("status") == "test" and задача.get("провал_проверки")]
    итог.update(stale_alert_failures(провалы, журналы))
    итог.update(retests(провалы, журналы, корень, history))
    return итог
