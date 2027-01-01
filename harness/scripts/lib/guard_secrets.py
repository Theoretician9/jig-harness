"""Часть scripts/hooks/guard_bash.py: значения секретов в вывод не печатаются: переменные, окружение контейнера, кириллические имена.

Отдельно не импортируется: точка входа исполняет её в своём пространстве имён по кортежу PARTS.
"""

# Имя переменной кириллицей: bash берёт в идентификаторы только латиницу,
# цифры и подчёркивание. Команда не падает молча — она печатает В ОШИБКУ САМО
# ЗНАЧЕНИЕ («ПУТЬ=/секрет: command not found»), и 12.08.2026 так утёк токен
# бота. За смену 25.08.2026 агент наступил трижды подряд (замер сценария,
# копирование скриптов, замер холодного старта) — правило в памяти есть, но
# решение, которое требует помнить, решением не является.
# Ловим и `for ИМЯ in`: то же самое, только через цикл.
#
# Ищем ТОЛЬКО в том, что исполнит сам bash: тела heredoc вырезаются
# (`heredoc_вырезан`). Внутри них чужой язык — в этом проекте python с русскими
# именами, где кириллица законна: первая редакция правила отменила правку
# журнала на строке `строка = (...)`. Ложный запрет хуже пропуска: от него
# избавляются обходом всей защиты.
# `=` без пробела — признак присваивания оболочки: python по PEP 8 пишет с
# пробелами, а `[ "$A" == "да" ]` отсекается требованием одиночного знака.
# Кириллица ГДЕ УГОДНО в имени, а не только первой буквой: 09.09.2026 имя
# `DSN_СТЕНД` прошло мимо прежней редакции (она требовала кириллицу в начале),
# bash имя не взял и напечатал в ошибку САМО ЗНАЧЕНИЕ — строку подключения с
# паролем. Опережающая проверка требует хотя бы одну русскую букву в имени.
_КИР_ИМЯ = (r"((?=[A-Za-zА-Яа-яЁё0-9_]*[А-Яа-яЁё])"
            r"[A-Za-zА-Яа-яЁё_][A-Za-zА-Яа-яЁё0-9_]*)")

КИРИЛЛИЦА_В_ИМЕНИ = re.compile(
    _CMD_POS + r"(?:for\s+)?" + _КИР_ИМЯ + r"(?:=(?!=)|\s+in\s)",
    re.MULTILINE,
)

# Второй путь к тому же нарушению: объявляющие команды получают имя АРГУМЕНТОМ,
# без знака «=», и правило присваивания его не видит. 10.09.2026 так прошли
# `read -r файл …` и `local -a слова` — bash ответил «not a valid identifier» на
# каждой строке, цикл не выполнился ни разу, а мутационная проба отчиталась
# зелёной, не проверив ни одного механизма. Латинские имена в списке
# пропускаются: ловится первое кириллическое, где бы в перечне оно ни стояло.
#
# Знак «=» в хвосте — третий путь: `local шаг="x"` не ловило НИ ОДНО из двух
# правил (присваивание требует позиции команды, а после `local` её нет;
# объявление требовало пробела после имени). Ровно так кириллическое имя
# прошло в USTANOVIT.sh 13.09.2026 — четвёртый случай за проект.
#
# Значение в перечне не переходит разделитель команд: `export LC_ALL=C; f 0` —
# это две команды, и слово после «;» — вызов, а не объявленное имя. Присвоение
# в новой команде судит КИРИЛЛИЦА_В_ИМЕНИ по позиции команды. Флаг с f или F
# (`declare -F`, `export -f`) называет ФУНКЦИИ, а кириллические функции bash берёт.
КИРИЛЛИЦА_В_ОБЪЯВЛЕНИИ = LazyPattern(
    ("local", "declare", "typeset", "export", "read"),
    _CMD_POS + _PRE + r"(?:local|declare|typeset|export|readonly|read)\s+"
    r"(?:-(?![A-Za-z]*[fF])[A-Za-z]+\s+)*(?:[A-Za-z_][A-Za-z0-9_]*(?:=[^\s;&|]*)?\s+)*" + _КИР_ИМЯ
    + r"(?:=(?!=)|\s|;|$)",
    re.MULTILINE,
)


