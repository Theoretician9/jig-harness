"""Часть scripts/hooks/guard_bash.py: суд по словам: сторож упал или не уложился в срок, а в команде признаки необратимого.

Отдельно не импортируется: точка входа исполняет её в своём пространстве имён по кортежу PARTS.
"""

def необратимое_в(cmd: str, место: str | None = "", рассказ: bool = False) -> bool:
    """Ловит ли команду хоть одна необратимая дверь. Кнопок не читает и сети не трогает: зовётся, когда сторож упал."""
    cmd = _без_продолжений(cmd)
    видимое = кавычки_погашены(heredoc_вырезан(cmd))
    with nested_values(cmd):
        if any(необратимое_в(нагрузка, где, рассказ or эта_рассказ)
               for нагрузка, _, где, эта_рассказ in вложенные_нагрузки(cmd, место)):
            return True
    return bool(GIT_PUSH.search(видимое) or DEPLOY_SH.search(видимое) or RMI_PREVIOUS.search(видимое)
                or ДВЕРЬ_ПО_ИМЕНИ.search(видимое) or _зов_двери(cmd)
                or защищённая_цель(cmd, _закрыто) or удаление_вне_места(cmd, место, рассказ)
                or volume_wipe_refusal(cmd, True, место) or history_rewrite_refusal(cmd, True, место)[0] or подъём_продукта_мимо_двери(cmd)
                or live_project_refusal(cmd, место) or protected_refusal(cmd, место)
                or дверь_данных_по_имени(cmd, rm_protected_targets, видимое, _закрыто)
                or дверь_данных_по_имени(cmd, find_delete_targets, видимое, _закрыто))


def _закрыто(есть_причина: bool, цель: str) -> tuple[dict | None, str]:
    """Судья предразбора: «закрыто» без чтения журнала — нужно лишь узнать, есть ли дверь в команде."""
    return None, "предразбор"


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
_КАТАЛОГИ_НА_ВИД = re.compile(r"(?:\bcd|\s-C)\s+[\"']?([^\s\"';&|]+)")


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
                or any(_журнал_согласий_ли(имя) for имя in _СОБЫТИЕ_НА_ВИД.findall(cmd))
                or _ИМПОРТ_СОБЫТИЙ.search(cmd) and _ВЫЗОВ_ДВЕРИ.search(cmd)
                or _ПИСАТЕЛЬ_КНОПОК.search(cmd) or _ПИСАТЕЛЬ_СОГЛАСИЯ_ПОЕЗДА.search(cmd))


def _окружение_на_вид(cmd: str) -> bool:
    # Длинный heredoc с рассказом о docker inspect — самый частый вход, которому не хватает срока.
    cmd = "\n".join([heredoc_вырезан(cmd), *тела_для_оболочки(cmd)])
    return bool(re.search(r"/proc/\S*/environ\b|/proc/[^\n]*\)/environ\b", cmd)) or any(
        re.search(r"\b(?:docker|docker-compose|podman)\b", строка) and re.search(r"\b(?:printenv|env|inspect)\b|\b(?:export|declare)\s+-[px]|\bcompose\b.*\bconfig\b", строка)
        for строка in cmd.splitlines())


# Каждый кусок до разделителя судится сам: ключ -v чужой команды к down не относится.
_ТОМА_НА_ВИД = re.compile(r"\bvolume\s.*\b(?:rm|remove|prune)\b|\b(?:down|rm|remove|prune)\b.*\s-(?:-volumes\b|\w*v)")
_ПОДЪЁМ_НА_ВИД = re.compile(r"\bcompose\b.*\s(?:up|pull)\b")
_LIVE_AT_SIGHT = re.compile(r"(?<![\w-])(?:down|rm|remove|kill|unlink|shred|truncate|delete\s+from)(?![\w-])|-delete\b", re.IGNORECASE)


_CHANGE_AT_SIGHT = re.compile(r"(?<![\w-])(?:stop|start|restart|exec|pause|update|rename|cp|run|commit|export|attach)(?![\w-])")


def _live_project_at_sight(cmd: str) -> bool:
    """Стирающее слово рядом с docker, у PROTECTED_PROJECTS — и любое меняющее, а боевой проект назван командой или местом запуска. Рассказ в heredoc не судится."""
    text = "\n".join([heredoc_вырезан(cmd), *тела_для_оболочки(cmd)])
    names = _live_names() if _LIVE_AT_SIGHT.search(text) else _protected_projects() if _CHANGE_AT_SIGHT.search(text) else set()
    if "docker" not in text or not names:
        return False
    places = f"{text}\n{os.getcwd()}\n{МЕСТО_СЕССИИ}".lower()
    return any(re.search(rf"(?:(?<![a-z0-9])|(?<=\s-p)){re.escape(name)}(?![a-z0-9])", places) for name in names)


def _docker_at_sight(cmd: str) -> bool:
    куски = [к for к in re.split(r"[\n;|&]", cmd) if "docker" in к]
    return any(_ТОМА_НА_ВИД.search(к) for к in куски) or _live_project_at_sight(cmd) or (
        any(_ПОДЪЁМ_НА_ВИД.search(к) for к in куски) and bool(имена_продукта() or путь_продукта()))


# Помощнику чужое место закрыто целиком, а цель по словам не судится: любое удаление — отказ с просьбой повторить.
_УДАЛЯЕТ_НА_ВИД = re.compile(r"\b(?:rm|unlink|rmdir|shred|rmtree)\b|-delete\b")


def _необратимое_на_вид(cmd: str) -> bool:
    cmd = _без_продолжений(cmd)
    текст = f"{cmd}\n{os.getcwd()}\n{МЕСТО_СЕССИИ}"
    return bool(re.search(r"\bgit\b", cmd) and re.search(r"\b(?:push|send-pack)\b", cmd)
                or ДВЕРЬ_ПО_ИМЕНИ.search(cmd) or _НЕОБРАТИМОЕ_НА_ВИД.search(cmd)
                or _ОБРЫВ_СМЕНЫ_НА_ВИД.search(cmd) or _сброс_на_вид(cmd)
                or _согласие_на_вид(cmd) or _секрет_на_вид(cmd)
                or _окружение_на_вид(cmd) or _docker_at_sight(cmd)
                or ПОМОЩНИК and _УДАЛЯЕТ_НА_ВИД.search(cmd)
                or re.search(_STOP_VERB, cmd) and re.search(_CONTAINER_LIST, cmd)
                or _СТИРАЕТ_НА_ВИД.search(cmd) and _ДАННЫЕ_НА_ВИД.search(текст)
                or any(корень in текст for корень in _защищённые_корни()))
