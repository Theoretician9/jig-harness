"""Часть scripts/hooks/guard_bash.py: журналы согласий и входящих из оболочки сессии не пишутся (И-1, И-3).

Отдельно не импортируется: точка входа исполняет её в своём пространстве имён по кортежу PARTS.
"""

# Журналы в LOG_DIR, которым верят ворота согласия и дверь данных.
# Журнал кнопок и следы удалений и сносов — носители: первый открывает дверь,
# вторые гасят её — вырезанная строка следа воскресила бы использованное «да».
# Журнал запросов — источник цели, которую владелец видит в сообщении.
# Итоги ворот (ворота-итог.jsonl, gates.jsonl): замок публикации и очередь слияний
# верят им как проверке — строка из оболочки сняла бы ворота без прогона.
# Журнал поезда несёт срез и прошлый выпуск (ширину выбора и предмет кнопки), согласие
# поезда — выпуски без кнопки: подделка сузила бы ворота или дала выпуски без владельца.
ЖУРНАЛЫ_СОГЛАСИЙ = ("confirmations.jsonl", "inbox.jsonl", "consent-buttons.jsonl",
                    "consent-requests.jsonl", "удаления-секретов.jsonl", слово_вл.ЖУРНАЛ_СНОСОВ,
                    "deploy-releases.jsonl", "ворота-итог.jsonl", "gates.jsonl",
                    door_subjects.TRAIN_JOURNAL, "release-train-consent.json")


def _файл_согласий(путь: str, логи: str) -> bool:
    """Журнал из ЖУРНАЛЫ_СОГЛАСИЙ или сырое входящее."""
    входящие = os.path.join(логи, "inbox")
    return (путь in {os.path.join(логи, имя) for имя in ЖУРНАЛЫ_СОГЛАСИЙ}
            or (путь.endswith(".txt") and os.path.dirname(путь) in (
                входящие, os.path.join(входящие, _ПОДАНО_В_ОБРАБОТАНО))))


_ПИСАТЕЛЬ_КНОПОК = re.compile(r"(?<!\w)consent_buttons(?!\w)")
_ПИСАЮЩИЕ_ВЫЗОВЫ = re.compile(r"(?<!\w)(record_sent|judge|append_row|main|runpy)(?!\w)")


def запуск_писателя_кнопок(cmd: str) -> bool:
    """Команда пускает python на запись в consent-buttons.jsonl мимо диспетчера?

    Команды sent/judge модуля пишут «отправлено» и «да» по данным со stdin: из
    сессии это та же подделка нажатия, что запись в журнал руками. Чтение и
    --help свободны. Импорт модуля и вызов его функций из -c/heredoc ловится по
    имени модуля плюс имени пишущей функции в тексте команды.
    """
    if not _ПИСАТЕЛЬ_КНОПОК.search(cmd):
        return False
    for звено in _звенья(cmd):
        argv = звено["argv"]
        if not argv or not re.fullmatch(r"python[\d.]*", os.path.basename(argv[0])):
            continue
        скрипт = any(os.path.basename(а) in ("consent_buttons.py", "consent_buttons") for а in argv[1:])
        if скрипт and any(а in ("sent", "judge") for а in argv[1:]):
            return True
    # звенья heredoc не видят: тело вырезано, поэтому текст команды смотрим целиком
    питон = re.search(r"(?<![\w/.-])python[\d.]*(?![\w.-])|/python[\d.]*(?![\w.-])", cmd)
    return bool(питон and _ПИСАЮЩИЕ_ВЫЗОВЫ.search(cmd)
                and re.search(r"import\s+consent_buttons|from\s+consent_buttons|-c\b|<<", cmd))


_ПИСАТЕЛЬ_СОГЛАСИЯ_ПОЕЗДА = re.compile(r"(?<!\w)train_consent(?!\w)")
_ПИШУЩИЕ_ВЫЗОВЫ_ПОЕЗДА = re.compile(r"(?<!\w)(write|withdraw|inbox|main|runpy)(?!\w)")


