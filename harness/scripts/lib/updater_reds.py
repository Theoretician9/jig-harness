# Часть scripts/update.py: красные проверки из вывода ворот, их причины, набор S, карантин.
# Исполняется в пространстве имён update.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена update.<имя> в пробе видна каждой части.

КРАСНАЯ = "  ПЛОХО · "
# Слова владельца для отката; те же слова — в bot-commands.yaml (update_rollback).
СЛОВА_ОТКАТА = "откати обновление"
СТРОК_ПРИЧИНЫ = 5


class Красные(Counter):
    """Счёт красных имён и рядом — .причины: имя → хвост её вывода; .не_прогнаны — имена выборки, которые не шли;
    .оборван — прогон не уложился в предел, и не шедшие — остаток."""
    не_прогнаны = ()
    оборван = False


def _имя_красной(строка: str) -> str:
    return re.split(r" \(код | — ", строка[len(КРАСНАЯ):], maxsplit=1)[0]


# Итог самого прогона — с начала строки: вложенная проба печатает такой же с отступом или в зелёной строке.
ИТОГ_ПРОГОНА = re.compile(r"^=== итог:", re.MULTILINE)
НЕ_ПРОГНАНО = re.compile(r"^  выбрано, не прогнано: [1-9]\d* \((.*)\)$", re.MULTILINE)


def красные_из_вывода(текст: str, хвост: frozenset = None) -> Counter | None:
    """Красные ворота из вывода gates.sh: имя → сколько строк; None — итог не
    прочитан.

    Красная — строка ровно с двумя пробелами отступа: вывод красного гейта
    идёт глубже, и его строки красными не считаются. Счёт, а не множество: две
    разные проверки носят одно имя, и вторая красная того же имени — новая."""
    if not ИТОГ_ПРОГОНА.search(текст):
        return None
    # Имя выборки, которого в gates.sh нет, печатает обычный итог: для набора S это провал, не зелёное.
    # Хвост выбран по файлам выпуска, и тяжёлые проверки раздела --всё в нём есть всегда: они не шли,
    # остальные прочитаны (копия сети 26.12: из-за 27 таких пропал итог 374 зелёных и 14 красных).
    пропуск = НЕ_ПРОГНАНО.search(текст)
    не_шли = {имя for имя in хвост or () if пропуск and f", {имя}, " in f", {пропуск[1]}, "}
    if пропуск and (not не_шли or не_шли == set(хвост)):
        return None
    красные = Красные(_имя_красной(строка) for строка in текст.splitlines()
                      if строка.startswith(КРАСНАЯ))
    красные.причины = причины_красных(текст)
    красные.не_прогнаны = sorted(не_шли)
    return красные


# Зелёная строка пробы внутри красного блока: «ок · …», «ok - …».
ЗЕЛЁНАЯ_СТРОКА = re.compile(r"^(ок|ok)\b", re.IGNORECASE)


# Тот же отбор — scripts/lib/gates_check.sh, GATES_FAIL_MARK.
ПРОВАЛ_В_СТРОКЕ = re.compile(r"ПЛОХО|НЕУДАЧА|ПАДЕНИЕ|КРАСНАЯ|Traceback|Error:|FAIL|✗")


def причины_красных(текст: str) -> dict:
    """Имя красной → до пяти строк её блока (строки глубже двух пробелов) без зелёных строк
    пробы: сперва названные провалом, затем начало вывода. По одним первым строкам sample-35
    откатил 67fcc8b, а причиной прислал шапку пробы.

    Находка копии сети 14.11.2026: вывод назвал пять имён и ни одной причины —
    чинится ли это данными копии или нужен пакет, судить было нечем."""
    причины, блок = {}, None
    for строка in текст.splitlines():
        if строка.startswith(КРАСНАЯ):
            блок = причины.setdefault(_имя_красной(строка), [])
        elif строка.startswith("   ") and блок is not None:
            if строка.strip() and not ЗЕЛЁНАЯ_СТРОКА.match(строка.strip()):
                блок.append(строка.strip())
        else:
            блок = None
    return {имя: sorted(строки, key=lambda с: not ПРОВАЛ_В_СТРОКЕ.search(с))[:СТРОК_ПРИЧИНЫ]
            for имя, строки in причины.items()}


