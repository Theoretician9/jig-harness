"""Часть scripts/hooks/guard_bash.py: обрыв смены: tmux, ротация, перезапуск при помощниках, остановка машины.

Отдельно не импортируется: точка входа исполняет её в своём пространстве имён по кортежу PARTS.
"""

# Завершение своей сессии мимо ротации. Улика 11.08.2026, 22:51: агент подал
# себе «/exit» в панель и вышел, а поднять преемника умеет только сторож —
# смена не состоялась, харнес встал до вмешательства владельца руками.
# Уход разрешён ровно один: session-warden.sh --rotate-now (выход + подъём).
TMUX_KILL = LazyPattern(
    ("kill-",),
    _POS + r"tmux\s+" + _FLAGS + r"kill-(?:session|server|window|pane)\b([^|;&()]*)", re.MULTILINE
)
TMUX_SEND = LazyPattern(
    ("send-keys",),
    _POS + r"tmux\s+" + _FLAGS + r"send-keys\b([^|;&()]*)", re.MULTILINE
)
# Нагрузка, завершающая агента: команда выхода TUI и клавиши обрыва.
PANE_QUIT_PAYLOAD = re.compile(r"(?:/exit\b|\bC-c\b|\bC-d\b|\bq\s*!)", re.IGNORECASE)
KILL_CLAUDE = LazyPattern(
    ("claude",),
    _POS + r"(?:pkill|killall)\b[^|;&()]*\bclaude\b", re.MULTILINE
)
# «claude» в пути рабочего каталога помощника — не имя агента: по такому пути снимают свой же процесс.
# Нужно имя внутри каталога: сам каталог и образец «.*» совпали бы и с оболочками смены.
_WORK_PATH = re.compile(r"(?:/tmp/claude-\d+|/\.claude/worktrees)/[\w-][^\s'\"|;&()*]*(?=[\s'\";&]|$)")


