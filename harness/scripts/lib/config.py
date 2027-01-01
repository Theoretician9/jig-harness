"""Чтение shell-конфига харнеса — ОДНО место на все гейты и приборы.

Ревью 10.09.2026: функция чтения LOG_DIR из install.conf была скопирована за
одну смену четыре раза (три копии байт в байт), и ни одна не понимала
HARNESS_INSTALL_CONF — из-за чего самотест журнала пропусков подменял свой же
глобал лямбдой, чтобы не писать в боевой каталог.

Не source: гейту нельзя исполнять чужой код, ему нужны только значения.
"""
import datetime
import os
import re
import stat
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def корень() -> str:
    """Корень установки: HARNESS_HOME → /etc/harness, если есть → ~/.harness.

    Та же функция, что `konf_koren` в config.sh, и порядок тот же. Половину
    правила закрыть нельзя: 21.09.2026 корень завели в bash-загрузчике, а
    питоновские гейты и панель продолжали читать `/etc/harness` строкой — на
    чужой машине bash нашёл бы конфиг в доме пользователя, а python в том же
    харнесе отчитался бы «конфига нет» и взял умолчания (тот же разрыв, что
    ревью 12.09 нашло у защиты окружения, F1-gen-07).
    """
    из_окружения = os.environ.get("HARNESS_HOME")
    if из_окружения:
        return из_окружения
    if Path("/etc/harness").is_dir():
        return "/etc/harness"
    return str(Path(os.environ.get("HOME") or "/root") / ".harness")


def _места(корень_установки: str, state: str = "") -> dict:
    """Места харнеса, выведенные из корня, — ОДНО место на python-половину.

    До 21.09.2026 строки «/var/log/harness» и «/var/lib/harness» были зашиты в
    30 питоновских читателях как умолчание `os.environ.get("LOG_DIR", …)`.
    Корень состояния назван отдельным ключом, остальное выводится из него:
    новое место состояния — строка здесь, а не путь в каждом читателе.

    `state` передаётся УЖЕ разрешённым (окружение, затем файл): первая редакция
    читала STATE_DIR только из окружения, и названный в конфиге корень
    состояния в вывод не попадал — heartbeat уезжал под корень конфигов. Поймал
    самотест на больном случае «наша машина: конфиги в /etc, состояние в /var».
    """
    state = state or f"{корень_установки}/state"
    return {
        "LOG_DIR": f"{корень_установки}/log",
        "STATE_DIR": state,
        "HEARTBEAT_DIR": f"{state}/heartbeat",
        "PANEL_STATE_DIR": f"{state}/panel-state",
        "INSTALL_STEPS_DIR": f"{state}/install-steps",
        "SECRETS_DIR": f"{state}/secrets",
    }


def корень_машины() -> str:
    """Корень установки МИМО HARNESS_HOME — для тех, кто решает про право.

    Тот же смысл, что у `konf_iz_fajla`: сторожу инварианта и входу в панель
    окружение не хозяин. Вход панели берёт отсюда паспорт: путь задаёт машина,
    а не вызывающий (ревью безопасности 13.09.2026, F-sec-01 — иначе
    подставленная переменная уводит «кто владелец» в чужой каталог).
    """
    if Path("/etc/harness").is_dir():
        return "/etc/harness"
    return str(Path(os.environ.get("HOME") or "/root") / ".harness")


def корень_двери(файл_двери: str) -> str:
    """Корень паспорта ДВЕРИ — то же правило, что `konf_dveri_puti` в config.sh.

    Дверь (клиент runner шлёт код проекта по адресу из паспорта) окружению не верит, кроме одной
    явной двери стенда: HARNESS_DOOR_STAND_HOME — только если сама дверь (realpath) лежит вне
    PROJECT_DIR паспорта машины, то есть это копия в стенде, а не настоящее дерево. Без
    python-половины стенд клиента был бы невозможен, а своя проверка в клиенте разошлась бы с bash.
    """
    машина = корень_машины()
    стенд = os.environ.get("HARNESS_DOOR_STAND_HOME")
    if стенд:
        проект = из_файла(f"{машина}/install.conf").get("PROJECT_DIR", "").rstrip("/")
        if not проект or not (os.path.realpath(файл_двери) + "/").startswith(проект + "/"):
            return стенд
    return машина


