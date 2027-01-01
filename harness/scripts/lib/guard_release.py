"""Часть scripts/hooks/guard_bash.py: выкат, публикация и коммит мимо двери (И-2), канал владельца, эталон, образы, запреты возможностей.

Отдельно не импортируется: точка входа исполняет её в своём пространстве имён по кортежу PARTS.
"""

# Беда — НЕ «MCP включён», а «на токене появился второй потребитель
# getUpdates»: он убивает живой канал с владельцем. Первая редакция правила
# требовала пустого набора MCP от ЛЮБОГО запуска claude и вместе с телеграмом
# отключала все остальные серверы. Владелец 11.08.2026: «надо только телеграм
# убрать». Запрет сужен до своей причины — гейт под случившийся отказ, а не
# под воображаемый.
#
# 1. Телеграм-канал плагина: ровно он и забирает getUpdates.
TELEGRAM_CHANNEL = LazyPattern(
    ("telegram",),
    _POS + r"claude\s+(?:\S+\s+)*?--channels[=\s]\S*telegram", re.MULTILINE
)
# 2. Телеграм среди серверов переданного набора MCP.
TELEGRAM_MCP = LazyPattern(
    ("--mcp-config",),
    _POS + r"claude\s+(?:\S|\s)*?--mcp-config[^\n]*telegram", re.MULTILINE
)
# 3. Правка состава MCP: включённый однажды телеграм переживёт сессию.
#    Чтение (list, get) безобидно и разрешено — запрет читать состав только
#    заставлял бы лезть в файлы руками.
MCP_MUTATE = LazyPattern(
    ("mcp",),
    _POS + r"claude\s+mcp\s+"
    r"(?:add|add-json|add-from-claude-desktop|remove|enable|disable|reset-project-choices)\b",
    re.MULTILINE,
)
# 4. Модель мимо носителя. Личность смены и класс запуска даёт только
#    scripts/claude-run.sh; голый `claude` из оболочки модели приходит без неё
#    (спека личности и политики, путь 16). Имя команды — как слово: `claude-run.sh`
#    сюда не попадает. Не модель: подкоманды и справка.
CLAUDE_МИМО_НОСИТЕЛЯ = LazyPattern(
    ("claude",),
    _POS + r"(?:[\w.~$/-]*/)?claude(?![\w-])"
    r"(?!\s+(?:--version|-v|--help|-h|plugin|mcp|auth|doctor|update|install)(?![\w-]))",
    re.MULTILINE,
)
# 5. Эталон слоя 1 личности (/etc/harness/self, печать self-seal) модели не
#    пишется: подмена эталона отключила бы сверку носителя. Чтение — свободно.
# Путь берём от корня МАШИНЫ, не от HARNESS_HOME: эталон печатает root, и подставленная
# переменная не должна уводить сторожа от настоящего эталона.
_ПУТЬ_ЭТАЛОНА = конф.корень_машины() + "/self"
_ЭТАЛОН = (r"[\"']?(?:" + re.escape(_ПУТЬ_ЭТАЛОНА) + r"(?:/[^\s\"';|&]*)?|/usr/local/lib/harness/self-seal)(?![\w/-])")
ЗАПИСЬ_В_ЭТАЛОН = re.compile(
    r"(?:>>?\s*" + _ЭТАЛОН + r"|\b(?:tee|rm|mv|ln|truncate|touch|chmod|chown|install|dd)\b[^\n;|&]*?"
    + _ЭТАЛОН + r"|\b(?:cp|rsync)\b[^\n;|&]*?\s" + _ЭТАЛОН + r"[\"']?\s*(?:$|[;|&\n])"
    r"|\bsed\s+(?:-\S+\s+)*-i\S*[^\n;|&]*?" + _ЭТАЛОН + r")",
    re.MULTILINE,
)
# Заякорено на позицию команды (В-3): незаякоренный паттерн блокировал
# «echo '...docker compose restart...'» и grep по документации.
# docker-compose (v1) — синоним; флаги между compose и restart — тоже он (В-2).
COMPOSE_RESTART = LazyPattern(
    ("restart",),
    _POS + r"docker(?:-compose|\s+compose)\s+" + _FLAGS + r"restart\b", re.MULTILINE
)
# Чистка образов «всё, что не запущено»: `docker image prune -a` / `docker
# system prune -a` сносят и `:previous` — снимок, на который откатывается
# выкат при мёртвом health (И-2, scripts/deploy.sh делает его перед сборкой).
# Улика 10.09.2026: агент убирал по слову владельца 3,5 ГБ мусора, взял форму
# с -a и вместе с десятью висячими образами снёс app-api:previous. Прод при
# этом жив, данные целы — но страховки выката не стало, и вернуть её нечем:
# образ не восстанавливается. Висячие образы чистятся БЕЗ -a и этим правилом
# не задеваются.
PRUNE_ALL = LazyPattern(
    ("prune",),
    _POS + r"docker\s+" + _FLAGS + r"(?:image|system)\s+prune\b[^\n;|&]*"
    r"(?:\s-[a-zA-Z]*a[a-zA-Z]*(?![a-zA-Z-])|\s--all\b)",
    re.MULTILINE,
)
# Тот же необратимый итог достигается ещё двумя путями: прямым удалением образа
# отката. Ревью 10.09.2026 показало на живом: `docker rmi app-api:previous` и
# `docker image rm …:previous` проходили мимо правила, хотя ломают ровно то же —
# страховку выката (scripts/deploy.sh держит откат на «:previous»).
RMI_PREVIOUS = LazyPattern(
    (":previous",),
    _POS + r"docker\s+" + _FLAGS + r"(?:rmi|image\s+rm)\b[^\n;|&]*:previous\b",
    re.MULTILINE,
)

# Причина сноса образа отката — в САМОЙ команде, а не в окружении: хук получает
# от Claude Code только ТЕКСТ команды, и env-префикс `X=... docker rmi` до него
# доезжает строкой, но не переменной (проба 28.09.2026 — дверь по os.environ не
# открылась ни разу). Причина обязана быть непустой: пустые кавычки — это не
# слово владельца, а обход.
# Сколько живёт слово владельца, решает носитель судьи (у машины — harness.conf): ручка в
# окружении вызывающего (SECRET_DELETE_FRESH_MIN) открывала дверь словом двухлетней давности
# (ревью кода 28.09.2026, C-2).
ПРИЧИНА_PREVIOUS = re.compile(
    r"HARNESS_PREVIOUS_DELETE_WHY="
    r"""(?:'([^']*[^\s'][^']*)'|"([^"]*[^\s"][^"]*)"|([^\s'"]\S*))""")

