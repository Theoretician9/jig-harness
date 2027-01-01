#!/usr/bin/env python3
"""Библиотека процессов харнеса: исключения выключателя и строки crontab.

Один модуль, чтобы форма строки крона жила в одном месте: её пишут и
доустановка (install-new.py), и установщик пакета, и живая правка
wrap-crontab. Три копии формата отстали бы друг от друга молча.

CLI (первым доводом любой команды — --package-only: слой установки и замер, файлы агента,
не читаются; с ним зовёт root, у которого id становятся правилами sudo и юнитами):
  process_library.py exempt <id>  rc 0 — процесс исключён из выключателя, 1 — нет
  process_library.py cron-lines <system-jobs.yaml> <проект> <журналы>
      строки crontab всех заданий реестра, по одной в строке (для USTANOVIT.sh)
  process_library.py checks-service <id>   rc 0 — запись идёт службой потока проверок
  process_library.py checks-ids            id таких записей, по одному в строке
  process_library.py runs-when-off <id>    rc 0 — запуск идёт и при выключателе off
      (исключение или запись службы проверок): один старт python на вопрос обёртки
  process_library.py checks-units <каталог> <проект> <журналы> <пользователь>
      пишет harness-checks.slice и пары harness-<id>.service/.timer; потолки —
      из $HARNESS_CONF (CHECKS_CPU_WEIGHT, CHECKS_CPU_QUOTA, CHECKS_MEMORY_HIGH, CHECKS_MEMORY_MAX),
      память — не выше доли ОЗУ машины (_MEMORY_SHARE)
  process_library.py wrap-crontab [--вход <файл>] [--выход <файл>]
      переписывает СВОИ необёрнутые строки crontab в обёрнутые; без --вход
      читает и пишет живой crontab (копия до правки — в $LOG_DIR или /tmp).
  process_library.py carry-own <прежний json проекта> <json пакета> <json прежней сборки | ->
      свои записи копии — в слой установки (зовёт раскладка до замены файла)

Слой установки: записи, которые принадлежат машине, а не пакету (чужие
контейнеры и т.п.), лежат в JSON того же вида по пути ключа PROCESS_LIBRARY_LOCAL
из harness.conf. Файла нет — реестр как есть; есть — записи добавляются, а при
том же id заменяют пакетные. Поле «механизмы» того же файла — паспорта своих
механизмов копии (вид записи mechanisms.yaml): их читают судьи библиотеки
процессов и сроков присмотра вместе с реестром пакета.

Замер нагрузки (доля_нагрузки.замер) — данные машины: process-dispatcher --в-библиотеку
пишет его в $LOG_DIR/process-library-measure.json, registry() накладывает поверх описания.

Двери проб: HARNESS_PROCESS_LIBRARY — путь к YAML библиотеки (расписание,
выключатель), HARNESS_PROCESS_LIBRARY_JSON — путь к JSON (свойства процессов),
HARNESS_PROCESS_LIBRARY_LOCAL — путь к слою установки, HARNESS_PROCESS_MEASURE — путь к замеру.
"""
import os
import re
import sys
import time
from pathlib import Path

