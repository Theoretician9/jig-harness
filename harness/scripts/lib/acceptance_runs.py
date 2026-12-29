# Часть scripts/acceptance.py: прогон мутаций: пачка, очередь, ночной проход долга.
# Исполняется в пространстве имён acceptance.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции приёмки в пробе видна каждой части.

class QueueBusy(Exception):
    """Очередь среза занята дольше предела ожидания: прогон не состоялся."""


QUEUE_BUSY_RC = 75


def мутации_задачи(ид: str, корень: Path, прибор: list[str]) -> int | None:
    """Прогнать мутации механизмов задачи в её бумагу. Дыр N; None — механизмов
    нет или история не прочитана (бумага тогда не пишется). Срок захода вышел
    до конца задачи — QueueBusy: прогон не состоялся, его повторят."""
    try:
        итог = мутации_пачки([ид], корень, прибор)
    except HistoryUnread:
        return None
    if ид not in итог:
        raise QueueBusy("срок захода вышел раньше, чем механизмы задачи догнаны")
    return итог[ид]


def _batch_lines(ids: list[str], корень: Path, файл: str) -> str | None:
    """Строки механизма для прогона пачки: объединение строк её задач. None — хоть
    одна задача сузить не даёт, механизм гонится целиком."""
    lines: set[int] = set()
    for ид in ids:
        own = task_changed_lines(ид, корень, файл)
        if own is None:
            return None
        lines |= {int(n) for n in own.split(",")}
    return ",".join(map(str, sorted(lines)))


ИСТОРИЯ_МЕХАНИЗМОВ = "мутации-механизмов.tsv"


def _history_path() -> Path:
    return Path(конф.log_dir()) / ИСТОРИЯ_МЕХАНИЗМОВ


def mechanism_estimates() -> dict[str, float]:
    """Оценка длительности механизма, с: медиана пяти последних прогонов из
    истории. Механизм без истории — медиана всех известных (нет истории — 0)."""
    import statistics
    прогоны: dict[str, list[float]] = {}
    try:
        строки = _history_path().read_text(encoding="utf-8").splitlines()
    except OSError:
        строки = []
    for строка in строки:
        поля = строка.split("\t")
        try:
            прогоны.setdefault(поля[1], []).append(float(поля[2]))
        except (IndexError, ValueError):
            continue
    return {м: statistics.median(с[-5:]) for м, с in прогоны.items()}


def _record_mechanism(файл: str, секунд: float, покраснели: int, дыр: int) -> None:
    """Строка истории ПО ГОТОВНОСТИ механизма: она же оценка для плана захода."""
    путь = _history_path()
    try:
        путь.parent.mkdir(parents=True, exist_ok=True)
        with путь.open("a", encoding="utf-8") as fh:
            fh.write(f"{int(time.time())}\t{файл}\t{секунд:.0f}\t{покраснели}\t{дыр}\n")
    except OSError as error:
        print(f"мутации: история длительностей не записана: {error}", flush=True)


def _run_deadline() -> float | None:
    """Мягкий срок захода (эпоха) из MUTATION_DEADLINE_TS: его ставит дверь среза
    до предела юнита с запасом. Пусто — без срока (ручной запуск вне двери)."""
    try:
        return float(os.environ["MUTATION_DEADLINE_TS"])
    except (KeyError, ValueError):
        return None