# И-2: docker cp ВНУТРЬ контейнера (второй аргумент вида имя:путь) — ручной выкат.
# Копирование ИЗ контейнера наружу (логи, дампы) не запрещено; источник может быть
# и контейнерным (В-2: «docker cp a:b backend:/x» — тоже выкат внутрь).
DOCKER_CP_IN = LazyPattern(
    ("docker",),
    _POS + r"docker\s+cp\s+(?:-\S+\s+)*\S+\s+[^\s:]+:\S+", re.MULTILINE
)

# Ворота деплоя: git push и запуск deploy.sh сначала спрашивают deploy_guard.py.
# Флаги между git и push: «git -C /path push» — тот же push (В-2).
GIT_PUSH = LazyPattern(("push",), _POS + r"git\s+" + _FLAGS + r"push\b", re.MULTILINE)
# Ключи, которые ничего не выкатывают (план, проверка и самотест дампа), ворот не
# ждут: выкат объявленного продукта проверяется планом ДО согласия владельца, а у
# «--проверка» ворот нет в самом deploy.sh — стек она не перезапускает. Судится
# только первый ключ: «--ветка x --проверка» остаётся под воротами (fail-closed).
DEPLOY_SH = LazyPattern(
    ("deploy.sh",),
    _CMD_POS + _PRE + r"(?:(?:bash|sh)\s+)?\S*deploy\.sh\b"
    r"(?!\s+--(?:план|проверка|selftest-dump)(?:\s|$|[;&|)]))",
    re.MULTILINE,
)
# Звено выката — от имени скрипта до разделителя: его доводы получает deploy.sh.
DEPLOY_LINK_ARGS = re.compile(r"[^;&|()\n]*")


# Двери-скрипты необратимого: имя → «опасен ли зов с такими аргументами». Безвредны проверка,
# самотест и сухой прогон; у deploy_guard.py опасна только просьба кнопки.
def _кроме(*безвредные: str):
    return lambda аргументы: not any(а in безвредные for а in аргументы)


ДВЕРИ_СКРИПТЫ = {"ask-consent.py": _кроме(), "deploy.sh": _кроме("--проверка"),
                 "publish.sh": _кроме("--проверка", "--selftest"), "drop-database.sh": _кроме("--selftest"),
                 "protected-delete.py": _кроме("--сухо", "--selftest"),
                 "release-train.py": _кроме("--сухо", "--selftest", "--согласие"),
                 "deploy_guard.py": lambda аргументы: "--просить" in аргументы}
# Ключа стенда у судьи больше нет: имя осталось пояском сторожа — команда с ним рядом с дверью
# отменяется, чтобы старая привычка не стала тихим «обходом».
КЛЮЧ_СТЕНДА_ПРАВИЛА = "HARNESS_OWNER_WORD_STEND"
КЛЮЧ_СТЕНДА_В_КОМАНДЕ = re.compile(r"(?<!\w)" + КЛЮЧ_СТЕНДА_ПРАВИЛА + r"\s*=")
ДВЕРЬ_ПО_ИМЕНИ = re.compile(r"(?<![\w-])(?:" + "|".join(re.escape(и) for и in ДВЕРИ_СКРИПТЫ)
                            + r")(?!\w)")
ПОМОЩНИК: bool = False      # во входе хука непустой agent_id: зовёт помощник, не оркестратор


def _дверь_звена(argv: list[str]) -> tuple[str, list[str]] | None:
    """Дверь-скрипт, которую зовёт звено: (имя, аргументы) или None.

    Нагрузку обёрток и исполнителей (heavy-slot.sh --, xargs, find -exec…) судит рекурсия
    check() по вложенным_нагрузкам: звено их дверью не считает.
    """
    if not argv:
        return None
    имя = os.path.basename(argv[0])
    if имя in ДВЕРИ_СКРИПТЫ:
        return имя, argv[1:]
    if not _ИНТЕРПРЕТАТОР.fullmatch(имя):
        return None
    # Флаги интерпретатора (python3 -u, bash -x) скрипт не сдвигают: он первый .py/.sh.
    at = next((i for i, а in enumerate(argv) if i and а.endswith((".py", ".sh"))), None)
    if not at or secret_read.syntax_only(argv):
        return None
    скрипт, доводы = os.path.basename(argv[at]), argv[at + 1:]
    return (скрипт, доводы) if скрипт in ДВЕРИ_СКРИПТЫ else None


def _зов_двери(cmd: str) -> list[tuple[str, list[str]]]:
    """Звенья, зовущие дверь-скрипт: (имя скрипта, его аргументы)."""
    return [зов for звено in _звенья(cmd) if (зов := _дверь_звена(звено["argv"]))]


_ПЕЧАТЬ_ЭТАЛОНА = ("self-seal", "self-seal.sh")


def печать_эталона_в_команде(cmd: str) -> bool:
    """Звено ЗОВЁТ печать эталона (сама или под интерпретатором); чтение её файла — нет."""
    for звено in _звенья(cmd):
        argv = звено["argv"]
        if argv and _ИНТЕРПРЕТАТОР.fullmatch(os.path.basename(argv[0])):
            argv = [а for а in argv[1:] if not а.startswith("-")]
        if argv and os.path.basename(argv[0]) in _ПЕЧАТЬ_ЭТАЛОНА:
            return True
    return False


_ОПАСНЫЕ_ДОВОДЫ_ПОЕЗДА = ("--ход", "--поезд")
_БЕЗВРЕДНЫЕ_ДОВОДЫ = ("--сухо", "--проверка", "--selftest", "--согласие")


def _код_python_c(cmd: str) -> list[str]:
    """Тексты `python -c <код>` во всех звеньях команды."""
    итог = []
    for звено in _звенья(cmd):
        argv = звено["argv"]
        if argv and re.fullmatch(r"python[\d.]*", os.path.basename(argv[0])):
            итог += [argv[i + 1] for i, а in enumerate(argv[:-1]) if а == "-c"]
    return итог


