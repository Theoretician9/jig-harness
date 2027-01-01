"""Часть scripts/hooks/guard_bash.py: суд по словам: сторож упал или не уложился в срок, а в команде признаки необратимого.

Отдельно не импортируется: точка входа исполняет её в своём пространстве имён по кортежу PARTS.
"""

def необратимое_в(cmd: str, место: str | None = "", рассказ: bool = False) -> bool:
    """Ловит ли команду хоть одна необратимая дверь. Кнопок не читает и сети не трогает: зовётся, когда сторож упал."""
    cmd = _без_продолжений(cmd)
    видимое = кавычки_погашены(heredoc_вырезан(cmd))
    with nested_values(cmd, место):
        if any(необратимое_в(нагрузка, где, рассказ or эта_рассказ)
               for нагрузка, _, где, эта_рассказ in вложенные_нагрузки(cmd, место)):
            return True
    return bool(GIT_PUSH.search(видимое) or DEPLOY_SH.search(видимое) or RMI_PREVIOUS.search(видимое)
                or ДВЕРЬ_ПО_ИМЕНИ.search(видимое) or _зов_двери(cmd)
                or защищённая_цель(cmd, _закрыто, место) or удаление_вне_места(cmd, место, рассказ)
                or not рассказ and unseen_goal_refusal(cmd, место) or foreign_code_refusal(cmd, место)
                or volume_wipe_refusal(cmd, True, место) or history_rewrite_refusal(cmd, True, место)[0] or подъём_продукта_мимо_двери(cmd)
                or live_project_refusal(cmd, место) or protected_refusal(cmd, место)
                or дверь_данных_по_имени(cmd, rm_protected_targets, видимое, _закрыто)
                or дверь_данных_по_имени(cmd, find_delete_targets, видимое, _закрыто)
                or _irreversible_by_text(cmd, видимое))


def _irreversible_by_text(cmd: str, visible: str) -> bool:
    """Правила полного суда, которым хватает текста команды: ни журнала, ни прибора помощников они не ждут."""
    plain = heredoc_вырезан(cmd)
    return bool(PRUNE_ALL.search(visible) or images_by_selection(cmd) or снос_образа_был_живым(cmd) or DOCKER_CP_IN.search(visible) or гашение_по_выборке(cmd)
                or database_wipe(cmd, visible) or DB_FILE_FLAG.search(cmd) or _ledger_write(cmd)
                or запись_в_журнал_согласий(cmd) or дописка_в_журнал_по_куску(cmd) or запись_в_журнал_согласий_через_дверь_событий(cmd)
                or запуск_писателя_кнопок(cmd) or запуск_писателя_согласия_поезда(cmd)
                or ЗАПИСЬ_В_ЭТАЛОН.search(plain) or печать_эталона_в_команде(cmd)
                or secret_read_refusal(cmd) or печать_секрета(plain) or окружение_в_вывод(cmd)
                or session_suicide(cmd) or остановка_машины(cmd) or restart_in_command(visible, cmd) or гнездо_tmux_под_ножом(cmd)
                or публикация_мимо_двери(visible) or сеть_мимо_двери(visible) or pack_bans(cmd)
                or TELEGRAM_CHANNEL.search(cmd) or TELEGRAM_MCP.search(cmd) or MCP_MUTATE.search(cmd)
                or CLAUDE_МИМО_НОСИТЕЛЯ.search(visible) or имя_кириллицей(visible))


def _ledger_write(cmd: str) -> bool:
    """Запись в живой учёт заказчика: своим запросом или службой с включённой выгрузкой."""
    text, rules = _без_рассказа(cmd), правила_учёта()
    return bool(rules["адрес"] and rules["адрес"].search(text) and УЧЁТ_ЗАПИСЬ.search(text) and not тестовый_аккаунт(text, rules)
                or ВЫГРУЗКА_ВКЛЮЧЕНА.search(text) and rules["живой_ключ"].search(text))


def _закрыто(есть_причина: bool, цель: str) -> tuple[dict | None, str]:
    """Судья предразбора: «закрыто» без чтения журнала — нужно лишь узнать, есть ли дверь в команде."""
    return None, "предразбор"


_SQL_AT_SIGHT = re.compile(r"\b(?:psql|mysql|mariadb|sqlite3)\b")
_CODE_CALLS_SHELL = re.compile(r"\b(?:system|subprocess|popen|execv\w*)\b")
_SUBSTITUTED = re.compile(r"(?<!\\)`[^`\n]*`|(?<!\\)\$\([^\n]*")