def имя_кириллицей(текст: str):
    """Первое кириллическое имя переменной — присвоенное или объявленное.

    Один экземпляр правила на оба пути (команда в оболочке и файл из
    редактора): два списка форм разъезжаются молча, и разошедшаяся половина
    молчит ровно тогда, когда нужна.
    """
    for правило in (КИРИЛЛИЦА_В_ИМЕНИ, КИРИЛЛИЦА_В_ОБЪЯВЛЕНИИ):
        найдено = правило.search(текст)
        if найдено:
            return найдено
    return None


# Формы, в которых секрет попадает в командную строку. Первая редакция знала
# две (DSN и KEY=значение) и пропускала главную — токен бота в ПУТИ URL
# (api.telegram.org/bot<токен>/sendMessage), а также Bearer, -p/--password и
# «-u user:pass» (ревью 10.09.2026: токен уехал бы в журнал отмен целиком).
ТАЙНОЕ = re.compile(
    r"(://[^:@\s/]+:)[^@\s]+(@)"                       # DSN: user:pass@host
    r"|((?:PASS|PASSWORD|PASSWD|TOKEN|SECRET|APIKEY|API_KEY|KEY)\s*[=:]\s*)\S+"
    r"|(/bot)[0-9]+:[A-Za-z0-9_-]+"                     # Telegram Bot API в пути
    r"|((?:Bearer|Basic)\s+)[A-Za-z0-9._~+/=-]{8,}"      # заголовок авторизации
    r"|(\s-p)[^\s-]\S*"                                 # mysql -pСЕКРЕТ
    r"|(\s--password[= ])\S+"
    r"|(\s-u\s+[^\s:]+:)\S+",                          # curl -u user:pass
    re.IGNORECASE)


def без_тайн(текст: str) -> str:
    """Пароль из DSN и значение PASS=/TOKEN= — под звёздочки.

    Журнал отмен живёт вне репозитория, но его читает девятый гейт
    (`check-secret-in-logs.py`), и он прав: пароль боевой базы уже уезжал в
    логи 257 раз через рецепты make. Пишем то, что нужно для счёта и разбора,
    а не всю командную строку.
    """
    def замена(m: "re.Match") -> str:
        if m.group(1):                       # DSN: сохраняем «user:» и «@»
            return m.group(1) + "***" + m.group(2)
        # Остальные формы: оставляем распознанный префикс, значение — под звёзды.
        for g in (3, 4, 5, 6, 7, 8):
            if m.group(g):
                return m.group(g) + "***"
        return "***"

    return ТАЙНОЕ.sub(замена, текст)


def _в_след(cmd: str, знаков: int | None = None, показать: str | None = None) -> str:
    """Команда для журнала либо запись о ней (`показать`). Имя файла секрета бывает ключом доступа, поэтому
    ни команда с его путём, ни запись о такой команде в след не идёт."""
    try:
        секрет = _секрет_на_вид(cmd)
    except Exception:
        секрет = True
    return "<Bash: путь секрета>" if секрет else без_тайн((cmd if показать is None else показать)[:знаков])


def _программа(cmd: str) -> str:
    return _в_след((cmd.split() or [""])[0], 40)


# Команда, которую сторож разбирает прямо сейчас: ставится в check() и нужна
# только следу. Передавать её вторым параметром в deny значило бы тронуть все
# двадцать с лишним мест отказа ради одной строки журнала.
ПРОВЕРЯЕМАЯ = ""