def batch_plan(по_задаче: dict[str, list[str] | None], оценки: dict[str, float]) -> list[str]:
    """Порядок механизмов захода: задачи — от дешёвой к дорогой по оценке, механизмы
    — задачей подряд. Обрыв или срок тогда застают больше готовых бумаг: одна
    задача на десятки механизмов иначе держит за собой все малые."""
    известные = sorted(оценки.values())
    # Без истории цена задачи — число её механизмов, а не ноль у всех.
    обычная = известные[len(известные) // 2] if известные else 1.0

    def цена(mechanisms: list[str]) -> float:
        return sum(оценки.get(м, обычная) for м in mechanisms)

    порядок: list[str] = []
    for ид in sorted((и for и in по_задаче if по_задаче[и]), key=lambda и: цена(по_задаче[и])):
        порядок += [м for м in по_задаче[ид] if м not in порядок]
    return порядок


def мутации_пачки(ids: list[str], корень: Path, прибор: list[str]) -> dict[str, int | None]:
    """Мутации пачки задач: общий механизм гонится ОДИН раз (по строкам всех её
    задач), бумага каждой задачи — только её механизмы. {id: дыр | None}.

    Бумага задачи пишется, КАК ТОЛЬКО догнаны её механизмы, а строка механизма с
    длительностью печатается сразу: обрыв захода по пределу юнита оставляет
    готовое и виден в журнале. После мягкого срока новый механизм не начинается;
    задачи с недогнанными механизмами в ответ не входят: о каждой печатается,
    сколько мутаций заход прогнал по-новой, — по этому числу очередь решает, тратить
    ли заявке попытку. Добьёт её следующий заход, сделанные мутации отдаст кэш прибора."""
    по_задаче = {ид: механизмы_задачи(ид, корень) for ид in ids}
    head = _git_lines(корень, "rev-parse", "HEAD")
    if not head:
        raise HistoryUnread("git rev-parse HEAD не ответил")
    итог: dict[str, int | None] = {ид: None for ид, m in по_задаче.items() if not m}
    оценки = mechanism_estimates()
    чьи = {м: [ид for ид in ids if м in (по_задаче[ид] or ())] for м in batch_plan(по_задаче, оценки)}
    срок = _run_deadline()
    print(f"мутации: заход {len(чьи)} механизмов, оценка "
          f"{sum(оценки.get(м, 0) for м in чьи) / 60:.0f} мин"
          + (f", срок {time.strftime('%H:%M', time.localtime(срок))}" if срок else ""), flush=True)
    прогоны = {}
    новых: dict[str, int] = {}
    for файл, owners in чьи.items():
        if срок and time.time() >= срок:
            print(f"мутации: срок захода вышел — не начато механизмов {len(чьи) - len(прогоны)}",
                  flush=True)
            break
        # Шаг задачи и проход долга гоняют мутации ИЗМЕНЁННЫХ задачей строк; полный набор — недельный прогон.
        env = dict(os.environ)
        lines = _batch_lines(owners, корень, файл)
        if lines:
            env["MUT_ONLY_LINES"] = lines
        else:
            env.pop("MUT_ONLY_LINES", None)
        # Файл истории — для захода; самотесты копий прибора во временных репо он бы сбил.
        env.pop("HARNESS_GIT_HISTORY", None)
        начало = time.monotonic()
        ответ = subprocess.run(прибор + ["--механизм", файл], cwd=str(корень), env=env,
                               capture_output=True, text=True, errors="replace")
        секунд = time.monotonic() - начало
        if ответ.returncode == QUEUE_BUSY_RC:
            raise QueueBusy((ответ.stdout + ответ.stderr).strip())
        вывод = ответ.stdout + ответ.stderr
        for line in вывод.splitlines():
            if "правка без мутаций" in line:
                print(line.strip(), flush=True)
        итог_прибора = ИТОГ_ПРИБОРА.findall(вывод)
        # Прибор без итога ничего не доказал — это дыра, а не тишина.
        покраснели, дыр, кэш = (tuple(int(x or 0) for x in итог_прибора[-1])
                                if итог_прибора else (0, 1, 0))
        недогон = НЕДОГОН_ПРИБОРА.findall(вывод)
        прогоны[файл] = (вывод, покраснели, дыр)
        # Дыра «без итога» — не ход: засчитай её, и сломанный прибор крутил бы заявку
        # в очереди без траты попыток.
        новых[файл] = покраснели + дыр - кэш if итог_прибора else 0
        print(f"механизм {len(прогоны)}/{len(чьи)} {файл}: {секунд:.0f} с, покраснели {покраснели}, "
              f"дыр {дыр}, из кэша {кэш}" + (f", не прогнано {недогон[-1]}" if недогон else "")
              + f" (задачи {','.join(owners)})", flush=True)
        _record_mechanism(файл, секунд, покраснели, дыр)
        for ид in owners:
            mechanisms = по_задаче[ид]
            if ид not in итог and all(м in прогоны for м in mechanisms):
                итог[ид] = _write_paper(ид, корень, head[0], {м: прогоны[м] for м in mechanisms})
                print(f"мутации задачи {ид}: дыр {итог[ид]}, бумага {журнал_мутаций(корень, ид)}",
                      flush=True)
    for ид in ids:
        if ид not in итог:
            сдвиг = sum(новых[м] for м in по_задаче[ид] if м in новых)
            print(f"мутации задачи {ид}: не догнана, новых мутаций {сдвиг} — срок захода вышел; "
                  "подай её снова, готовые мутации отдаст кэш прибора", flush=True)
    return итог


def _write_paper(ид: str, корень: Path, head: str, прогоны: dict) -> int:
    """Бумага задачи из прогонов её механизмов; отдаёт дыр."""
    покраснели = sum(к for _, к, _ in прогоны.values())
    дыр = sum(д for _, _, д in прогоны.values())
    куски = [f"--- {файл}\n{вывод}" for файл, (вывод, _, _) in прогоны.items()]
    итог = f"=== мутации задачи {ид}: покраснели {покраснели}, дыр {дыр} ==="
    журнал = журнал_мутаций(корень, ид)
    журнал.parent.mkdir(parents=True, exist_ok=True)
    журнал.write_text("\n".join([f"коммит {head}"] + куски + [итог]) + "\n", encoding="utf-8")
    return дыр


ДЫРЫ_БУМАГИ = re.compile(r"мутации: .+: дыр \d+")


def задачи_с_долгом_мутаций(карта: dict, корень: Path) -> list[str]:
    """Задачи для прохода долга: `test` с долгом мутаций и родители открытых
    карточек <id>-prod-debt — у хакатона мутаций другого прохода нет. Долг из
    одних дыр в бумаге неизменного кода не берётся: прогон того же кода даст
    те же дыры, а час прибора уйдёт у задач, чей прогон что-то решит."""
    ids = []
    for з in карточки(карта):
        ид = з.get("id", "?")
        if з.get("status") == "test":
            долг = долг_мутаций_задачи(з, корень)
        elif (з.get("status") not in разбор_карточки.CLOSED_STATUSES
              and ид.endswith(_хакатон().DEBT_SUFFIX)):
            ид = ид[:-len(_хакатон().DEBT_SUFFIX)]
            долг = долг_мутаций(ид, корень, ["мутации"])
        else:
            continue
        if долг and "не прочитана" not in долг and not all(
                ДЫРЫ_БУМАГИ.fullmatch(часть) for часть in долг.split("; ")):
            ids.append(ид)
    return list(dict.fromkeys(ids))


def ночные_мутации(карта: dict, корень: Path, прибор: list[str], писатель) -> list:
    """Проход долга мутаций одной пачкой: общий механизм гонится раз, дешёвые
    задачи первыми, строки задачи — как в шаге, который долг отложил. Дыр 0 гасит
    карточку слабой пробы, дыры или их отсутствие заводят её. Отдаёт [(id, дыр | None)]."""
    import hashlib
    ids = задачи_с_долгом_мутаций(карта, корень)
    try:
        готово = мутации_пачки(ids, корень, прибор) if ids else {}
    except (QueueBusy, HistoryUnread):
        return []  # очередь занята: проход повторят, а не заводят карточку «слабая проба»
    итог = []
    for ид, дыр in готово.items():
        ключ = "task-mutations:" + hashlib.sha1(ид.encode()).hexdigest()[:12]
        if дыр == 0:
            писатель(["--resolve", ключ])
        else:
            беда = f"дыр {дыр}" if дыр else "мутаций для её механизмов нет"
            писатель(["--key", ключ, "--title", f"Проба слабая: мутации задачи {ид} — {беда}",
                      "--text", f"Журнал .tasks/{ид}/мутации.log. Приёмка не примет задачу, "
                                "пока мутации механизмов задачи не покраснеют все."])
        итог.append((ид, дыр))
    return итог


def _mutation_probe() -> list[str]:
    import shlex
    return shlex.split(os.environ.get("HARNESS_MUTATION_PROBE") or "") or ПРИБОР_МУТАЦИЙ


def _task_mutations(ids: list[str]) -> int:
    """Шаг «мутации» пачки задач: бумага .tasks/<id>/мутации.log каждой. Код 0 — дыр 0,
    1 — дыры, 2 — история не прочитана. Тревог не заводит: дыру чинит тот же исполнитель."""
    unread = [ид for ид in ids if механизмы_задачи(ид, КОРЕНЬ) is None]
    for ид in unread:
        print(f"мутации задачи {ид}: история не прочитана (git молчит)", flush=True)
    # Повтор после обрыва берёт только недоделанное: свежая зелёная бумага —
    # результат, перегонять её значит тратить срез заново.
    fresh = [ид for ид in ids if ид not in unread and механизмы_задачи(ид, КОРЕНЬ)
             and mutation_paper_debts(ид, КОРЕНЬ) == []]
    for ид in fresh:
        print(f"мутации задачи {ид}: дыр 0, бумага {журнал_мутаций(КОРЕНЬ, ид)} "
              "(свежая и зелёная — не перегонялась)", flush=True)
    # Пачку собирает очередь из заявок разных помощников: чужая нечитаемая
    # задача не отнимает прогон у остальных.
    ids = [ид for ид in ids if ид not in unread and ид not in fresh]
    try:
        итог = мутации_пачки(ids, КОРЕНЬ, _mutation_probe()) if ids else {}
    except QueueBusy as busy:
        print(f"мутации задач {','.join(ids)}: не прогнано: очередь среза занята — {busy}", flush=True)
        return QUEUE_BUSY_RC
    except HistoryUnread as error:
        for ид in ids:
            print(f"мутации задачи {ид}: история не прочитана ({error})", flush=True)
        return 2
    for ид, дыр in итог.items():
        if дыр is None:
            print(f"мутации задачи {ид}: механизмов с записями нет — шаг пуст", flush=True)
    short = [ид for ид in ids if ид not in итог]
    return 2 if unread or short else 1 if any(итог.values()) else 0


# Закон пачек (слово владельца 14.11): ключи — pipeline.yaml → пачка, умолчания — в очереди.
ИТОГ_ЗАДАЧИ = re.compile(r"^мутации задачи (\S+): (.*)$")


def _batch_settings() -> dict:
    import batch_queue
    return batch_queue.settings(КОРЕНЬ)


def _own_view(ids: list[str], код: int, строки: list[str]) -> tuple[int, list[str]]:
    """Свой итог из вывода общего захода: строки чужих задач убраны; код — по
    итогу своих id (дыры → 1, нечитаемая или без итога → 2), упавший заход — его код."""
    видно, коды = [], {}
    for строка in строки:
        найдено = ИТОГ_ЗАДАЧИ.match(строка)
        if найдено and найдено[1] not in ids:
            continue
        видно.append(строка)
        if найдено:
            дыр = re.match(r"дыр (\d+)", найдено[2])
            коды[найдено[1]] = (1 if int(дыр[1]) else 0) if дыр else (0 if "шаг пуст" in найдено[2] else 2)
    if код not in (0, 1, 2):
        return код, видно
    без_итога = [ид for ид in ids if ид not in коды]
    if без_итога:
        видно.append(f"мутации задач {','.join(без_итога)}: заход не дал итога (код {код})")
    return max([2 if без_итога else 0, *коды.values()]), видно


def _queued_mutations(ids: list[str]) -> int:
    """Заявка в очередь пачек: заход в срез гонит все накопленные id разом."""
    import batch_queue
    настройки = _batch_settings()
    door = str(Path(__file__).resolve().parent / "run-in-checks-slice.sh")
    команда = ["/bin/bash", door, sys.executable, str(Path(__file__).resolve()), "--мутации-задачи"]
    # Заход берёт место общего пула тяжёлых прогонов: ЦП среза — та же машина. Место
    # заявителя уже взято (его позвали через heavy-slot.sh) — второе заход не ждёт:
    # иначе N заявителей на N местах ждали бы заход, которому места нет.
    if not os.environ.get("HEAVY_SLOT_HELD"):
        команда = ["/bin/bash", str(Path(__file__).resolve().parent / "heavy-slot.sh"), "--", *команда]

    def ход(строка: str) -> None:
        # Ход захода — сразу в журнал запуска; итоги чужих задач заявителю не нужны.
        найдено = ИТОГ_ЗАДАЧИ.match(строка)
        if not (найдено and найдено[1] not in ids):
            sys.stderr.write(строка)
            sys.stderr.flush()

    код, строки = batch_queue.request(
        ids, команда, Path(конф.log_dir()) / "очередь-мутаций",
        float(настройки["окно_сбора_сек"]), int(настройки["задач"]),
        float(настройки["ждать_итога_мин"]) * 60, ход, tree=str(КОРЕНЬ))
    код, видно = _own_view(ids, код, строки)
    print("\n".join(видно))
    return код


def _record_history(ids: list[str], target: str) -> int:
    """`--история <ids> --в <файл>`: те же чтения git, что у шага «мутации», — без прогона.
    Исполнитель зовёт это вне среза и отдаёт файл заходу. Код 0 — файл записан."""
    global _recorded
    _recorded = {}
    try:
        for task in ids:
            mechanisms = механизмы_задачи(task, КОРЕНЬ)
            if mechanisms:
                mutation_paper_debts(task, КОРЕНЬ)
            for mechanism in mechanisms or []:
                task_changed_lines(task, КОРЕНЬ, mechanism)
        _git_lines(КОРЕНЬ, "rev-parse", "HEAD")
    except HistoryUnread as error:
        _event("mutations.history-unread", "error", ids=ids, причина=str(error))
        print(f"история не прочитана: {error}", flush=True)
        return 2
    Path(target).write_text(json.dumps(_recorded, ensure_ascii=False), encoding="utf-8")
    return 0


def _batch_ids() -> list[str]:
    """id пачки из довода --мутации-задачи: через запятую, без повторов."""
    довод = sys.argv[sys.argv.index("--мутации-задачи") + 1]
    return list(dict.fromkeys(и for и in довод.split(",") if и))


def _ночные_мутации() -> int:
    import yaml
    карта = yaml.safe_load(КАРТА.read_text(encoding="utf-8"))
    прибор = _mutation_probe()

    def писатель(доводы: list) -> None:
        subprocess.run([sys.executable, str(КОРЕНЬ / "scripts" / "alert-task.py"), *доводы],
                       stdin=subprocess.DEVNULL, capture_output=True, timeout=120)

    итог = ночные_мутации(карта, КОРЕНЬ, прибор, писатель)
    for ид, дыр in итог:
        print(f"  {ид}: " + ("мутаций нет" if дыр is None else f"дыр {дыр}"))
    print(f"мутации задач с долгом: {len(итог)}")
    return 0