def ротация_ведётся_сторожем(now: float | None = None) -> bool:
    """Смену уже ведёт session-warden и ждёт РОВНО моего выхода?

    Пережито 12.08.2026. Сторож подал в панель поручение «заверши по регламенту
    и выйди командой /exit; НЕ зови --rotate-now: смену веду я». Единственный
    способ исполнить — послать себе /exit, а этот сторож его отменял: правило
    «не уходи сам» не различало, кто заказал уход. Получалось поручение,
    исполнить которое нельзя ничем: `--rotate-now` встал бы в очередь за локом
    ведущего прогона и заблокировал обоих (авария 13:20 того же дня).

    Признак берётся из журнала ротаций, а НЕ из «бежит ли процесс сторожа»:
    плановый прогон тоже виден в ps, но преемника не поднимет — выйти по нему
    значило бы уйти без смены, то есть ровно та беда 11.08 в 22:51, ради
    которой запрет и написан. Та же логика и тот же порог, что у
    session-warden (`ротация_в_ходу`): два прибора должны отвечать одинаково.
    """
    conf = read_conf()
    путь = os.path.join(conf["LOG_DIR"], "rotation.jsonl")
    порог = int(conf.get("ROTATE_FINISH_TIMEOUT_SEC") or 900)
    try:
        with open(путь, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            хвост = fh.read()[-8192:] if fh.tell() > 8192 else None
        if хвост is None:
            with open(путь, "rb") as fh:
                хвост = fh.read()
        последнее = None
        for строка in хвост.decode("utf-8", "replace").splitlines():
            try:
                событие = json.loads(строка)
            except ValueError:
                continue            # обрезанная первая строка хвоста — не наш контракт
            if событие.get("event"):
                последнее = событие
        if not последнее or последнее.get("event") != "rotate_command":
            return False
        подан = time.mktime(time.strptime(последнее["ts"][:19], "%Y-%m-%dT%H:%M:%S"))
        return 0 <= ((now if now is not None else time.time()) - подан) < порог
    except Exception:
        # Журнала нет или он нечитаем — запрет остаётся в силе. Fail-closed
        # именно здесь: ошибиться в сторону «выходить нельзя» стоит одного
        # лишнего вопроса, а в другую — остановки харнеса до рук владельца.
        return False


# Гнездо tmux: каталог /tmp/tmux-<uid> держит сокет ЖИВОГО сервера агента. Снести
# его — оставить сервер работающим, но недостижимым: сторож смены читает это как
# «агент пропал» и поднимает вторую смену (улики 29.10.2026: чистка /tmp с
# исключением только claude-*, rm -rf /tmp/tmux-<uid>, find /tmp -name 'tmux-*'
# -delete). Префикс тот же, что в «защищено» tmp-sweep.yaml (проба сверяет).
ПРЕФИКС_ГНЕЗДА = "tmux-"


def _образцы_гнезда() -> tuple[str, str]:
    """Имена гнезда агента и сокета в нём: по ним судим, выберет ли шаблон или find их.

    uid — того, под кем идёт сторож: хук работает от пользователя агента, а
    номер у каждой установки свой. Дверь HARNESS_OWN_UID — для проб, как в
    deploy_guard: второго пользователя на машине заказчика проба не заведёт.
    """
    из_среды = os.environ.get("HARNESS_OWN_UID", "")
    uid = из_среды if из_среды.isdigit() else str(os.getuid())
    return ПРЕФИКС_ГНЕЗДА + uid, "default"


_ШАБЛОН_СИМВОЛЫ = re.compile(r"[*?\[]")
FIND_ЧЕРЕЗ_XARGS = re.compile(r"^\s*\|\s*xargs\b[^;&|]*\brm\b")
# mv уносит гнездо так же, как rm (сервер теряет сокет), unlink — тот же rm сокета.
ГЛАГОЛ_СНОСА = LazyPattern(("rm", "unlink", "mv"), _POS + r"(rm|unlink|mv)\s+([^|;&()]*)", re.MULTILINE)
CD_CMD = re.compile(_CMD_POS + r"(?:cd|pushd)\b([^|;&()]*)", re.MULTILINE)


def _каталог_перед(текст: str, поз: int) -> str | None:
    """Каталог последнего cd перед позицией, если он назван абсолютно."""
    cd = [m for m in CD_CMD.finditer(текст) if m.end() <= поз]
    доводы = _strip_comment(cd[-1].group(1)).split() if cd else []
    каталог = os.path.expandvars(доводы[0].strip("'\"")) if доводы else ""
    return каталог if каталог.startswith("/") else None


def _путь_цели(довод: str, текст: str, m: re.Match) -> str | None:
    """Путь, который увидит программа звена `m`: $VAR раскрыт, относительный — от cd и каталога обёртки, // и .. сняты."""
    путь = os.path.expandvars(довод)
    if not путь.startswith("/"):
        начало = текст[m.start():m.start(1)]
        звенья = _звенья(начало) if _МЕНЯЕТ_КАТАЛОГ.search(начало) else []
        for слово in reversed(звенья[-1]["каталоги"] if звенья else []):
            путь = os.path.join(os.path.expandvars(слово), путь)
        if not путь.startswith("/"):
            база = _каталог_перед(текст, m.start())
            if база is None:
                return None
            путь = база + "/" + путь
    return "/" + os.path.normpath(путь).lstrip("/")


def _живые_сокеты() -> set[str]:
    """Пути unix-сокетов, у которых сейчас есть живой владелец (/proc/net/unix)."""
    живые = set()
    try:
        with open("/proc/net/unix", encoding="utf-8", errors="replace") as f:
            for строка in f.readlines()[1:]:
                поля = строка.split(None, 7)
                if len(поля) == 8:
                    живые.add(поля[7].strip())
    except OSError:
        return set()
    return живые


def _гнездо_живое(путь: str) -> bool:
    """Держит ли кто-то живой сокет на этом пути или под ним."""
    цели = {os.path.normpath(путь), os.path.realpath(путь)}
    for сокет in _живые_сокеты():
        if any(сокет == ц or сокет.startswith(ц + "/") for ц in цели):
            return True
    return False


def _отказ_гнезда(цель: str, причина: str) -> str:
    return (
        f"«{цель}»: {причина}\n"
        "Каталог /tmp/tmux-<uid> держит сокет живого сервера tmux (сессия агента).\n"
        "Без него сервер жив, но недостижим, и сторож смены решит, что агент\n"
        "пропал, и поднимет ВТОРУЮ смену. Законные пути:\n"
        "  а) чистка /tmp — штатно: python3 scripts/tmp-sweep.py (tmux-* он бережёт);\n"
        "     своя выборка через find — с исключением: ! -name 'tmux-*';\n"
        "  б) свой пробный сервер гасится его же командой, а не удалением каталога:\n"
        "     tmux -L <имя> kill-server;\n"
        "  в) гнездо без живого владельца (сервер умер, остался сокет-файл) удаляется\n"
        "     ПРЯМЫМ путём, без шаблона: rm -rf /tmp/tmux-<uid> — сторож пропускает,\n"
        "     если на сокетах в нём никто не слушает (/proc/net/unix)."
    )


def гнездо_tmux_под_ножом(cmd: str) -> str | None:
    """Текст отказа, если команда удалит гнездо tmux или может его задеть, или None."""
    текст = heredoc_вырезан(cmd)
    образцы = _образцы_гнезда()
    for m in ГЛАГОЛ_СНОСА.finditer(текст):
        доводы = [x.strip("'\"") for x in _strip_comment(m.group(2)).split()
                  if not x.startswith("-")]
        if m.group(1) == "mv":
            доводы = доводы[:-1]          # последний — куда кладут, он не сносится
        for t in доводы:
            путь = _путь_цели(t, текст, m)
            if путь is None or not (путь == "/tmp" or путь.startswith("/tmp/")):
                continue
            if путь == "/tmp":
                return _отказ_гнезда(t, "удаление всего /tmp задевает и гнездо tmux.")
            первый = путь.split("/")[2]
            if _ШАБЛОН_СИМВОЛЫ.search(первый):
                if fnmatch.fnmatchcase(образцы[0], первый):
                    return _отказ_гнезда(t, "шаблон захватывает гнездо tmux, а что он "
                                            "снесёт, заранее не видно.")
            elif первый.startswith(ПРЕФИКС_ГНЕЗДА) and _гнездо_живое(путь):
                return _отказ_гнезда(t, "в этом гнезде слушает живой сервер tmux.")
    for m in FIND_CMD.finditer(текст):
        токены = [x.strip("'\"") for x in _strip_comment(m.group(1)).split()]
        рубит = "-delete" in токены or any(
            токены[i] in ("-exec", "-execdir") and os.path.basename(токены[i + 1]) == "rm"
            for i in range(len(токены) - 1)
        ) or bool(FIND_ЧЕРЕЗ_XARGS.match(текст[m.end():]))
        if not рубит:
            continue
        корни = []
        for x in токены:
            if x.startswith("-") or x in ("!", "(", "\\("):
                break
            корни.append(x)
        for корень in корни or ["."]:
            путь = _путь_цели(корень, текст, m)
            if путь is None:
                continue
            if путь.startswith("/tmp/" + ПРЕФИКС_ГНЕЗДА):
                if _гнездо_живое(путь):
                    return _отказ_гнезда(корень, "в этом гнезде слушает живой сервер tmux.")
            elif путь in ("/", "/tmp"):
                # find печатает путь от корня, как он написан: по нему и судим -path.
                гнездо = корень.rstrip("/") + ("/" if путь == "/tmp" else "/tmp/") + образцы[0]
                if not _выборка_обходит_гнездо(токены, образцы, (гнездо, гнездо + "/default")):
                    return _отказ_гнезда(корень, "find по /tmp удаляет найденное, и выборка "
                                                 "не исключает гнездо tmux.")
    return None


def _выборка_обходит_гнездо(токены: list[str], образцы_имени: tuple[str, str],
                             образцы_пути: tuple[str, str]) -> bool:
    """Выбор find не заденет гнездо: исключено по имени, назван другой шаблон или только файлы."""
    положительные = []
    for i, т in enumerate(токены[:-1]):
        if т not in ("-name", "-iname", "-path", "-wholename", "-ipath"):
            continue
        образцы = образцы_пути if "path" in т else образцы_имени
        задевает = any(fnmatch.fnmatch(о, токены[i + 1]) for о in образцы)
        if i > 0 and токены[i - 1] in ("!", "-not"):
            if задевает:
                return True
        else:
            положительные.append(задевает)
    if any(положительные):
        return False
    if положительные:
        return True
    return any(токены[i] == "-type" and токены[i + 1] in ("f", "l")
               for i in range(len(токены) - 1))


def _tmux_target(args: str) -> str | None:
    """Значение -t у команды tmux; None — цели нет (значит, текущая сессия)."""
    m = re.search(r"-t\s*=?\s*(\"[^\"]*\"|'[^']*'|\S+)", args)
    if not m:
        return None
    # `=` точного имени бывает и внутри кавычек (`-t "=agent:"`); `:` — уровень панели, имя сессии до него.
    target = m.group(1).strip("\"'").lstrip("=")
    return target if "$" in target else target.split(":", 1)[0]


_TMUX_SOCKET = re.compile(r"-([LS])\s*=?\s*(\"[^\"]*\"|'[^']*'|\S+)")


def _other_server(cmd: str) -> bool:
    """Обращена ли команда tmux к ДРУГОМУ серверу, где панели агента нет.

    Агент поднят без -L/-S, то есть на сокете по умолчанию. Проба на своём
    сокете (`tmux -L проба kill-server`) его сессии не касается — а запрет
    на неё запрещал ровно ту проверку аварии «tmux слетел целиком», ради
    которой сторож и написан (пережито 12.08.2026).

    Сокет из подстановки неизвестен — значит свой: так же 11.08 пустая
    переменная в -t увела команду в собственную сессию.
    """
    m = _TMUX_SOCKET.search(cmd)
    if not m:
        return False
    socket = m.group(2).strip("\"'")
    if not socket or "$" in socket:
        return False
    return socket.rstrip("/").rsplit("/", 1)[-1] != "default"


def _hits_agent_session(args: str) -> bool:
    """Бьёт ли команда tmux по сессии агента.

    Цели нет — бьёт по текущей, а текущая для агента своя. Цель с подстановкой
    ($S) сторожу неизвестна: именно так 11.08 и вышло — переменную читали из
    того файла, где её нет, она была пуста, и «-t ''» ушло в свою же сессию.
    """
    target = _tmux_target(args)
    if target is None or "$" in target or target == "":
        return True
    session = read_conf(os.environ.get("HARNESS_CONF") or HARNESS_CONF_PATH).get(
        "TMUX_SESSION", "agent"
    )
    # `<сессия>-old-<epoch>` — дорабатывающая смена после ротации с преемником: её гасит только сторож.
    return target == session or target.startswith(f"{session}-old-")


def session_suicide(cmd: str) -> str | None:
    """Причина запрета на завершение сессии агента, или None."""
    if KILL_CLAUDE.search(_WORK_PATH.sub("", cmd)):
        return "процесс агента снимается сигналом (pkill/killall claude)"
    for m in TMUX_KILL.finditer(cmd):
        if not _other_server(m.group(0)) and _hits_agent_session(m.group(1)):
            return "tmux kill-* закрывает панель агента"
    for m in TMUX_SEND.finditer(cmd):
        if _other_server(m.group(0)):
            continue
        if PANE_QUIT_PAYLOAD.search(m.group(1)) and _hits_agent_session(m.group(1)):
            return "в панель агента подаётся команда выхода"
    return None


# Помощники живут внутри процесса claude смены: остановка юнита, перезагрузка
# машины и выход смены обрывают их работу вместе с токенами. Судья «идёт ли
# помощник» один на харнес — stall-in-log.py --работа --shift; второго
# определения здесь нет.
AGENT_UNIT = "harness-agent"
HELPERS_PROBE_TIMEOUT_SEC = 10          # хук ограничен 15 с, остаток — на остальные правила
RESTART_VERBS = ("restart", "stop", "kill", "try-restart", "reload-or-restart", "condrestart")
POWER_VERBS = ("reboot", "poweroff", "halt", "kexec")
SERVICE_VERBS = ("restart", "stop", "force-reload")
POWER_COMMAND = LazyPattern(
    ("reboot", "poweroff", "halt", "shutdown", "systemctl", "service"),
    _POS + r"(?P<cmd>reboot|poweroff|halt|shutdown|systemctl|service)(?![\w./-])(?P<args>[^;&|\n)]*)",
    re.MULTILINE)
HELPERS_STOP_TEXT = (
    "Слово владельца 02.11: перезапуск при работающих помощниках запрещён. "
    "Дождись их окончания (уведомление придёт само). Перезапуск агента делает смена сама, "
    "после конца помощников (R-19). Если он нужен сейчас — законная дверь: слово владельца "
    "в канале с названием перезапуска («перезапусти агента»).")


class HelpersUnknown(Exception):
    """Судья помощников не ответил: незнание не разрешение."""


def restart_kind(command: str, args: str) -> str | None:
    """Что именно оборвёт помощников в этой команде, или None."""
    words = [w.strip("\"'").removesuffix(".service") for w in args.split()]
    plain = [w for w in words if not w.startswith("-")]
    if command in ("reboot", "poweroff", "halt"):
        return command
    if command == "shutdown":
        return None if "-c" in words else "shutdown"
    if command == "systemctl" and plain:
        if plain[0] in POWER_VERBS:
            return f"systemctl {plain[0]}"
        if plain[0] in RESTART_VERBS and AGENT_UNIT in plain[1:]:
            return f"systemctl {plain[0]} {AGENT_UNIT}"
    if command == "service" and len(plain) >= 2 and plain[0] == AGENT_UNIT and plain[1] in SERVICE_VERBS:
        return f"service {AGENT_UNIT} {plain[1]}"
    return None


OWNER_ROTATE = re.compile(r"session-warden\.sh\b[^;&|\n]*--rotate-now\s+--owner\b")


# Ротация с преемником (спека ротация-ждёт-помощников, 14.7): старая смена «дорабатывает», канал, входящие,
# STATE.md, пуш и выкат у преемника: ворота выката дорабатывающую в счёт смен не берут (shift_agents). Преемник и помощники старой не задеты: правило судит session_id главной сессии.
_STATE_FILE = r"(?:[^\s;&|<>]*/)?STATE\.md(?![\w.-])"
# Вызов tg_send.sh — в позиции команды, с кавычками: путь к нему часто стоит в кавычках, и в «видимом» он погашен.
TG_SEND_CALL = LazyPattern(
    ("tg_send.sh",),
    _CMD_POS + _PRE + r"(?:(?:bash|sh|source|\.)\s+(?:-\S+\s+)*)?[\"']?(?:[^\s;&|<>\"']*/)?tg_send\.sh(?![\w.-])",
    re.MULTILINE)
# Входящие и запись STATE.md — по «видимому»: слово в кавычках рассказ, а не путь.
_ВХОДЯЩИЕ = r"(?<![\w.-])inbox(?:/|(?![\w.-]))"
INBOX_OR_STATE_WRITE = re.compile(
    _ВХОДЯЩИЕ + r"|>>?\s*" + _STATE_FILE +
    r"|(?<![\w.-])tee\b[^;&|\n]*\s" + _STATE_FILE +
    r"|(?<![\w.-])sed\b[^;&|\n]*\s-[A-Za-z]*i[^;&|\n]*\s" + _STATE_FILE +
    r"|(?<![\w.-])(?:cp|mv)\b[^;&|\n]*\s" + _STATE_FILE + r"\s*(?=$|[;&|)])",
    re.MULTILINE)
FINISHING_TEXT = (
    "Ты — дорабатывающая смена: канал и входящие у преемника (tmux `{tmux}`). "
    "Пиши журнал задачи и handover, коммить; владельцу не пиши, входящие не трогай, STATE.md не правь, "
    "не пушь и не выкатывай: это делает только преемник. Помощников доведи и остановись, «/exit» подаст сторож.")


def finishing_shift_block(cmd: str, visible: str) -> str | None:
    """Причина отказа главной сессии, которая дорабатывает после передачи преемнику, или None."""
    if ПОМОЩНИК or not СЕССИЯ:
        return None
    flag = rotation_flag.finishing_flag(СЕССИЯ)
    if flag is None or not (TG_SEND_CALL.search(heredoc_вырезан(cmd)) or INBOX_OR_STATE_WRITE.search(visible)
                            or GIT_PUSH.search(visible) or DEPLOY_SH.search(visible)):
        return None
    return FINISHING_TEXT.format(tmux=flag.get("tmux_роли") or rotation_flag.main_tmux())


def restart_in_command(видимое: str, cmd: str) -> str | None:
    """Команда перезапуска/остановки, убивающая помощников. Аргументы берутся из
    строки с теми же смещениями, что у «видимого» (heredoc вырезан), но с
    кавычками: юнит в кавычках в видимой версии погашен."""
    if OWNER_ROTATE.search(видимое):
        return "session-warden.sh --rotate-now --owner"
    без_heredoc = heredoc_вырезан(cmd)
    for m in POWER_COMMAND.finditer(видимое):
        kind = restart_kind(m.group("cmd"), без_heredoc[m.start("args"):m.end("args")])
        if kind:
            return kind
    return None


# Остановка машины роняет и сессию, и прод: проверить, что всё поднялось, из сессии уже некому
# (И-1, И-2). Перезагрузку в окне ротации ведёт сторож сессий своим REBOOT_CMD, не эта команда.
# Судятся звенья: обёртки (busybox, sudo, nice, command --) уже сняты, нагрузки bash -c,
# systemd-run, xargs судит рекурсия check().
_ЦЕЛИ_ОСТАНОВКИ = {"reboot.target", "poweroff.target", "halt.target", "kexec.target"}
_ГЛАГОЛЫ_ОСТАНОВКИ = {"reboot", "poweroff", "halt", "kexec", "soft-reboot"}


def _слова(доводы: list[str]) -> list[str]:
    return [д for д in доводы if not д.startswith("-")]


def _systemctl_останавливает(доводы: list[str]) -> bool:
    слова = _слова(доводы)
    return bool(слова) and (слова[0] in _ГЛАГОЛЫ_ОСТАНОВКИ
                            or слова[0] in ("start", "isolate") and bool(_ЦЕЛИ_ОСТАНОВКИ & set(слова[1:])))


# Команда звена → останавливает ли машину с этими доводами.
ОСТАНОВКА_МАШИНЫ = {
    "reboot": lambda д: True, "poweroff": lambda д: True, "halt": lambda д: True,
    "shutdown": lambda д: "-c" not in д,
    "kexec": lambda д: bool({"-e", "--exec"} & set(д)),
    "init": lambda д: _слова(д)[:1] in (["0"], ["6"]),
    "telinit": lambda д: _слова(д)[:1] in (["0"], ["6"]),
    "systemctl": _systemctl_останавливает,
    "loginctl": lambda д: _слова(д)[:1] in (["reboot"], ["poweroff"], ["halt"]),
}
_SYSRQ = "/proc/sysrq-trigger"
MACHINE_STOP_TEXT = (
    "Остановка машины ({kind}) роняет сессию, помощников и прод разом (И-1, И-2): проверить, что всё "
    "поднялось, из сессии будет некому. Перезагрузку в окне ротации делает сторож сессий сам. "
    "Если она нужна сейчас — законная дверь: кнопка «Да» владельца на эту машину; просит её оркестратор:\n"
    "  python3 scripts/ask-consent.py --вид остановка-машины --почему …\nДверь: {why}.")


def остановка_машины(cmd: str) -> str | None:
    """Звено, которое остановит машину, — текстом, или None. «r=reboot; $r» раскрывается."""
    переменные = {}
    for звено in _звенья(cmd):
        argv = звено["argv"]
        if not argv:
            переменные.update(звено["env"])
            continue
        if (m := _ПЕРЕМЕННАЯ.fullmatch(argv[0])) and (m.group(1) or m.group(2)) in переменные:
            argv = переменные[m.group(1) or m.group(2)].split() + argv[1:]
        имя = os.path.basename(argv[0]) if argv else ""
        if _SYSRQ in звено["пишет"] or имя in ("tee", "dd") and any(_SYSRQ in д for д in argv[1:]):
            return f"запись в {_SYSRQ}"
        if имя in ОСТАНОВКА_МАШИНЫ and ОСТАНОВКА_МАШИНЫ[имя](argv[1:]):
            return " ".join([имя, *argv[1:]])[:80]
    return None


def machine_stop_block(cmd: str) -> str | None:
    """Причина отказа остановки машины, или None. Дверь — только кнопка «Да» на имя машины."""
    kind = остановка_машины(cmd)
    if not kind:
        return None
    открыто, причина = слово_вл.судить_кнопкой("остановка-машины", socket.gethostname())
    if открыто:
        log_fail_open("дверь: остановка машины", _в_след(cmd, показать=f"{причина} | {cmd[:160]}"))
        return None
    return MACHINE_STOP_TEXT.format(kind=kind, why=причина)


def _probe_transcript(tool: pathlib.Path, target: str) -> dict | None:
    """Один вызов прибора: `target` — `--shift` (смена) или sid/путь транскрипта (`--работа <sid>`)."""
    args = ["--работа", "--shift"] if target == "--shift" else ["--работа", target]
    try:
        done = subprocess.run([sys.executable, str(tool), *args], capture_output=True,
                              text=True, timeout=HELPERS_PROBE_TIMEOUT_SEC)
    except subprocess.TimeoutExpired:
        raise HelpersUnknown(f"прибор не ответил за {HELPERS_PROBE_TIMEOUT_SEC} с")
    if done.returncode == 1 and not done.stderr.strip():
        return None             # «транскрипта смены нет» прибор говорит молча; падение шумит в stderr
    if done.returncode != 0:
        raise HelpersUnknown(f"прибор ответил кодом {done.returncode}: {(done.stderr or '').strip()[:200]}")
    rows = [line.split("\t") for line in done.stdout.splitlines()]
    counts = {r[0]: r[1] for r in rows if len(r) == 2}
    if not (counts.get("помощников", "").isdigit() and counts.get("зависших", "").isdigit()):
        raise HelpersUnknown("ответ прибора не разобран: нет строк «помощников» и «зависших»")
    return {"running": int(counts["помощников"]), "hung": int(counts["зависших"]),
            "rows": [r for r in rows if len(r) >= 5 and r[0] in ("помощник", "зависший")]}


def probe_shift_helpers() -> dict | None:
    """Помощники СМЕНЫ и дорабатывающей смены (ротация с преемником) глазами прибора. None — транскриптов
    нет, судить нечего; HelpersUnknown — прибор упал, завис или молчит (R-12).

    Дорабатывающая смена живёт в своей tmux-сессии и держит своих помощников: перезапуск юнита или машины
    оборвал бы и их, а «--shift» её транскрипт может не выбрать (свежайший — у преемника)."""
    here = pathlib.Path(__file__).resolve().parent
    tool = next((p for p in (here.parent / "stall-in-log.py", here.parent / "scripts" / "stall-in-log.py")
                 if p.is_file()), None)
    if tool is None:
        raise HelpersUnknown("прибора stall-in-log.py рядом нет")
    found = [_probe_transcript(tool, "--shift")]
    found += [_probe_transcript(tool, sid) for sid in rotation_flag.finishing_sessions()]
    found = [f for f in found if f is not None]
    if len(found) <= 1:
        return found[0] if found else None
    # Свежайший транскрипт смены мог оказаться транскриптом дорабатывающей: тот же помощник — одна строка.
    rows = [list(r) for r in dict.fromkeys(tuple(r) for f in found for r in f["rows"])]
    return {"running": sum(r[0] == "помощник" for r in rows), "hung": sum(r[0] == "зависший" for r in rows),
            "rows": rows}


def helpers_block_reason() -> str | None:
    """Почему сейчас нельзя обрывать помощников, или None."""
    try:
        state = probe_shift_helpers()
    except HelpersUnknown as беда:
        return (f"Не удалось узнать, идут ли помощники ({беда}). Незнание не разрешение: "
                "оборвать помощников вслепую нельзя.")
    if state is None or not (state["running"] or state["hung"]):
        return None
    hung = [f"помощник «{r[4]}» молчит {r[2]} мин — похоже, завис" for r in state["rows"] if r[0] == "зависший"]
    running = [f"«{r[4]}» (идёт {r[3]} мин)" for r in state["rows"] if r[0] == "помощник"]
    parts = []
    if running:
        parts.append(f"Перезапуск оборвёт идущих помощников ({state['running']}): {', '.join(running)} — "
                     "их работа и токены пропадут.")
    parts += [h + "." for h in hung]
    return " ".join(parts)


def restart_while_helpers(видимое: str, cmd: str) -> str | None:
    """Причина отказа перезапуска при помощниках, или None. Дверь — слово владельца."""
    if not restart_in_command(видимое, cmd):
        return None
    reason = helpers_block_reason()
    if not reason:
        return None
    try:
        word = слово_вл.разрешение(слово_вл.это_разрешение_перезапуска)
    except слово_вл.НетНосителя as беда:
        return f"{reason}\n{HELPERS_STOP_TEXT}\nСлово владельца прочитать не смогли — дверь закрыта: {беда}"
    if word:
        log_fail_open("дверь: перезапуск при помощниках",
                      _в_след(cmd, показать=f"слово владельца: {word['файл']} | {видимое[:160]}"))
        return None
    return f"{reason}\n{HELPERS_STOP_TEXT}"