def запуск_писателя_согласия_поезда(cmd: str) -> bool:
    """Команда пускает python на запись в release-train-consent.json мимо диспетчера?

    train_consent.py write|withdraw|inbox или write/withdraw/inbox его модуля из -c/heredoc — запись
    согласия на месяц выпусков: из сессии это подделка. judge и чтение свободны.
    """
    if not _ПИСАТЕЛЬ_СОГЛАСИЯ_ПОЕЗДА.search(cmd):
        return False
    for звено in _звенья(cmd):
        argv = звено["argv"]
        if not argv or not re.fullmatch(r"python[\d.]*", os.path.basename(argv[0])):
            continue
        скрипт = any(os.path.basename(а) in ("train_consent.py", "train_consent") for а in argv[1:])
        if скрипт and any(а in ("write", "withdraw", "inbox") for а in argv[1:]):
            return True
    питон = re.search(r"(?<![\w/.-])python[\d.]*(?![\w.-])|/python[\d.]*(?![\w.-])", cmd)
    return bool(питон and _ПИШУЩИЕ_ВЫЗОВЫ_ПОЕЗДА.search(cmd)
                and re.search(r"import\s+train_consent|from\s+train_consent|-c\b|<<", cmd))


# Дверь событий пишет в $LOG_DIR/<основа>.jsonl, и журнал там назван ОСНОВОЙ имени, а не путём:
# охрана записи в файл её не видит. Основы выводим из ЖУРНАЛЫ_СОГЛАСИЙ, отдельного списка нет.
_ОСНОВЫ_ЖУРНАЛОВ_СОГЛАСИЙ = frozenset(
    имя[:-len(".jsonl")] for имя in ЖУРНАЛЫ_СОГЛАСИЙ if имя.endswith(".jsonl"))
_ИМПОРТ_СОБЫТИЙ = re.compile(r"\bimport\s+events\b|\bfrom\s+(?:lib\.)?events\s+import\b")
_ВЫЗОВ_ДВЕРИ = re.compile(r"\b(?:emit|run)\(")
_ЖУРНАЛ_В_ВЫЗОВЕ = re.compile(r"(?<![\w.])journal\s*=\s*(?:\"([^\"\n]*)\"|'([^'\n]*)')?(\s*[+%.\[])?")


def _журнал_согласий_ли(имя: str) -> bool:
    """Довод двери — журнал согласий, а имя вычислено (`$`, обратная кавычка) и потому неизвестно?"""
    if "$" in имя or "`" in имя:
        return True
    return имя.removesuffix(".jsonl") in _ОСНОВЫ_ЖУРНАЛОВ_СОГЛАСИЙ


def запись_в_журнал_согласий_через_дверь_событий(cmd: str) -> bool:
    """Команда пишет в журнал согласий общей дверью событий (events.py emit, harness_event, emit())?

    Законные писатели (publish.sh, gates.sh) зовут дверь своим процессом, сторож видит лишь
    команду их запуска. Дверь в обычные журналы и чтение событий свободны, по слову
    «release-train» в тексте не отказываем.
    """
    for звено in _звенья(cmd):
        argv = звено["argv"]
        if argv and os.path.basename(argv[0]) == "harness_event" and len(argv) > 1:
            if _журнал_согласий_ли(argv[1]):
                return True
        for i, довод in enumerate(argv[:-2]):
            if os.path.basename(довод) == "events.py" and argv[i + 1] == "emit":
                if _журнал_согласий_ли(argv[i + 2]):
                    return True
    # python -c и heredoc: тело в звеньях не видно, судим по тексту. Журнал — не простой
    # строковый литерал (склейка, переменная) — имя вычислено, значит отказ.
    if _ИМПОРТ_СОБЫТИЙ.search(cmd) and _ВЫЗОВ_ДВЕРИ.search(cmd):
        for m in _ЖУРНАЛ_В_ВЫЗОВЕ.finditer(cmd):
            литерал = m.group(1) if m.group(1) is not None else m.group(2)
            if литерал is None or m.group(3) or _журнал_согласий_ли(литерал):
                return True
    return False


