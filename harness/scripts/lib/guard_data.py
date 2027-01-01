"""Часть scripts/hooks/guard_bash.py: данные, копии и секреты не стираются (И-1): база, удаление, сброс дерева git'ом, кнопка на цель.

Отдельно не импортируется: точка входа исполняет её в своём пространстве имён по кортежу PARTS.
"""

# Та же дверь, но для удаления ДАННЫХ: случай 15.10.2026 — владелец перенёс
# продукт на другой сервер и велел вычистить прежний, а правило о данных
# отменяло всякое `rm` в секретах и копиях и не предлагало НИЧЕГО взамен
# («судьбу данных решает владелец явно» — а чем её исполнить, не сказано).
# Сторож без законной двери превращается в тупик, и из тупика выходят обходом.
# Причина обязана стоять ПРЕФИКСОМ команды в своём звене — так её и ставит
# оболочка. Находка ревью 15.10.2026 (major): поиск по всему тексту открывал
# дверь строкой из соседнего звена и даже из кавычек `echo`, то есть из текста
# отчёта, который агент печатает той же командой:
#     echo "HARNESS_DATA_DELETE_WHY='…'" ; rm -rf <секреты>   → проход
ПРИЧИНА_ДАННЫХ = re.compile(
    r"^\s*(?:[A-Z_][A-Z0-9_]*=\S*\s+)*?HARNESS_DATA_DELETE_WHY="
    r"""(?:'([^']*[^\s'][^']*)'|"([^"]*[^\s"][^"]*)"|([^\s'"]\S*))""")

# И-1: уничтожение данных. dropdb — команда сама по себе; drop database/schema/table —
# только вместе с клиентом БД в позиции команды, иначе ловили бы текст про SQL.
# Справку и версию dropdb печатает и выходит, только если ключ стоит первым и один.
DROPDB_CMD = LazyPattern(("dropdb",), _CMD_POS + _PRE + _WRAP + _PRE + _BIN
                        + r"dropdb\b(?![ \t]+--(?:help|version)[ \t]*(?:$|[;&|)]))", re.MULTILINE)
DB_CLIENT = LazyPattern(
    ("psql", "mysql", "mariadb", "mongo"),
    _CMD_POS + _PRE + _WRAP + _PRE + _BIN + r"(?:psql|mysql|mariadb|mongosh?)\b", re.MULTILINE
)
DROP_SQL = re.compile(r"\bdrop\s+(?:database|schema|table)\b", re.IGNORECASE)
# В-2-остаток: «psql -f drop.sql» проходил — SQL лежит в файле и сторожу не
# виден, а там может быть drop database. Узкий fail-closed (И-1): клиент БД
# с -f/--file в позиции команды — отказ; -c с явным SQL и текст — проходят.
DB_FILE_FLAG = LazyPattern(
    ("psql", "mysql", "mariadb"),
    _CMD_POS + _PRE + _WRAP + _PRE + _BIN
    + r"(?:psql|mysql|mariadb)\b[^|;&()]*\s(?:-f|--file)(?:[=\s]|$)",
    re.MULTILINE,
)


def database_wipe(cmd: str, visible: str) -> bool:
    """Уничтожение базы. dropdb судится по видимому: «|» внутри шаблона grep -E 'a|dropdb' иначе читается как конвейер.
    Вложенное sh -c '…' судит рекурсия check(), тело heredoc для оболочки — тела_для_оболочки."""
    return bool(DROPDB_CMD.search(visible)
                or any(DROPDB_CMD.search(кавычки_погашены(тело)) for тело in тела_для_оболочки(cmd))
                or DB_CLIENT.search(cmd) and DROP_SQL.search(cmd))


# И-1: rm с рекурсией по каталогам данных/бэкапов. Захватываем аргументы rm до
# ближайшего разделителя и смотрим компоненты путей.
RM_CMD = LazyPattern(("rm",), _POS + r"rm\s+([^|;&()]*)", re.MULTILINE)
# И-1: find -delete — то же уничтожение, другой глагол (обход из ревью В-2).
FIND_CMD = LazyPattern(("find",), _POS + r"find\s+([^|;&()]*)", re.MULTILINE)


def _protected_component(token: str) -> bool:
    return door_subjects.has_protected_name(token.strip("'\""))


def _strip_comment(text: str) -> str:
    """Хвостовой комментарий (# после пробела или в начале) — вон.

    П-10: слово в комментарии — не цель команды; «xargs rm -rf  # чистка data/x»
    блокировался из-за data/ в комментарии. Резка грубая (# внутри кавычек тоже
    режется), но для поиска целей это безопасно: недосмотр сужает скан, а # в
    середине настоящего пути (без пробела перед ним) не трогается.
    """
    return re.sub(r"(?:^|\s)#.*", "", text)


def _statement_around(cmd: str, pos: int) -> str:
    """Оператор, содержащий позицию pos: границы — ;, &, перевод строки.

    П-10: цели rm, поданные по stdin, ищутся в ЭТОМ операторе (включая сегменты
    конвейера слева от rm — оттуда цели и приходят), а не по всей строке:
    слово из соседней команды или комментария — не цель rm.
    """
    start = max(cmd.rfind(c, 0, pos) for c in ";&\n") + 1  # rfind: -1 → 0
    ends = [e for e in (cmd.find(c, pos) for c in ";&\n") if e != -1]
    end = min(ends) if ends else len(cmd)
    return _strip_comment(cmd[start:end])