# ── окружение контейнера и процесса: там лежат токены и пароли ─────────────────
# Вывод команды оседает в транскрипте, поэтому печать окружения целиком — утечка всех секретов
# разом. Одно несекретное имя, имена без значений и счёт строк свободны.
_ОКРУЖЕНИЕ_НА_ВИД = re.compile(r"\b(?:inspect|environ|printenv|env|export|declare|set|config|convert)\b")
_ФАЙЛ_ОКРУЖЕНИЯ = re.compile(r"/proc/[^/\s]+/(?:task/[^/\s]+/)?environ")
_ЧИТАЮТ_ФАЙЛ = frozenset({"cat", "tr", "strings", "xargs", "head", "tail", "sed", "awk", "grep", "egrep", "less",
                          "more", "od", "xxd", "hexdump", "base64", "cut", "sort", "cp", "dd", "tee", "tac", "rev", "nl", "paste", "fold",
                          "column", "uniq"})
_ОБЪЕКТЫ_БЕЗ_ОКРУЖЕНИЯ = frozenset({"network", "volume", "image", "plugin", "node", "context", "buildx", "manifest"})
# Значение печатается только у этих имён: чужое имя бывает секретом, как бы оно ни звалось.
_НЕСЕКРЕТНЫЕ_ИМЕНА = frozenset({
    "NODE_ENV", "APP_ENV", "ENV", "ENVIRONMENT", "DEBUG", "LOG_LEVEL", "LOG_DIR", "LANG", "LC_ALL", "TZ", "HOME", "PATH",
    "PWD", "USER", "SHELL", "TERM", "HOSTNAME", "HOST", "PORT", "TMPDIR", "CI", "VERSION", "GIT_SHA", "GIT_COMMIT",
    "PYTHONPATH", "PYTHONUNBUFFERED", "WORKERS", "HARNESS_HOME", "HARNESS_CONF", "HARNESS_INSTALL_CONF", "HARNESS_TASK",
    "HARNESS_RUN", "HARNESS_CALLER"})
# Звенья, которые передают вход дальше и сами никуда его не печатают.
_ПЕРЕДАЮТ_ДАЛЬШЕ = frozenset({"tr", "sort", "uniq", "head", "tail", "cat"})
_ВЫБОРКА_ИМЁН = re.compile(r"\^(?:\(([A-Z0-9_|]+)\)|([A-Z0-9_]+))=")
_ОДНИ_ИМЕНА = re.compile(r"\^\[[A-Za-z0-9_-]+\][+*]=")
_ПОЛЕ_ОПИСАНИЯ = re.compile(r'"[A-Za-z]+"(?::)?')
# Одно поле описания; весь .Config и перебор полей (`.[0][]`, `.Config[]`) несут окружение.
_ПУТЬ_JQ = re.compile(r"\.\[\d*\]\.(?:(?!(?:Container)?Config\b)[A-Z][A-Za-z]*|(?:Container)?Config\.(?!Env\b)[A-Z][A-Za-z]*)"
                      r"(?:\.[A-Za-z]+|\[\d*\])*")
# compose config подставляет в вывод значения из .env и env_file; эти ключи печатают только имена.
_COMPOSE_CONFIG_БЕЗ_ЗНАЧЕНИЙ = frozenset({"-q", "--quiet", "--services", "--images", "--volumes", "--networks", "--profiles",
                                          "--hash"})
_RUN_БЕЗ_ДОВОДА = re.compile(r"-[ditPqT]+|--(?:detach|interactive|tty|rm|init|privileged|read-only|publish-all|no-healthcheck"
                             r"|oom-kill-disable|quiet|no-deps|no-TTY|sig-proxy|service-ports|use-aliases|build|remove-orphans|quiet-pull)")
_ENV_С_ДОВОДОМ = frozenset({"-u", "--unset", "-C", "--chdir"})
_ПОТОК_МИМО_ВЫВОДА = re.compile(r"(?<![^\s;&|()])(?!1>)\d+>>?&?\s*[^\s;&|()<>\"'`]+")
_PROC_ПОДСТАНОВКОЙ = re.compile(r"/proc/(?:\$\([^()]*\)|`[^`]*`)/")