def _код_зовёт_дверь_поезда(код: str) -> bool:
    """Код -c называет дверь по имени и опасный довод литералом, безвредного рядом нет."""
    return bool(ДВЕРЬ_ПО_ИМЕНИ.search(код)
                and any(д in код for д in _ОПАСНЫЕ_ДОВОДЫ_ПОЕЗДА)
                and not any(д in код for д in _БЕЗВРЕДНЫЕ_ДОВОДЫ))


def двери_только_оркестратору(cmd: str, видимое: str) -> str | None:
    """Причина отказа: помощник зовёт необратимую дверь либо команда ставит ключ стенда у двери."""
    if ПОМОЩНИК:
        for имя, аргументы in _зов_двери(cmd):
            if ДВЕРИ_СКРИПТЫ[имя](аргументы):
                return ("необратимые двери и просьба кнопки — только сессия оркестратора (И-2): "
                        f"помощник зовёт {имя}")
        if any(_код_зовёт_дверь_поезда(код) for код in _код_python_c(cmd)):
            return ("необратимые двери — только сессия оркестратора (И-2): "
                    "помощник зовёт дверь поезда из python -c")
        if GIT_PUSH.search(видимое) or any(_git_push_звено(звено) for звено in _звенья(cmd)):
            return ("git push — только сессия оркестратора (И-2): помощник оставляет коммит в своей ветке\n"
                    "и называет её в отчёте")
    if КЛЮЧ_СТЕНДА_В_КОМАНДЕ.search(видимое) and ДВЕРЬ_ПО_ИМЕНИ.search(видимое):
        return (f"ключ стенда {КЛЮЧ_СТЕНДА_ПРАВИЛА} у двери — только внутри пробы: из команды он "
                "подменил бы журнал кнопок и открыл необратимое без владельца")
    return None


def _образы_был_живым() -> tuple[set[str], set[str]]:
    """(полные id без sha256:, теги «имя:sha12») образов живого выката; нет файла или он битый — пусто."""
    данные = read_conf(os.environ.get("HARNESS_CONF") or HARNESS_CONF_PATH)
    # Место — то же правило, что у deploy.sh (agent_state_path в config.sh/config.py): разойдись они,
    # сторож судил бы пустое место, и живой образ остался бы без защиты. Отказ agent-state
    # (PermissionError) — как нет файла: подложенному группой панели файлу верить нельзя.
    try:
        путь = данные.get("DEPLOY_LIVE_FILE", "") or конф.agent_state_path("deploy-live.json")
        with open(путь, encoding="utf-8") as fh:
            запись = json.load(fh)
        образы = запись["образы"]
        sha12 = str(запись.get("sha", ""))
        ids = {str(v).removeprefix("sha256:").lower() for v in образы.values()}
        return ids, {f"{имя}:{sha12}" for имя in образы if sha12}
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return set(), set()


def _цели_rmi(argv: list[str]) -> list[str]:
    """Образы, которые сносит `docker rmi …` / `docker image rm …`; не снос — пусто."""
    if not argv or os.path.basename(argv[0]) != "docker":
        return []
    слова = [а for а in argv[1:] if not а.startswith("-")]
    if слова[:1] == ["rmi"]:
        слова = слова[1:]
    elif слова[:2] == ["image", "rm"]:
        слова = слова[2:]
    else:
        return []
    return слова


def снос_образа_был_живым(cmd: str) -> str | None:
    """Первая цель rmi/image rm, которая есть образ «был живым» (файл deploy-live.json); иначе None."""
    ids, теги = _образы_был_живым()
    if not ids and not теги:
        return None
    for звено in _звенья(cmd):
        for цель in _цели_rmi(звено["argv"]):
            хекс = цель.removeprefix("sha256:").lower()
            if len(хекс) >= 12 and re.fullmatch(r"[0-9a-f]+", хекс) and any(i.startswith(хекс) for i in ids):
                return цель
            if any(цель == т or цель.endswith("/" + т) for т in теги):
                return цель
    return None


_ПУШ_С_ХЭШЕМ = re.compile(r"[0-9a-f]{40}:refs/heads/[^\s:]+")


def пуш_одним_звеном(cmd: str) -> tuple[str, str, str] | None:
    """(удалённый, refspec, репо), если ВСЯ команда — `git [-C dir] push <удалённый> <40-hex>:refs/heads/<ветка>`.

    Кнопка судится только такой команде: любая приставка (окружение, обёртка, флаг,
    второе звено) меняет то, что уйдёт, а предмет, показанный владельцу, считается
    по хэшу из команды. У прочих команд предмета нет: ворота закрыты, кнопку просят через ask-consent.py.
    """
    лексер = shlex.shlex(cmd.strip(), posix=True, punctuation_chars=True)
    лексер.whitespace_split = True
    лексер.commenters = ""
    try:
        токены = list(лексер)
    except ValueError:
        return None
    каталог = os.getcwd()
    if токены[:2] == ["git", "-C"] and len(токены) > 2:
        if re.search(r"[$`*?\[]", токены[2]):
            return None
        каталог = _реальный_путь(токены[2], каталог)
        токены = ["git", *токены[3:]]
    if len(токены) != 4 or токены[:2] != ["git", "push"] or токены[2].startswith("-"):
        return None
    if not _ПУШ_С_ХЭШЕМ.fullmatch(токены[3]):
        return None
    return токены[2], токены[3], os.path.realpath(каталог)


# Меньше таймаута хука (.claude/settings.json) на целых 5 с: отказ обязан дойти до сессии.
ПРЕДЕЛ_ВОРОТ_СЕК = 10