# Главные проверки — данные установки: только их новая красная откатывает обновление.
# Прочая красная судит код и среду самой копии, откат пакета её не снимает.
ПРОВЕРКИ_ГЛАВНЫЕ = "update-rollback.yaml"
# В сообщение владельцу — по две строки причины на красную, строка не длиннее этого.
СТРОК_В_СЛОВАХ, ЗНАКОВ_СТРОКИ = 2, 200


def каталоги_данных(корень: Path = None) -> tuple:
    """Где искать данные отката: в установке, затем рядом с самим обновлятором. Команда
    перехода запускает НОВЫЙ update.py из извлечения выпуска над копией, которая старше
    этих файлов, — без третьего каталога набор S у такой копии пуст навсегда."""
    корень = корень or КОРЕНЬ
    return (корень / "harness" / "config", корень / "config",
            Path(__file__).resolve().parent.parent / "config")


def check_set_s(корень: Path = None) -> frozenset:
    """Набор S: главные проверки отката ∪ проверки предмета копии. Только они судят
    обновление; пуст — копия старше обоих файлов данных."""
    имена = set()
    for файл, ключ in ((ПРОВЕРКИ_ГЛАВНЫЕ, "главные"), ("copy-subject-checks.yaml", "проверки")):
        for каталог in каталоги_данных(корень):
            путь = каталог / файл
            if путь.is_file():
                записи = (yaml.safe_load(путь.read_text(encoding="utf-8")) or {}).get(ключ) or []
                имена |= {запись["имя"] for запись in записи}
                break
    return frozenset(имена)


def copy_checks() -> set | None:
    """Имена проверок, которые судит копия (gates-project.yaml); None — судится всё: здесь харнес пишут
    или списка нет. Тот же отбор — в scripts/lib/gates_check.sh."""
    if конф_модуль.конфиг(конф_модуль.путь_harness_conf()).get("HARNESS_DEV_GATES") == "1":
        return None
    for каталог in каталоги_данных():
        путь = каталог / "gates-project.yaml"
        if путь.is_file():
            return {row["имя"] for row in (yaml.safe_load(путь.read_text(encoding="utf-8")) or {}).get("проверки") or []} or None
    return None


ATTENTION = "внимание после обновления"
ALIVE_BEFORE = "HARNESS_ALIVE_BEFORE"     # файл снимка: имя читает scripts/lib/copy_alive.py


def _alive_judge() -> Path:
    """Судья выпуска рядом с самим обновлятором: у копии до раскладки его может не быть."""
    return Path(__file__).resolve().parent / "lib" / "copy_alive.py"


def machine_sections() -> dict:
    """Имя проверки → раздел copy_alive.py, который её судит; из update-rollback.yaml выпуска."""
    path = Path(__file__).resolve().parents[1] / "config" / ПРОВЕРКИ_ГЛАВНЫЕ
    if not path.is_file():
        path = КОРЕНЬ / "harness" / "config" / ПРОВЕРКИ_ГЛАВНЫЕ
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {} if path.is_file() else {}
    return {row["имя"]: row["раздел"] for key in ("главные", "внимание") for row in data.get(key) or [] if row.get("раздел")}


def _judge_machine(section: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(_alive_judge()), section, "--корень", str(КОРЕНЬ)], capture_output=True,
                          text=True, errors="replace", timeout=900, stdin=subprocess.DEVNULL)