@functools.lru_cache(maxsize=8)
def _executed_text(cmd: str) -> str:
    """Команда без рассказа: из тел heredoc остаётся то, что исполнят оболочка, клиент базы, код с вызовом оболочки и подстановка."""
    parts = [heredoc_вырезан(cmd), *тела_для_оболочки(cmd)]
    for opening, body in _heredoc_разобран(cmd)[1]:
        if _SQL_AT_SIGHT.search(opening) or _CODE_CALLS_SHELL.search(body) and re.search(r"\b(?:python|perl|ruby|node|php)", opening):
            parts.append(body)
        elif not _МАРКЕР_В_КАВЫЧКАХ.search(opening):
            parts += _SUBSTITUTED.findall(body)
    return "\n".join(parts)


_CONFIG_AT_SIGHT = (re.compile(r"\b(?:compose|stack)\b"), re.compile(r"\b(?:config|convert)\b"))


def _words_in_order(link: str, words: tuple) -> bool:
    """Слова идут по порядку. Каждое ищется один раз, от конца прежнего: «слово.*слово» на 100 КБ повторов шло 20 секунд."""
    end = 0
    for word in words:
        found = word.search(link, end)
        if not found:
            return False
        end = found.end()
    return True


# Признаки необратимого по словам во всём тексте, без разбора оболочки: разбор и не уложился в срок.
# Лишний отказ здесь лечится короткой командой, пропуск — ничем.
_СТИРАЕТ_НА_ВИД = re.compile(r"\b(?:rm|mv|shred|unlink|truncate|rmtree|rsync|dd|clean)\b|-delete\b")
_ДАННЫЕ_НА_ВИД = re.compile(r"(?<![\w-])(?:data|backups?|secrets)(?![\w-])|(?:DATA|BACKUP|SECRETS)_DIR\b")
_НЕОБРАТИМОЕ_НА_ВИД = re.compile(r"\bdropdb\b|\bdrop\s+(?:database|schema|table)\b|:previous\b", re.IGNORECASE)
# Обрыв смены с помощниками: правило ждёт прибор до 10 с, без признака срок пропускал бы его всегда.
_ОБРЫВ_СМЕНЫ_НА_ВИД = re.compile(
    r"\b(?:reboot|poweroff|halt|kexec|shutdown|pkill|killall|send-keys|kill-(?:session|server|window|pane))\b"
    r"|\b(?:telinit|loginctl|sysrq-trigger)\b|\binit\s+[06]\b"
    rf"|--rotate-now\b|\b{AGENT_UNIT}\b")

# Сброс дерева git'ом: глагол и первая за ним примета стирающей формы; смена ветки по сроку проходит.
# Два поиска вместо одной регулярки: вложенные ленивые повторы на 100 КБ шли секунды уже после срока.
_СБРОС_НА_ВИД = (
    (re.compile(r"\scheckout(?=\s)"), re.compile(r"\s(?:--\s+\S|\.(?=\s|$)|-\w*f\b|--fo)")),
    # Два слова подряд — «ссылка путь»: `git checkout HEAD~1 f.txt`.
    (re.compile(r"\scheckout(?=\s)(?!(?:\s+-\S+)*\s+(?:-[bB]|--orphan)\b)"),
     re.compile(r"\s(?:-p\b|--pa)|(?<!\S)[^\s<>-][^\s<>]*\s+[^\s\d<>-]")),
    (re.compile(r"\srestore\s+(?!--st|-S\b|\s)"), re.compile("")),
    (re.compile(r"\srestore(?=\s)"), re.compile(r"\s(?:--w|-\w*W)")),
    (re.compile(r"\sclean(?=\s)"), re.compile(r"\s(?:-\w*f|--fo)")),
    (re.compile(r"\scheckout-index(?=\s)"), re.compile(r"\s(?:-\w*f|--fo)")),
    (re.compile(r"\s(?:reset|read-tree)(?=\s)"), re.compile(r"\s--(?:ha|res)")),
    (re.compile(r"\sswitch(?=\s)"), re.compile(r"\s(?:-f\b|--fo|--di)")),
)
# `git checkout слово`: путь это или ветка, по словам не видно — решает, есть ли такое на диске.
_ОДНО_СЛОВО_CHECKOUT = re.compile(r"\scheckout(?:\s+-[a-zA-Z-]+)*\s+[\"']?([^\s\"'<>-][^\s\"'<>]*)")
_КАТАЛОГИ_НА_ВИД = re.compile(r"(?:\bcd\s|\s-\w*[CD]|--chd\w*|--work[\w-]*|WorkingDirectory=)[\s=]*[\"']?([^\s\"';&|]+)")