def deploy_gate_busy(действие: str = "deploy", пуш: tuple[str, str, str] | None = None,
                     силой: bool = False) -> str | None:
    """Спросить ворота. Возвращает причину «занято» или None (путь свободен).

    `действие` — «push» либо «deploy»: у отправки в репозиторий и у выката
    разные предметы согласия владельца, и «да» про одно не разрешает другого.
    Улика 03.09.2026: хук звал ворота БЕЗ действия, они считали всё выкатом, и
    push встал при разрешении, данном словами «на гит отправляй, да».

    `пуш` — предмет кнопки (см. пуш_одним_звеном); без него ворот-кнопки нет, и отказ называет команду просьбы.

    `силой` — «--силой» из звена самого deploy.sh (deploy_force): ворота печатают жертв, а
    согласие владельца и запрет двух смен он не снимает — это судят сами ворота.

    FAIL-CLOSED: ворот нет (нет конфига, нет PROJECT_DIR, нет скрипта), они упали или не
    ответили в срок — это ОТКАЗ с причиной «ворота не ответили», а не пропуск: выкат и пуш
    необратимы, и молчащие ворота не разрешение. Предел 10 с — меньше 15 с хука из
    .claude/settings.json, иначе хук убьют раньше, чем он ответит.
    """
    project_dir = read_conf().get("PROJECT_DIR", "")
    if not project_dir:
        return "ворота не ответили: PROJECT_DIR не прочитан из install.conf"
    guard = os.path.join(project_dir, "scripts", "deploy_guard.py")
    if not os.path.isfile(guard):
        return f"ворота не ответили: нет скрипта {guard}"
    try:
        p = subprocess.run(["python3", guard, "--действие", действие, *(["--пуш", *пуш] if пуш else []),
                            *(["--силой"] if силой else [])],
                           capture_output=True, text=True, timeout=ПРЕДЕЛ_ВОРОТ_СЕК)
    except Exception as e:
        log_fail_open("сломанные ворота deploy_guard: отказ", repr(e))
        return f"ворота не ответили: {e!r}"
    if p.returncode != 0:
        return (p.stdout + p.stderr).strip() or "ворота ответили «занято» без пояснения"
    return None


def deploy_force(видимое: str) -> bool:
    """«--силой» стоит в звене КАЖДОГО выката команды.

    Только довод самого deploy.sh: «deploy.sh; echo --силой» его не даёт, а из двух
    выкатов с «--силой» у одного не получает ни один — ворота зовутся раз на дверь.
    """
    звенья = [DEPLOY_LINK_ARGS.match(видимое, m.end()).group(0) for m in DEPLOY_SH.finditer(видимое)]
    return bool(звенья) and all("--силой" in звено.split() for звено in звенья)


# Зов писателя тревог на запись из сессии. Родословная процесса ловит скрипт-
# посредник, а отрыв (`setsid`, `&`) делает сироту без предка claude — его видно
# только по тексту команды. Чтение (--is-green, --open) не трогаем.
ALERT_TASK_WRITE = LazyPattern(
    ("alert-task.py",),
    _CMD_POS + rf"(?:(?:python3?|{_ПРЕФИКС})\s+)*"
    r"(?:\S*/)?alert-task\.py\s+[^|;&()\n]*?--(?:resolve|key)\b", re.MULTILINE)


def публикация_мимо_двери(cmd: str) -> str | None:
    """Причина отказа, если push уходит в ПУБЛИЧНЫЙ репозиторий руками.

    СЛУЧАЙ 27.09.2026 (карточка hr.publikaciya-mimo-dveri): владелец — «почему я
    в релизах в тагах вижу только релизы двухнедельной давности». Причина: смена
    собрала публичную сборку и запушила её вручную (`git commit` плюс
    `git push jig`), минуя scripts/publish.sh. Дверь ставит тег, пишет VERSION и
    CHANGELOG и держит три замка (зелёные ворота, отдельное «да» владельца,
    каждая задача ветки проверена им) — в обход всё это не сработало, и в
    публичном гите оказался код без тега и без записи в журнале версий.

    Признак: это push, и он адресован публичному удалённому (PUBLIC_REMOTE) или
    идёт из каталога публичной сборки (PUBLIC_BUILD_DIR). Имена берутся из
    harness.conf — данные, а не литералы: у другой установки они свои. Нет
    конфига или ключей — молчим (fail-open): сторож не выдумывает запретов.
    """
    if not GIT_PUSH.search(cmd):
        return None
    конф_харнеса = read_conf(os.environ.get("HARNESS_CONF") or HARNESS_CONF_PATH)
    удалённый = (конф_харнеса.get("PUBLIC_REMOTE") or "").strip()
    сборка = (конф_харнеса.get("PUBLIC_BUILD_DIR") or "").strip()
    попал = None
    if удалённый and re.search(r"push\b[^|;&]*\b" + re.escape(удалённый) + r"\b", cmd):
        попал = f"удалённый «{удалённый}»"
    elif сборка and сборка in cmd:
        попал = f"каталог публичной сборки «{сборка}»"
    if not попал:
        return None
    return (
        f"Публикация мимо двери: в команде назван {попал}, а публичный харнес\n"
        "обновляется ТОЛЬКО через scripts/publish.sh — он ставит тег vX.Y.Z,\n"
        "пишет VERSION и CHANGELOG и держит три замка (зелёные ворота, отдельное\n"
        "«да» владельца на публикацию, каждая задача публичной ветки проверена им).\n"
        "27.09.2026 ручной push оставил в публичном гите код без тега и без записи\n"
        "в журнале версий, и владелец увидел «релизы двухнедельной давности».\n"
        "Правильный путь:\n"
        "  bash scripts/publish.sh"
    )


_ОТПРАВЛЯЮЩИЕ = ("push", "send-pack")
_ПСЕВДОНИМ_ОТПРАВКИ = re.compile(r"^!?\s*(?:git\s+)?(?:push|send-pack)\b")