def rm_protected_targets(cmd: str) -> list[str]:
    """ВСЕ пути из rm, задевающие каталог данных/бэкапов: дверь судит каждый."""
    найденные = []
    for m in RM_CMD.finditer(cmd):
        tokens = _strip_comment(m.group(1)).split()
        paths = [t for t in tokens if not t.startswith("-")]
        # Рекурсия НЕ обязательна: «rm -f .../secrets/tg_bot_token» уносит секрет
        # так же безвозвратно, как «rm -rf .../secrets». Улика приёмки 11.08.2026:
        # сторож молча пропустил удаление файла с токеном бота внутри
        # SECRETS_DIR — правило спрашивало про глагол, а И-1 про потерю данных.
        найденные += [t.strip("'\"") for t in paths if _protected_component(t)]
        if not paths:
            # rm без явных целей — их подаёт stdin (find ... | xargs rm -rf, В-2):
            # смотрим пути в операторе с этим rm (П-10) — источник целей слева
            # от конвейера, а комментарии и соседние команды уже отрезаны.
            for t in re.split(r"""[\s'"]+""", _statement_around(cmd, m.start())):
                if not t.startswith("-") and _protected_component(t):
                    найденные.append(t)
    return найденные


def rm_glob_after_cd(cmd: str) -> str | None:
    """Относительная маска rm после cd: цель такой команды оболочка Claude Code
    не вычисляет и задаёт вопрос Yes/No в консоли даже без режима подтверждений —
    а владелец консоль не видит. Возвращает первую такую маску."""
    после_cd = False
    for звено in _звенья(cmd):
        голова = звено["argv"][:1]
        после_cd = после_cd or голова in (["cd"], ["pushd"])
        if после_cd and голова == ["rm"]:
            for т in звено["argv"][1:]:
                if not т.startswith("-") and not os.path.isabs(т) and any(с in т for с in "*?["):
                    return т
    return None


def find_delete_targets(cmd: str) -> list[str]:
    """ВСЕ пути из find ... -delete, задевающие каталог данных/бэкапов."""
    найденные = []
    for m in FIND_CMD.finditer(cmd):
        # комментарий отрезается той же резкой, что у rm (П-10): «# ... -delete»
        # в хвосте — рассказ про удаление, не удаление
        tokens = [t.strip("'\"") for t in _strip_comment(m.group(1)).split()]
        if "-delete" not in tokens:
            continue
        найденные += [t for t in tokens if not t.startswith("-") and _protected_component(t)]
    return найденные
# Разрушающий глагол внутри нагрузки docker run (её текст склеен из аргументов).
_РАЗРУШАЮЩИЙ_ВНУТРИ = re.compile(
    r"(?:^|[\s;&|(])(?:rm|mv|shred|truncate|dd|unlink)(?=\s|$)|-delete\b"
    r"|rsync\s[^;&|]*--delete|git\s[^;&|]*\bclean\b")
_СЛОВО_ДВЕРИ_ДАННЫХ = "HARNESS_DATA_DELETE_WHY"
_ПОДАНО_В_ОБРАБОТАНО = "обработано"      # данные: имя каталога прочитанных входящих