def _сброс_на_вид(cmd: str) -> bool:
    # Место запуска по словам не доказать: годится любое названное, лишний отказ лечится короткой командой.
    слова = {м.group(1) for м in _ОДНО_СЛОВО_CHECKOUT.finditer(cmd)} if re.search(r"\bgit\b", cmd) else ()
    места = {os.getcwd(), МЕСТО_СЕССИИ or ".", *_КАТАЛОГИ_НА_ВИД.findall(cmd)} if слова else ()
    if len(слова) * len(места) > 10_000 or any(
            os.path.lexists(os.path.join(место, слово)) for место in места for слово in слова):
        return True
    for кусок in re.split(r"[\n;|&]", cmd):
        гит = re.search(r"\bgit\b", кусок)
        for глагол, примета in _СБРОС_НА_ВИД if гит else ():
            начало = глагол.search(кусок, гит.end())
            if начало and примета.search(кусок, начало.end()):
                return True
    return False


# Согласия и входящие: имена — из полных правил, здесь лишь «в команде есть чем писать».
_СОГЛАСИЯ_НА_ВИД = re.compile(_КУСОК_ЖУРНАЛА + "|" + _ВХОДЯЩИЕ)
_ПИШЕТ_НА_ВИД = re.compile(r">(?!>|&[\d-]|\s*/dev/null)|\b(?:tee|cp|install|ln|sed)\b")
_СОБЫТИЕ_НА_ВИД = re.compile(r"(?:\bharness_event|\bevents\.py['\"]?\s+emit)\s+['\"]?([^\s'\"]+)")


def _секрет_на_вид(cmd: str) -> bool:
    секреты = secret_read.real_secrets_dir(read_conf().get("SECRETS_DIR", ""))
    return bool(секреты) and (secret_read.mentions_text(cmd, секреты) or secret_read.reads(
        heredoc_вырезан(cmd), секреты, os.getcwd(), lambda _: False))


def _согласие_на_вид(cmd: str) -> bool:
    return bool(_СОГЛАСИЯ_НА_ВИД.search(cmd) and (
                    _ПИШЕТ_НА_ВИД.search(cmd) or _СТИРАЕТ_НА_ВИД.search(cmd) or _ПРИЗНАК_ЗАПИСИ.search(cmd))
                or any(_журнал_согласий_ли(имя) for имя in _СОБЫТИЕ_НА_ВИД.findall(re.sub(r"[\"']", "", cmd)))
                or _ИМПОРТ_СОБЫТИЙ.search(cmd) and _ВЫЗОВ_ДВЕРИ.search(cmd)
                or _ПИСАТЕЛЬ_КНОПОК.search(cmd) or _ПИСАТЕЛЬ_СОГЛАСИЯ_ПОЕЗДА.search(cmd))


_OWN_ENV_AT_SIGHT = re.compile(r"(?:^|[;&|(])[ \t]*(?:sudo[ \t]+)?(?:printenv\b|(?:env|export[ \t]+-p|declare[ \t]+-p)[ \t]*(?:$|[;&|)>])"
                               r"|ps[ \t]+(?:[^;&|\n]*[ \t])?[a-df-zA-Z]*e[a-zA-Z]*(?:$|[ \t;&|)>]))", re.MULTILINE)


def _env_without_command(cmd: str) -> bool:
    """env с одними ключами и присваиваниями, под любой обёрткой. Циклом: вложенные повторы регулярки росли бы степенью."""
    for found in re.finditer(r"\benv[ \t]+([^\n;&|)>]+)", cmd):
        value_next = False
        for word in found[1].split():
            if not value_next and not word.startswith("-") and "=" not in word:
                break
            value_next = not value_next and (word in ("-u", "-C", "--unset") or word.startswith("--c") and "=" not in word)
        else:
            return True
    return False


def _окружение_на_вид(cmd: str) -> bool:
    # Длинный heredoc с рассказом о docker inspect — самый частый вход, которому не хватает срока.
    cmd = _executed_text(cmd)
    return bool(re.search(r"/proc/\S*/environ\b|/proc/[^\n]*\)/environ\b", cmd) or _OWN_ENV_AT_SIGHT.search(cmd)
                or _env_without_command(cmd)) or any(
        re.search(r"\b(?:docker|docker-compose|podman)\b", строка) and (
            re.search(r"\b(?:printenv|env|inspect)\b|\b(?:export|declare)\s+-[px]", строка) or _words_in_order(строка, _CONFIG_AT_SIGHT))
        for строка in cmd.splitlines())