def _git_push_звено(звено: dict) -> dict | None:
    """Звено `git [флаги] push|send-pack …` → каталог запуска и GIT_DIR звена; иначе None.

    Каталог ведётся от `cd` звена и сдвигается каждым `-C`; `--git-dir` — тот же
    GIT_DIR, только флагом. `-c alias.X=push` делает отправкой и слово `X`. Без этого
    `git -C клон push`, `GIT_DIR=… git push` и `git send-pack` уходили в общий
    репозиторий мимо правила.
    """
    argv = звено["argv"]
    if not argv or os.path.basename(argv[0]) != "git":
        return None
    каталог, git_dir, i = звено["каталог"], звено["env"].get("GIT_DIR"), 1
    отправка, настройки = {имя: "" for имя in _ОТПРАВЛЯЮЩИЕ}, []
    while i < len(argv) and argv[i].startswith("-"):
        if argv[i] == "-C" and i + 1 < len(argv):
            каталог = _реальный_путь(argv[i + 1], каталог)
            i += 2
        elif argv[i] in ("-c", "--git-dir", "--work-tree", "--namespace") and i + 1 < len(argv):
            git_dir = argv[i + 1] if argv[i] == "--git-dir" else git_dir
            имя, _, значение = argv[i + 1].partition("=")
            if argv[i] == "-c" and имя.lower().startswith("alias.") and _ПСЕВДОНИМ_ОТПРАВКИ.match(значение):
                отправка[имя[len("alias."):]] = _ПСЕВДОНИМ_ОТПРАВКИ.sub("", значение)
            elif argv[i] == "-c" and re.fullmatch(r"remote\..*\.(?:push|mirror)", имя, re.IGNORECASE):
                настройки.append("--mirror" if имя.lower().endswith("mirror") else значение)
            i += 2
        else:
            if argv[i].startswith("--git-dir="):
                git_dir = argv[i].partition("=")[2]
            i += 1
    if i >= len(argv) or argv[i] not in отправка:
        return None
    return {"каталог": каталог, "git_dir": _реальный_путь(git_dir, каталог) if git_dir else None,
            "доводы": отправка[argv[i]].split() + argv[i + 1:] + настройки}


def _rewrites_history(доводы: list[str]) -> bool:
    """Доводы push, с которыми вершина удалённой ветки может пропасть: силой, `+ветка` или --mirror."""
    for д in доводы:
        if д.startswith("--"):
            # git берёт и сокращение; --force-if-includes сам по себе ничего не перезаписывает.
            if д.startswith(("--forc", "--m")) and not д.startswith("--force-i"):
                return True
        elif д.startswith("+") or re.match(r"-[^o-]*f", д):     # после -o идёт значение, не ключи
            return True
    return False


_ПУШ_СИЛОЙ = re.compile(
    r"\s*HARNESS_DATA_DELETE_WHY=(?P<why>'[^']*'|\"[^\"$`\\]*\")\s+git(?:\s+-C\s+(?P<repo>[\w./@-]+))?\s+push"
    r"\s+--force-with-lease=(?P<lease>[\w./-]+):(?P<base>[0-9a-f]{40})"
    r"\s+(?P<remote>[\w.][\w./-]*)\s+(?P<head>[0-9a-f]{40}):refs/heads/(?P<branch>[\w./-]+)\s*")


def history_rewrite_refusal(cmd: str, вложенная: bool = False, место: str | None = "") -> tuple[str | None, bool]:
    """(отказ, открыла ли кнопка) для push, который переписывает удалённую ветку.

    Кнопка судится одной командой с хэшами: --force-with-lease=<ветка>:<хэш> перезапишет ровно ту
    вершину, которую видел владелец, а голый --force — любую, какая окажется там к этому часу.
    """
    if not re.search(r"\b(?:push|send-pack)\b", cmd):
        return None, False
    отправки = (_git_push_звено({"argv": argv, "env": env, "каталог": каталог or os.getcwd()})
                for argv, env, каталог in _links_with_substitutions(cmd, место))
    if not any(о and _rewrites_history(о["доводы"]) for о in отправки):
        return None, False
    форма, просьба = _ПУШ_СИЛОЙ.fullmatch(cmd), "  Кнопка судит только такую команду, целиком и с хэшами."
    беда = "команда не той формы"
    if форма and форма["lease"] == форма["branch"] and not вложенная:
        try:
            предмет = door_subjects.push_subject.push_subject(_реальный_путь(форма["repo"] or ".", МЕСТО_СЕССИИ or os.getcwd()), форма["remote"],
                                                форма["head"], форма["branch"], base=форма["base"], force=True)
        except door_subjects.push_subject.PushSubjectError as сбой:
            беда = str(сбой)
        else:
            беда = _subject_door(cmd, {_СЛОВО_ДВЕРИ_ДАННЫХ: форма["why"][1:-1]}, предмет, "git push силой")
            if беда is None:
                return None, True
            просьба = ("  Кнопку просит оркестратор: python3 scripts/ask-consent.py --вид удаление --предмет-двери "
                       f"'{предмет}' --почему …")
    return (
        f"Кнопки «Да» нет: {беда}\n"
        "git push силой (--force, -f, --force-with-lease, --mirror, +ветка) переписывает историю удалённого\n"
        "репозитория: чужие коммиты пропадают, и вернуть их нечем (И-1). Обычный push проходит как прежде;\n"
        "отвергнут как не-ff — git fetch и rebase своей ветки, а не сила.\n"
        "Переписать решает владелец кнопкой на этот предмет, а команда — одна и с хэшами:\n"
        "  HARNESS_DATA_DELETE_WHY='<его слово>' git push --force-with-lease=<ветка>:<хэш вершины там> <удалённый> "
        "<хэш>:refs/heads/<ветка>\n" + просьба), False


def _канон_адреса(токен: str) -> str:
    """Адрес репозитория без способа доступа: `git@h:O/R.git`, `ssh://git@h/O/R`,
    `https://h/O/R` — один и тот же репозиторий. Сравнивается целиком, не подстрокой:
    соседний `R-other.git` — другой репозиторий."""
    остаток = re.sub(r"^[A-Za-z][A-Za-z0-9+.-]*://", "", токен.strip())
    остаток = re.sub(r"^[^@/]*@", "", остаток)
    найдено = re.match(r"^([^/:]+)(?::\d+)?[:/](.+)$", остаток)
    if not найдено:
        return остаток.removesuffix(".git").rstrip("/").lower()
    путь = найдено.group(2).strip("/").removesuffix(".git").rstrip("/")
    return f"{найдено.group(1).lower()}/{путь.lower()}"


def _токены_команды(cmd: str) -> list[str]:
    """Слова команды, в том числе внутри кавычек (`bash -c 'cd X; git push'`)."""
    return [т for т in re.split(r"""[\s'"`;&|()<>=]+""", cmd) if т]