WRAPPER = "scripts/run-background.sh"
# Поле времени cron: цифры, звёздочка, шаг, список, диапазон.
_ПОЛЯ_ЗАДАНИЯ = ("расписание", "прежние_расписания", "команда", "журнал", "если_задан", "равно")
_ПОЛЕ_ВРЕМЕНИ = re.compile(r"^[0-9*/,\-]+$")
# Признак записи JSON: её гонит служба systemd, а не крон, и выключатель её не гасит.
CHECKS_SIGN = "служба-проверок"
CHECKS_SLICE = "harness-checks.slice"
# Директива среза -> ключ harness.conf с её значением.
_CHECKS_CEILINGS = {
    "CPUWeight": "CHECKS_CPU_WEIGHT",
    "CPUQuota": "CHECKS_CPU_QUOTA",
    "MemoryHigh": "CHECKS_MEMORY_HIGH",
    "MemoryMax": "CHECKS_MEMORY_MAX",
}
# harness.conf пишет агент, а срез — юнит root: в него идёт только число с единицей или слово systemd.
_CEILING_VALUE = re.compile(r"[0-9]+(\.[0-9]+)?[%KMGT]?|idle|infinity")
PACKAGE_ONLY = False   # ставит довод --package-only
# Верх потолка памяти — доля ОЗУ: образец писан под 23 ГБ, и на машине в 7 ГБ его 8G не
# срабатывал никогда — раньше приходили своп и OOM-убийца.
_MEMORY_SHARE = {"MemoryHigh": 0.70, "MemoryMax": 0.85}
_DOW_NAMES = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _корень() -> Path:
    # Раскладка проекта и пакета разные: ищем вверх каталог, где лежит harness/config.
    начало = Path(__file__).resolve()
    for каталог in начало.parents:
        if (каталог / "harness" / "config").is_dir():
            return каталог
    return начало.parents[2]


def _каталог_конфигов() -> Path:
    # В пакете корень — сам каталог harness, в проекте — каталог над ним.
    начало = Path(__file__).resolve()
    for каталог in начало.parents:
        if (каталог / "config" / "system-jobs.yaml").is_file():
            return каталог / "config"
    return _корень() / "harness" / "config"


def _прочитать_yaml(путь: Path) -> dict:
    # Быстрый разбор взят у самого yaml, не у yaml_fast: файл исполняет установщик под root, и каждый
    # сосед, которого он читает, стал бы ещё одним файлом, которому root доверяет.
    import yaml
    загрузчик = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    return yaml.load(Path(путь).read_text(encoding="utf-8"), Loader=загрузчик) or {}


def load(path=None) -> dict:
    путь = path or os.environ.get("HARNESS_PROCESS_LIBRARY") or _каталог_конфигов() / "process-library.yaml"
    return _прочитать_yaml(Path(путь))


# Каталог агента доступен ему на запись, /etc/harness/ — нет: поэтому слой лежит здесь.
LOCAL_LAYER_KEY = "PROCESS_LIBRARY_LOCAL"
LOCAL_LAYER_NAME = "agent/process-library.local.json"


def local_layer_path() -> Path:
    # Путь слоя нужен и чтению, и пробам; держим его в одном месте, чтобы ключ конфига и дверь не расходились.
    путь = os.environ.get("HARNESS_PROCESS_LIBRARY_LOCAL") or _checks_conf().get(LOCAL_LAYER_KEY)
    return Path(путь or f"{_config().корень()}/{LOCAL_LAYER_NAME}")


def with_local_layer(library: dict) -> dict:
    """Новая библиотека: записи слоя установки заменяют пакетные по id или дописываются.
    Слой правит человек руками, а читают его и крон, и панель: битый слой не должен
    ронять их трейсбеком на каждом запуске, поэтому — строка в stderr и реестр пакета."""
    import json
    путь = local_layer_path()
    try:
        документ = json.loads(путь.read_text(encoding="utf-8"))
        слой = {запись["id"]: запись for запись in layer_records(документ)}
    except FileNotFoundError:
        return library
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        print(f"process_library: слой установки {путь} не прочитан ({type(error).__name__}: {error}) — "
              "беру реестр пакета без слоя", file=sys.stderr)
        return library
    слитые = [слой.pop(запись["id"], запись) for запись in library.get("процессы") or []]
    return {**library, "процессы": слитые + list(слой.values())}


def local_mechanisms() -> list:
    """Паспорта своих механизмов копии — поле «механизмы» слоя установки, вид записи тот
    же, что в mechanisms.yaml. Паспорт в файле пакета затирает обновление (копия сети,
    19.11.2026), а слой раскладка не трогает. Файла нет — пусто; битый — строка в stderr."""
    import json
    путь = local_layer_path()
    try:
        паспорта = json.loads(путь.read_text(encoding="utf-8")).get("механизмы") or []
    except FileNotFoundError:
        return []
    except (OSError, ValueError, AttributeError) as error:
        print(f"process_library: слой установки {путь} не прочитан ({type(error).__name__}: {error}) — "
              "своих механизмов нет", file=sys.stderr)
        return []
    return [п for п in паспорта if isinstance(п, dict)]