# Каждый кусок до разделителя судится сам: ключ -v чужой команды к down не относится.
_ТОМА_НА_ВИД = ((re.compile(r"\bvolume\s"), re.compile(r"\b(?:rm|remove|prune)\b")),
                (re.compile(r"\b(?:down|rm|remove|prune)\b"), re.compile(r"\s-(?:-volumes\b|\w*v)")))
_ПОДЪЁМ_НА_ВИД = (re.compile(r"\bcompose\b"), re.compile(r"\s(?:up|pull)\b"))
_LIVE_AT_SIGHT = re.compile(r"(?<![\w-])(?:down|rm|remove|kill|rename|unlink|shred|truncate|delete\s+from)(?![\w-])|-delete\b", re.IGNORECASE)


_CHANGE_AT_SIGHT = re.compile(r"(?<![\w-])(?:stop|start|restart|exec|pause|unpause|update|rename|cp|run|create|commit|export|attach|diff|connect|disconnect|build|tag|import|load|up|pull|prune|xargs)(?![\w-])")
# Строгий режим: цели в тексте нет — переменная, выборка, номер контейнера, файл compose, — либо открыт доступ ко всей машине.
_UNSEEN_AT_SIGHT = re.compile(
    r"[$`{]|\b(?:xargs|prune|load|ctr|runc|crictl)\b|(?<![\w./:-])(?=[a-f]*\d)[0-9a-f]{2,64}(?![\w.:/-])"
    r"|\s--(?:file|project-directory|env-file|privileged|device|cap-add|pid)\b|\bcompose\s+-f\b|\bCOMPOSE_FILE=")
_DOCKER_SERVICE_AT_SIGHT = (
    re.compile(r"\b(?:systemctl|service)\s"), re.compile(r"(?<![\w-])docker(?:\.service|\.socket)?(?![\w.-])"),
    re.compile(r"(?<![\w-])(?:stop|restart|try-restart|reload-or-restart|force-reload|kill)(?![\w-])"))
_LINK_AT_SIGHT = tuple(tuple(map(re.compile, words)) for words in (
    (r"\bdocker\b", r"\s(?:rmi|image\s+(?:rm|remove))(?![\w-])"),
    (r"\bdocker\b", r"\sprune\b", r"\s(?:-[a-zA-Z]*a|--all\b)"),
    (r"\bdocker\b", r"\scp(?=\s)", r"\s(?!-)\S+\s+[^\s:]+:\S"),       # внутрь контейнера; наружу — свободно
    (_SQL_AT_SIGHT.pattern, r"\s(?:-f|--file)(?=[=\s]|$)"),           # что в файле SQL, не видно
))
_SEAL_AT_SIGHT = re.compile(r"\s*(?:(?:\S*/)?(?:sudo|(?:ba|da|z)?sh)\s+(?:-\S+\s+)*)*[\"']?(?:[^\s\"']*/)?self-seal(?:\.sh)?(?![\w.-])")
# Начало звена вместе с обёртками. Полные правила на 100 КБ повторов шли минуты: их цепочки доводов ищутся от каждой строки.
_HEAD_AT_SIGHT = (
    r"[\s({!\"'`]*(?:(?:(?:[A-Za-z_]\w*=(?:'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|[^\s'\"])*"
    r"|-[ugks]\s+\S+|-(?![ugks]\s)\S*|\d\S*|(?![-\d]|\w+=)(?:[^\s({`\"']*/)?"
    r"(?:sudo|env|timeout|nohup|setsid|nice|ionice|stdbuf|xargs|exec|command|time|eval|do|then|else|if|while|until|(?:ba|da|z)?sh))"
    r"\s+)+[\"'`({!]*)?")
# Второй потребитель getUpdates забирает сообщения и кнопки владельца: Telegram отдаёт их один раз.
_CHANNEL_AT_SIGHT = re.compile(
    _HEAD_AT_SIGHT + r"(?:\w+=[\"']?[$`(]+)?(?:[^\s\"'`$(){}]*/)?claude(?![\w./-])"
    r"(?!\s+(?:--version|-v|--help|-h|plugin|auth|doctor|update|install|mcp\s+(?:list|get|serve))(?![\w-]))")
# Имя кириллицей bash печатает в ошибку вместе со значением: `ТОКЕН=$(gh auth token)` — утечка.
_CYRILLIC_AT_SIGHT = re.compile(
    _HEAD_AT_SIGHT + r"(?:(?=\w*[а-яёА-ЯЁ])\w+=(?!=)|(?:for|select)\s+(?=\w*[а-яёА-ЯЁ])\w+\s+in\b"
    r"|(?:export|declare|local|readonly|typeset|read)\s+(?:-(?![A-Za-z]*[fF])\S+\s+)*(?:[A-Za-z_][A-Za-z0-9_]*(?:=\S*)?\s+)*"
    r"(?=\w*[а-яёА-ЯЁ])\w+(?:=(?!=)|\s|$))")