def сеть_мимо_двери(cmd: str) -> str | None:
    """Причина отказа, если push уходит в общий репозиторий сети серверов руками.

    Ручной push в клон HarnessEvolution проходил сторож целиком: коммит уходил ко
    всем серверам без суда подписи и без закреплённого адреса. Суд и закреплённый
    адрес сидят в двери `scripts/evolution-net.py --отправить`; здесь только отказ,
    пропусков правило не добавляет. Клон и адрес — данные harness.conf; нет обоих
    ключей — молчим (у установки без сети серверов запрещать нечего).
    """
    if not (GIT_PUSH.search(cmd) or re.search(r"\bsend-pack\b|\balias\.[\w.-]+=!?\s*(?:git\s+)?(?:push|send-pack)\b", cmd)):
        return None
    данные = read_conf(os.environ.get("HARNESS_CONF") or HARNESS_CONF_PATH)
    сырой_клон = (данные.get("EVOLUTION_DIR") or "").strip()
    адрес = (данные.get("EVOLUTION_REMOTE_URL") or "").strip()
    if not сырой_клон and not адрес:
        return None
    клон = os.path.realpath(os.path.expanduser(сырой_клон)) if сырой_клон else ""

    def в_клоне(путь: str) -> bool:
        return bool(клон) and (путь == клон or путь.startswith(клон + os.sep))

    попал = None
    for звено in _звенья(cmd):
        push = _git_push_звено(звено)
        if push and (в_клоне(push["каталог"]) or (push["git_dir"] and в_клоне(push["git_dir"]))):
            попал = f"каталог клона «{клон}»"
    for токен in _токены_команды(cmd):
        if попал:
            break
        if в_клоне(os.path.expandvars(os.path.expanduser(токен))):
            попал = f"каталог клона «{клон}»"
        elif адрес and _канон_адреса(токен) == _канон_адреса(адрес):
            попал = f"адрес общего репозитория «{адрес}»"
    if not попал:
        return None
    return (
        f"Push в сеть серверов мимо двери: в команде назван {попал}. Общий\n"
        "репозиторий принимает ТОЛЬКО коммит, прошедший суд подписи и путей\n"
        "(у копии — только свою находку: --находка <файл> собирает коммит),\n"
        "и только fast-forward в main по закреплённому адресу — это делает\n"
        "дверь, а ручной push не судит ничего. Правильный путь:\n"
        "  python3 scripts/evolution-net.py --отправить <sha>"
    )


# Глобальные флаги git со значением отдельным словом (как в _git_push_звено).
_GIT_ФЛАГ_СО_ЗНАЧЕНИЕМ = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
# Флаги `git commit`, берущие значение следующим словом: значение — не путь.
_COMMIT_ДЛИННЫЕ_СО_ЗНАЧЕНИЕМ = {
    "--file", "--message", "--reuse-message", "--reedit-message", "--template", "--author",
    "--date", "--cleanup", "--fixup", "--squash", "--trailer",
}
# Короткие флаги со значением: приклеено, если за буквой есть текст, иначе — следующее слово.
_COMMIT_КОРОТКИЕ_СО_ЗНАЧЕНИЕМ = "FmCct"
_ЭКСПОРТ_ИНДЕКСА = {"export", "declare", "typeset"}


def _доводы_commit(звено: dict) -> list[str] | None:
    """Доводы звена `git [флаги] commit …` после слова commit; иначе None.

    Слово сравнивается целиком: `commit-tree` и `commit-graph` — другие команды.
    """
    argv = звено["argv"]
    if not argv or os.path.basename(argv[0]) != "git":
        return None
    i = 1
    while i < len(argv) and argv[i].startswith("-"):
        i += 2 if argv[i] in _GIT_ФЛАГ_СО_ЗНАЧЕНИЕМ else 1
    if i < len(argv) and argv[i] == "commit":
        return argv[i + 1:]
    return None


def _есть_путь_у_commit(доводы: list[str]) -> bool:
    """Назван ли путь: после `--`, позиционным словом или `--pathspec-from-file`."""
    i = 0
    while i < len(доводы):
        д = доводы[i]
        i += 1
        if д == "--":
            return i < len(доводы)
        if д.startswith("--pathspec-from-file"):
            return True
        if д.startswith("--"):
            i += 1 if д in _COMMIT_ДЛИННЫЕ_СО_ЗНАЧЕНИЕМ else 0
        elif д.startswith("-") and len(д) > 1:
            буквы = д[1:]
            где = next((k for k, б in enumerate(буквы) if б in _COMMIT_КОРОТКИЕ_СО_ЗНАЧЕНИЕМ), None)
            i += 1 if где is not None and где == len(буквы) - 1 else 0
        else:
            return True
    return False


def _экспортирует_индекс(звено: dict) -> bool:
    """Звено `export`/`declare -x`/`typeset -x`, среди слов которого имя GIT_INDEX_FILE (с `=` или без)."""
    argv = звено["argv"]
    if not argv or argv[0] not in _ЭКСПОРТ_ИНДЕКСА:
        return False
    флаги = [а for а in argv[1:] if а.startswith("-")]
    if argv[0] != "export" and not any("x" in ф for ф in флаги):
        return False
    return any(а.partition("=")[0] == "GIT_INDEX_FILE" for а in argv[1:])


def коммит_мимо_обёртки(cmd: str) -> str | None:
    """Причина отказа, если `git commit` идёт с личным индексом или путями мимо обёртки.

    `git commit -F` пишет текст в общий .git/COMMIT_EDITMSG и перечитывает его после хука
    commit-msg; при личном индексе и при путях index.lock у каждого свой, и сосед подменяет
    сообщение. Обёртка держит общий замок и сверяет сообщение после. Обычный коммит без
    путей и личного индекса сторож пропускает: его сериализует общий index.lock.
    Звенья разбирает `_звенья`; нагрузки `bash -c`/`eval` судит рекурсия check().
    """
    индекс_экспортирован = False
    for звено in _звенья(cmd):
        индекс_экспортирован = индекс_экспортирован or _экспортирует_индекс(звено)
        доводы = _доводы_commit(звено)
        if доводы is None:
            continue
        if "GIT_INDEX_FILE" in звено["env"] or индекс_экспортирован or _есть_путь_у_commit(доводы):
            return (
                "Коммит с личным индексом или путями — только обёрткой:\n"
                "  bash scripts/git-commit-locked.sh -F <файл> -- <пути>\n"
                "(общий .git/COMMIT_EDITMSG: сосед подменяет сообщение).\n"
                "Личный индекс — переменной\n"
                "перед обёрткой: GIT_INDEX_FILE=<личный> bash scripts/git-commit-locked.sh -F -"
            )
    return None