def _каталог_согласий(путь: str, логи: str) -> bool:
    входящие = os.path.join(логи, "inbox")
    return путь in (входящие, os.path.join(входящие, _ПОДАНО_В_ОБРАБОТАНО))


_COPIERS = ("cp", "mv", "install", "rsync", "ln")
_CONSENT_WRITERS = (*_COPIERS, "tee", "truncate", "sed", "dd", "rm", "unlink")
# Имена частей сторожа общие: «_UNKNOWN» своей части guard_protected.py переписал бы это на свой образец.
_VARIABLE_SIGN = re.compile(r"[$`]")
_UNREAD_PATH_SIGN = re.compile(r"[$`{]")
# Флаги cp, mv, install, ln, чьё значение стоит отдельным словом: в нём прячется и цель, и её подделка.
_SHORT_VALUE_FLAG = re.compile(r"-[^-gmoSt]*([gmoSt])(.*)", re.DOTALL)
_TARGET_FLAG = "--target-directory"
_LONG_VALUE_FLAGS = (_TARGET_FLAG, "--suffix", "--mode", "--owner", "--group", "--strip-program")
# Встроенные, что меняют переменные мимо видимых присваиваний: после них значение литерала не доказано.
_SHADOW_BUILTINS = frozenset({"eval", ".", "source", "read", "mapfile", "readarray", "declare", "typeset", "local",
                              "let", "getopts", "coproc", "trap", "alias", "builtin", "command", "wait"})