def local_mechanisms_place() -> str:
    """Где копия держит паспорт своего механизма — для текста отказа судей."""
    return f"поле «механизмы» слоя установки {local_layer_path()} (ключ {LOCAL_LAYER_KEY})"


MEASURE_NAME = "process-library-measure.json"


def measure_path(logs=None) -> Path:
    # Замер — данные машины: учтённый файл пакета, переписанный демоном, держал дерево
    # копии грязным неделями (копия сети 16.11.2026). Файл пакета несёт только описание.
    путь = os.environ.get("HARNESS_PROCESS_MEASURE")
    return Path(путь) if путь else Path(logs or _config().log_dir()) / MEASURE_NAME


def read_measure(path: Path) -> dict:
    """{id: замер} из данных установки; файла нет или он битый — пусто (панель покажет замер описания)."""
    import json
    try:
        замеры = json.loads(path.read_text(encoding="utf-8")).get("процессы")
    except (OSError, ValueError, AttributeError):
        return {}
    return замеры if isinstance(замеры, dict) else {}


def with_measure(library: dict, path=None) -> dict:
    """Копия библиотеки, где «доля_нагрузки.замер» записи взят из данных установки, если он там есть."""
    замеры = read_measure(path or measure_path())
    записи = [{**r, "доля_нагрузки": {**r["доля_нагрузки"], "замер": замеры[r["id"]]}}
              if r.get("id") in замеры and isinstance(r.get("доля_нагрузки"), dict) else r
              for r in library.get("процессы") or []]
    return {**library, "процессы": записи}


def layer_records(документ) -> list:
    if not isinstance(документ, dict) or not isinstance(документ.get("процессы") or [], list):
        raise ValueError("верхний уровень — не объект с «процессы»-списком")
    return документ.get("процессы") or []


def own_records(old: dict, package: dict, baseline: dict) -> list:
    """Записи прежнего файла проекта, которых нет ни в пакете, ни в прежней сборке пакета, —
    свои процессы копии: её агент вносит их туда по слову судьи. Запись прежней сборки,
    которой нет в новой, пакет снял; «снят …» не переносится — её процесса уже нет."""
    known = {r["id"] for r in (package.get("процессы") or []) + (baseline.get("процессы") or [])}
    return [r for r in old.get("процессы") or []
            if r.get("id") not in known and not str(r.get("статус", "")).startswith("снят")]