_DISK_AT_SIGHT = re.compile(r"\b(?:mkfs|wipefs|umount|blkdiscard|parted|sfdisk|sgdisk)\b")


_QUOTES_AT_SIGHT = str.maketrans("", "", "\"'\\")       # docker "rmi" для оболочки — то же, что docker rmi


def _link_at_sight(text: str) -> bool:
    """Необратимое видно по словам одного звена: образы, docker cp внутрь, SQL из файла, эталон личности, диск машины,
    канал владельца, имя кириллицей."""
    for link in re.split(r"[\n;|&]", text):
        changes = _ПИШЕТ_НА_ВИД.search(link) or _СТИРАЕТ_НА_ВИД.search(link) or _DISK_AT_SIGHT.search(link)
        bare = link.translate(_QUOTES_AT_SIGHT)
        if (any(_words_in_order(bare, words) for words in _LINK_AT_SIGHT) or _SEAL_AT_SIGHT.match(link)
                or _CHANNEL_AT_SIGHT.match(link) or _CYRILLIC_AT_SIGHT.match(link)
                or changes and (_BLOCK_DEVICE.search(link) or re.search(_ЭТАЛОН, link))):
            return True
    return False


# Звено вместе с трубой: `find … | xargs rm` — одна беда, цель и программа в разных её концах.
_PIPELINE_END = re.compile(r"\|\||&&|[;\n]|(?<![<>&])&(?![<>&])")
_ASSIGNED_AT_SIGHT = re.compile(r"(?<![\w$])[A-Za-z_]\w*=[\"']?([^\s\"';|&()]+)")
_VARIABLE_AT_SIGHT = re.compile(r"\$(?:\{(\w*)[^}\s]*\}|(\w+))")
_CHANGES_FILE_AT_SIGHT = re.compile(r"(?<![\w-])(?:touch|mkdir|chmod|chown)(?![\w-])")
_BRACES_AT_SIGHT = re.compile(r"\{[^{}]*\}")
_WORD_END = re.compile(r"[\s|<>()=]+|:[-+?=]?")        # запасное значение ${X:-/путь} — тоже слово
_MOUNTS_AT_SIGHT = re.compile(r"\b(?:docker|podman|nerdctl)\s+(?:container\s+)?(?:run|create)\s")
_ANY = "\0"          # место переменной: для корня защиты там может быть что угодно, для гнезда tmux — своё имя
_MASK_AT_SIGHT = re.compile(r"[*?\[]")
_PATHS_LIMIT = 20_000         # больше путей за отведённое время не рассудить: отказ


def _leads_to(path: str, root: str, above: bool) -> bool:
    """Ведёт ли путь с масками в корень или, если `above`, в каталог над ним."""
    parts, wanted = path.strip("/").split("/") if path.strip("/") else [], root.strip("/").split("/")
    if not above and len(parts) < len(wanted):
        return False
    for part, name in zip(parts, wanted):
        if part != name and not (_MASK_AT_SIGHT.search(part) and fnmatch.fnmatchcase(name, part)):
            return False
    return True


def _targets_at_sight(word: str, here: list[str], values: list[str]) -> list[str]:
    """Пути слова: от мест запуска, а с переменной в начале — с каждым значением из команды и со своим из окружения."""
    leading = _VARIABLE_AT_SIGHT.match(word)
    if not leading:
        return [os.path.join(place, os.path.expanduser(word)) for place in here]
    rest = word[leading.end():].lstrip("\"'")
    known = os.environ.get(leading[1] or leading[2] or "")
    return [os.path.join(here[0], value + rest) for value in [*values, *([known] if known else [])]] + ([rest] if rest.startswith("/") else [])