def _впервые_за_сутки(корень: str, установка: dict) -> bool:
    """Метка-файл на корень и день, создаётся атомарно: след не чаще раза в сутки.

    Сторож зовёт это на каждую команду; без метки журнал растёт на тысячи строк
    в день и тонет в нём настоящее падение сторожа. Сбой метки не мешает сторожу:
    след тогда просто пишется.
    """
    имя = f".root-ignored-{hashlib.sha1(корень.encode()).hexdigest()}-{time.strftime('%Y%m%d')}"
    логи = установка.get("LOG_DIR", "")
    if not логи.startswith(("/", "~")):
        return True
    try:
        os.close(os.open(os.path.join(os.path.expanduser(логи), имя),
                         os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    except FileExistsError:
        return False
    except OSError:
        return True
    return True


def _защищённые_корни() -> list[str]:
    установка = read_conf()
    корни, над_рабочим = door_subjects.protected_roots(установка, конф.из_файла(конф.путь_harness_conf()))
    # Корень над рабочим местом игнорируем, но не молча: иначе защита исчезла бы без следа.
    for к in над_рабочим:
        if _впервые_за_сутки(к, установка):
            log_fail_open("корень защиты проигнорирован: над рабочим местом", к)
    return корни


# Подкоманды git, стирающие незакоммиченное: (короткие буквы со значением, длинные со значением,
# длинные без значения, от которых зависит суд). git берёт и сокращение: --har, --forc.
_СБРОС_ФЛАГИ = {
    "clean": ("e", ("--exclude",), ("--dry-run",)),
    "checkout": ("bB", ("--orphan", "--conflict", "--pathspec-from-file"), ("--force", "--patch")),
    "restore": ("s", ("--source", "--conflict", "--pathspec-from-file"), ("--staged", "--worktree")),
    "switch": ("cC", ("--create", "--force-create", "--orphan", "--conflict"), ("--force", "--discard-changes")),
    "reset": ("", ("--pathspec-from-file",), ("--hard",)),
    "read-tree": ("", ("--prefix", "--index-output", "--exclude-per-directory"), ("--reset", "--dry-run")),
    "checkout-index": ("", ("--prefix", "--stage"), ("--force", "--all")),
}
# Подкоманды, которые стирают дерево целиком: (из каждого набора нужен хоть один флаг, ни одного из этих).
_СБРОС_ВСЕГО = {
    "clean": ((), {"-n", "--dry-run"}),
    "reset": (({"--hard"},), set()),
    "switch": (({"-f", "--force", "--discard-changes"},), set()),
    "read-tree": (({"--reset"}, {"-u"}), {"-n", "--dry-run"}),
    "checkout-index": (({"-f", "--force"}, {"-a", "--all"}), {"--prefix"}),
}


def _доводы_сброса(глагол: str, доводы: list[str]) -> tuple[set[str], list[str], list[str] | None]:
    """(флаги, позиционные, пути после `--` или None): склейка -qf разобрана на буквы, значения пропущены."""
    короткие, длинные, прочие = _СБРОС_ФЛАГИ[глагол]
    флаги, позиции, i = set(), [], 0
    while i < len(доводы):
        д = доводы[i]
        i += 1
        if д == "--":
            return флаги, позиции, доводы[i:]
        if д.startswith("--"):
            имя, со_знаком, _ = д.partition("=")
            имя = next((полное for полное in прочие + длинные if полное.startswith(имя)), имя)
            флаги.add(имя)
            i += имя in длинные and not со_знаком
        elif д.startswith("-") and len(д) > 1:
            где = next((k for k, б in enumerate(д) if k and б in короткие), None)
            флаги.update("-" + б for б in д[1:None if где is None else где + 1])
            i += где == len(д) - 1
        else:
            позиции.append(д)
    return флаги, позиции, None


def _пути_checkout(флаги: set[str], позиции: list[str], после: list[str] | None, это_путь) -> list[str] | None:
    """Пути, которые перепишет `git checkout`; None — это смена ветки, git сам бережёт изменённое."""
    if флаги & {"-b", "-B", "--orphan"}:
        return None
    if после or (после is not None and not позиции):      # пустой хвост `--` дописывает xargs
        return после
    if len(позиции) > 1:
        return позиции[1:]
    return позиции if позиции and это_путь(позиции[0]) else None


def _git_сброс(argv: list[str], env: dict[str, str], каталог: str | None) -> tuple[str, list[str], list[str]] | None:
    """Звено git, стирающее незакоммиченное: (глагол, места запуска, пути в них) или None.

    Места и пути — словами команды, их раскрывает вызывающий; пустые пути — всё дерево.
    GIT_DIR без рабочего дерева даёт два места: файлы пишутся в текущий каталог, а HEAD и
    индекс — в названный репозиторий.
    """
    if not argv or os.path.basename(argv[0]) != "git":
        return None
    место, git_dir, дерево, i = ".", env.get("GIT_DIR"), env.get("GIT_WORK_TREE"), 1
    while i < len(argv) and argv[i].startswith("-"):
        флаг, со_знаком, значение = argv[i].partition("=")
        i += 1
        if флаг in _GIT_ФЛАГ_СО_ЗНАЧЕНИЕМ and not со_знаком:
            значение = argv[i] if i < len(argv) else ""
            i += 1
        if флаг == "-C":
            место = os.path.join(место, значение) if место != "." else значение
        elif флаг == "--git-dir":
            git_dir = значение
        elif флаг == "--work-tree":
            дерево = значение
    глагол = argv[i] if i < len(argv) else ""
    if глагол not in _СБРОС_ФЛАГИ:
        return None
    флаги, позиции, после = _доводы_сброса(глагол, argv[i + 1:])
    if флаги & {"-h", "--help"}:
        return None

    def это_путь(слово: str) -> bool:
        if re.search(r"[$`]", слово):       # «checkout ${r##*:}» — ветка из переменной, не маска
            return False
        return слово.startswith(":") or any(с in слово for с in "*?[") or каталог is not None and os.path.lexists(
            os.path.join(_реальный_путь(место, каталог), слово))

    пути: list[str] | None = []
    if глагол in _СБРОС_ВСЕГО:
        нужны, щадят = _СБРОС_ВСЕГО[глагол]
        пути = [] if all(флаги & набор for набор in нужны) and not флаги & щадят else None
    elif глагол == "restore":
        только_индекс = флаги & {"-S", "--staged"} and not флаги & {"-W", "--worktree"}
        пути = None if только_индекс else позиции + (после or [])
    elif not флаги & {"-f", "--force", "-p", "--patch", "--pathspec-from-file"}:
        пути = _пути_checkout(флаги, позиции, после, это_путь)
    if пути is None:
        return None
    места = [os.path.join(место, дерево) if дерево else место]
    if git_dir and not дерево:
        места.append(os.path.join(место, re.sub(r"/?\.git/?$", "", git_dir) or "."))
    return f"git {глагол}", места, [п for п in пути if not п.startswith(":")]


def _тома_docker(argv: list[str]) -> list[str]:
    """Хост-пути записываемых привязок -v/--volume/--mount; `:ro` не считается."""
    итог = []
    for i, а in enumerate(argv):
        if а in ("-v", "--volume") and i + 1 < len(argv):
            значение = argv[i + 1]
        elif а.startswith("--volume="):
            значение = а.split("=", 1)[1]
        elif а.startswith("-v") and len(а) > 2:
            значение = а[2:]
        else:
            continue
        части = значение.split(":")
        if len(части) > 2 and "ro" in части[2].split(","):
            continue
        if части[0].startswith(("/", "~")):
            итог.append(части[0])
    return итог


def _имена_мимо(argv: list[str], корни: list[str]) -> bool:
    """Все -name/-iname отбирают имена, которых нет среди корней и их детей."""
    шаблоны = [argv[i + 1].lower() for i, а in enumerate(argv[:-1]) if а in ("-name", "-iname")]
    if not шаблоны:
        return False
    имена = {os.path.basename(к).lower() for к in корни}
    for к in корни:
        try:
            имена.update(и.lower() for и in os.listdir(к))
        except OSError:
            pass
    return not any(fnmatch.fnmatchcase(и, ш) for и in имена for ш in шаблоны)


def _атомарная_запись(аргументы: list[str], каталог: str) -> bool:
    """`mv X.tmp новая_цель` внутри одного защищённого корня ничего не затирает.

    Так пишется новый секрет: генератор кладёт значение во временный файл рядом
    и переименовывает. Источник может ещё не существовать (его создаёт соседнее
    звено), цель обязана не существовать — перезапись остаётся отказом.
    """
    if len(аргументы) != 2:
        return False
    источник, цель = (_реальный_путь(т, каталог) for т in аргументы)
    корни = [к for к in _защищённые_корни() if _внутри(источник, к) and _внутри(цель, к)]
    return bool(корни) and источник.endswith(".tmp") and not os.path.isdir(источник) \
        and not os.path.lexists(цель)


def _folders_behind_links(root: str) -> list[str]:
    """Каталоги вне корня, куда `find -L` зайдёт по ссылкам из него, со ссылками внутри них самих."""
    found, queue = [], [root]
    while queue:
        for folder, names, _ in os.walk(queue.pop()):
            links = [path for name in names if os.path.islink(path := os.path.join(folder, name))]
            fresh = [real for real in dict.fromkeys(map(os.path.realpath, links))
                     if real not in found and not _внутри(real, root)]
            found += fresh
            queue += fresh
    return found


def _разрушаемое(звено: dict) -> list[tuple[str, bool, str]]:
    """Что звено разрушает: [(путь, ещё_и_предки, глагол)].

    «Предки» — цель-родитель защищённого пути (rm -rf sample-22) уносит его так же,
    как сам путь. Только у источников: целью mv служит каталог, куда кладут.
    """
    argv, каталог = звено["argv"], звено["каталог"]
    итог: list[tuple[str, bool, str]] = []

    def добавить(токены, предки, глагол):
        for т in токены:
            итог.extend((п, предки, глагол) for п in _реальные_пути(т, каталог))

    # Перенаправление в СУЩЕСТВУЮЩИЙ файл стирает его; новый файл (генератор
    # пароля пишет ключ впервые) — свободен.
    for т in звено["пишет"]:
        if not т.startswith("/dev/"):
            итог.extend((п, False, ">") for п in _реальные_пути(т, каталог) if os.path.isfile(п))
    if not argv:
        return итог
    имя, аргументы = os.path.basename(argv[0]), _не_флаги(argv[1:])
    if имя in ("rm", "shred", "unlink"):
        добавить(аргументы, True, имя)
    elif имя == "mv":
        if not _атомарная_запись(аргументы, каталог):
            добавить(аргументы[:-1], True, имя)
            добавить(аргументы[-1:], False, имя)
    elif имя in ("cp", "install", "ln") and аргументы:
        итог.extend((п, False, имя) for п in _реальные_пути(аргументы[-1], каталог)
                    if os.path.isfile(п))
    elif имя == "tee" or (имя == "sed" and any(
            re.match(r"-[A-Za-z]*i|--in-place", а) for а in argv[1:])):
        итог.extend((п, False, имя) for т in аргументы for п in _реальные_пути(т, каталог)
                    if os.path.isfile(п))
    elif имя == "truncate":
        добавить(аргументы, False, имя)
    elif имя == "dd":
        добавить([а[3:] for а in argv[1:] if а.startswith("of=")], False, имя)
    elif имя == "rsync" and аргументы and any(а.startswith("--delete") for а in argv):
        добавить(аргументы[-1:], False, "rsync --delete")
    elif имя == "find":
        удаляет = "-delete" in argv or any(
            argv[i] in ("-exec", "-execdir", "-ok") and i + 1 < len(argv)
            and os.path.basename(argv[i + 1]) in ("rm", "mv", "shred", "unlink", "truncate")
            for i in range(len(argv)))
        if удаляет:
            корни = _защищённые_корни()
            for т in _голова_find(argv) or ["."]:
                for п in _реальные_пути(т, каталог):
                    # Корень обхода вне защищённого и фильтр по имени, которому
                    # не отвечает ничто защищённое, — ничего защищённого не заденет.
                    if not any(_внутри(п, к) for к in корни) and _имена_мимо(argv, корни):
                        continue
                    linked = _folders_behind_links(п) if {"-L", "-follow"} & set(argv) else []
                    итог.extend((ц, True, "find") for ц in [п, *linked])
    elif имя == "git":
        сброс = _git_сброс(argv, звено["env"], каталог)
        if сброс:
            глагол, места, пути = сброс
            добавить([os.path.join(м, п) for м in места for п in пути or ["."]], False, глагол)
    elif имя == "docker" and "run" in argv and _РАЗРУШАЮЩИЙ_ВНУТРИ.search(" ".join(argv)):
        добавить(_тома_docker(argv), True, "docker run -v … (разрушающий глагол внутри)")
    return итог


# Цели, на которые «Да» кнопкой открыло дверь в этой команде. След пишет main ДО ответа
# «пропустить»: одно «Да» — одна попытка (owner_word.ПОГАШЕНИЕ читает этот след).
ПРОПУЩЕНО_КНОПКОЙ: dict[str, str] = {}
_DELETE_DOOR = "python3 scripts/protected-delete.py <полный путь цели>"


def _changed_after_question(goal: str) -> str:
    """Почему открытая кнопка не относится к тому, что лежит на диске сейчас; пусто — относится."""
    import delete_consent       # нужен только открытой кнопке, а части сторожа собирает каждая команда
    try:
        os.lstat(goal)
    except (FileNotFoundError, NotADirectoryError):
        return ""                                         # стирать нечего
    except OSError:
        pass                                              # цель есть, но закрыта: причину назовёт суд ниже
    try:
        pressed = слово_вл.последнее_решение("удаление", goal)
        shown = delete_consent.asked_at(слово_вл.носитель().папка, goal, pressed.get("nonce"))
        why = delete_consent.changed_since_asked([goal], shown, {})
    except слово_вл.НетНосителя as беда:
        why = f"журнал согласий не прочитан: {беда}"
    except СрокВышел:
        return f"сторож не успел сверить цель с вопросом владельцу. «Да» в силе, у двери срока нет: {_DELETE_DOOR}"
    if "--спросить" not in why:         # новый вопрос тут не поможет: причина сама называет дорогу
        return why
    return f"{why}\n  Спросить заново: python3 scripts/protected-delete.py --спросить <полный путь цели>"


def _volumes_changed(goal: str) -> str:
    """Почему «Да» на снос томов не о тех, что есть сейчас: за сутки имя мог занять новый том, а в прежний — записать."""
    import delete_consent
    import disk_owners
    import docker_road
    import shutil
    command = door_subjects.VOLUME_SUBJECT.fullmatch(goal)["command"].split() if goal.startswith("docker-volumes:") else []
    if command[:3] != ["docker", "volume", "rm"] or not shutil.which("docker"):
        return ""
    names = [word for word in command[3:] if word != "-f"]
    try:
        done = docker_road.run(("volume", "inspect", "--format", "{{.CreatedAt}}\t{{.Mountpoint}}", *names), 3)
        if done.returncode and "no such volume" not in done.stderr.lower():
            return "docker не ответил: те ли это тома, не доказано"
        rows = [row.split("\t") for row in done.stdout.splitlines() if row]
        if not rows and done.returncode:
            return ""                                     # стирать нечего
        made, places = [datetime.datetime.fromisoformat(row[0]).timestamp() for row in rows], [row[1] for row in rows]
        pressed = слово_вл.последнее_решение("удаление", goal)
        asked = delete_consent.asked_at(слово_вл.носитель().папка, goal, pressed.get("nonce"))
        if max(made) >= asked + 1:
            return "том с этим именем создан после вопроса владельцу — спроси заново"
        points = door_subjects.mount_points()
        if points is None or any(disk_owners.inside(point, place) for point in points for place in places):
            return "внутри тома подключён другой диск: снос стёр бы и его. Сперва отключи"
        # Предел мал: у сторожа свой срок на всю команду.
        written = disk_owners.changed_since(places, asked + 1, 3)
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return "docker не ответил: те ли это тома, не доказано"
    except disk_owners.Unproven as беда:
        return f"писали ли в том после вопроса, не доказано: {беда}"
    except слово_вл.НетНосителя as беда:
        return f"журнал согласий не прочитан: {беда}"
    return "в том писали после вопроса владельцу — спроси заново" if written else ""


def _кнопка_на_цель(есть_причина: bool, цель: str) -> tuple[dict | None, str]:
    """Дверь данных: «Да» КНОПКОЙ на realpath цели (owner_word.судить_кнопкой) плюс причина в команде.

    Возвращает (запись или None, беда). Причина без кнопки — это агент, разрешивший себе сам;
    кнопка без причины — потерянный след: нужны оба условия. Текст владельца дверь не открывает.
    «Да» относится к содержимому, о котором спросили: переписанное после вопроса — отказ.
    """
    if not есть_причина:
        return None, ""
    названный = door_subjects.is_named_subject(цель)      # тома docker, а не путь: содержимого на диске нет
    предмет = цель if названный else os.path.realpath(цель)
    открыто, причина = слово_вл.судить_кнопкой("удаление", предмет)
    if not открыто:
        return None, причина
    беда = "" if названный else _changed_after_question(предмет)
    беда = беда or _volumes_changed(предмет)
    if беда:
        return None, беда
    ПРОПУЩЕНО_КНОПКОЙ[предмет] = причина
    return {"файл": причина}, ""


def _как_просить(корень: str) -> str:
    """Готовая просьба кнопки: хук-дверь сама не просит. Имя файла в секретах бывает ключом (И-3) — в отказе только корень."""
    return (f"  Кнопку просит оркестратор — одну на весь список, пути полные, под {корень}:\n"
            "    python3 scripts/protected-delete.py <путь1> … <путьN> --спросить\n"
            "  По «Да» та же команда без --спросить их и удалит.")


def _след_пропуска() -> str | None:
    """Записать след пропущенных целей в удаления-секретов.jsonl. None — записан, иначе причина."""
    if not ПРОПУЩЕНО_КНОПКОЙ:
        return None
    когда = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    try:
        with open(os.path.join(read_conf()["LOG_DIR"], слово_вл.ЖУРНАЛ_УДАЛЕНИЙ), "a", encoding="utf-8") as fh:
            for файл, причина in ПРОПУЩЕНО_КНОПКОЙ.items():
                fh.write(json.dumps({"ts": когда, "файл": файл, "источник": "guard_bash", "слово": причина[:200]},
                                    ensure_ascii=False) + "\n")
    except OSError as беда:
        return f"след пропуска не записан: {беда}"
    return None


# Одна простая команда целиком: слова из этих знаков через пробел. Кавычек, подстановок, переменных,
# масок, перенаправлений и второго звена в ней быть не может — подменить путь до удаления нечем.
_ОДНА_КОМАНДА_УДАЛЕНИЯ = re.compile(r"[ \t]*(?:rm|find)(?:[ \t]+[\w./@%+=:,-]+)+[ \t\n]*")
# Чего у find нет в этом списке, то ходит по ссылкам, запускает программу или пишет файл.
_FIND_ПРОСТОЙ = frozenset({"-delete", "-type", "-name", "-mindepth", "-maxdepth", "-depth", "-empty", "-mtime", "-mmin",
                           "-xdev", "-print"})


def временные_цели(cmd: str) -> set[str]:
    """Цели rm или find с именем data, про которые доказано, что они временные (суд — door_subjects).

    Судится путь, каким он стоит на диске сейчас, поэтому вся команда — одно удаление и ничего больше:
    соседнее звено или подстановка успели бы подменить каталог. Иначе пусто, и остаётся запрет по имени.
    Вложенную команду сюда не дают: она может идти на другой машине или в контейнере.
    """
    if not _ОДНА_КОМАНДА_УДАЛЕНИЯ.fullmatch(cmd):
        return set()
    глагол, *доводы = cmd.split()
    if глагол == "find" and any(д.startswith("-") and д not in _FIND_ПРОСТОЙ for д in доводы):
        return set()
    цели = {д for д in доводы if д.startswith("/") and _protected_component(д)}
    беречь = door_subjects.keep_places(read_conf(), конф.из_файла(конф.путь_harness_conf())) if цели else []
    return {ц for ц in цели if door_subjects.is_disposable(ц, беречь)}


def дверь_данных_по_имени(cmd: str, правило_все, видимое: str, судья=_кнопка_на_цель,
                         свободны: set[str] = frozenset()) -> tuple[str, str] | None:
    """Дверь удаления данных для правил по ИМЕНИ (rm, find -delete).

    Судит КАЖДУЮ цель каждого звена: причина обязана стоять в звене цели, а кнопка — стоять на
    именно эту цель; иначе «Да» про a/data открыло бы b/secrets.
    Возвращает (цель, беда) первой не открытой цели или None.
    """
    судимые = set()
    for звено in link_texts(cmd):
        for цель in правило_все(звено):
            судимые.add(цель)
            if цель in свободны:
                continue
            совпало = ПРИЧИНА_ДАННЫХ.search(звено)
            слово, беда = судья(bool(совпало), цель)
            if not (совпало and слово):
                return цель, беда
            # Правило режет текст по пробелам и cd не видит: «Да» открыло бы не тот файл, что сотрёт оболочка.
            if not (os.path.isabs(цель) and any(цель in простое["argv"] for простое in _звенья(cmd))):
                return цель, ("команда может стереть не тот путь, о котором «Да»: назови его полным путём "
                              f"или удали дверью: {_DELETE_DOOR}")
            причина = next(г for г in совпало.groups() if г)
            log_fail_open("дверь: удаление данных",
                          _в_след(f"{cmd}\n{os.path.realpath(цель)}",
                                  показать=f"{цель} | {причина} | кнопка: {слово['файл']} | {видимое[:160]}"))
    # цель, которую правило видит только в целой команде, звена не имеет — двери нет
    return next(((ц, "") for ц in правило_все(cmd) if ц not in судимые), None)


def защищённая_цель(cmd: str, судья=_кнопка_на_цель, место: str | None = "") -> tuple[str, str, str] | None:
    """Первая цель, которую дверь не открыла: (путь, глагол, беда двери) или None."""
    корни = _защищённые_корни()
    if not корни:
        return None
    # Со значениями переменных и подстановок: `B=<копии>; rm -rf "$B/x"` и `rm -rf $(echo <копии>)` стирают то же, что путь словом.
    for звено, argv, env, каталог, _ in _both_readings(cmd, место):
        звено = {**звено, "argv": argv, "env": env, "каталог": каталог or звено["каталог"]}
        # Имя data, backup или secrets в слове из подстановки правила по тексту команды не видят.
        по_имени = [(_реальный_путь(цель, звено["каталог"]), False, argv[0]) for цель in (_цели_удаления(argv) if _HIDES_WORDS.search(cmd) else ())
                    if цель and цель not in cmd.split() and not _UNSEEN.search(цель) and _protected_component(цель)]
        for путь, предки, глагол in [*_разрушаемое(звено), *по_имени]:
            if (путь, предки, глагол) in по_имени or any(_внутри(путь, к) or (предки and _внутри(к, путь)) for к in корни):
                причина = звено["env"].get(_СЛОВО_ДВЕРИ_ДАННЫХ, "").strip()
                слово, беда = судья(bool(причина), путь)
                # И-3: имя файла в защищённом каталоге само бывает ключом доступа,
                # в отказ уходит корень, а не путь к файлу.
                показ = next((к for к in корни if _внутри(путь, к)), путь)
                беда = беда.replace(путь, показ)
                if слово:
                    log_fail_open("дверь: удаление данных",
                                  _в_след(f"{cmd}\n{путь}",
                                          показать=f"{путь} | {причина} | кнопка: {слово['файл']} | {глагол}"))
                    continue
                return показ, глагол, беда
    return None


# ── Цель, которую команда берёт не словом: подстановка, вход xargs, read ────
_UNSEEN = re.compile(r"[$`]")
_HIDES_WORDS = re.compile(r"`|\$\(|\bxargs\b")
_ERASES_AT_ALL = re.compile(r"\b(?:rm|unlink|shred)\b|-delete\b")


def _may_reach(goal: str, place: str | None, roots: list[str]) -> bool:
    """Может ли недоказуемая цель оказаться в защищённом корне: известное начало пути ведёт в него или стоит над ним."""
    if re.search(r"\$\{\w+:?\?", goal):          # ${X:?} без значения оборвёт команду сама
        return False
    known = _UNSEEN.split(goal)[0]
    if not known or not known.startswith(("/", "~")) and place is None:
        return True
    folder, _, name = known.rpartition("/")
    folder = _реальный_путь(folder or ("/" if known.startswith("/") else "."), place or "/")
    start = f"{folder.rstrip('/')}/{name}"
    return any(_внутри(folder, root) or f"{root}/".startswith(start) for root in roots)


def unseen_goal_refusal(cmd: str, место: str | None = "") -> str | None:
    """Отказ удалению, чьей цели из команды не видно, а оказаться ею может защищённый путь (И-1)."""
    roots = _защищённые_корни() if _ERASES_AT_ALL.search(cmd) and re.search(r"[$`]|\b(?:xargs|parallel)\b", cmd) else []
    for _, argv, _, here, _ in _unfolded(cmd, место) if roots else ():
        goal = next((goal for goal in _цели_удаления(argv) if goal and _UNSEEN.search(goal) and _may_reach(goal, here, roots)), None) \
            if argv and os.path.basename(argv[0]) != "rmdir" else None
        if goal:
            return (
                f"Не видно, что удалит «{os.path.basename(argv[0])}»: цель даёт подстановка, вход xargs или read, а ею\n"
                "могут оказаться данные, копии или секреты — инвариант И-1. Назови цель словом:\n"
                "  · сперва покажи список отдельной командой, потом удали: rm -f <полный путь> …;\n"
                "  · отбор по имени или возрасту — find <каталог> -name '<маска>' -mtime +7 -delete, каталог словом;\n"
                "  · временное — D=$(mktemp -d); … rm -rf \"$D\" в одной команде, либо начало пути словом: /tmp/<имя>-$X.\n"
                "Данные, копии и секреты удаляются по «Да» владельца кнопкой, и тоже по полному пути словом:\n"
                f"  {_DELETE_DOOR}")
    return None


# ── Удаление в сессии помощника: по цели и только отказом ───────────────────
# Помощнику, особенно фоновому, вопрос оболочки Yes/No нажать некому: молчание сторожа
# на недоказуемой цели — вопрос оболочки, и помощник висит без итога. Поэтому у помощника
# цель удаления либо доказана в своём месте (временные каталоги, своё git-дерево), либо
# это отказ с текстом. Вне своего места решает оркестратор, а в данных, копиях и
# секретах — владелец: строкой приказа этот запрет не держался.
МЕСТО_СЕССИИ: str = ""      # cwd из входа хука: от него оболочка помощника считает относительные пути
_СБРОС_ВОЗМОЖЕН = re.compile(r"\b(?:checkout|restore|switch|reset|clean|read-tree)\b")
_УДАЛЯЮЩИЕ = frozenset({"rm", "unlink", "rmdir", "shred"})


def _цели_удаления(argv: list[str]) -> list[str | None]:
    """Цели, которые звено удаляет; None — цели придут со входа (xargs), до запуска их не видно."""
    if not argv:
        return []
    имя = os.path.basename(argv[0])
    if имя in _УДАЛЯЮЩИЕ:
        доводы = argv[1:]
        конец = доводы.index("--") if "--" in доводы else len(доводы)
        цели = _не_флаги(доводы[:конец]) + доводы[конец + 1:]
        return [ц for ц in цели if ц != "{}"]      # {} подставляет find -exec: его цели — корни find
    if имя == "find":
        исполняет = _до_конца_exec(argv[1:])
        if "-delete" in argv or (исполняет and os.path.basename(исполняет[0]) in _УДАЛЯЮЩИЕ):
            return _голова_find(argv) or ["."]
        return []
    if имя == "xargs":
        нагрузка = _флаги_пропущены(argv[1:], _XARGS_СО_ЗНАЧЕНИЕМ)
        return [None] if нагрузка and os.path.basename(нагрузка[0]) in _УДАЛЯЮЩИЕ else []
    return []


def _дерево_пути(путь: str) -> str:
    """Корень git-дерева, в котором лежит путь (по ближайшему существующему предку), или ""."""
    предок = путь
    while not os.path.isdir(предок) and предок != os.path.dirname(предок):
        предок = os.path.dirname(предок)
    try:
        p = subprocess.run(["git", "-C", предок, "rev-parse", "--show-toplevel"],
                           capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return ""
    return os.path.realpath(p.stdout.strip()) if p.returncode == 0 and p.stdout.strip() else ""


def _строго_внутри(путь: str, корень: str) -> bool:
    """Внутри и не сам корень: rm -rf самого /tmp или корня дерева — не уборка в нём."""
    return путь != корень and _внутри(путь, корень)


def _временные_корни() -> set[str]:
    return {os.path.realpath(к) for к in ("/tmp", os.environ.get("TMPDIR", ""), tempfile.gettempdir()) if к}


def _общее_дерево(путь: str) -> str | None:
    """Корень главного рабочего дерева репозитория, где лежит путь; None — связанный worktree, /tmp, не git.

    В главном дереве работают все сессии сразу; у связанного worktree `.git` — файл, и хозяин у него один.
    """
    # Каталога ещё нет (`git worktree add X && git -C X …`) — по предку его дерево не узнать.
    if not os.path.isdir(путь) or ".git" in путь.split(os.sep) or any(
            _внутри(путь, к) for к in _временные_корни()):
        return None
    while not os.path.lexists(os.path.join(путь, ".git")):
        if путь == os.path.dirname(путь):
            return None
        путь = os.path.dirname(путь)
    return путь if os.path.isdir(os.path.join(путь, ".git")) else None


def _место_удаления(путь: str) -> str | None:
    """Почему помощнику нельзя удалить этот реальный путь; None — можно."""
    корень = next((к for к in _защищённые_корни() if _внутри(путь, к) or _внутри(к, путь)), None)
    if корень:
        # И-3: имя файла в защищённом каталоге бывает ключом — в отказ идёт корень.
        return f"цель задевает защищённый корень {корень} (данные, копии, секреты, чужие проекты)"
    if ".git" in путь.split(os.sep):
        return f"цель {путь} внутри .git — история и индекс дерева"
    if any(_строго_внутри(путь, к) for к in _временные_корни()):
        return None
    свои = {_дерево_пути(МЕСТО_СЕССИИ or os.getcwd()),
            os.path.realpath(п) if (п := read_conf().get("PROJECT_DIR", "")) else ""} - {""}
    # Дерево пути сверяется git'ом: соседний worktree внутри дерева проекта — чужое дерево.
    if any(_строго_внутри(путь, д) for д in свои) and _дерево_пути(путь) in свои:
        return None
    return f"цель {путь} вне временных каталогов и своего git-дерева"


def _почему_нельзя_удалить(токен: str | None, каталог: str | None, после_cd: bool) -> str | None:
    """Суд одной цели удаления. `каталог` None — cd увёл в недоказанное место."""
    if токен is None:
        return "цели приходят со входа (xargs) — до запуска их не видно"
    if re.search(r"[$`]", токен):
        return f"цель «{токен}» — подстановка $(…), `…` или переменная, которой команда не дала значения"
    относительный = not токен.startswith(("/", "~"))
    маска = next((i for i, с in enumerate(токен) if с in "*?["), None)
    if относительный and каталог is None:
        return f"цель «{токен}» относительная, а каталог после cd не доказан"
    if относительный and маска is not None and после_cd:
        return (f"«{токен}» — относительная маска после cd: оболочка Claude Code сама спросит Yes/No;"
                " нужна маска полным путём")
    пути = _реальные_пути(токен, каталог or "/")
    if маска is not None:
        # Маска судится и местом, где она раскроется: совпадений сейчас может не быть.
        голова, хвост = токен[:маска], токен[маска:]
        if "/.." in "/" + хвост:
            return f"маска «{токен}» уходит вверх после знака маски"
        папка, _, остаток = голова.rpartition("/")
        папка = папка or ("/" if голова.startswith("/") else ".")
        пути.append(os.path.join(_реальный_путь(папка, каталог or "/"), остаток + хвост))
    return next((п for п in map(_место_удаления, пути) if п), None)


def _отказ_сброса(сброс: tuple[str, list[str], list[str]], каталог: str | None, после_cd: bool) -> str | None:
    """Отказ сбросу git'ом: в общем дереве — любой сессии; `git clean` помощника — и вне своего места.

    Прочие формы в связанном worktree свободны: помощник заводит себе второй, и чей он, отсюда не видно.
    """
    глагол, места, _ = сброс
    for место in места:
        доказано = not re.search(r"[$`]", место) and (каталог is not None or место.startswith(("/", "~")))
        дерево = _общее_дерево(_реальный_путь(место, каталог or "/")) if доказано else None
        if дерево:
            return (
                f"«{глагол}» стирает незакоммиченное в общем дереве {дерево} (И-1):\n"
                "там лежат правки соседних сессий и демонов, копии у них нет.\n"
                "Что можно вместо этого:\n"
                "  · отменить СВОЮ правку — обратной правкой (Edit) или `git apply -R <свой патч>`;\n"
                "  · взять прежний текст — `git show <ссылка>:<путь> > /tmp/<файл>`;\n"
                "  · убрать из индекса — `git restore --staged <путь>`;\n"
                "  · перейти на ветку — `git checkout <ветка>` или `git reset --keep <ссылка>`: изменённое git бережёт;\n"
                "  · нужно чистое дерево — своё: `git worktree add <путь> <ссылка>`, в нём сброс свободен."
            )
        почему = ПОМОЩНИК and глагол == "git clean" and _почему_нельзя_удалить(место, каталог, после_cd)
        if почему:
            return _отказ_удаления_помощника(почему)
    return None


def удаление_вне_места(cmd: str, место: str | None = "", рассказ: bool = False) -> str | None:
    """Отказ первой цели, которую стирать не в своём месте нельзя.

    Сброс git'ом в общем дереве закрыт всем; остальное удаление судится только у помощника:
    оркестратор удаляет под прежними дверями. В `рассказе` из сбросов судится лишь `git clean`.
    """
    # Разбор на звенья дорог на длинных командах; слово в теле heredoc его не требует.
    if not ПОМОЩНИК and not (_СБРОС_ВОЗМОЖЕН.search(cmd) and _СБРОС_ВОЗМОЖЕН.search(heredoc_вырезан(cmd))):
        return None
    for _, argv, env, каталог, после_cd, _ in _звенья_на_местах(cmd, место):
        сброс = _git_сброс(argv, env, каталог)
        судим = сброс and (сброс[0] == "git clean" or not рассказ)
        отказ = судим and _отказ_сброса(сброс, каталог, после_cd)
        if отказ:
            return отказ
        for цель in _цели_удаления(argv) if ПОМОЩНИК else ():
            почему = _почему_нельзя_удалить(цель, каталог, после_cd)
            if почему:
                return _отказ_удаления_помощника(почему)
    подстановки: list[tuple[int, int]] = []
    код = _без_комментариев(heredoc_вырезан(cmd)) if re.search(r"`|\$\(", cmd) else ""
    if _СБРОС_ВОЗМОЖЕН.search(код):
        кавычки_погашены(код, подстановки)
    for начало, конец in подстановки:
        отказ = удаление_вне_места(код[начало:конец], _место_после(код[:начало], место, подстановка=True), рассказ)
        if отказ:
            return отказ
    return None


def _отказ_удаления_помощника(почему: str) -> str:
    return (
        f"Помощнику удалять это нельзя (И-1): {почему}.\n"
        "Помощник удаляет сам только внутри /tmp, $TMPDIR и своего git-дерева — по пути,\n"
        "видному в самой команде (без $(…), `…`, xargs и переменных без значения), и не в\n"
        "данных, копиях, секретах и .git. Вопрос оболочки фоновому помощнику нажать\n"
        "некому, поэтому это отказ, а не вопрос.\n"
        "Что делать: цель в своём месте — напиши её полным путём. Иначе не удаляй: назови\n"
        "путь и причину в отчёте управляющему или оркестратору — удаляет он, а данные,\n"
        "копии и секреты — только владелец кнопкой."
    )