def _grep_без_значений(доводы: list[str], из_описания: bool) -> bool:
    флаги = "".join(а[1:] for а in доводы if re.fullmatch(r"-[A-Za-z]+", а))
    if set("cql") & set(флаги) or {"--count", "--quiet"} & set(доводы):
        return True
    # Контекст (-A3) и -v показали бы соседей; второй образец (-e, -f) судить нечем.
    слова = _не_флаги(доводы)
    if len(слова) != 1 or any(а not in слова and not re.fullmatch(r"-[EioFs]+", а) for а in доводы):
        return False
    if из_описания:
        # Строка окружения в описании — «"ИМЯ=значение"»: закрытое кавычками слово без «=» в ней не встретится.
        return bool(_ПОЛЕ_ОПИСАНИЯ.fullmatch(слова[0]))
    if "o" in флаги and _ОДНИ_ИМЕНА.fullmatch(слова[0]):
        return True
    выбор = _ВЫБОРКА_ИМЁН.fullmatch(слова[0])
    return bool(выбор) and "i" not in флаги and set((выбор[1] or выбор[2]).split("|")) <= _НЕСЕКРЕТНЫЕ_ИМЕНА


def _прячет_значения(argv: list[str], из_описания: bool = False) -> bool:
    """Звено трубы, после которого значения окружения не печатаются; `из_описания` — на входе вывод docker inspect."""
    имя, доводы = os.path.basename(argv[0]) if argv else "", argv[1:]
    if имя in ("wc", "md5sum", "sha256sum", "sha1sum"):
        return True
    if имя in ("grep", "egrep", "fgrep"):
        return _grep_без_значений(доводы, из_описания)
    if из_описания:
        return имя == "jq" and bool(_ПУТЬ_JQ.fullmatch(next(iter(_не_флаги(доводы)), "")))
    if имя == "cut":
        return " ".join(доводы).replace(" ", "") in ("-d=-f1", "-f1-d=")
    if имя == "sed":
        return доводы in (["s/=.*//"], ["s/=.*$//"], ["-E", "s/=.*//"])
    if имя == "awk":
        return " ".join(доводы).replace(" ", "") == "-F={print$1}"
    return False


def _труба_прячет(звенья: list[list[str]], из_описания: bool = False) -> bool:
    """Доходит ли вход до прячущего звена, не напечатанный по дороге (tee, неизвестная программа)."""
    for argv in звенья:
        if _прячет_значения(argv, из_описания):
            return True
        if not argv or os.path.basename(argv[0]) not in _ПЕРЕДАЮТ_ДАЛЬШЕ:
            return False
    return False


def _шаблон_печатает_окружение(шаблон: str) -> bool:
    """Назван ли в шаблоне Env, весь .Config или само описание (голая точка)."""
    имена = re.sub(r"index\s+\(split\s+\.\s+[\"']=[\"']\)\s+0", "", шаблон)     # печатает имя без значения
    if имена != шаблон:
        имена = имена.replace("range .Config.Env", "")
    return any(re.search(r"\.Env\b|(?<![\w)\]])\.(?:Config)?(?![\w.])", кусок) for кусок in re.findall(r"\{\{(.*?)\}\}", имена))


def _файл_окружения(argv: list[str], читает: list[str]) -> bool:
    """Читает ли звено /proc/<pid>/environ; образец grep с этим путём — текст, а не файл."""
    имя, доводы = os.path.basename(argv[0]), _не_флаги(argv[1:])
    if имя in ("grep", "egrep") and not {"-e", "-f"} & set(argv):
        доводы = доводы[1:]
    return имя in _ЧИТАЮТ_ФАЙЛ and any(_ФАЙЛ_ОКРУЖЕНИЯ.fullmatch(а) for а in [*доводы, *читает])


def _сам_прячет(argv: list[str]) -> bool:
    """`grep -c X /proc/1/environ`, `cut -d= -f1 /proc/1/environ`: прячет само читающее звено."""
    return _прячет_значения([а for а in argv if not _ФАЙЛ_ОКРУЖЕНИЯ.fullmatch(а)])