def snapshot_before() -> set:
    """Снимок бед машины до раскладки → имена проверок, которые после неё судят разницу с ним, а не счёт
    красных: имя одно на много бед. Пусто — снимка нет, судит счёт, как раньше."""
    os.environ.pop(ALIVE_BEFORE, None)
    if not (_alive_judge().is_file() and (КОРЕНЬ / "scripts" / "gates.sh").is_file()):
        return set()
    path = Path(конф_модуль.log_dir()) / "update-alive-before.json"
    for old in (path, Path(f"{path}.doubts")):
        old.unlink(missing_ok=True)
    os.environ[ALIVE_BEFORE] = str(path)
    try:
        done = _judge_machine("до")
        trouble = "" if done.returncode == 0 and path.is_file() else (done.stderr or done.stdout).strip()[-400:] or "вывода нет"
    except (OSError, subprocess.SubprocessError) as error:
        trouble = str(error)
    if trouble:
        os.environ.pop(ALIVE_BEFORE, None)
        print(f"[обновление] снимок машины до раскладки не снят: {trouble}")
        return set()
    if done.stdout.strip():
        print(f"[обновление] {done.stdout.strip()[-1500:]}")
    return set(machine_sections())


def machine_doubts() -> list:
    """Чего судья машины после раскладки осмотреть не смог: сомнение не откатывает, а идёт карточкой."""
    path = Path(os.environ.get(ALIVE_BEFORE, "") + ".doubts")
    return list(dict.fromkeys(path.read_text(encoding="utf-8").splitlines())) if path.is_file() else []


def judge_without_gates() -> Counter | None:
    """Ворота дважды не дали итога: главное спрашивается у судьи машины прямо. None — снимка нет, судить нечем."""
    if not os.environ.get(ALIVE_BEFORE):
        return None
    os.environ["HARNESS_UPDATE_STAGE"] = "повтор"
    reds = Красные({ATTENTION: 1})
    reds.причины = {ATTENTION: ["ворота после обновления не дали итога, прочие проверки не прогнаны"]}
    for name, section in machine_sections().items():
        try:
            done = _judge_machine(section)
        except (OSError, subprocess.SubprocessError) as error:
            reds.причины[ATTENTION].append(f"{name}: {error}")
            continue
        if done.returncode not in (0, 77):
            reds[name] = 1
            reds.причины.setdefault(name, []).extend(line for line in done.stdout.splitlines() if line.startswith("✗"))
    return reds


def слова_о_причинах(причины: dict) -> str:
    """«имя — строка | строка; …»: гейт и первые строки причины, коротко."""
    return "; ".join(
        f"{имя} — " + (" | ".join(строка[:ЗНАКОВ_СТРОКИ] for строка in строки[:СТРОК_В_СЛОВАХ]) or "вывода нет")
        for имя, строки in причины.items())


# Срок карантина — предел суда карантина (gates-quarantine.py MAX_DAYS).
СРОК_КАРАНТИНА_ДНЕЙ = 7


# Первая строка вывода писателя тревог: «заведена|повтор|беклог <id>»; следом бывают строки notice.
КАРТОЧКА_ИЗ_ВЫВОДА = re.compile(r"^(заведена|повтор|беклог) (\S+)$")
# Код писателя тревог на зов из сессии: карточки заводит только демон.
ПИСАТЕЛЬ_ТОЛЬКО_ДЕМОН = 6


def _писатель_тревог() -> list:
    писатель = os.environ.get("HARNESS_ALERT_TASK")
    return [писатель] if писатель else [sys.executable, str(КОРЕНЬ / "scripts" / "alert-task.py")]


def _файл_карантина() -> Path:
    return Path(os.environ.get("HARNESS_GATES_QUARANTINE")
                or КОРЕНЬ / "harness" / "config" / "gates-quarantine.yaml")