def путь_install_conf() -> str:
    return os.environ.get("HARNESS_INSTALL_CONF") or f"{корень()}/install.conf"


def путь_harness_conf() -> str:
    return os.environ.get("HARNESS_CONF") or f"{корень()}/harness.conf"


def release_dir_on(door: str | None = None) -> bool:
    """Включена ли папка версии. Ключ — только из файла: RELEASE_DIR=1 в окружении переехал бы, а записи
    копии остались бы не перенесёнными. door — файл двери: ей окружение не назовёт и другого файла."""
    path = f"{корень_двери(door)}/harness.conf" if door else путь_harness_conf()
    return из_файла(path).get("RELEASE_DIR") == "1"


def корень_дерева(откуда: str | None = None):
    """Каталог, внутри которого лежит `harness/config` — корень установки.

    Зачем функция. Один и тот же скрипт живёт в ДВУХ раскладках: в пакете он в
    `harness/scripts/`, после раскладки — в `scripts/` корня проекта. Жёсткое
    `parent.parent` верно ровно в одной из них, и 12.09.2026 это выстрелило
    пять раз за смену: путь `harness/harness/config`, молча пропущенные пробы
    самотеста, красный гейт. Поиск вверх по дереву верен в обеих.
    """
    from pathlib import Path as _Path
    начало = _Path(откуда or __file__).resolve()
    for каталог in [начало, *начало.parents]:
        if (каталог / "harness" / "config").is_dir():
            return каталог
    return начало.parent.parent


def из_текста(текст: str) -> dict:
    """KEY="value" → словарь из уже прочитанного текста конфига.

    Отдельно от `из_файла`, потому что у некоторых читателей текст уже на
    руках: писатель ключей сравнивает прежнее значение с новым в том же
    содержимом, которое собирается переписать. Своя регулярка на этот случай
    была одной из десяти копий (ревизия лаконичности 12.09.2026).
    """
    итог: dict = {}
    for строка in текст.splitlines():
        m = re.match(r"""\s*([A-Z][A-Z0-9_]*)\s*=\s*("[^"]*"|'[^']*'|[^#\s]*)""", строка)
        if m:
            сырое = m.group(2)
            итог[m.group(1)] = сырое[1:-1] if сырое[:1] in "\"'" else сырое
    return итог