def _печать_описания(доводы: list[str]) -> tuple[bool, bool]:
    """docker inspect: (печатает окружение, печатает описание целиком)."""
    форматы = [а.partition("=")[2] for а in доводы if а.startswith(("--format=", "-f="))]
    форматы += [доводы[i + 1] for i, а in enumerate(доводы[:-1]) if а in ("-f", "--format")]
    виды = [а.partition("=")[2] for а in доводы if а.startswith("--type=")]
    виды += [доводы[i + 1] for i, а in enumerate(доводы[:-1]) if а == "--type"]
    # «/» и «:» в имени контейнера не бывает: это образ.
    if _ОБЪЕКТЫ_БЕЗ_ОКРУЖЕНИЯ.intersection(виды) or all("/" in и or ":" in и for и in _не_флаги(доводы)):
        return False, False
    if not форматы:
        return True, True
    return any(map(_шаблон_печатает_окружение, форматы)), False


def _печатает_окружение(argv: list[str]) -> bool:
    """Печатает ли команда (внутри контейнера) окружение целиком или значение имени не из списка."""
    имя, доводы = os.path.basename(argv[0]), argv[1:]
    if имя == "printenv":
        имена = _не_флаги(доводы)
        return not имена or not set(имена) <= _НЕСЕКРЕТНЫЕ_ИМЕНА
    if имя == "env":
        return all(map(_ПРИСВАИВАНИЕ.match, _флаги_пропущены(доводы, _ENV_С_ДОВОДОМ)))
    if имя == "set":
        return not доводы
    if имя in ("export", "declare", "typeset"):
        return not доводы or bool(re.fullmatch(r"-[px]+", доводы[0])) and len(доводы) == 1
    return False


def _окружение_без_обёртки(argv: list[str]) -> list[str]:
    """`env` обёртки сняли бы целиком и увидели пустоту: он сам и есть печать, если команды за ним нет."""
    while argv and os.path.basename(argv[0]) in _ОБЁРТКИ:
        дальше = _без_обёртки(os.path.basename(argv[0]), argv[1:], [])
        while дальше and _ПРИСВАИВАНИЕ.match(дальше[0]):
            дальше = дальше[1:]
        if not дальше:
            return argv
        argv = дальше
    return argv


def _труба_после(звенья: list[dict], номер: int) -> list[list[str]]:
    хвост = []
    for звено in звенья[номер + 1:]:
        if not _после_трубы(звено["переход"]):
            break
        хвост.append(звено["argv"])
    return хвост


def _команда_run(доводы: list[str]) -> list[str]:
    """Команда контейнера у `run`: за флагами и образом (службой); --entrypoint встаёт первым словом."""
    i, вход = 0, []
    while i < len(доводы) and доводы[i].startswith("-"):
        имя, равно, значение = доводы[i].partition("=")
        # Слитно «-eA=1» и «--имя=значение» следующего слова не берут.
        отдельно = not равно and not _RUN_БЕЗ_ДОВОДА.fullmatch(имя) and (имя.startswith("--") or len(имя) == 2)
        if имя == "--entrypoint":
            вход = " ".join([значение] if равно else доводы[i + 1:i + 2]).split()
        i += 2 if отдельно else 1
    return [*вход, *доводы[i + 1:]]


def _команда_контейнера(argv: list[str]) -> list[str]:
    """Что docker [compose] exec или run запустит в контейнере; пусто — не запускает."""
    разбор = _compose(argv)
    слова = разбор[1] if разбор else _опции(argv[1:], _DOCKER_С_ДОВОДОМ)[1]
    слова = слова[1:] if слова[:1] == ["container"] else слова
    if слова[:1] == ["run"]:
        return _команда_run(слова[1:])
    return _опции(слова[1:], _EXEC_С_ДОВОДОМ)[1][1:] if слова[:1] == ["exec"] else []