def _завести_карточку(коммит: str, красные: dict) -> str:
    """Одна карточка на обновление через писатель тревог → её id.

    Ключ по версии, а не по имени красной: писатель держит потолок открытых карточек на
    сторожа, и карточка на каждое имя оставила бы часть красных без неё."""
    версия = коммит[:7]
    готово = subprocess.run(
        [*_писатель_тревог(), "--key", f"update:quarantine:{версия}", "--watcher", "update",
         "--title", f"Обновление {версия}: новые красные стоят в карантине копии ({len(красные)})",
         "--text", f"После обновления до {версия} красны проверки, они не главные: обновление встало, "
                   f"карантин на {СРОК_КАРАНТИНА_ДНЕЙ} дней. Причины: {слова_о_причинах(красные)}. "
                   + " ".join(filter(None, (held_words(), "Починить до конца срока.")))],
        capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    if готово.returncode == ПИСАТЕЛЬ_ТОЛЬКО_ДЕМОН:
        raise OSError("карточки заводит только демон: обновление запущено из сессии, "
                      "запусти командой бота «обнови»")
    первая = готово.stdout.splitlines()[0].strip() if готово.stdout.strip() else ""
    найдено = КАРТОЧКА_ИЗ_ВЫВОДА.match(первая)
    if готово.returncode != 0 or not найдено:
        raise OSError(f"писатель тревог не завёл карточку (код {готово.returncode}): {первая or 'вывода нет'}")
    return найдено.group(2)


# Столько последних правок файла карантина читается в поиске снятых записей: карантин живёт неделю.
QUARANTINE_VERSIONS = 50


def _removed_records() -> dict:
    """{карточка: {гейты}} по истории файла карантина: снятую руками запись помнит только git.
    Истории нет — пусто."""
    path = _файл_карантина().resolve()

    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=path.parent, env=_git_env(), capture_output=True, text=True,
                              errors="replace", timeout=60).stdout
    found: dict = {}
    for commit in git("log", f"-{QUARANTINE_VERSIONS}", "--format=%H", "--", path.name).split():
        with contextlib.suppress(yaml.YAMLError, AttributeError):
            for row in (yaml.safe_load(git("show", f"{commit}:./{path.name}")) or {}).get("карантин") or []:
                found.setdefault(str(row.get("карточка")), set()).add(row.get("гейт"))
    return found


def _снять_тревоги_карантина(зелёные: set, коммит: str) -> None:
    """Погасить тревоги прежних постановок, у которых ни одного гейта под карантином не осталось
    красным: заводит их обновление, и никто, кроме него, причину не пересматривает. Гейт, который
    эта постановка не судила, зелёным не считается — его тревога ждёт; своя тревога не судится.
    Запись, снятую руками, помнит git; нет её и там — гейты неизвестны, и тревога стоит."""
    своя = f"update:quarantine:{коммит[:7]}"
    try:
        записи = (yaml.safe_load(_файл_карантина().read_text(encoding="utf-8")) or {}).get("карантин") or []
        открытые = subprocess.run([*_писатель_тревог(), "--open"], capture_output=True, text=True, timeout=60,
                                  stdin=subprocess.DEVNULL).stdout
        гейты_карточек = _removed_records()
    except (yaml.YAMLError, OSError, subprocess.SubprocessError) as беда:
        print(f"[обновление] тревоги карантина не пересмотрены: {беда}")
        return
    for запись in записи:
        гейты_карточек.setdefault(str(запись.get("карточка")), set()).add(запись.get("гейт"))
    гаснут = {карточка for карточка, гейты in гейты_карточек.items() if гейты <= зелёные}
    for строка in открытые.splitlines():
        ключ, _, хвост = строка.partition("\t")
        if ключ.startswith("update:quarantine:") and ключ != своя and хвост.split("\t")[0] in гаснут:
            _позвать_писателя_тревог(["--resolve", ключ])


def _запись_карантина(имя: str, карточка: str, причины: list) -> str:
    сегодня = datetime.now().date()
    причина = (причины[0] if причины else "вывода нет")[:ЗНАКОВ_СТРОКИ]
    return (f"  - гейт: {json.dumps(имя, ensure_ascii=False)}\n    карточка: {карточка}\n"
            f"    заведено: \"{сегодня}\"\n    срок: \"{сегодня + timedelta(days=СРОК_КАРАНТИНА_ДНЕЙ)}\"\n"
            f"    причина: {json.dumps(причина, ensure_ascii=False)}\n")