def имена_продукта() -> list[str]:
    """Имена продукта из harness.conf: каталог и прозвища. Нет ключей — пусто."""
    данные = read_conf(os.environ.get("HARNESS_CONF") or HARNESS_CONF_PATH)
    имена = [(данные.get("PRODUCT_DIR") or "").strip().strip("/").split("/")[-1]]
    имена += (данные.get("PRODUCT_ALIASES") or "").split()
    return [имя for имя in имена if имя]


# Сигнал, по которому служба перечитывает настройки и продолжает работать.
_REREAD_SIGNAL = r"(?i:(?:SIG)?(?:HUP|USR1|USR2)|1|10|12)"
_REREAD_KILL = r"kill\s+(?:-s[\s=]*|--signal[\s=]\s*)[\"']?" + _REREAD_SIGNAL + r"(?![\w-])(?![^;|&\n]*\s(?:-s|--signal))"
_STOP_VERB = rf"docker\s+(?:container\s+)?(?!{_REREAD_KILL})(?:stop|rm|kill)\b"
_CONTAINER_LIST = r"\bdocker\s+(?:container\s+)?(?:ps|ls|list)\b"
_STATEMENT_END = re.compile(r"\|\||&&|[;\n]|(?<![>|&])&(?![>&])")
_LOOP_HEAD = re.compile(r"(?:^|[|({]|\b(?:do|then|else))\s*(?:for|while|until)\s")
# Имена, которым фраза даёт значение: присваивание в позиции команды, цикл for, read и mapfile.
_NAMES_SET = re.compile(r"(?:^|[|({]|\b(?:do|then|else|export|local|readonly|declare)\b)\s*(\w+)\+?=|\bfor\s+(\w+)\s+in\b"
                        r"|\b(?:read|mapfile|readarray)\s+(?:-\S+\s+)*(\w[\w \t]*)")


def _stopped_selection(text: str, target: str, listing: str = _CONTAINER_LIST) -> re.Match | None:
    """Выборка контейнеров с `target`, которую гасит docker stop|rm|kill; None — такой нет.

    Команда читается по фразам. Имя, получившее значение во фразе с выборкой или с уже помеченным именем,
    помечено; получившее другое — снова своё. Гашение — глагол, чьи доводы (прямо или через xargs) берутся
    из выборки либо из помеченного имени. Вход цикла (`done < <(…)`) читает его голова."""
    if not re.search(_STOP_VERB, text):
        return None
    selection = re.compile(listing + r".*?" + target)
    statements, loops, fed_by = _STATEMENT_END.split(text), [], {}
    for i, statement in enumerate(statements):
        if _LOOP_HEAD.search(statement):
            loops.append(i)
        elif re.match(r"\s*done\b", statement) and loops:
            fed_by[loops.pop()] = statement
    marked: dict[str, re.Match] = {}

    def sources(part: str) -> list[tuple[int, re.Match]]:
        return [(m.start(), m) for m in selection.finditer(part)] + [
            (m.start(), marked[m[1]]) for m in re.finditer(r"\$\{?(\w+)", part) if m[1] in marked]

    for i, statement in enumerate(statements):
        found = sources(statement)
        for verb in re.finditer(_STOP_VERB, statement) if found else ():
            for start, origin in found:
                if start > verb.end() and "|" not in statement[verb.end():start] or (
                        start < verb.start() and re.search(r"\|.*\bxargs\b", statement[start:verb.start()])):
                    return origin
        found = found or sources(fed_by.get(i, ""))
        for name in " ".join(filter(None, itertools.chain(*_NAMES_SET.findall(statement)))).split():
            if found:
                marked[name] = found[0][1]
            else:
                marked.pop(name, None)
    return None


def гашение_по_выборке(cmd: str) -> str | None:
    """Причина отказа, если контейнеры продукта гасятся ВЫБОРКОЙ по имени.

    Выкат и откат гасят и поднимают продукт сами; выборка `docker ps | grep X |
    xargs docker kill` кладёт боевую витрину, и поднять её некому. Граница имени
    `(?![\\w-])`, не `\\b`: `\\b` стоит и между «X» и «-», и свой стенд `X-stand`
    судился бы как продукт. Кавычки не гасим: фильтр `--filter "name=X"` живёт
    именно в них.
    """
    текст = heredoc_вырезан(cmd)
    # Выборка ПО ОБРАЗУ задевает всех его потомков: тестовый `docker run` и
    # боевая служба собраны из одного образа, имя продукта тут не граница
    # (находка sample-35 09.12: прод лежал 5 минут). Поэтому — при любом продукте.
    if _stopped_selection(текст, r"(?:ancestor=|\{\{\s*\.Image\s*\}\})"):
        return (
            "Гашение контейнеров по выборке ОБРАЗА: боевая служба собрана из того же\n"
            "образа, выборка гасит и её, а поднять её некому. Свой контейнер называй\n"
            "и гаси по его имени:\n"
            "  docker run --name <своё> … ; docker stop <своё>\n"
            "  docker run --cidfile <файл> … ; docker stop \"$(cat <файл>)\""
        )
    имена = имена_продукта()
    if not имена:
        return None
    имя = "(?<![\\w-])(?:" + "|".join(re.escape(n) for n in имена) + ")(?![\\w-])"
    найдено = _stopped_selection(текст, имя)
    if not найдено:
        return None
    return (
        f"Гашение контейнеров по выборке с именем продукта «{re.search(имя, найдено.group(0)).group(0)}»:\n"
        "выкат и откат гасят и поднимают его сами, а выборка оставляет боевой\n"
        "сервис лежать, и поднять его некому. Нужно:\n"
        "  ./scripts/deploy.sh\n"
        "Свой стенд называй иначе (<имя>-stand) — он этим правилом не задет."
    )


def путь_продукта() -> str:
    """Каталог продукта на машине (PRODUCT_PATH из harness.conf); нет ключа — пусто."""
    return (read_conf(os.environ.get("HARNESS_CONF") or HARNESS_CONF_PATH).get("PRODUCT_PATH") or "").strip()