# Окружение самой оболочки: у сессии в нём токен канала и ключи.
_OWN_ENV_WORD = re.compile(r"\b(?:printenv|env|export|declare|typeset|set|ps)\b")
# Голый «env» разбор звеньев снял бы как обёртку; слово-двойник оставляет его командой. Ключи и присваивания
# без команды за ними — та же печать.
_OWN_ENV_LEAD = (r"(?:(?:\{|then|do|else|if|while|!|exec|command|builtin|nohup|time|timeout\s+\S+|sudo(?:\s+(?:-[CDTUghpru]\s+[^\s-]\S*|-(?![CDTUghpru]\s)[A-Za-z]+))*"
                 r"|(?:nice|ionice|setsid|stdbuf)(?:\s+-\S+(?:\s+\d+)?)*"
                 r"|[A-Za-z_]\w*=[^\s;&|()]*)\s+)*")
_BARE_ENV = re.compile(r"(?:^|(?<=[;&|(\n]))(\s*" + _OWN_ENV_LEAD + r")\\?(?:/usr)?(?:/bin/)?env"
                       r"(?:\s+(?:(?:-u|-C|--unset|--chdir)[\s=]*[^\s;&|()]+|-[0iv]+|--(?!unset|chdir)[\w-]+|-|[A-Za-z_]\w*=[^\s;&|()]*))*"
                       r"(?=\s*(?:$|[;&|)\n<>]))")
_PS_LONG_ALONE = frozenset({"--forest", "--headers", "--no-headers", "--deselect", "--cumulative", "--help", "--info", "--version"})
_PS_VALUE_LETTERS = frozenset("CGNOUgopqstuk")


def _ps_prints_environment(args: list[str]) -> bool:
    """Буква «e» в ключах ps без дефиса печатает окружение каждого процесса; «-e» — все процессы, не оно."""
    skip = False
    for word in args:
        if skip:
            skip = False
        elif word.startswith("--"):
            skip = "=" not in word and word not in _PS_LONG_ALONE
        elif word.startswith("-"):
            skip = word[-1] in _PS_VALUE_LETTERS
        elif word.isalpha():
            letters = re.split("[oOkptqU]", word, maxsplit=1)
            if "e" in letters[0]:
                return True
            skip = len(letters) == 2 and not letters[1]
    return False


def _own_environment(cmd: str) -> str | None:
    """Какой командой оболочка напечатает своё окружение или окружение соседних процессов."""
    if not _OWN_ENV_WORD.search(cmd):
        return None
    text = re.sub(r"&>>?", " >", re.sub(r"`([^`]*)`", r"$(\1)", heredoc_вырезан(cmd)))
    links = _звенья(_BARE_ENV.sub(r"\1printenv ", _ПОТОК_МИМО_ВЫВОДА.sub(" ", text)))
    depth = 0
    for number, link in enumerate(links):
        depth += {"(": 1, ")": -1}.get(link["переход"], 0)
        depth = max(depth, 0)
        # «env)» без открытой скобки — образец case, а не команда.
        pattern = depth == 0 and links[number + 1:] and links[number + 1]["переход"] == ")"
        argv = link["argv"]
        if not argv or pattern or link["доводы_прежней"] or set(link["пишет"]) == {"/dev/null"}:
            continue
        shown = _ps_prints_environment(argv[1:]) if os.path.basename(argv[0]) == "ps" else _печатает_окружение(argv)
        if shown and not _труба_прячет(_труба_после(links, number)):
            return "ps … e" if os.path.basename(argv[0]) == "ps" else os.path.basename(argv[0])
    return None