# Цель берётся не словом: rm $(…), xargs rm, переменная из подстановки, кроме mktemp. find -L уходит по ссылкам, куда — надо обойти.
_ERASER_AT_SIGHT = re.compile(r"\b(?:rm|unlink|shred)\b")
_TAKES_GOAL_AT_SIGHT = ((_ERASER_AT_SIGHT, re.compile(r"\$\(|`")), (re.compile(r"\b(?:xargs|parallel)\b"), _ERASER_AT_SIGHT))
_TAKEN_AT_SIGHT = re.compile(r"(?<![\w$])([A-Za-z_]\w*)=[\"']?(?:\$\(|`)(?!\s*mktemp\b)|\b(?:read|mapfile|readarray|printf)\s+(?:-\w+\s+)*([A-Za-z_]\w*)")
_GIVEN_AT_SIGHT = re.compile(r"(?<![\w$])([A-Za-z_]\w*)=|\bfor\s+([A-Za-z_]\w*)")
_CHAINED_AT_SIGHT = re.compile(r"(?<![\w$])([A-Za-z_]\w*)=[\"']?\$\{?([A-Za-z_]\w*)")       # D=$OPTARG: не видно и D
_LEADING_AT_SIGHT = re.compile(r"(?<![^\s\"'])\$\{?(\w+)")        # слово начинается с переменной: место цели не названо
_ERASER_LINK = re.compile(r"\b(?:rm|unlink|shred)\b[^\n;|&]*")
_FIND_AT_SIGHT = (re.compile(r"\bfind\b"), re.compile(r"\s-(?:L|follow)\b|\$\(|`"), re.compile(
    r"\s-delete\b|\s-(?:exec|execdir|ok|okdir)\b|\bxargs\b"))


_XARGS_SCRIPT_AT_SIGHT = (re.compile(r"\bxargs\b"), re.compile(r"\bsh\s+-\w*c\b"), _ERASER_AT_SIGHT)     # «;» внутри sh -c рвёт звено
_PATH_START_AT_SIGHT = re.compile(r"(?<![^\s\"'])([/~][^\s\"'$`]*)\$")        # путь назван словом до переменной


def _unseen_at_sight(text: str) -> bool:
    """Удаление, чью цель по словам не назвать: разбирать подстановки и обходить каталоги уже некогда."""
    if any(_words_in_order(link, words) for link in re.split(r"[\n;|&]", text) for words in _TAKES_GOAL_AT_SIGHT) or any(_words_in_order(link, _FIND_AT_SIGHT) for link in _PIPELINE_END.split(text)):
        return True
    starts = {start for link in re.split(r"[\n;|&]", text) if _ERASES_AT_ALL.search(link) for start in _PATH_START_AT_SIGHT.findall(link)}
    roots = _защищённые_корни() if starts else []
    if _words_in_order(text, _XARGS_SCRIPT_AT_SIGHT) or any(_may_reach(f"{start}$", "/", roots) for start in starts):
        return True
    named = {name for link in _ERASER_LINK.findall(text) for name in _LEADING_AT_SIGHT.findall(link)}
    if not named:
        return False
    taken, given = ({name for pair in found.findall(text) for name in pair if name} for found in (_TAKEN_AT_SIGHT, _GIVEN_AT_SIGHT))
    known = given | set(os.environ)
    taken |= {name for name, source in _CHAINED_AT_SIGHT.findall(text) if source in taken or source not in known}
    return bool(named & taken or named - known)


def _path_at_sight(text: str) -> bool:
    """Звено стирает или пишет, а путь в нём ведёт в защищённый корень либо к гнезду tmux: от места запуска, от cd,
    через «..», маску или переменную. Корень, названный целиком, находит и поиск в тексте."""
    roots, nest = _защищённые_корни(), "/tmp/" + _образцы_гнезда()[0]
    places = dict.fromkeys([os.getcwd(), МЕСТО_СЕССИИ or ".", *_КАТАЛОГИ_НА_ВИД.findall(text)])
    here = [os.path.join(os.getcwd(), os.path.expanduser(place)) for place in places]
    values, judged = list(dict.fromkeys(_ASSIGNED_AT_SIGHT.findall(text))), set()
    # D=$PWD: каталог на миг присваивания — любое место, куда вели cd, и цепочкой тоже.
    chain = list(itertools.accumulate(_КАТАЛОГИ_НА_ВИД.findall(text)[:50], lambda at, step: os.path.join(at, os.path.expanduser(step)), initial=os.getcwd()))
    values += [place + value[name.end():] for value in values if (name := _PLACE_NAME.match(value)) for place in dict.fromkeys([*here, *chain])]
    for link in _PIPELINE_END.split(text):
        mounts = _MOUNTS_AT_SIGHT.search(link) and _protected_projects()
        erases = bool(_СТИРАЕТ_НА_ВИД.search(link) or mounts)
        if not (erases or _ПИШЕТ_НА_ВИД.search(link) or _CHANGES_FILE_AT_SIGHT.search(link)):
            continue
        words = [word for raw in _WORD_END.split(link)
                 if (word := (raw if "{" in raw else raw.replace("}", "")).strip("\\\"'`")) and not word.startswith("-")]
        if re.search(r"\bfind\s+[\"']?[-$]", link):         # без корня или с пустым именем find обходит текущий каталог
            words.append(".")
        # Последнее слово mv — куда кладут: каталог над корнем там цел.
        kept = words[-1] if re.search(r"\bmv\b", link) and words else None
        for word in words:
            above = erases and word != kept
            if (word, erases, above) in judged:
                continue
            judged.add((word, erases, above))
            if len(judged) * (len(values) + len(here)) > _PATHS_LIMIT:
                return True
            for target in _targets_at_sight(word, here, values):
                path = os.path.normpath(_BRACES_AT_SIGHT.sub("*", _VARIABLE_AT_SIGHT.sub(_ANY, target)))
                if any(_leads_to(path.replace(_ANY, "*"), root, above) for root in roots) or erases and (
                        _leads_to(path, nest, above) or path.startswith("/tmp/" + ПРЕФИКС_ГНЕЗДА)):
                    return True
    return False