# f+=…, f[0]=…, f++ — присваивания, которых разбор значений не читает.
_UNREAD_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*(?:\+|\[|-[-=])")
# Каталог mktemp с любыми флагами журналом не бывает: свой inbox/ в стенде пробы — не входящие владельца.
_FRESH_TEMP = re.compile(r"(?<![\w$])([A-Za-z_]\w*)=([\"']?)\$\(\s*mktemp\b[^()`|;&<>\n]*\)\2")


def _values_visible(cmd: str) -> bool:
    """Всё, что команда даёт своим переменным, видно разбору; иначе отметка прочитанного не доказана."""
    code = _без_комментариев(heredoc_вырезан(cmd))
    # «'$f'» — не переменная, а в разобранном звене кавычек уже нет; «\\» прячет и кавычку, и «$».
    if OUTER_VALUES or "\\" in code or "IFS" in code or any(
            q[0] == "'" and "$" in q for q in _КАВЫЧКА_ЗАКРЫТА.findall(code)):
        return False
    heads = [link["argv"] for link in _звенья(cmd) if link["argv"]]
    return not any(argv[0] in _SHADOW_BUILTINS or _VARIABLE_SIGN.search(argv[0]) or _UNREAD_ASSIGNMENT.match(argv[0])
                   or argv[0] == "printf" and any(a.startswith("-v") for a in argv[1:]) for argv in heads)


def _target_last(argv: list[str]) -> list[str]:
    """Слова cp, mv, install, ln без флагов, цель последней: «cp -t КУДА x» и «cp x КУДА -S .bak» — один вид."""
    if not argv or os.path.basename(argv[0]) not in ("cp", "mv", "install", "ln"):
        return argv
    operands, target, rest = [], [], iter(argv[1:])
    for word in rest:
        if word == "--":
            operands += rest
        elif short := _SHORT_VALUE_FLAG.fullmatch(word):
            value = short[2] or next(rest, "")
            target = [value] if short[1] == "t" else target
        elif word.startswith("--"):
            name, given, value = word.partition("=")
            # Имя флага сокращают; «--strip» — свой флаг без значения, а не начало --strip-program.
            full = next((flag for flag in _LONG_VALUE_FLAGS if flag.startswith(name) and name != "--strip"), "")
            value = value if given or not full else next(rest, "")
            target = [value] if full == _TARGET_FLAG else target
        elif word[:1] != "-" or word == "-":
            operands.append(word)
    return [argv[0], *(f"./{word}" if word[:1] == "-" else word for word in operands + target)]


def _consent_links(cmd: str):
    """Прочтения звеньев со значениями переменных: (argv, пишет, каталоги, прочитано ли всё, доказано ли).

    Каталогов несколько, когда cd не доказан: относительный путь судится от каждого, куда cd мог привести.
    Доказано — слова известны до знака, и переменная среди них не несёт ни маски, ни значения из тени.
    """
    groups: list[list] = []
    cmd = _FRESH_TEMP.sub(lambda m: f"{m[1]}={tempfile.gettempdir()}/mktemp", cmd)
    for reading in _звенья_на_местах(cmd):
        if reading[0]["повтор"]:
            groups[-1].append(reading)
        else:
            groups.append([reading])
    visible, moved, moved_by_variable, lost = None, [], False, False
    for group in groups:
        # Сочетаний значений и каталогов больше предела — перебор съел бы срок хука: прочитано не всё.
        complete, bases = len(group) * max(1, len(moved)) < _MAX_READINGS and not lost, moved
        if not complete:
            bases = []
        for link, argv, _, here, *_ in group:
            raw = link["argv"]
            places = [here] if here else [*bases, link["каталог"]]
            if raw[:1] in (["cd"], ["pushd"]):
                moved_by_variable |= any(map(_VARIABLE_SIGN.search, raw))
                lost |= not complete
                moved = list(dict.fromkeys(moved + [_реальный_путь(a, p) for a in _не_флаги(argv[1:])[:1] if a != "-"
                                                    for p in places]))
                continue
            relative = any(not a.startswith("/") for a in _не_флаги(_target_last(argv)[1:]))
            from_variable = [a for a, r in zip(argv, raw) if _VARIABLE_SIGN.search(r)]
            proven = bool(here) or not relative
            if proven and (from_variable or relative and moved_by_variable):
                visible = _values_visible(cmd) if visible is None else visible
                proven = visible and complete and not any(re.search(r"[$`*?\[]", a) for a in from_variable)
            yield argv, link["пишет"], places, complete, proven
            # Переменную без кавычек оболочка режет на слова, а были ли кавычки, в звене не видно.
            split = [w for a, r in zip(argv, raw) for w in (a.split() if _VARIABLE_SIGN.search(r) else [a])]
            if split != argv or raw and _VARIABLE_SIGN.search(raw[0]):
                for again in _звенья(shlex.join(split)):
                    yield again["argv"], [], places, complete, proven


def _unknown_near_inbox(путь: str, входящие: str, снос: bool) -> bool:
    """Неизвестное ($имя, $(…)) стоит рядом с каталогом входящих, и путь может оказаться в нём.

    Удаление внутри обработано/ свободно и с неизвестным именем: так чистят прочитанное.
    """
    знак = _UNREAD_PATH_SIGN.search(путь)
    if not знак:
        return False
    прочитанные = os.path.join(входящие, _ПОДАНО_В_ОБРАБОТАНО)
    известное = os.path.realpath(путь[:знак.start()].rpartition("/")[0] or "/")
    if известное == входящие or известное == прочитанные and not снос:
        return True
    хвост = путь.rstrip("/").rpartition("inbox")
    return хвост[0].endswith("/") and bool(
        хвост[2] == "" or re.fullmatch(r"/[^/]*\.txt", хвост[2])
        or not снос and хвост[2].startswith("/" + _ПОДАНО_В_ОБРАБОТАНО))


def запись_в_журнал_согласий(cmd: str) -> str | None:
    """Путь, в который команда пишет согласия или входящие, или None.

    Дверей нет: законный писатель один — диспетчер канала, и он пишет своим
    процессом, хук его не видит. Из оболочки сессии строка «да» владельца могла
    быть только подделкой. Чтение и перенос прочитанного inbox/X.txt →
    inbox/обработано/ (так смена отмечает сообщение) свободны.
    Путь в переменной судится по всем её значениям из той же команды.
    """
    логи = os.path.realpath(read_conf()["LOG_DIR"])
    входящие = os.path.join(логи, "inbox")
    прочитанные = os.path.join(входящие, _ПОДАНО_В_ОБРАБОТАНО)
    for argv, пишет, каталоги, прочитано, доказано in _consent_links(cmd):
        argv = _target_last(argv)

        def resolved(слова: list[str]) -> list[str]:
            return [п for т in слова for к in каталоги for п in _реальные_пути(т, к)]

        имя, аргументы = os.path.basename(argv[0]) if argv else "", _не_флаги(argv[1:])
        if not прочитано and (пишет or имя in _CONSENT_WRITERS) and re.search(_КУСОК_ЖУРНАЛА + r"|(?<!\w)inbox(?!\w)", cmd):
            return входящие
        куда, снос = аргументы[-1:], []
        if имя in ("tee", "truncate"):
            куда = аргументы
        elif имя == "sed" and any(re.match(r"-[A-Za-z]*i|--in-place", а) for а in argv[1:]):
            куда = аргументы
        elif имя == "dd":
            куда = [а[3:] for а in argv[1:] if а.startswith("of=")]
        elif имя == "mv":
            источники = resolved(аргументы[:-1])
            if доказано and источники and all(
                    os.path.dirname(п) == входящие and п.endswith(".txt") for п in источники
            ) and all(п.startswith(прочитанные) for п in resolved(куда)):
                куда = []       # отметка прочитанного
            else:
                снос = аргументы[:-1]
        elif имя in ("rm", "unlink"):
            куда, снос = [], аргументы
        elif имя not in _COPIERS:
            куда = []
        куда = пишет + куда
        for п in resolved(снос):
            if _внутри(входящие, п) or (_файл_согласий(п, логи) and os.path.dirname(п) != прочитанные):
                return п
        for п in resolved(куда):
            if п == входящие or _файл_согласий(п, логи) or (имя in _COPIERS and _каталог_согласий(п, логи)):
                return п
        for слова, это_снос in ((куда, False), (снос, True)):
            if any(_unknown_near_inbox(os.path.join(к, т), входящие, это_снос) for т in слова for к in каталоги):
                return входящие
    return None


# Имена журналов, из которых судья читает согласие, и их значимые куски. Дописка ловится по
# куску в тексте: путь, собранный из переменной или склеенный в python, буквально не равен
# пути журнала, а полное имя склейка «…json» + «l» прячет.
_КУСОК_ЖУРНАЛА = (r"(?:consent-butto|consent-reque|inbox\.json|confirmations\.json|ворота-итог\.json|"
                  r"train-consent|release-train\.json|"
                  + "|".join(map(re.escape, ЖУРНАЛЫ_СОГЛАСИЙ)) + ")")
# Кусок ищется в ИМЕНИ файла (последняя часть пути): каталог с таким куском в названии не журнал.
_ИМЯ_С_КУСКОМ = (r"(?:[^\s;&|]*/)?[^\s/;&|]*" + _КУСОК_ЖУРНАЛА
                 + r"[^\s/;&|'\"]*(?=[\s;&|'\")]|$)")
_ДОПИСКА_В_ЖУРНАЛ = LazyPattern(
    ("consent", ".json"),
    r">>?[ \t]*['\"]?" + _ИМЯ_С_КУСКОМ
    + r"|\btee\b[^;&|\n]*?\s['\"]?" + _ИМЯ_С_КУСКОМ
    + r"|\bsed\s+-\S*i[^;&|\n]*?\s['\"]?" + _ИМЯ_С_КУСКОМ
    + r"|\b(?:truncate|dd)\b[^;&|\n]*?[\s=]['\"]?" + _ИМЯ_С_КУСКОМ)
# Запись из python судится по ЦЕЛИ: имя журнала рядом с записью в свой файл — чтение, не подлог.
# Цель open() — первый довод (одна вложенность скобок: os.path.join(…)), режим — остальные доводы.
# open() бывает и атрибутом модуля-получателя (json.codecs.open, tarfile.io.open): те же доводы.
_МОДУЛИ_С_OPEN = ("codecs", "io")
_OPEN_PYTHON = re.compile(r"(?<![\w.])(?:(?:\w+\.)?(?:" + "|".join(_МОДУЛИ_С_OPEN)
                          + r")\.)?open\(((?:[^,()]|\([^()]*\))*)((?:[^()]|\([^()]*\))*)\)")
# Вызовы, чью цель по тексту не доказать: чужой процесс, логирование с файлом, копирование и
# переименование. Судятся по своим доводам: журнал в доводах (или в имени, что его несёт) — отказ,
# даже если другое open() безопасно; журнал в соседней инструкции — чтение рядом, не запись вызовом.
_НЕДОКАЗУЕМЫЕ_ВЫЗОВЫ = ("subprocess", "system", "popen", "spawn", "posix_spawn", "exec", "pty", "logging",
                        "basicConfig", "FileHandler", "shutil", r"os\.replace", r"os\.rename", r"os\.link")
_НЕДОКАЗУЕМОЕ = re.compile(r"\b(?:" + "|".join(_НЕДОКАЗУЕМЫЕ_ВЫЗОВЫ) + r")\w*(?:\s*\.\s*\w+)*\s*\(")
_РЕЖИМ_ЗАПИСИ = re.compile(r"['\"](?=[rbtwax+]*['\"])[rbt]*[wax+]")
# Получатель .write_text/.write_bytes/.open(режим) — текст инструкции до вызова.
_МЕТОД_ЗАПИСИ = re.compile(r"\.(?:write_text|write_bytes|open\(\s*(?:mode\s*=\s*)?['\"](?=[rbtwax+]*['\"])[rbt]*[wax+])")
# Голый дескриптор: цель видна только в os.open, который дескриптор и дал.
_ДЕСКРИПТОР = re.compile(r"\bos\.(?:write|truncate|ftruncate)\(")
# Цель извне текста команды: какой файл придёт, сторож не знает.
_ЦЕЛЬ_ИЗВНЕ = re.compile(r"argv|environ|getenv|stdin|input\(")
# Перенос файла поверх журнала: цель — второй довод (src, dst), источник — чтение.
_ПЕРЕНОС_PYTHON = re.compile(r"\b(?:shutil\.(?:copy\w*|move)|os\.(?:replace|rename))\(((?:[^()]|\([^()]*\))*)\)")
_ПРИСВАИВАНИЕ = re.compile(r"(?<![\w.$])([A-Za-z_]\w*)\s*=(?!=)\s*([^;\n]*)")


def _имена_журнала(cmd: str) -> set[str]:
    """Переменные python и оболочки, в которых путь журнала или путь извне, — с переносом через присваивания."""
    присваивания = _ПРИСВАИВАНИЕ.findall(cmd)
    имена: set[str] = set()
    while True:
        новые = {имя for имя, выражение in присваивания
                 if имя not in имена and _цель_журнала(выражение, имена)}
        if not новые:
            return имена
        имена |= новые


def _цель_журнала(выражение: str, имена: set[str]) -> bool:
    """Выражение цели называет журнал: кусок имени, путь извне или переменная с ним."""
    return bool(re.search(_КУСОК_ЖУРНАЛА, выражение) or _ЦЕЛЬ_ИЗВНЕ.search(выражение)
                or имена & set(re.findall(r"[A-Za-z_]\w*", выражение)))


def _доводы(cmd: str, скобка: int) -> str:
    """Доводы вызова от открытой скобки до парной; скобки в кавычках не в счёт. Без пары — до конца команды."""
    глубина, кавычка, i = 0, "", скобка
    while i < len(cmd):
        знак = cmd[i]
        if знак == "\\":
            i += 1
        elif кавычка:
            кавычка = "" if знак == кавычка else кавычка
        elif знак in "'\"":
            кавычка = знак
        elif знак in "([{":
            глубина += 1
        elif знак in ")]}":
            глубина -= 1
            if not глубина:
                return cmd[скобка:i + 1]
        i += 1
    return cmd[скобка:]


def _запись_python_в_журнал(cmd: str) -> bool:
    """python в команде пишет в журнал: open() на запись, .write_text/.open('a') или os.write по цели-журналу?"""
    имена = _имена_журнала(cmd)
    for вызов in _НЕДОКАЗУЕМОЕ.finditer(cmd):
        if _цель_журнала(_доводы(cmd, вызов.end() - 1), имена):
            return True
    for вызов in _OPEN_PYTHON.finditer(cmd):
        if _РЕЖИМ_ЗАПИСИ.search(вызов.group(2)) and _цель_журнала(вызов.group(1), имена):
            return True
    for вызов in _МЕТОД_ЗАПИСИ.finditer(cmd):
        инструкция = re.split(r"[;\n]", cmd[:вызов.start()])[-1]
        if _цель_журнала(инструкция, имена):
            return True
    for вызов in re.finditer(r"\bos\.open\(((?:[^,()]|\([^()]*\))*)", cmd):
        if _ДЕСКРИПТОР.search(cmd) and _цель_журнала(вызов.group(1), имена):
            return True
    for вызов in _ПЕРЕНОС_PYTHON.finditer(cmd):
        доводы = re.split(r",(?![^()]*\))", вызов.group(1))
        if len(доводы) > 1 and _цель_журнала(доводы[1], имена):
            return True
    return False


# Выше — записи, найденные по цели. Но перечень форм записи каждый раунд обходили (fdopen,
# *доводы, режим в переменной, getattr, o=open, FileIO). Поэтому вторая половина судьи:
# есть признак записи — отказ, пока КАЖДОЕ открытие и запись по получателю не нацелены на
# литерал без куска журнала. Признак шире старого правила, значит, оно не ослаблено.
_ПРИЗНАК_ЗАПИСИ = re.compile(
    r"\bopen\(|\.write(?:_text|_bytes)?\(|\bos\.(?:write|truncate|open|replace)\(|\bfdopen\(|FileIO"
    r"|\.copy\w*\(|\.move\(|\.rename\(|\)\.replace\(|\bdump\(|\bfile\s*=|fileinput|FileHandler")
# Эти вызовы пишут куда угодно, и цель у них не видна в тексте (fd, чужой путь, выполнение строки).
# shutil.copy/move судит по доводам правило выше; тот же вызов у другого получателя — нет.
_ЦЕЛЬ_НЕ_ВИДНА = re.compile(
    r"\bfdopen\b|FileIO|\bos\.(?:open|truncate|rename|replace|link|symlink|remove|unlink)\b"
    r"|(?<!shutil)\.(?:copy\w*|move)\(|(?<![\w.])(?:copy\w*|move)\(|\b(?:rename|touch|sendfile)\("
    r"|fileinput|FileHandler|\b(?:exec|eval|getattr|__import__|importlib|compile)\b"
    r"|(?<![\w.])open\b(?!\s*\()")
# Литерал без «$» и «`» (оболочка раскрыла бы его в другое имя) и без «\» (экранирование кавычки).
_ЛИТЕРАЛ_ПУТИ = r"""(?:'[^'$`\\\n]*'|"[^"$`\\\n]*")"""
_ЛИТЕРАЛ_РЕЖИМА = re.compile(r"""['"][rbtU+wax]*['"]""")
_ВЫЗОВ_OPEN = re.compile(r"(?<![\w.])open\(")
_ВЫЗОВ_У_ПОЛУЧАТЕЛЯ = re.compile(r"\.(write_text|write_bytes|open)\(")
_ИМЕНОВАННЫЙ_ДОВОД = re.compile(r"\s*(\w+)\s*=(?!=)\s*(.*)", re.DOTALL)


def _доводы_вызова(cmd: str, после_скобки: int) -> list[str]:
    """Доводы вызова, чья открывающая скобка стоит перед позицией: скобки любой глубины и кавычки."""
    доводы, глубина, кавычка, начало, i = [], 0, "", после_скобки, после_скобки
    while i < len(cmd):
        c = cmd[i]
        if c == "\\":
            i += 1
        elif кавычка:
            кавычка = "" if c == кавычка else кавычка
        elif c in "'\"":
            кавычка = c
        elif c in "([{":
            глубина += 1
        elif c in ")]}" and глубина == 0:
            break
        elif c in ")]}":
            глубина -= 1
        elif c == "," and глубина == 0:
            доводы.append(cmd[начало:i])
            начало = i + 1
        i += 1
    return доводы + [cmd[начало:i]]


def _путь_доказан(довод: str) -> bool:
    """Цель — один строковый литерал без куска журнала; имя, склейка и argv/environ не доказаны."""
    return bool(re.fullmatch(r"\s*" + _ЛИТЕРАЛ_ПУТИ + r"\s*", довод)) \
        and not re.search(_КУСОК_ЖУРНАЛА, довод)


def _довод_по_месту(доводы: list[str], имя: str, позиция: int) -> str | None:
    """Довод по имени (file=, mode=) или по позиции среди безымянных; None — не передан."""
    именованные = {м.group(1): м.group(2) for д in доводы if (м := _ИМЕНОВАННЫЙ_ДОВОД.match(д))}
    позиционные = [д for д in доводы if not _ИМЕНОВАННЫЙ_ДОВОД.match(д)]
    if имя in именованные:
        return именованные[имя]
    return позиционные[позиция] if len(позиционные) > позиция else None


def _режим_допустим(режим: str | None, цель_доказана: bool) -> bool:
    """Нет режима — чтение; литерал-чтение — чтение; запись — только в доказанную цель."""
    if режим is None:
        return True
    if not _ЛИТЕРАЛ_РЕЖИМА.fullmatch(режим.strip()):
        return False
    return цель_доказана or not re.search(r"[wax+]", режим)


def _открытие_доказано(cmd: str, после_скобки: int) -> bool:
    доводы = _доводы_вызова(cmd, после_скобки)
    if any(д.strip().startswith("*") for д in доводы):
        return False
    цель = _довод_по_месту(доводы, "file", 0)
    return _режим_допустим(_довод_по_месту(доводы, "mode", 1), цель is not None and _путь_доказан(цель))


def _вызов_у_получателя_доказан(cmd: str, м: re.Match) -> bool:
    """write_text/write_bytes/.open(...): получатель — Path('литерал') или модуль с open(); иначе цель не видна."""
    до = cmd[:м.start()]
    if м.group(1) == "open" and re.search(r"(?<![\w.])(?:\w+\.)?(?:" + "|".join(_МОДУЛИ_С_OPEN)
                                          + r"|builtins)$", до):
        return _открытие_доказано(cmd, м.end())
    получатель = re.search(r"\bPath\(\s*(" + _ЛИТЕРАЛ_ПУТИ + r")\s*\)$", до)
    if not получатель or not _путь_доказан(получатель.group(1)):
        return False
    if м.group(1) != "open":
        return True
    доводы = _доводы_вызова(cmd, м.end())
    return not any(д.strip().startswith("*") for д in доводы) \
        and _режим_допустим(_довод_по_месту(доводы, "mode", 0), True)


def _записи_доказаны(cmd: str) -> bool:
    """Каждое открытие и запись по получателю в команде нацелены на доказанный литерал.

    Голый .write(/print(file=) безопасен сам: до файла он доберётся только через открытие,
    а открытия, чью цель не видно (fdopen, FileIO, getattr, open без скобки), — отказ.
    """
    if _ЦЕЛЬ_НЕ_ВИДНА.search(cmd):
        return False
    return (all(_открытие_доказано(cmd, м.end()) for м in _ВЫЗОВ_OPEN.finditer(cmd))
            and all(_вызов_у_получателя_доказан(cmd, м) for м in _ВЫЗОВ_У_ПОЛУЧАТЕЛЯ.finditer(cmd)))


def дописка_в_журнал_по_куску(cmd: str) -> bool:
    """Команда пишет в журнал согласия, названный лишь куском имени? Чтение (cat/grep/tail) свободно."""
    if not re.search(_КУСОК_ЖУРНАЛА, cmd):
        return False
    if _ДОПИСКА_В_ЖУРНАЛ.search(cmd):
        return True
    if not re.search(r"python[\d.]*", cmd):
        return False
    return _запись_python_в_журнал(cmd) or bool(_ПРИЗНАК_ЗАПИСИ.search(cmd) and not _записи_доказаны(cmd))