def из_файла(путь: str) -> dict:
    """KEY="value" → словарь СТРОГО из названного файла.

    Ни умолчаний, ни слоя окружения: тому, кто судит установку (сторож И-3,
    сборщик публичного дерева, гейт чистоты), окружение не хозяин — иначе
    подставленная переменная заставляет его судить не тот проект и отвечать
    «чисто» (правило смены 12.09.2026, см. config.sh: konf_iz_fajla).
    """
    try:
        return из_текста(Path(путь).read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return {}     # файла нет — пустой словарь (гейт не падает)


def sample_value(key: str) -> str:
    """Значение ключа в образце harness.conf — умолчание для копии, где ключ закомментирован или пуст."""
    sample = корень_дерева() / "harness" / "config" / "harness.conf"
    values = из_файла(str(sample))
    if not values.get(key):
        raise KeyError(f"{key}: нет ни в конфиге, ни в образце {sample}")
    return values[key]


# Заголовки блоков статуса и запасной потолок: их делят сборщик (status-report.py)
# и сторож канала (check-channel-messages.py), чтобы они не расходились.
STATUS_HEADERS = ("✅ СДЕЛАНО", "🔄 ДЕЛАЕТСЯ", "⏭ ДАЛЬШЕ")
STATUS_FALLBACK_CEILING = 1400


def status_ceiling(values: dict) -> int:
    """Потолок статуса из ключа STATUS_STRUCT_MAX_CHARS; ключа нет — запасной."""
    raw = str(values.get("STATUS_STRUCT_MAX_CHARS") or "")
    return int(raw) if raw.isdigit() and int(raw) > 0 else STATUS_FALLBACK_CEILING


def конфиг(путь: str | None = None) -> dict:
    """KEY="value" → словарь. HARNESS_INSTALL_CONF переопределяет путь."""
    путь = путь or путь_install_conf()
    итог = из_файла(путь)
    # ОКРУЖЕНИЕ СТАРШЕ ФАЙЛА — то же правило, что у config.sh. Без этого проба,
    # задающая PROJECT_DIR или LOG_DIR, играла на боевом у девяти питоновских
    # гейтов: bash-половину правила закрыли, python-половину нет (ревью кода
    # 12.09.2026, F1-gen-07). Пустое значение окружения значит «не задано».
    for ключ in list(итог):
        if os.environ.get(ключ):
            итог[ключ] = os.environ[ключ]
    # Места — ПОСЛЕ файла и окружения, и только те, что ими не названы:
    # умолчание, поставленное выше, неотличимо от значения окружения и делает
    # ключ конфига мёртвым ([[default-above-loader-kills-setting]]).
    места = _места(корень(), os.environ.get("STATE_DIR") or итог.get("STATE_DIR", ""))
    for ключ, значение in места.items():
        if not итог.get(ключ):
            итог[ключ] = os.environ.get(ключ) or значение
    return итог


def час_владельца(unix: int, формат: str = "%H:%M") -> str:
    """«HH:MM» момента в поясе ВЛАДЕЛЬЦА (OWNER_TZ), а не машины: на свежем VPS пояс обычно UTC,
    и владелец прочёл бы час, которого у него нет. Пояс не назван или неизвестен — пояс машины.

    Через общий загрузчик (окружение старше файла): `source harness.conf` в демоне ключи не
    экспортирует, и питоновский помощник их не увидел бы ([[default-above-loader-kills-setting]]).
    """
    момент = datetime.datetime.fromtimestamp(unix, datetime.timezone.utc)
    пояс = str(конфиг(путь_harness_conf()).get("OWNER_TZ") or "").strip()
    try:
        return момент.astimezone(ZoneInfo(пояс) if пояс else None).strftime(формат)
    except (ZoneInfoNotFoundError, ValueError):
        return момент.astimezone().strftime(формат)


def активная_линия() -> str:
    """Над каким направлением карты работаем: харнес, продукт или пусто.

    Один судья на всех: то же чтение было скопировано дословно в приёмку,
    прибор очереди и страницу состояния — вместе с `import re as _re` внутри
    тела (ревизия лаконичности 12.09.2026). Пустая строка значит «над всем».
    Окружение старше файла — правило то же, что у остального конфига.
    """
    из_окружения = os.environ.get("HARNESS_ACTIVE_LINE")
    if из_окружения is not None:
        return из_окружения
    return из_файла(путь_harness_conf()).get("ACTIVE_LINE", "")


def job_mark(job: dict) -> str:
    """Метка задания system-jobs.yaml — имя скрипта из команды: два режима
    одного демона (с ключом и без) пишут одну метку."""
    command = str(job.get("команда", "")).split()
    return re.sub(r"\.(sh|py)$", "", Path(command[0]).name) if command else str(job.get("имя", ""))


def job_gated_off(job: dict, values: dict) -> bool:
    """Задание выключено своим ключом: `если_задан` пуст, а при `равно` — не равен ему.

    `равно` нужно ключу-выключателю с явным «0»: непустой «0» не должен включать.
    """
    key = job.get("если_задан")
    if not key:
        return False
    value = values.get(key)
    return value != str(job["равно"]) if "равно" in job else not value


def switched_off_marks(jobs: list, values: dict) -> set:
    """Метки заданий, выключенных ключом конфига `если_задан` (см. job_gated_off).

    Такое задание не ставится в расписание и не получает срока метки: сторож
    продукта на машине без продукта запускался 2 016 раз в неделю впустую
    (замер О7 28.10.2026), а срок без строки крона — ложное «МЁРТВ». Судят
    одинаково доустановка (что ставить) и сверка сроков (что требовать).
    """
    return {job_mark(job) for job in jobs
            if job_gated_off(job, values)}


def log_dir() -> str:
    return конфиг()["LOG_DIR"]


def live_check_trace_root() -> str:
    """Корень следов живой проверки: весь вывод произвольной команды не должен
    лежать в репозитории. Ключ пуст — каталог под LOG_DIR."""
    return (os.environ.get("LIVE_CHECK_TRACE_ROOT")
            or из_файла(путь_harness_conf()).get("LIVE_CHECK_TRACE_ROOT")
            or os.path.join(log_dir(), "живая-проверка"))


def live_check_task_dir(состояние) -> Path:
    """Каталог следов приборов живой проверки ЭТОЙ установки.

    Имя — ключ «каталог_следов» её состояния (live-check-state.yaml), а не код:
    код едет в публичную сборку, и id карточки установки в нём краснил замок
    сборки. Заготовка состояния ключа не несёт — копия пишет в нейтральный
    каталог, как прибор и проба."""
    import yaml                                           # noqa: PLC0415 — нужен только здесь
    try:
        данные = yaml.safe_load(Path(состояние).read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        данные = {}
    return Path(live_check_trace_root()) / (данные.get("каталог_следов") or "живая-проверка")


def purge_root() -> str:
    """Корень замороженных каталогов сноса (root): ключ PURGE_ROOT; пусто — машинный
    каталог рядом с состоянием, не под ним — его пишет root, а не установка."""
    return из_файла(путь_harness_conf()).get("PURGE_ROOT") or "/var/lib/harness-purge"


def heartbeat_dir() -> str:
    return конфиг()["HEARTBEAT_DIR"]


def install_steps_dir() -> str:
    return конфиг()["INSTALL_STEPS_DIR"]


def secrets_dir() -> str:
    return конфиг()["SECRETS_DIR"]


def panel_state_dir() -> str:
    return конфиг()["PANEL_STATE_DIR"]


def agent_state_dir() -> str:
    """Запасное место состояния агента — под PANEL_STATE_DIR: на копиях STATE_DIR
    принадлежит root, и запись «был живым», сеть эволюции, каталог аккаунтов падали
    Permission denied (находки sample-35, CF, sample-29). panel-state установщик отдаёт агенту
    на шаге 1 — новых прав root не нужно. Та же строка — agent_state_dir в config.sh."""
    return os.path.join(panel_state_dir(), "agent-state")


def check_agent_state_dir() -> None:
    """panel-state — 2770 agent:harness-panel без sticky-бита: пользователь панели может
    переименовать agent-state и подложить свой. От файлов внутри зависят защита сторожа
    от rmi живого образа, цель отката и ключ смены — каталог не агента или открытый
    группе не судим и не пишем. Каталога нет — проверять нечего, его заведёт писатель."""
    path = agent_state_dir()
    if not os.path.lexists(path):
        return
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise PermissionError(f"каталог состояния агента {path} не агента или открыт группе/прочим "
                              f"(владелец uid {st.st_uid}, права {stat.S_IMODE(st.st_mode):o}): отказ")


def agent_state_path(name: str) -> str:
    """Место состояния `name` выбирается каталогом целиком, чтобы файлы одного состояния
    (profiles.json и state.json, evolution-net.json и его lock) не расщепились: прежнее
    $STATE_DIR/name, если агент туда пишет (каталог — он сам, файл — его родитель);
    иначе agent-state. Ничего не переносится (И-1): когда STATE_DIR копии станет агенту
    писаемым, выбор сам вернётся на прежнее место. Та же строка — в config.sh."""
    old = os.path.join(конфиг()["STATE_DIR"], name)
    probe = old if os.path.isdir(old) else os.path.dirname(old)
    if os.access(probe, os.W_OK | os.X_OK):
        return old
    check_agent_state_dir()
    return os.path.join(agent_state_dir(), name)


def make_agent_state_dir() -> str:
    """Каталог агента создаёт писатель. 0700: panel-state — setgid-каталог группы панели,
    а ей ни ключи аккаунтов, ни запись «был живым», по которой откат ставит образ, не нужны."""
    path = agent_state_dir()
    os.makedirs(path, mode=0o700, exist_ok=True)
    check_agent_state_dir()
    return path


def version_file() -> str:
    """Версию пишет обновление от имени агента, а STATE_DIR принадлежит root:
    место — каталог состояния панели (агентский, панель его и читает)."""
    return os.environ.get("HARNESS_VERSION_FILE") or os.path.join(panel_state_dir(), "версия-харнеса")


def backup_dir() -> Path:
    """Каталог копий — из ключа BACKUP_DIR, умолчания нет.

    Умолчание здесь стало бы второй дверью: ключ в файле был бы мёртв, а
    раскладка при отсутствии файла писала бы архив в живой каталог копий.
    Окружение старше файла только над ключом, который в файле есть.
    """
    значение = конфиг(путь_harness_conf()).get("BACKUP_DIR", "")
    if not значение:
        raise LookupError(f"ключ BACKUP_DIR пуст в {путь_harness_conf()}")
    return Path(значение)

# Каталог кода продукта — ДАННЫЕ установки, а не знание харнеса о чужом
# проекте. Живёт в harness.conf (пороги механики), а не в install.conf
# (паспорт установки), поэтому путь отдельный.
#
# Владелец 12.09.2026 велел проверить, что харнес очищен от имени продукта.
# Имя чужого продукта в коде общего инструмента — и утечка, и поломка у того,
# у кого продукт называется иначе: гейт импортов искал корни по вшитому имени
# и на другой установке не нашёл бы ничего, промолчав.


def product_dir() -> str:
    """Каталог кода продукта, либо "" — продукта нет (первая установка)."""
    return конфиг(путь_harness_conf()).get("PRODUCT_DIR", "")


# Каталог стартового пакета — ДАННЫЕ установки. Путь, вшитый по одной машине,
# у нового владельца ведёт в пустоту, и проверка, которая его читает, молча
# судит по несуществующему дереву — замок чистоты публичной сборки 14.09.2026
# назвал два таких места. Домашний каталог собирается из имени агента, взятого
# в паспорте: имя пользователя — тоже данные, а не знание кода.


def katalog_paketa() -> Path:
    """Пакет-источник: окружение → STARTER_DIR → конвенция по AGENT_USER."""
    из_окружения = os.environ.get("HARNESS_STARTER")
    if из_окружения:
        return Path(из_окружения)
    названный = конфиг(путь_harness_conf()).get("STARTER_DIR", "").strip()
    if названный:
        return Path(названный)
    агент = из_файла(путь_install_conf()).get("AGENT_USER", "").strip() or "agent"
    return Path(f"/home/{агент}/starter/STARTER-PACKAGE")


def _selftest() -> int:
    """Больные случаи разбора. Модуль стал общим для всех читателей конфига
    (ревизия лаконичности 12.09.2026 свела сюда десять своих регулярок), и
    молчаливая ошибка здесь теперь молчит везде сразу."""
    import tempfile

    from selftest_cases import Cases
    случаи = Cases()
    проба = случаи.check

    проба("простая пара", {"A": "1"}, из_текста("A=1\n"))
    проба("значение в кавычках без них и есть значение", {"B": "два слова"},
          из_текста('B="два слова"\n'))
    проба("хвостовой комментарий отброшен", {"C": "3"}, из_текста("C=3   # почему\n"))
    проба("строка-комментарий не ключ", {}, из_текста("# A=1\n"))
    проба("нижний регистр не конфиг харнеса", {}, из_текста("abc=1\n"))
    проба("пробелы вокруг знака равенства", {"D": "4"}, из_текста("  D = 4\n"))
    # БОЛЬНОЙ СЛУЧАЙ: значение с решёткой ВНУТРИ кавычек — не комментарий.
    проба("решётка внутри кавычек уцелела", {"E": "цвет#1"}, из_текста('E="цвет#1"\n'))

    with tempfile.TemporaryDirectory() as врем:
        файл = Path(врем) / "install.conf"
        файл.write_text('LOG_DIR="/своё/лог"\nPROJECT_DIR=/своё/код\n', encoding="utf-8")
        проба("из_файла читает строго файл", "/своё/лог",
              из_файла(str(файл))["LOG_DIR"])
        проба("нет файла — пустой словарь, а не отказ", {},
              из_файла(str(Path(врем) / "нет-такого")))

        прежний = os.environ.get("LOG_DIR")
        try:
            os.environ["LOG_DIR"] = "/из/окружения"
            проба("окружение старше файла", "/из/окружения",
                  конфиг(str(файл))["LOG_DIR"])
            os.environ["LOG_DIR"] = ""
            проба("пустое окружение значит «не задано»", "/своё/лог",
                  конфиг(str(файл))["LOG_DIR"])
        finally:
            os.environ.pop("LOG_DIR", None)
            if прежний is not None:
                os.environ["LOG_DIR"] = прежний

        прежняя = os.environ.get("HARNESS_ACTIVE_LINE")
        try:
            os.environ["HARNESS_ACTIVE_LINE"] = "проба"
            проба("активная линия: окружение старше файла", "проба", активная_линия())
            os.environ["HARNESS_ACTIVE_LINE"] = ""
            проба("пустая линия — законный ответ «над всем»", "", активная_линия())
        finally:
            os.environ.pop("HARNESS_ACTIVE_LINE", None)
            if прежняя is not None:
                os.environ["HARNESS_ACTIVE_LINE"] = прежняя

    проба("ключ образца прочитан", True, sample_value("DEVMAP_SUMMARY_MAX").isdigit())
    try:
        отказ = f"вернул {sample_value('NO_SUCH_KEY')!r}"
    except KeyError as беда:
        отказ = "NO_SUCH_KEY" in str(беда)
    проба("ключа нет и в образце — отказ с именем ключа, а не тишина", True, отказ)

    проба("корень дерева найден по harness/config", True,
          (Path(корень_дерева()) / "harness" / "config").is_dir())

    # ── корень установки: python-половина того же правила, что в config.sh ──
    # Снимаются все ключи, которые судят случаи ниже: окружение старше файла, и
    # унаследованный ключ (поезд выпуска экспортирует PROJECT_DIR среза) отвечал
    # бы вместо конфига чужого дома.
    прежние = {к: os.environ.get(к) for к in
               ("HARNESS_HOME", "HARNESS_INSTALL_CONF", "PROJECT_DIR", *_места("").keys())}
    try:
        for к in прежние:
            os.environ.pop(к, None)
        with tempfile.TemporaryDirectory() as чужой:
            # БОЛЬНОЙ СЛУЧАЙ: чужая машина, корень задан переменной. Пока путь
            # /etc/harness был зашит строкой, python читал конфиг не оттуда,
            # куда его положила установка, и молча брал умолчания.
            os.environ["HARNESS_HOME"] = чужой
            Path(чужой, "install.conf").write_text('PROJECT_DIR="/из-чужого-дома"\n',
                                                   encoding="utf-8")
            проба("корень из переменной: конфиг читается оттуда", "/из-чужого-дома",
                  конфиг().get("PROJECT_DIR"))
            проба("места от корня, когда конфиг молчит",
                  (f"{чужой}/log", f"{чужой}/state/heartbeat", f"{чужой}/state/secrets"),
                  (log_dir(), heartbeat_dir(), secrets_dir()))
            # Корень состояния назван — места едут за ним (наша машина: конфиги
            # в /etc/harness, состояние в /var/lib/harness).
            Path(чужой, "install.conf").write_text('STATE_DIR="/свой/двор"\n',
                                                   encoding="utf-8")
            проба("heartbeat и panel-state едут за STATE_DIR",
                  ("/свой/двор/heartbeat", "/свой/двор/panel-state"),
                  (heartbeat_dir(), panel_state_dir()))
            # И обратное: место, названное поимённо, старше вывода из STATE_DIR.
            Path(чужой, "install.conf").write_text(
                'STATE_DIR="/свой/двор"\nHEARTBEAT_DIR="/поимённо"\n', encoding="utf-8")
            проба("поимённое место старше вывода из STATE_DIR", "/поимённо",
                  heartbeat_dir())
            # Окружение старше файла и для мест — иначе проба играет на боевом.
            os.environ["LOG_DIR"] = "/из/окружения"
            проба("окружение старше файла и для мест", "/из/окружения", log_dir())
    finally:
        for к, v in прежние.items():
            os.environ.pop(к, None)
            if v is not None:
                os.environ[к] = v

    # ── корень двери: python-половина konf_dveri_puti (config.sh) ──
    # Больной случай — дверь в настоящем дереве: HARNESS_DOOR_STAND_HOME увёл бы её паспорт
    # (адрес runner, ключ) туда, куда назовёт вызывающий.
    прежние = {к: os.environ.get(к) for к in ("HARNESS_DOOR_STAND_HOME", "HARNESS_HOME")}
    try:
        проект_машины = из_файла(f"{корень_машины()}/install.conf").get("PROJECT_DIR", "")
        with tempfile.TemporaryDirectory() as стенд:
            os.environ.pop("HARNESS_DOOR_STAND_HOME", None)
            os.environ["HARNESS_HOME"] = стенд
            проба("корень двери: HARNESS_HOME не подменяет паспорт машины", корень_машины(),
                  корень_двери(f"{стенд}/scripts/remote-run.py"))
            os.environ["HARNESS_DOOR_STAND_HOME"] = стенд
            проба("корень двери: копия вне PROJECT_DIR машины верит стенду", стенд,
                  корень_двери(f"{стенд}/scripts/remote-run.py"))
            проба("БОЛЬНОЙ СЛУЧАЙ корень двери: дверь в дереве машины стенду не верит",
                  корень_машины() if проект_машины else стенд,
                  корень_двери(f"{проект_машины.rstrip('/')}/scripts/remote-run.py"))
            проба("корень двери: соседний каталог с тем же началом имени — вне дерева", стенд,
                  корень_двери(f"{проект_машины.rstrip('/')}-копия/scripts/remote-run.py"))
    finally:
        for к, v in прежние.items():
            os.environ.pop(к, None)
            if v is not None:
                os.environ[к] = v

    проба("корень по умолчанию — /etc/harness, пока он есть",
          "/etc/harness" if Path("/etc/harness").is_dir()
          else str(Path(os.environ.get("HOME") or "/root") / ".harness"),
          корень())

    # ── backup_dir(): one door to the backup directory, no default ──
    # The sick case is «no file»: a default /var/backups/harness would answer a
    # path there, and the layout would write the archive into the live directory.
    def backup_dir_outcome():
        try:
            return ("путь", backup_dir())
        except LookupError as refusal:
            return ("LookupError", str(refusal))

    def refused_naming(conf_path: str):
        outcome = backup_dir_outcome()
        if outcome[0] != "LookupError":
            return outcome
        return (outcome[0], "ключ BACKUP_DIR пуст в" in outcome[1], conf_path in outcome[1])

    saved = {k: os.environ.get(k) for k in ("HARNESS_CONF", "BACKUP_DIR")}
    try:
        with tempfile.TemporaryDirectory() as stand:
            conf = Path(stand) / "harness.conf"
            conf.write_text('BACKUP_DIR="/стенд/копии"\n', encoding="utf-8")
            os.environ["HARNESS_CONF"] = str(conf)
            os.environ["BACKUP_DIR"] = ""
            проба("backup_dir: ключ файла — путь", ("путь", Path("/стенд/копии")),
                  backup_dir_outcome())
        with tempfile.TemporaryDirectory() as stand:
            missing = str(Path(stand) / "нет-такого.conf")
            os.environ["HARNESS_CONF"] = missing
            os.environ["BACKUP_DIR"] = ""
            проба("БОЛЬНОЙ СЛУЧАЙ backup_dir: файла нет — отказ с путём, умолчания нет",
                  ("LookupError", True, True), refused_naming(missing))
        with tempfile.TemporaryDirectory() as stand:
            conf = Path(stand) / "harness.conf"
            conf.write_text('BACKUP_DIR=""\nLOG_DIR="/стенд/лог"\n', encoding="utf-8")
            os.environ["HARNESS_CONF"] = str(conf)
            os.environ["BACKUP_DIR"] = ""
            проба("backup_dir: ключ пуст — тот же отказ", ("LookupError", True, True),
                  refused_naming(str(conf)))
        with tempfile.TemporaryDirectory() as stand:
            conf = Path(stand) / "harness.conf"
            conf.write_text('BACKUP_DIR="/стенд/копии"\n', encoding="utf-8")
            os.environ["HARNESS_CONF"] = str(conf)
            os.environ["BACKUP_DIR"] = "/из/окружения"
            проба("backup_dir: окружение старше ключа файла", ("путь", Path("/из/окружения")),
                  backup_dir_outcome())
            os.environ["BACKUP_DIR"] = ""
            проба("backup_dir: пустое окружение — значение файла",
                  ("путь", Path("/стенд/копии")), backup_dir_outcome())
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v

    # Пакет ищется одним правилом: STARTER_DIR, взятый мимо katalog_paketa()/konf_katalog_paketa(),
    # не видит HARNESS_STARTER, и в поезде проверка судит живой пакет вместо среза. Читатель
    # опознаётся по тексту, а не по одной форме: словарь из файла, регулярка по тексту конфига,
    # bash-умолчание `${STARTER_DIR:-`; все .py и .sh в scripts/, включая lib.
    формы = [re.compile(р) for р in (
        r"из_файла\([^\n]*\)\s*(?:\.get\(\s*|\[\s*)[\"']STARTER_DIR",
        r"STARTER_DIR\\s\*=",
        r"\$\{STARTER_DIR:-")]

    def читает_мимо(текст: str) -> bool:
        return any(ф.search(текст) for ф in формы)

    for форма, образец in (
            ("из_файла(...)[ключ]", 'x = из_файла(п)["STARTER_DIR"]\n'),
            ("из_файла(...).get", "x = из_файла(п).get('STARTER_DIR', '')\n"),
            ("регулярка по тексту конфига", "re.match(r'\\s*STARTER_DIR\\s*=\\s*(.*)', строка)\n"),
            ("bash-умолчание", 'P="${STARTER_DIR:-$HOME/starter}"\n')):
        проба(f"читатель мимо искателя опознан: {форма}", True, читает_мимо(образец))
    проба("через искатель — не читатель мимо", False,
          читает_мимо('P="$(konf_katalog_paketa)"\nx = config.katalog_paketa()\n'))

    # Долг поимённо и со сроком годности: имя, которое больше так не читает, прикрыло бы будущий
    # возврат читателя в этот же файл. Два теста читают пакет сами; publish.sh публикует В живой
    # пакет (цель хода), а не судит его. Сами искатели не судятся.
    долг = {"test_panel_install.py", "test_evolution_net.py", "publish.sh"}
    искатели = {"config.py", "config.sh"}
    читатели = [п for п in sorted(Path(__file__).resolve().parent.parent.rglob("*"))
                if п.is_file() and п.suffix in (".py", ".sh") and п.name not in искатели]
    мимо = {п.name for п in читатели if читает_мимо(п.read_text(encoding="utf-8"))}
    проба("пакет — через искатель: STARTER_DIR мимо него не читает ни одна проверка (.py и .sh)",
          (True, set()), (bool(читатели), мимо - долг))
    проба("долг свеж: каждое имя долга всё ещё читает пакет мимо искателя", set(), долг - мимо)

    print(f"SELFTEST: {'зелёный' if случаи.ok else 'КРАСНЫЙ'} ({случаи.paths} путей; "
          "среди них больной случай «решётка внутри кавычек»)")
    return 0 if случаи.ok else 1


if __name__ == "__main__":
    import sys
    sys.exit(_selftest() if "--selftest" in sys.argv else print(__doc__) or 0)