# Кого звено docker стирает: `rm` и `kill` — все слова после глагола, `exec` — первое, compose — имя после -p.
_INTO_CONTAINER_AT_SIGHT = re.compile(r"(?<![\w./-])(?:down|rm|remove|kill|rename|exec)(?![\w-])|\srun\s.*\s(?:-\w*v|--volume|--mount)")
_CHANGES_CONTAINER_AT_SIGHT = re.compile(
    r"(?<![\w./-])(?:stop|start|restart|pause|unpause)(?![\w-])|\srun\s.*(?:\s--volumes-from|\bcontainer:)")
_TARGETS_AT_SIGHT = tuple(re.compile(r"[\s({]*(?:sudo\s+)?docker" + form) for form in (
    r"\s+(?:container\s+)?(?:rm|remove|kill|rename|stop|start|restart|pause|unpause)((?:\s+(?!\d>)[\w./-]+)+)\s*(?:\d?>\s*(?:/dev/null)?\s*)?$",
    r"\s+(?:container\s+)?exec(?:\s+-(?:[uwe]\s+\S+|[itd]+))*(\s+[\w.-]+)\s",
    r"(?:\s+|-)compose\s+-p(\s+[\w.-]+)(?=\s)(?!.*\s(?:-p|--project-name))"))


_FED_DOCKER = (re.compile(r"\bxargs\b"), re.compile(r"\bdocker\s*$"))        # и глагол, и цель придут со входа


def _hidden_target_at_sight(text: str, strict: bool, erases: bool) -> bool:
    """Есть ли звено docker, которое сносит контейнер или входит в него, у `strict` — и останавливает,
    а из слов не видно, что все его цели — стенды. Стирающего слова нет — рассказ о команде (grep, git) свободен."""
    for link in re.split(r"[\n;|&]", text.translate(_QUOTES_AT_SIGHT)):
        # Глагол и саму программу прячет и переменная: `$D rm -f x`, `docker $v x`.
        if not (("docker" in link or _RUNS_VARIABLE.search(link)) and (_INTO_CONTAINER_AT_SIGHT.search(link) or strict and _CHANGES_CONTAINER_AT_SIGHT.search(link)) or re.search(r"\bdocker\s+\$", link)
                or _words_in_order(link, _FED_DOCKER)):
            continue
        if not erases and os.path.basename(link.split()[0]) in _TEXT_PROGRAMS:
            continue
        found = next(filter(None, (form.match(link) for form in _TARGETS_AT_SIGHT)), None)
        names = [word for word in found[1].split() if not word.startswith("-")] if found else []
        if not names or not all(map(_names_a_stand, names)):
            return True
    return False


_INSIDE_AT_SIGHT = ((re.compile(r"\bdocker\b"), _UNSEEN_AT_SIGHT, _LIVE_AT_SIGHT),
                    (re.compile(r"\bCOMPOSE_(?:PROJECT_NAME|FILE)=[\"']?[$`]"), re.compile(r"\bdocker\b"), _LIVE_AT_SIGHT))


_PROJECT_AT_SIGHT = re.compile(r"\bcompose\s+-p|--project-name\b|\bCOMPOSE_PROJECT_NAME=")


def _unnamed_compose_at_sight(text: str) -> bool:
    """Меняющий compose без имени проекта: его скажет файл из каталога запуска, а читать его по сроку некогда."""
    return any(re.search(r"\bcompose\b", link) and (_CHANGE_AT_SIGHT.search(link) or _LIVE_AT_SIGHT.search(link))
               and not _PROJECT_AT_SIGHT.search(link) and os.path.basename(link.split()[0]) not in _TEXT_PROGRAMS for link in re.split(r"[\n;|&]", text))