def окружение_в_вывод(cmd: str) -> str | None:
    """Какой командой окружение контейнера, процесса или самой оболочки уйдёт в вывод; None — не уйдёт."""
    контейнер = _ОКРУЖЕНИЕ_НА_ВИД.search(cmd) and ("docker" in cmd or "/proc/" in cmd or "podman" in cmd)
    if not контейнер and not _OWN_ENV_WORD.search(cmd):
        return None
    if '"' in cmd and ("$(" in cmd or "`" in cmd):
        # Подстановку в двойных кавычках звенья видят словом, а оболочка её исполнит.
        код, внутри = _без_комментариев(heredoc_вырезан(cmd)), []
        кавычки_погашены(код, внутри)
        for начало, конец in внутри:
            if (что := окружение_в_вывод(код[начало:конец])):
                return что
    if (что := _own_environment(cmd)) or not контейнер:
        return что
    # Потоки кроме вывода убраны до разбора: иначе «2>/dev/null» не отличить от «>/dev/null». «&>» здесь —
    # вывод, а общий разбор рвёт его на фон и перенаправление: в sh команда за ним исполнится.
    вывод_одним_знаком = re.sub(r"&>>?", " >", _PROC_ПОДСТАНОВКОЙ.sub("/proc/1/", cmd))
    звенья = _звенья(_ПОТОК_МИМО_ВЫВОДА.sub(" ", вывод_одним_знаком))
    for номер, звено in enumerate(звенья):
        argv = звено["argv"]
        if not argv or set(звено["пишет"]) == {"/dev/null"}:
            continue
        имя, труба = os.path.basename(argv[0]), _труба_после(звенья, номер)
        if _файл_окружения(argv, звено["читает"]) and not _сам_прячет(argv) and not _труба_прячет(труба):
            return "/proc/…/environ"
        if имя in ("xargs", "parallel"):
            # Имена контейнеров xargs допишет в конец сам.
            argv = _окружение_без_обёртки([*_флаги_пропущены(argv[1:], _XARGS_СО_ЗНАЧЕНИЕМ | {"-j"}), "со-входа"])
            имя = os.path.basename(argv[0])
        if имя not in ("docker", "podman", "docker-compose"):
            continue
        argv = ["docker", *argv[1:]] if имя == "podman" else argv
        слова = _опции(argv[1:], _DOCKER_С_ДОВОДОМ)[1]
        состав = слова[1:] if слова[:1] == ["stack"] else (_compose(argv) or ({}, []))[1]
        ключи = {с.partition("=")[0] for с in состав}
        if состав[:1] in (["config"], ["convert"]) and (
                "--environment" in ключи or not _COMPOSE_CONFIG_БЕЗ_ЗНАЧЕНИЙ & ключи) \
                and not _труба_прячет(труба, из_описания=True):      # строки «ИМЯ: значение», cut по «=» их не режет
            return "docker compose config"
        слова = слова[1:] if слова[:1] == ["container"] else слова
        if слова[:1] == ["inspect"]:
            печатает, целиком = _печать_описания(слова[1:])
            if печатает and not _труба_прячет(труба, целиком):
                return "docker inspect"
            continue
        for часть, читает, своя_труба in _части_контейнера(_команда_контейнера(argv)):
            if (часть and (_печатает_окружение(часть) or _файл_окружения(часть, читает))
                    and not _сам_прячет(часть) and not _труба_прячет([*своя_труба, *труба])):
                return "docker … " + os.path.basename(часть[0])
    return None


def _части_контейнера(argv: list[str]) -> list[tuple[list[str], list[str], list[list[str]]]]:
    """Команды, которые пойдут в контейнере: (argv, читает, труба за ним); `sh -c "sh -c env"` — до дна."""
    argv = _окружение_без_обёртки(argv)
    if not argv or os.path.basename(argv[0]) not in {*_ОБОЛОЧКИ_СО_ВХОДОМ, "su"}:
        return [(argv, [], [])]
    код = next((argv[i + 1] for i, а in enumerate(argv[:-1]) if re.fullmatch(r"-[a-z]*c", а)), "")
    return [(часть, [*читает, *своё], [*своя, *труба]) for звено, своё, труба in _звенья_с_env(код)
            for часть, читает, своя in _части_контейнера(звено)]