def _имя_compose(имя: str) -> str:
    """Имя проекта так, как его нормализует compose: строчные, только [a-z0-9_-]."""
    return re.sub(r"[^a-z0-9_-]", "", имя.lower())


def _проект_compose_боевой(опции: dict[str, list[str]], звено: dict, имена: set[str], путь: str) -> bool:
    """Явное имя проекта судится только именем: свой стенд из файла продукта зовётся иначе.
    Без имени compose берёт каталог проекта — он боевой по имени или по месту."""
    явное = (опции.get("-p") or [звено["env"].get("COMPOSE_PROJECT_NAME", "")])[-1]
    if явное:
        return _имя_compose(явное) in имена
    каталог = звено["каталог"]
    файлы = опции.get("-f") or \
        [ф for ф in звено["env"].get("COMPOSE_FILE", "").split(":") if ф]
    места_файлов = [os.path.dirname(_реальный_путь(файл, каталог)) for файл in файлы]
    if опции.get("--project-directory"):
        место = _реальный_путь(опции["--project-directory"][-1], каталог)
    else:
        место = места_файлов[0] if файлы else каталог
    # Имя проекта compose берёт из `name:` любого файла: файл продукта, названный вторым, ведёт к нему же.
    return (_имя_compose(os.path.basename(место)) in имена
            or bool(путь) and any(_внутри(где, os.path.realpath(путь)) for где in (место, *места_файлов)))


def _protected_projects() -> set[str]:
    """Проекты compose из PROTECTED_PROJECTS: ключ рядом с именами продукта, но гейт чистоты его не читает."""
    listed = read_conf(os.environ.get("HARNESS_CONF") or HARNESS_CONF_PATH).get("PROTECTED_PROJECTS") or ""
    return {name for raw in re.split(r"[\s,]+", listed) if (name := _имя_compose(raw))}


def подъём_продукта_мимо_двери(cmd: str) -> str | None:
    """Ручной `docker compose up|pull` боевого проекта — причина отказа или None.

    Подъём и подкачка образа — часть выката: deploy.sh делает их после ворот, с тегом
    и автооткатом. Ручной up поднимает непроверенное, pull подменяет образ под живой
    службой, и откатить это некому. Продукт не объявлен — правило молчит.
    """
    имена = {_имя_compose(и) for и in имена_продукта()} | _protected_projects()
    путь = путь_продукта()
    if not имена and not путь:
        return None
    for звено in _звенья(cmd):
        разбор = _compose(звено["argv"])
        if not разбор or разбор[1][:1] not in (["up"], ["pull"]):
            continue
        if _проект_compose_боевой(разбор[0], звено, имена, путь):
            return (
                f"Ручной «docker compose {разбор[1][0]}» боевого проекта продукта — выкат мимо двери\n"
                "(И-2): выкат только ./scripts/deploy.sh (ворота, тег, автооткат).\n"
                "Свой стенд поднимай под своим именем: docker compose -p <имя>-stand …"
            )
    return None


@functools.lru_cache(maxsize=1)
def copy_ban_rows() -> tuple:
    """Запреты самой копии (реестр guard-bans и его слой). Не прочитались — след, а не отказ."""
    said = io.StringIO()
    try:
        import copy_layer
        with contextlib.redirect_stderr(said):
            rows = tuple(copy_layer.load_registry("guard-bans")["запреты"] or ())
    except Exception as e:
        log_fail_open("запреты копии не прочитаны", repr(e))
        return ()
    if said.getvalue():
        log_fail_open("запреты копии не прочитаны", said.getvalue().strip())
    return rows


def copy_ban(visible: str) -> str | None:
    """Запрет, который добавила копия, или None. Судит после запретов пакета и снять их не может."""
    for row in copy_ban_rows():
        try:
            if re.search(row["образец"], visible, re.MULTILINE):
                return f"{row.get('причина') or 'причина не названа'}\n(запрет этой копии «{row['имя']}»)"
        except (re.error, KeyError, TypeError) as e:
            log_fail_open(f"битый запрет копии {row!r}", repr(e))
    return None


def pack_bans(cmd: str) -> str | None:
    """Запрет от УСТАНОВЛЕННОЙ возможности или None.

    Возможность (harness/vozmozhnosti/<id>/) может принести свои запреты файлом
    `запреты.list`: строки «РЕГЭКСП<TAB>СООБЩЕНИЕ». Читаются только у тех
    возможностей, у которых стоит метка `.установлено`, — пока набор не
    поставлен, сторож этих строк не видит и лишних запретов не появляется.
    Это тот же принцип, что у скилов возможностей: механизм, а не намерение.

    Fail-open со следом: битый регэксп, нечитаемый файл, отсутствие каталога —
    команда проходит, причина уходит в guard_exceptions.log. Сломанный
    дополнительный запрет не имеет права останавливать работу.
    """
    project_dir = read_conf().get("PROJECT_DIR", "")
    if not project_dir:
        return None
    root = os.path.join(project_dir, "harness", "vozmozhnosti")
    if not os.path.isdir(root):
        return None
    try:
        packs = sorted(os.listdir(root))[:20]  # потолок: сторож бежит на каждой команде
    except OSError as e:
        log_fail_open("не читается каталог возможностей", repr(e))
        return None
    for pack in packs:
        list_path = os.path.join(root, pack, "запреты.list")
        if not os.path.isfile(os.path.join(root, pack, ".установлено")):
            continue
        if not os.path.isfile(list_path):
            continue
        try:
            lines = open(list_path, encoding="utf-8").read().splitlines()[:50]
        except OSError as e:
            log_fail_open(f"не читается {list_path}", repr(e))
            continue
        for n, line in enumerate(lines, 1):
            if not line.strip() or line.lstrip().startswith("#") or "\t" not in line:
                continue
            pattern, _, message = line.partition("\t")
            try:
                if re.search(pattern, cmd, re.MULTILINE):
                    return (message.replace("\\n", "\n")
                            + f"\n(запрет возможности «{pack}», строка {n} запреты.list)")
            except re.error as e:
                log_fail_open(f"битый регэксп в {list_path}:{n}", repr(e))
                continue
    return None