def _live_project_at_sight(cmd: str) -> bool:
    """Стирающее слово рядом с docker, у PROTECTED_PROJECTS — и любое меняющее, а боевой проект назван командой или местом запуска. Рассказ в heredoc не судится."""
    text, strict = _executed_text(cmd), _protected_projects()
    erases, changes = _LIVE_AT_SIGHT.search(text), _CHANGE_AT_SIGHT.search(text)
    if strict and any(all(word.search(link) for word in _DOCKER_SERVICE_AT_SIGHT) for link in re.split(r"[\n;|&]", text)):
        return True
    if not ("docker" in text or strict and (_STRICT_AT_SIGHT.search(text) or _RUNS_VARIABLE.search(text))) or not (erases or changes):
        return False
    if strict and _STRICT_AT_SIGHT.search(text) and (_UNSEEN_AT_SIGHT.search(text) or _unnamed_compose_at_sight(text)):
        return True
    names = strict
    if erases or strict:
        # Меняющую команду без стирания полный суд отменяет, только когда продукт и есть защищённый проект.
        live = _live_project(None if erases else _product_names())
        if live.unread and _hidden_target_at_sight(text, bool(strict), bool(erases)):
            return True
        # Стирают внутри контейнера, а какого — выборка, переменная или номер.
        if live.projects and any(_words_in_order(link, words) for link in _PIPELINE_END.split(text) for words in _INSIDE_AT_SIGHT):
            return True
        names = strict | {name.lower() for name in (live.projects | live.containers | live.volumes if erases else _guarded_names(live, strict))}
    places = f"{text}\n{os.getcwd()}\n{МЕСТО_СЕССИИ}".lower()
    return any(re.search(rf"(?:(?<![a-z0-9])|(?<=\s-p)){re.escape(name)}(?![a-z0-9])", places) for name in names)


def _docker_at_sight(cmd: str) -> bool:
    куски = [к for к in re.split(r"[\n;|&]", _executed_text(cmd)) if "docker" in к]
    return any(_words_in_order(к, words) for к in куски for words in _ТОМА_НА_ВИД) or _live_project_at_sight(cmd) or (
        any(_words_in_order(к, _ПОДЪЁМ_НА_ВИД) for к in куски) and bool(имена_продукта() or путь_продукта() or _protected_projects()))


# Помощнику чужое место закрыто целиком, а цель по словам не судится: любое удаление — отказ с просьбой повторить.
_УДАЛЯЕТ_НА_ВИД = re.compile(r"\b(?:rm|unlink|rmdir|shred|rmtree)\b|-delete\b")


def _необратимое_на_вид(cmd: str) -> bool:
    cmd = _без_продолжений(cmd)
    текст = f"{cmd}\n{os.getcwd()}\n{МЕСТО_СЕССИИ}"
    executed = _executed_text(cmd)
    return bool(re.search(r"\bgit\b", cmd) and re.search(r"\b(?:push|send-pack)\b", cmd)
                or _СЛОВО_ДВЕРИ_ДАННЫХ in cmd          # удаление по «Да»: защищённое бывает названо через ссылку
                or ДВЕРЬ_ПО_ИМЕНИ.search(cmd) or _НЕОБРАТИМОЕ_НА_ВИД.search(cmd)
                or _ОБРЫВ_СМЕНЫ_НА_ВИД.search(cmd) or _сброс_на_вид(cmd)
                or _согласие_на_вид(cmd) or _секрет_на_вид(cmd)
                or _окружение_на_вид(cmd) or _docker_at_sight(cmd)
                or ПОМОЩНИК and _УДАЛЯЕТ_НА_ВИД.search(cmd)
                or re.search(_STOP_VERB, cmd) and re.search(_CONTAINER_LIST, cmd)
                or _СТИРАЕТ_НА_ВИД.search(cmd) and _ДАННЫЕ_НА_ВИД.search(текст)
                or any(корень in текст for корень in _защищённые_корни())
                or _link_at_sight(executed) or _unseen_at_sight(executed) or _path_at_sight(executed) or _ledger_write(cmd)
                or _foreign_at_sight(cmd, [os.getcwd(), *(os.path.join(os.getcwd(), os.path.expanduser(place)) for place in _КАТАЛОГИ_НА_ВИД.findall(cmd)[:50])])
                or печать_секрета(heredoc_вырезан(cmd)) or pack_bans(cmd))