# Якорь списка: «карантин:» с пустым списком или без него, комментарий в конце строки допустим.
ЯКОРЬ_КАРАНТИНА = re.compile(r"^карантин:\s*(\[\])?\s*(#.*)?$", re.MULTILINE)


def _вставить_в_карантин(текст: str, вставка: str) -> str:
    """Вставка сразу после блока списка под `карантин:`: комментарии и записи копии — на местах.
    Нет якоря — ключ дописывается в конец."""
    якорь = ЯКОРЬ_КАРАНТИНА.search(текст)
    if not якорь:
        return текст.rstrip("\n") + ("\n" if текст.strip() else "") + "карантин:\n" + вставка
    строки = текст.splitlines(keepends=True)
    номер = текст.count("\n", 0, якорь.start())
    if якорь.group(1):   # пустой список `[]` становится блоком
        строки[номер] = "карантин:" + (f" {якорь.group(2)}" if якорь.group(2) else "") + "\n"
    конец = номер + 1
    for след in range(номер + 1, len(строки)):
        if строки[след][:1] in (" ", "\t", "-") and строки[след].strip():
            конец = след + 1
        elif строки[след].strip() and not строки[след].startswith("#"):
            break
    if not строки[конец - 1].endswith("\n"):
        строки[конец - 1] += "\n"
    return "".join(строки[:конец]) + вставка + "".join(строки[конец:])


def _просрочка(запись: dict) -> str:
    """Почему старая запись карантина больше не прикрывает гейт (пусто — прикрывает): суд
    карантина — gates-quarantine.py defect, свой набор правил здесь разошёлся бы с ним."""
    спека = importlib.util.spec_from_file_location("gates_quarantine", КОРЕНЬ / "scripts" / "gates-quarantine.py")
    суд = importlib.util.module_from_spec(спека)
    спека.loader.exec_module(суд)
    return суд.defect(запись, datetime.now().date(), {str(запись.get("карточка"))}, [])


def _в_карантин_копии(прочие: dict, коммит: str) -> tuple:
    """Прочие новые красные → записи в карантин копии на одну карточку → ({имя: карточка}, беды).

    Файл — живая настройка копии: записи вставляются текстом после списка, комментарии и
    свои записи копии остаются. Нет карточки — нет записи: карантин без карточки суд
    карантина всё равно назвал бы бедой. Нечитаемый файл не переписывается."""
    путь = _файл_карантина()
    try:
        текст = путь.read_text(encoding="utf-8") if путь.is_file() else "карантин:\n"
        записи = (yaml.safe_load(текст) or {}).get("карантин") or []
    except (yaml.YAMLError, OSError) as беда:
        return {}, [f"{путь.name} — {str(беда).splitlines()[0]}"]
    есть = {з.get("гейт"): з for з in записи}
    карточки, беды, новые = {}, [], {}
    for имя, причины in прочие.items():
        старая = есть.get(имя)
        просрочка = _просрочка(старая) if старая else ""
        if просрочка:
            беды.append(f"{имя} — запись карантина просрочена ({просрочка}): прикрытия нет")
        elif старая:
            карточки[имя] = str(старая.get("карточка"))
        else:
            новые[имя] = причины
    if not новые:
        return карточки, беды
    try:
        карточка = _завести_карточку(коммит, новые)
        вставка = "".join(_запись_карантина(имя, карточка, причины) for имя, причины in новые.items())
        итог = _вставить_в_карантин(текст, вставка)
        после = (yaml.safe_load(итог) or {}).get("карантин") or []
        if len(после) != len(записи) + len(новые):
            raise OSError(f"счёт записей {len(записи)} → {len(после)}, ждали {len(записи) + len(новые)}")
        путь.write_text(итог, encoding="utf-8")
    except (OSError, subprocess.SubprocessError, yaml.YAMLError) as беда:
        return карточки, [*беды, *(f"{имя} — {str(беда).splitlines()[0]}" for имя in новые)]
    return {**карточки, **{имя: карточка for имя in новые}}, беды