def add_to_local_layer(records: list, path: Path) -> list:
    """Дописать в слой установки записи, которых в нём нет по id → id дописанных.
    Битый слой не переписывается: ValueError (его правит человек, байты его)."""
    import json
    try:
        документ = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        документ = {"процессы": []}
    стоят = {запись["id"] for запись in layer_records(документ)}
    новые = [запись for запись in records if запись["id"] not in стоят]
    if новые:
        документ["процессы"] = (документ.get("процессы") or []) + новые
        path.parent.mkdir(parents=True, exist_ok=True)
        черновик = path.with_name(path.name + ".layout-tmp")
        черновик.write_text(json.dumps(документ, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(черновик, path)
    return [запись["id"] for запись in новые]


def _user() -> str:
    import pwd
    return pwd.getpwuid(os.getuid()).pw_name


def _cli_carry_own(old_path: str, package_path: str, baseline_path: str) -> int:
    """Раскладка кладёт пакетный process-library.json поверх проектного: свои записи копии
    переезжают в слой установки до замены. Прежней сборки нет (пакет не в git) — своя запись
    неотличима от снятой пакетом: слой не пишется, снятые записи названы строкой."""
    import json
    try:
        old = json.loads(Path(old_path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return 0
    package = json.loads(Path(package_path).read_text(encoding="utf-8"))
    путь = local_layer_path()
    if baseline_path == "-":
        чужие = own_records(old, package, {})
        if чужие:
            print(f"  process-library.json: записи не из пакета сняты ({', '.join(r['id'] for r in чужие)}) — "
                  f"прежней сборки пакета нет, своя запись неотличима от снятой; копия файла — в архиве "
                  f"раскладки, свои процессы держите в слое установки {путь}")
        return 0
    свои = own_records(old, package, json.loads(Path(baseline_path).read_text(encoding="utf-8")))
    if not свои:
        return 0
    # Стенд с образцом harness.conf назвал бы слой живой машины: без своей двери слой не пишется.
    if os.environ.get("HARNESS_SELFTEST") == "1" and not os.environ.get("HARNESS_PROCESS_LIBRARY_LOCAL"):
        print(f"  process-library.json: свои записи ({', '.join(r['id'] for r in свои)}) не перенесены — "
              "стенд без двери HARNESS_PROCESS_LIBRARY_LOCAL")
        return 0
    try:
        дописаны = add_to_local_layer(свои, путь)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as беда:
        # Строка — причина отказа раскладки для владельца: что не перенесено, почему и чем открыть.
        print(f"свои записи библиотеки процессов ({', '.join(r['id'] for r in свои)}) не перенесены "
              f"в слой установки {путь}: {type(беда).__name__}: {беда} — проект не тронут; откройте "
              f"каталог слоя на запись (sudo install -d -o {_user()} {путь.parent}) или задайте "
              f"{LOCAL_LAYER_KEY} в harness.conf и повторите обновление")
        return 1
    print(f"  свои записи библиотеки процессов — в слое установки {путь}: "
          f"{', '.join(r['id'] for r in свои)} (дописано {len(дописаны)})")
    return 0


def registry(path=None) -> dict:
    # Свойства процессов (класс, запуск, механизмы, доля нагрузки) живут в JSON, расписание — в YAML.
    import json
    путь = path or os.environ.get("HARNESS_PROCESS_LIBRARY_JSON") or _каталог_конфигов() / "process-library.json"
    package = json.loads(Path(путь).read_text(encoding="utf-8"))
    return package if PACKAGE_ONLY else with_measure(with_local_layer(package))


def mechanisms_by_file() -> dict:
    """файл → запись механизма: «что делает» процесса без своего «зачем» берётся оттуда."""
    import yaml
    путь = Path(os.environ.get("HARNESS_USTROJSTVO") or _каталог_конфигов() / "mechanisms.yaml")
    try:
        записи = _прочитать_yaml(путь)["механизмы"]
    except (OSError, KeyError, TypeError, yaml.YAMLError):
        return {}
    return {запись["файл"]: запись for запись in записи if isinstance(запись, dict) and запись.get("файл")}


def what_it_does(record: dict, mechanisms=None) -> str:
    """«Зачем» процесса одним правилом для панели и картины режима: поле записи, а без него —
    «роль» механизма по его `механизмы`/`файлы`."""
    if mechanisms is None:
        mechanisms = mechanisms_by_file()
    механизм = next((mechanisms[путь] for путь in [*(record.get("механизмы") or []), *(record.get("файлы") or [])]
                     if путь in mechanisms), {})
    return " ".join(str(record.get("зачем") or механизм.get("роль") or "").split())


def is_exempt(process_id: str, path=None) -> bool:
    try:
        исключения = (load(path).get("выключатель") or {}).get("исключения") or []
    except (OSError, ValueError):
        return False
    return any(запись.get("id") == process_id for запись in исключения)


def jobs(path=None) -> list:
    """Задания крона в форме system-jobs. Без довода — из `процессы:` библиотеки:
    записи без расписания (sentinel живёт под таймером) заданиями не считаются.
    С доводом — реестр в прежней форме (`задания:` system-jobs.yaml): так зовёт
    USTANOVIT.sh пакета."""
    if path:
        return _прочитать_yaml(Path(path)).get("задания") or []
    return [{"имя": имя, **{поле: запись[поле] for поле in _ПОЛЯ_ЗАДАНИЯ if поле in запись}}
            for имя, запись in (load().get("процессы") or {}).items() if "расписание" in запись]


def checks_ids(path=None) -> list:
    """id записей с признаком «служба-проверок» — по JSON, расписание живёт в YAML."""
    return [запись["id"] for запись in registry(path).get("процессы") or []
            if запись.get("запуск") == CHECKS_SIGN]


def _calendar_field(spec: str, first=0, names=None) -> str:
    """Поле крона → поле OnCalendar. first — первое значение поля: «*/n» у systemd
    не принимается и пишется «<first>/n»; у дня месяца и месяца отсчёт с 1.
    Дни недели (names) раскрываются в список имён: диапазон «0-2» через воскресенье
    у systemd не склеивается, а список даёт те же срабатывания, что в кроне."""
    def one(part):
        body, sep, step = part.partition("/")
        if names:
            low, _, high = body.partition("-")
            return ",".join(names[i] for i in range(int(low), int(high or low) + 1))
        if body == "*" and step:
            body = str(first)
        return body.replace("-", "..") + sep + step
    return ",".join(one(part) for part in spec.split(","))


def on_calendar(cron: str) -> str:
    """Пять полей крона → OnCalendar. Крон при заданных днях месяца и недели
    срабатывает по любому из них, у systemd это И: такое расписание не переводим."""
    minute, hour, dom, month, dow = cron.split()
    if dom != "*" and dow != "*":
        raise ValueError(f"расписание «{cron}»: день месяца и день недели вместе в systemd значат иное")
    if "/" in dow:
        raise ValueError(f"расписание «{cron}»: шаг в дне недели не переводится")
    day = "" if dow == "*" else _calendar_field(dow, names=_DOW_NAMES) + " "
    return (f"{day}*-{_calendar_field(month, 1)}-{_calendar_field(dom, 1)} "
            f"{_calendar_field(hour)}:{_calendar_field(minute)}:00")


# Как запускается запись без расписания крона — словами владельцу.
_START_WORDS = {
    "хук": "при событии сессии (хук)", "служба": "постоянно", "контейнер": "постоянно",
    "загрузка": "при загрузке сервера", "таймер": "по таймеру systemd",
    "служба-проверок": "по таймеру службы проверок",
    "вызов-модели": "по ходу работы сессии", "агент-сессии": "по ходу работы сессии",
    "команда-сессии": "по ходу работы сессии",
}
_DOW_WORDS = ("воскресеньям", "понедельникам", "вторникам", "средам", "четвергам", "пятницам", "субботам", "воскресеньям")


def _plural(count: int, forms: tuple) -> str:
    """forms: (1, 2-4, 5+) — «минута, минуты, минут»."""
    if count % 100 in range(11, 15) or count % 10 not in range(1, 5):
        return forms[2]
    return forms[0] if count % 10 == 1 else forms[1]


def _step(field: str):
    """«*/n» → n, иначе None."""
    return int(field[2:]) if re.fullmatch(r"\*/\d+", field) else None


def _number(field: str) -> bool:
    return re.fullmatch(r"\d{1,2}", field) is not None


def _minute(field: str) -> bool:
    return _number(field) and int(field) < 60


def schedule_words(cron, start=None) -> str:
    """Расписание крона словами; без расписания — по виду запуска. Что не разобрано —
    сама строка с пометкой «как в кроне»: молчать или падать на чужой строке нельзя."""
    if not cron:
        return _START_WORDS.get(start, "по событию")
    fields = str(cron).split()
    if len(fields) == 5 and fields[3] == "*":
        minute, hour, dom, _, dow = fields
        if (minute, hour, dom, dow) == ("*", "*", "*", "*"):
            return "каждую минуту"
        if _step(minute) and (hour, dom, dow) == ("*", "*", "*"):
            return f"каждые {_step(minute)} {_plural(_step(minute), ('минуту', 'минуты', 'минут'))}"
        if _minute(minute) and (hour, dom, dow) == ("*", "*", "*"):
            return f"каждый час в :{int(minute):02d}"
        if _minute(minute) and _step(hour) and (dom, dow) == ("*", "*"):
            return f"каждые {_step(hour)} {_plural(_step(hour), ('час', 'часа', 'часов'))} в :{int(minute):02d}"
        if _minute(minute) and _number(hour) and int(hour) < 24:
            clock = f"{int(hour):02d}:{int(minute):02d}"
            if (dom, dow) == ("*", "*"):
                return f"каждый день в {clock}"
            if dom == "*" and re.fullmatch(r"[0-7]", dow):
                return f"по {_DOW_WORDS[int(dow)]} в {clock}"
            if _number(dom) and dow == "*":
                return f"{int(dom)}-го числа каждого месяца в {clock}"
    return f"{cron} (как в кроне)"


def _config():
    # Под `python3 -I` каталога скрипта в sys.path нет.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import config
    return config


def _checks_conf() -> dict:
    config = _config()
    return config.из_файла(config.путь_harness_conf())


def _total_memory_mb() -> int:
    return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // 1024 ** 2


def _ceiling(directive: str, value: str, memory_mb: int) -> str:
    """Значение директивы среза. Память больше доли ОЗУ (infinity — тоже) срезается до доли;
    меньшее значение и проценты systemd остаются как в конфиге. Неразобранный размер — отказ:
    молча пропущенный, он обошёл бы долю."""
    share = _MEMORY_SHARE.get(directive)
    if share is None or re.fullmatch(r"\d+(\.\d+)?%", value):
        return value
    size = re.fullmatch(r"(\d+(?:\.\d+)?)([KMGT]?)", value)
    if not (size or value == "infinity"):
        raise ValueError(f"{_CHECKS_CEILINGS[directive]}=«{value}»: нужен размер (6G, 20.5G), проценты или infinity")
    limit = int(memory_mb * share)
    asked = float(size[1]) * 1024 ** " KMGT".index(size[2] or " ") if size else float("inf")
    return value if asked <= limit * 1024 ** 2 else f"{limit}M"


def checks_units(project: str, logs: str, user: str, conf=None, memory_mb=None) -> dict:
    """{имя файла: текст} среза и пар service+timer. Расписание и команда — из
    библиотеки, потолки — из harness.conf; ключа нет — ошибка, а не молчаливое
    умолчание: потолок, выбранный тут, разошёлся бы с конфигом."""
    conf = _checks_conf() if conf is None else conf
    нет = [ключ for ключ in _CHECKS_CEILINGS.values() if not conf.get(ключ)]
    if нет:
        raise KeyError(f"в harness.conf нет ключей потолка: {', '.join(нет)}")
    odd = [f"{key}=«{conf[key]}»" for key in _CHECKS_CEILINGS.values() if not _CEILING_VALUE.fullmatch(conf[key])]
    if odd:
        raise ValueError(f"в harness.conf потолок — не число с единицей: {', '.join(odd)}")
    memory_mb = _total_memory_mb() if memory_mb is None else memory_mb
    ceilings = "".join(f"{директива}={_ceiling(директива, conf[ключ], memory_mb)}\n"
                       for директива, ключ in _CHECKS_CEILINGS.items())
    units = {CHECKS_SLICE: ("[Unit]\nDescription=Поток проверок харнеса: общий потолок ядер и памяти\n\n"
                            f"[Slice]\n{ceilings}")}
    processes = load().get("процессы") or {}
    for pid in checks_ids():
        запись = processes[pid]
        calendar = on_calendar(запись["расписание"])
        units[f"harness-{pid}.service"] = (
            f"[Unit]\nDescription=Харнес: {pid} (поток проверок)\n\n"
            "[Service]\nType=oneshot\n"
            f"User={user}\nSlice={CHECKS_SLICE}\n"
            # Журнал открывает оболочка агента, а не systemd: StandardOutput=append
            # открывался до смены пользователя, и новый файл выходил root:root —
            # демон, пишущий в него по имени, падал «Permission denied».
            f"ExecStart=/bin/sh -c 'exec {project}/{WRAPPER} {pid} -- {project}/{запись['команда']}"
            f" >>{logs}/{запись['журнал']} 2>&1'\n")
        units[f"harness-{pid}.timer"] = (
            f"[Unit]\nDescription=Харнес: расписание {pid}\n\n"
            f"[Timer]\nOnCalendar={calendar}\n"
            "Persistent=false\n"
            f"Unit=harness-{pid}.service\n\n"
            "[Install]\nWantedBy=timers.target\n")
    return units


def _выключено_ключом(job: dict, conf: dict) -> bool:
    import config
    return config.job_gated_off(job, conf)


def cron_line(job: dict, project: str, logs: str) -> str:
    return (f"{job['расписание']}  {project}/{WRAPPER} {job['имя']} -- "
            f"{project}/{job['команда']} >>{logs}/{job['журнал']} 2>&1")


def cron_lines(project: str, logs: str, conf=None, jobs_list=None) -> list:
    """Строки crontab заданий. conf (словарь или текст harness.conf): задание с
    пустым `если_задан` не ставится; conf=None — ставятся все (установщик пакета
    сверяет crontab со всем реестром). Сам выключатель состав не меняет: строки
    стоят всегда, гасит ключ."""
    if isinstance(conf, str):
        import config
        conf = config.из_текста(conf)
    checks = checks_ids()
    return [cron_line(job, project, logs)
            for job in (jobs() if jobs_list is None else jobs_list)
            if job["имя"] not in checks
            if conf is None or not _выключено_ключом(job, conf)]


def split_cron_line(line: str):
    """(приставка, время, команда, хвост) или None, если это не строка задания.

    Приставка — ведущий `#` с необязательной меткой («#ВЫКЛ-0511 »); хвост —
    перенаправление вывода со своими пробелами. Строка собирается обратно
    конкатенацией, чужие байты не теряются."""
    m = re.match(r"^(\s*#\s*(?:[^\s0-9*@/,\-]\S*\s+)?)(.*)$", line, re.S)
    приставка, остаток = (m.group(1), m.group(2)) if m else ("", line)
    закомментирована = bool(m)
    if закомментирована:
        поля = остаток.split(None, 5) if not остаток.startswith("@") else остаток.split(None, 1)
        время_полей = 1 if остаток.startswith("@") else 5
        if len(поля) < время_полей + 1 or not all(
                _ПОЛЕ_ВРЕМЕНИ.match(п) for п in поля[:время_полей] if not п.startswith("@")):
            return None
    elif line.strip() == "":
        return None
    if остаток.startswith("@"):
        m2 = re.match(r"^(@\S+\s+)(.*)$", остаток, re.S)
    else:
        m2 = re.match(r"^((?:\S+\s+){5})(.*)$", остаток, re.S)
    if not m2:
        return None
    время, остаток = m2.group(1), m2.group(2)
    m3 = re.match(r"^(.*?)(\s*>>?.*)?$", остаток, re.S)
    команда, хвост = m3.group(1), m3.group(2) or ""
    return приставка, время, команда.strip(), хвост


def wrap_crontab(text: str, project: str, job_list=None) -> tuple:
    """(новый текст, сколько строк обёрнуто). Оборачиваются только строки,
    чья команда ЦЕЛИКОМ равна `<project>/<команда>` известного задания."""
    известные = {" ".join(f"{project}/{j['команда']}".split()): j
                 for j in (jobs() if job_list is None else job_list)}
    итог, обёрнуто = [], 0
    for строка in text.splitlines(keepends=True):
        тело = строка.rstrip("\n")
        разбор = split_cron_line(тело)
        задание = известные.get(" ".join(разбор[2].split())) if разбор else None
        if not задание:
            итог.append(строка)
            continue
        приставка, время, команда, хвост = разбор
        новая = f"{приставка}{время}{project}/{WRAPPER} {задание['имя']} -- {команда}{хвост}"
        итог.append(новая + строка[len(тело):])
        обёрнуто += 1
    return "".join(итог), обёрнуто


def _cli_wrap(argv: list) -> int:
    # subprocess — только здесь: вопрос обёртки (runs-when-off) идёт на каждый запуск при off.
    import subprocess
    вход = выход = None
    i = 0
    while i < len(argv):
        if argv[i] == "--вход" and i + 1 < len(argv):
            вход = argv[i + 1]; i += 2
        elif argv[i] == "--выход" and i + 1 < len(argv):
            выход = argv[i + 1]; i += 2
        else:
            print(f"wrap-crontab: неизвестный довод {argv[i]}", file=sys.stderr)
            return 2
    проект = os.environ.get("PROJECT_DIR") or str(_корень())
    if вход:
        было = Path(вход).read_text(encoding="utf-8")
    else:
        готово = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=30)
        было = готово.stdout if готово.returncode == 0 else ""
    стало, число = wrap_crontab(было, проект)
    if выход:
        Path(выход).write_text(стало, encoding="utf-8")
    elif not вход and число:
        копия = Path(os.environ.get("LOG_DIR") or "/tmp") / f"crontab.before-wrap-{time.strftime('%Y%m%d-%H%M%S')}"
        копия.write_text(было, encoding="utf-8")
        sys.path.insert(0, str(Path(__file__).resolve().parent))   # под python3 -I каталога скрипта нет
        import schedule_guard
        беда = schedule_guard.refusal()
        готово = None if беда else subprocess.run(["crontab", "-"], input=стало, text=True,
                                                  capture_output=True, timeout=30)
        if беда or готово.returncode != 0:
            print(f"wrap-crontab: crontab не записан: {беда or готово.stderr.strip()}", file=sys.stderr)
            return 1
        print(f"wrap-crontab: копия до — {копия}")
    print(f"wrap-crontab: обёрнуто строк {число}")
    return 0


def main(argv: list) -> int:
    global PACKAGE_ONLY
    if argv[:1] == ["--package-only"]:
        PACKAGE_ONLY, argv = True, argv[1:]
    if len(argv) == 2 and argv[0] == "exempt":
        return 0 if is_exempt(argv[1]) else 1
    if len(argv) == 4 and argv[0] == "cron-lines":
        print("\n".join(cron_lines(argv[2], argv[3], None, jobs(argv[1]))))
        return 0
    if len(argv) == 2 and argv[0] == "checks-service":
        return 0 if argv[1] in checks_ids() else 1
    if len(argv) == 2 and argv[0] == "runs-when-off":
        return 0 if is_exempt(argv[1]) or argv[1] in checks_ids() else 1
    if len(argv) == 2 and argv[0] == "gated-off":
        job = next((j for j in jobs() if j["имя"] == argv[1]), {})
        return 0 if _выключено_ключом(job, _checks_conf()) else 1
    if argv == ["checks-ids"]:
        print("\n".join(checks_ids()))
        return 0
    if len(argv) == 5 and argv[0] == "checks-units":
        каталог = Path(argv[1])
        каталог.mkdir(parents=True, exist_ok=True)
        for имя, текст in checks_units(argv[2], argv[3], argv[4]).items():
            (каталог / имя).write_text(текст, encoding="utf-8")
        return 0
    if argv and argv[0] == "wrap-crontab":
        return _cli_wrap(argv[1:])
    if len(argv) == 4 and argv[0] == "carry-own":
        return _cli_carry_own(*argv[1:])
    print("process_library.py [--package-only] exempt <id> | cron-lines <реестр> <проект> <журналы> | checks-service <id> | "
          "checks-ids | checks-units <каталог> <проект> <журналы> <пользователь> | wrap-crontab [--вход Ф] [--выход Ф] | "
          "carry-own <прежний> <пакет> <прежняя сборка|-> | runs-when-off <id> | gated-off <id>",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