def _звенья_с_env(код: str) -> list[tuple[list[str], list[str], list[list[str]]]]:
    """Звенья текста оболочки, где голый `env` остаётся командой: (argv, читает, труба за ним)."""
    # «env» без команды _звенья снимает как обёртку; слово-двойник сохраняет его на месте.
    звенья = _звенья(re.sub(r"(?:(?<=^)|(?<=[;&|(\n]))(\s*(?:(?:exec|command)\s+)*)(?:/usr)?(?:/bin/)?env"
                            r"(?=\s*(?:$|[;&|)\n]|\d*[<>]))", r"\1printenv", код))
    return [(з["argv"], з["читает"], _труба_после(звенья, i)) for i, з in enumerate(звенья)]


# ── печать значения секрета в вывод ──────────────────────────────────────────
# Улика 12.09.2026: проверяя, доходит ли долгий токен до оболочек, агент
# написал `echo "${CLAUDE_CODE_OAUTH_TOKEN:+есть}${CLAUDE_CODE_OAUTH_TOKEN:-НЕТ}"`.
# Вторая подстановка печатает ЗНАЧЕНИЕ, когда переменная непуста, — токен на
# год ушёл в вывод и осел в двух транскриптах (шесть вхождений). Затирать
# пришлось задним числом; сам секрет при этом лежал в файле 0600, то есть
# правило «секреты вне репо» соблюдалось, а дыра была в ПЕЧАТИ.
#
# Правило одно на все формы: подстановка секретной переменной запрещена, кроме
# тех форм, которые значения напечатать не могут, — длина `${#VAR}` и признак
# `${VAR:+…}`. Частные случаи «echo», «printf», «env» не перечисляются: значение
# утекает любым выводом, а перечисление команд — это список дыр, а не правило.
СЕКРЕТНОЕ_ИМЯ = re.compile(r"TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|CREDENTIAL")
# Имена, где то же слово означает ПУТЬ, ЧИСЛО или ИМЯ, а не сам секрет:
# TG_TOKEN_FILE — путь к файлу, CTX_WINDOW_TOKENS — размер окна, SECRETS_DIR —
# каталог. Прогон правила по всему репозиторию до включения дал 59 совпадений в
# 18 файлах, и почти все были из этих трёх видов: краснеющий без причины сторож
# отключают, поэтому граница проведена до включения, а не после жалоб.
НЕ_СЕКРЕТ = re.compile(r"(?:_(?:FILE|DIR|PATH|REPORT|LOG|URL|NAME|ID|VAR|GLOB)$)|TOKENS")
_ПОДСТАНОВКА = re.compile(r"\$\{([^}]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")
_ИМЯ_И_ФОРМА = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)(.*)", re.DOTALL)


def secret_read_refusal(cmd: str) -> str | None:
    """Чтение файла секрета. Тела heredoc судятся отдельно: интерпретатору со stdin они — код, остальным — текст."""
    conf = read_conf()
    return secret_read.bash_denial(
        heredoc_вырезан(cmd), [тело for _, тело in _heredoc_разобран(cmd)[1]],
        conf.get("SECRETS_DIR", ""), os.getcwd(), conf.get("PROJECT_DIR", ""),
        lambda: str(конф.katalog_paketa()), own_secret_dirs)


def печать_секрета(cmd: str) -> str | None:
    """Имя секретной переменной, чьё ЗНАЧЕНИЕ команда способна напечатать."""
    for найдено in _ПОДСТАНОВКА.finditer(cmd):
        тело, простое = найдено.group(1), найдено.group(2)
        if простое is not None:
            имя, форма = простое, ""
        else:
            if тело.startswith("#"):
                continue                      # ${#VAR} — длина, не значение
            разбор = _ИМЯ_И_ФОРМА.match(тело)
            if not разбор:
                continue
            имя, форма = разбор.group(1), разбор.group(2)
            if форма.startswith(("+", ":+")):
                continue                      # ${VAR:+есть} — признак, не значение
        if СЕКРЕТНОЕ_ИМЯ.search(имя) and not НЕ_СЕКРЕТ.search(имя):
            return имя
    return None
