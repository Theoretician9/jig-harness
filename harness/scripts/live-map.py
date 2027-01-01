#!/usr/bin/env python3
"""live-map.py — сборщик снимка живой карты процесса работы.

Зачем. Владелец видит в браузере, где в системе идут события, как ходят
данные между частями, где нагрузка и кто сейчас работает. Сборщик раз в
минуту (демон под кроном) пишет `$PANEL_STATE_DIR/live-map.json`; панель его
только отдаёт. Образец формата — scripts/fixtures/live-map/snapshot-v1.json.

Откуда что берётся (своих журналов событий и замеров сборщик не заводит; журнал
запусков live-map пишет events.run, и в ленту событий он не идёт):
- события — журналы из journals.yaml через events.iter_journal_events;
- объект и связь события — таблица harness/config/live-map.yaml;
- исполнители — общий судья живых living_helpers.py, название задачи — из dev-map.yaml.

Режимы: без доводов — демон; `--один-снимок [--отчёт]` — один снимок и выход;
`--selftest` — сверка таблицы объектов и связей с journals.yaml.
"""
import ast
import datetime as dt
import fcntl
import functools
import json
import math
import os
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Настоящий модуль architecture лежит в scripts/lib; пробе он подменяется дверью
# HARNESS_ARCHITECTURE, а не другим модулем.
sys.path.insert(0, str(HERE / "lib"))
import yaml  # noqa: E402
import config  # noqa: E402
import events  # noqa: E402
import owner_word  # noqa: E402
import accounts  # noqa: E402
import agent_processes  # noqa: E402
import launch_plan_lib  # noqa: E402
import agents_index  # noqa: E402
import living_helpers  # noqa: E402
from branch_flow_tab import FlowTab, write_atomic  # noqa: E402
import account_status  # noqa: E402
import account_usage  # noqa: E402
import load_history  # noqa: E402
import second_server_load  # noqa: E402

# Через CSafeLoader: mechanisms.yaml около 900 КБ, чистый Python разбирает его
# секундами, а старт обязан уложиться в три.
LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
CONF = HERE.parent / "harness" / "config"
MAX_AGENT_LINES = 3
NO_TASK = ("", "-")               # запуск без карточки: в журнале пусто или «-»
MAX_TITLE = 34                   # название задачи в сводке исполнителей
FIRST_READ_TAIL = 256 * 1024     # первый запуск читает только хвост журнала
DAY_BACK_BYTES = 4 * 1024 * 1024  # хвост журнала, из которого берутся сутки при старте
MAX_SNAPSHOT_BYTES = 65536
MAX_EVENTS = 200
MAX_SHIFT_STARTS = 20            # сессий с хранимым началом: старые вытесняются
MAX_SHIFT_ROWS = 300             # строк rotation в состоянии: сессия держится сутки
TOKEN_JOURNAL = re.compile(r"tokens-\d{4}-\d{2}")
OWN_JOURNAL = "live-map"
STATE_NAME = "live-map-state"
HOUR = dt.timedelta(minutes=60)
MINUTE = "%Y-%m-%dT%H:%M"      # ключ минутной корзины счётчиков за час
EVOLUTION_NET_FILE = "evolution-net.json"
# Тот же множитель, что DEFAULT_MULT в harness/demons/heartbeat-watch.sh: сторож молчит, когда метка старше двух периодов.
HEARTBEAT_MULT = 2
# Машина жёлтая выше этой доли ядер; Топливо — с этой доли лимита подписки (в процентах).
MACHINE_BUSY = 0.7
FUEL_WARN = 80
LIMIT_WINDOWS = {"five_hour": "5 ч", "seven_day": "7 дн"}
FINDING_PATH = re.compile(r"находки/(?P<copy>[^/]+)/(?P<date>\d{4}-\d{2}-\d{2})-")


@functools.lru_cache(maxsize=1)
def conf_file():
    return config.из_файла(config.путь_harness_conf())


def conf_value(key, default=None):
    return os.environ.get(key) or conf_file().get(key) or default


def day_seconds():
    """Горизонт «за сутки»: единственное место, где он назван."""
    return setting("LIVE_MAP_DAY_S", 86400)


def setting(key, default):
    return int(conf_value(key, default))


def fail(text):
    # Не SystemExit с текстом: events.run гасит его в код, и причина пропала бы.
    print(f"live-map: {text}", file=sys.stderr)
    sys.exit(1)


def own_state_dir():
    """Состояние и замок — под LOG_DIR: STATE_DIR на живой машине принадлежит root,
    а LOG_DIR — agent (там же места пула heavy-slots), и копии не нужен шаг root.
    Уборка журналов чистит только файлы верхнего уровня; снесённый каталог стоит
    лишь повторного чтения хвостов. LIVE_MAP_STATE_DIR — свой каталог для ручного
    снимка и проб: курсор живого сборщика остаётся на месте."""
    path = Path(os.environ.get("LIVE_MAP_STATE_DIR") or Path(events.log_dir()) / STATE_NAME)
    try:
        path.mkdir(mode=0o700, exist_ok=True)
    except OSError as err:
        fail(f"каталог состояния {path} не создать ({err.strerror})")
    return path


def yaml_load(path):
    with open(path, encoding="utf-8") as fh:
        return yaml.load(fh, Loader=LOADER)


def clip(text):
    """Данные событий идут в браузер: секреты маскируются, длина режется."""
    return events.mask_secrets(str(text))[:200] if text is not None else None


def parse_ts(text):
    return dt.datetime.fromisoformat(text)


def age_s(text, now):
    return (now - parse_ts(text)).total_seconds()


# --- таблица объектов и связей ---------------------------------------------------


def load_table(path):
    """Таблица live-map.yaml: объекты, связи и журналы, которыми их считают."""
    return (yaml_load(path) or {}) if Path(path).exists() else {}


def edges_path():
    return os.environ.get("LIVE_MAP_EDGES") or CONF / "live-map.yaml"


def row_matches(row, journal, event):
    names = row.get("события") or []
    return row.get("журнал") == journal and ("*" in names or event in names)


def object_row(table, journal, event):
    """Строка журналы_объектов события: первая подходящая, иначе None."""
    return next((row for row in table.get("журналы_объектов") or [] if row_matches(row, journal, event)), None)


def object_of(table, journal, event):
    return (object_row(table, journal, event) or {}).get("объект")


def count_key(table, journal, ev):
    """Корзина счёта события: объект, а у строки «по_сессии» — объект своей сессии.
    Толчок отставной сессии не должен менять число и «последнее» живой."""
    row = object_row(table, journal, ev.event)
    if row is None:
        return None
    return f"{row['объект']}#{ev.session}" if row.get("по_сессии") and ev.session else row["объект"]


def link_of(table, journal, event):
    """Связь события: первая по порядку таблицы, у которой есть подходящая строка."""
    return next((link.get("id") for link in table.get("связи") or []
                 if any(row_matches(row, journal, event) for row in link.get("журналы") or [])), None)


def queue_dir_names():
    """Каталоги очереди из QUEUE_DIRS в merge-queue.py: разбор файла, не импорт (дефис в имени)."""
    tree = ast.parse((HERE / "merge-queue.py").read_text(encoding="utf-8"))
    consts = {t.id: node.value.value for node in tree.body if isinstance(node, ast.Assign)
              and isinstance(node.value, ast.Constant) for t in node.targets if isinstance(t, ast.Name)}
    dirs = next(node.value for node in tree.body if isinstance(node, ast.Assign)
                and any(getattr(t, "id", None) == "QUEUE_DIRS" for t in node.targets))
    return {consts[e.id] if isinstance(e, ast.Name) else e.value for e in dirs.elts}


def queue_dir_claims(dirs):
    named = [*(dirs.get("в_очереди") or []), *([dirs["держатся"]] if dirs.get("держатся") else [])]
    return [f"каталога очереди {name} нет в QUEUE_DIRS merge-queue.py" for name in named
            if name not in queue_dir_names()]


def object_claims(doc, journals):
    """Претензии таблицы объектов и связей: журналов нет, конца отрезка нет, счёт не тот,
    цвет связи не #rrggbb или повторён — страница красит связь только цветом из таблицы."""
    rows = list(doc.get("журналы_объектов") or [])
    rows += [row for link in doc.get("связи") or [] for row in link.get("журналы") or []]
    ids = {obj.get("id") for obj in doc.get("объекты") or []}
    claims = [f"журнала {r.get('журнал')} нет" for r in rows if r.get("журнал") not in journals]
    claims += [f"объекта {end} нет" for link in doc.get("связи") or [] for seg in link.get("отрезки") or [] for end in seg if end not in ids]
    claims += queue_dir_claims(doc.get("каталоги_очереди") or {})
    colours = [link.get("цвет") for link in doc.get("связи") or []]
    claims += [f"связь {link.get('id')}: цвет {link.get('цвет')!r} не #rrggbb" for link in doc.get("связи") or []
               if not re.fullmatch(r"#[0-9a-f]{6}", str(link.get("цвет")))]
    claims += [f"цвет {c} у двух связей" for c in sorted(set(colours), key=str) if colours.count(c) > 1 and c]
    want = doc.get("ждём") or {}
    for key, items in (("объектов", doc.get("объекты") or []), ("связей", doc.get("связи") or [])):
        if len(items) != want.get(key):
            claims.append(f"{key} {len(items)}, ждали {want.get(key)}")
    return claims


# --- чтение журналов ----------------------------------------------------------

def readable(entry):
    return entry.get("kind") not in ("sample", "registry") and entry.get("time_kind") not in (None, "none")


def read_complete(fh, offset):
    """Целые строки с offset → (строки, конец последней целой, прочитано байт).
    Недописанная строка остаётся до следующего раза."""
    fh.seek(offset)
    data = fh.read()
    cut = data.rfind(b"\n") + 1
    return data[:cut].decode("utf-8", "replace").splitlines(), cut, len(data)


def read_journal(name, entry, cursor):
    """Новые строки журнала с курсора (inode, смещение). Журнал без курсора — хвост
    256 КиБ: и в первый запуск, и когда запись добавили к уже большому файлу.
    Смена inode или усечение — чтение с нуля."""
    path = events.journal_file(entry)
    try:
        st = os.stat(path)
    except OSError:
        return None
    ino, offset = cursor.get(name) or (st.st_ino, max(0, st.st_size - FIRST_READ_TAIL))
    if ino != st.st_ino or offset > st.st_size:
        offset = 0
    with open(path, "rb") as fh:
        lines, cut, nbytes = read_complete(fh, offset)
    if name not in cursor and offset > 0:
        lines = lines[1:]      # хвост начался посреди строки
    cursor[name] = (st.st_ino, offset + cut)
    return lines, nbytes


def read_new(journals, cursor):
    found, size, count = [], 0, 0
    for name, entry in journals.items():
        # Токены считает отдельный отсчёт часа, не лента событий; свой журнал
        # запусков мигал бы в channel каждую минуту.
        if not readable(entry) or TOKEN_JOURNAL.fullmatch(name) or name == OWN_JOURNAL:
            continue
        got = read_journal(name, entry, cursor)
        if got is None:
            continue
        lines, nbytes = got
        count += 1
        size += nbytes
        found.extend((name, ev) for ev in events.iter_journal_events(name, entry, lines))
    return found, size, count


def read_day_back(journals, cursor):
    """События из хвоста (DAY_BACK_BYTES) каждого читаемого журнала; курсор журнала
    ставится на конец прочитанных целых строк."""
    found = []
    for name, entry in journals.items():
        if not readable(entry) or TOKEN_JOURNAL.fullmatch(name) or name == OWN_JOURNAL:
            continue
        try:
            path = events.journal_file(entry)
            st = os.stat(path)
            start = max(0, st.st_size - DAY_BACK_BYTES)
            with open(path, "rb") as fh:
                lines, cut, _ = read_complete(fh, start)
        except OSError:
            continue
        if start > 0:
            lines = lines[1:]      # хвост начался посреди строки
        cursor[name] = (st.st_ino, start + cut)
        found.extend((name, ev) for ev in events.iter_journal_events(name, entry, lines))
    return found


# --- токены и машина ----------------------------------------------------------

def month_entry(journals, name, sources):
    """Запись журнала токенов месяца; нет записи, но есть файл — по образцу
    последней записи семейства, чтобы в первый день месяца полоса не гасла."""
    if journals.get(name):
        return journals[name]
    family = sorted(n for n in journals if TOKEN_JOURNAL.fullmatch(n))
    if family and (Path(events.log_dir()) / f"{name}.jsonl").exists():
        sources.append({"имя": name, "беда": f"запись месяца по образцу {family[-1]}"})
        return dict(journals[family[-1]], file=f"{name}.jsonl")
    sources.append({"имя": name, "беда": "нет записи месяца или файла"})
    return None


def token_rows(name, entry, lines):
    """Строки журнала токенов → [время, сумма n_fields]: в состоянии лежит час, не месяц."""
    fields = entry.get("n_fields") or []
    return [[e.time.isoformat(), sum(int(e.data.get(f) or 0) for f in fields)]
            for e in events.iter_journal_events(name, entry, lines)]


def last_hour(rows):
    """Строки за 60 мин до последней, а не до «сейчас»: отставший журнал
    не должен показывать ноль вместо последнего известного расхода."""
    if not rows:
        return rows
    last = max(parse_ts(t) for t, _ in rows)
    return [r for r in rows if last - parse_ts(r[0]) < HOUR]


def read_hour_back(name, entry, fh, size):
    """Первый проход журнала токенов: месяц — десятки МБ, а нужен час. Читает с
    конца блоками по 256 КиБ, пока не встретит строку старше часа от последней.
    → (строки часа, конец последней целой строки, прочитано байт)."""
    pos = max(0, size - FIRST_READ_TAIL)
    fh.seek(pos)
    block = fh.read()
    nbytes, end = len(block), pos + block.rfind(b"\n") + 1
    block, rows = block[:end - pos], []
    while True:
        carry = b""
        if pos > 0:
            carry, _, block = block.partition(b"\n")    # первая строка блока — обрывок
        rows = token_rows(name, entry, block.decode("utf-8", "replace").splitlines()) + rows
        if pos == 0 or len(last_hour(rows)) < len(rows):
            return last_hour(rows), end, nbytes
        start = max(0, pos - FIRST_READ_TAIL)
        fh.seek(start)
        block = fh.read(pos - start) + carry
        nbytes, pos = nbytes + pos - start, start


def same_file(saved, name, st):
    return saved.get("name") == name and saved.get("ino") == st.st_ino and saved.get("offset", 0) <= st.st_size


def busy_slots(total):
    """Занятые места пула тяжёлых прогонов: flock, который держит чужой процесс."""
    busy = 0
    for k in range(1, total + 1):
        path = Path(events.log_dir()) / "heavy-slots" / f"{k}.lock"
        try:
            with open(path, "a") as fh:
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(fh, fcntl.LOCK_UN)
                except OSError:
                    busy += 1
        except OSError:
            pass
    return busy


def machine():
    with open(os.environ.get("LIVE_MAP_LOADAVG") or "/proc/loadavg") as fh:
        load1 = float(fh.read().split()[0])
    total = setting("HEAVY_SLOTS", 4)
    return {"load1": load1, "ядер": os.cpu_count(), "места": {"занято": busy_slots(total), "всего": total}}


# --- карта задач и механизмов -------------------------------------------------

def devmap_tasks():
    """Задача → её карточка из dev-map.yaml (доска board.json полей не несёт)."""
    out = {}

    def walk(node):
        if isinstance(node, dict):
            if node.get("id") and "status" in node:
                out[node["id"]] = node
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
    try:
        walk(yaml_load(events.devmap_path()))
    except OSError:
        pass
    return out


def phrases_path():
    return os.environ.get("LIVE_MAP_PHRASES") or CONF / "live-map-phrases.yaml"


def load_phrases():
    """Словарь живой карты: фразы событий и этапы помощников (данные, не код)."""
    path = phrases_path()
    return (yaml_load(path) or {}) if Path(path).exists() else {}


def phrase_of(phrases, name, data=None):
    """Фраза события; «{поле}» в ней подставляется из data события, без поля — пусто."""
    text = phrases.get(name) or f"работа: {name}"
    fields = data if isinstance(data, dict) else {}
    return re.sub(r"\{(\w+)\}", lambda m: str(fields.get(m[1], "")), text).strip()


def count_words(n, one, few, many):
    """Число со словом: 1 помощник, 2 помощника, 5 помощников."""
    if n % 10 == 1 and n % 100 != 11:
        word = one
    elif 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        word = few
    else:
        word = many
    return f"{n} {word}"


def stage_by_words(text, stages):
    text = str(text or "").lower()
    return next((row["этап"] for row in stages if any(w in text for w in row["слова"])), None)


def stage_of(data, stages, by_type):
    """Шаг работы помощника, от точного к грубому: флаг ревью, «Вид работы» приказа,
    тип помощника, слова описания; ничего не названо — просто «работа»."""
    if data.get("ревью"):
        return "ревью"
    return (stage_by_words(data.get("вид"), stages) or by_type.get(data.get("тип"))
            or stage_by_words(data.get("описание"), stages) or "работа")


# --- сборка снимка ------------------------------------------------------------


def place_events(window, phrases, objects):
    """Окно событий для снимка по времени: каждому — свой объект и своя связь."""
    out = []
    for ev in sorted(window, key=lambda x: parse_ts(x["ts"])):
        out.append({"ts": ev["ts"], "src": clip(ev["src"]), "событие": clip(ev["событие"]),
                    "исход": clip(ev["исход"]),
                    "объект": object_of(objects, ev["журнал"], ev["событие"]),
                    "связь": link_of(objects, ev["журнал"], ev["событие"]),
                    "фраза": ev.get("фраза") or clip(phrase_of(phrases, ev["событие"])),
                    "задача": clip(ev.get("task"))})
    return out


def hour_edge(now):
    return (now - dt.timedelta(seconds=setting("LIVE_MAP_HOUR_S", 3600))).strftime(MINUTE)


def hour_total(bucket) -> int:
    return sum(bucket.values())


# Объект без своей функции получает общее состояние; функция (item, collector, now) → item.
OBJECT_BUILDERS = {}


def object_state(total, errored):
    if errored:
        return "error"
    return "active" if total > 0 else "quiet"


def object_list(doc, collector, now):
    edge = hour_edge(now)
    out = []
    for obj in doc.get("объекты") or []:
        total = hour_total(collector.hour["объекты"].get(obj["id"]) or {})
        seen = collector.recent["объекты"].get(obj["id"]) or {}
        errored = (seen.get("ошибка") or "") >= edge
        item = {"id": obj["id"], "имя": obj.get("имя"), "знак": obj.get("знак"), "место": obj.get("место"),
                "состояние": object_state(total, errored), "число": total, "подпись": obj.get("подпись"),
                "строки": [], "плашка": None, "за_час": total,
                "последнее": {"ts": seen["ts"], "фраза": seen["фраза"]} if seen else None, "внутри": {}}
        out.append(OBJECT_BUILDERS.get(obj["id"], lambda it, col, now: it)(item, collector, now))
    return out


def minutes_ago(ts, now):
    return ago_words(age_s(ts, now))


def owner_object(item, col, now):
    """Владелец: вопросы без ответа и срока — плашка; когда писал и когда ответили."""
    asks = len(pending_asks(col.day, now))
    item["состояние"] = "waiting" if asks else "owner"
    item["плашка"] = f"ждёт твоей кнопки: {asks}" if asks else None
    day = col.day
    if day["inbox"]:
        item["строки"].append(f"последнее письмо {minutes_ago(day['inbox'], now)}")
    if day["sent"]:
        item["строки"].append(f"последний ответ {minutes_ago(day['sent'], now)}")
    return item


# События rotation, которые не толчки, но решают, идёт ли замена смены.
REPLACE_MARKS = ("rotation_flag_set", "agent_restarted", "work_resumed")
SILENCE_KICKS = ("pulse_kick", "silence_kick")


def shift_lead(table):
    """Ведущие события смены: строки rotation таблицы, приписанные объекту shift."""
    return {name for row in table.get("журналы_объектов") or []
            if row.get("объект") == "shift" and row.get("журнал") == "rotation" for name in row.get("события") or []}


@functools.lru_cache(maxsize=1)
def panel_session(_now):
    """Живая сессия главной панели по реестру Claude (тот же судья, что у warden); пусто — не узнана.
    Обход процессов дорог, поэтому один на снимок: ключ кэша — его момент."""
    return agent_processes.session_of_tmux(conf_value("TMUX_SESSION", "agent"))


def shift_session(rows, now):
    """Сессия Смены: сессия главной панели; её не узнать или её строк нет — сессия последнего
    ведущего события."""
    panel = panel_session(now)
    if any(r["сессия"] == panel for r in rows):
        return panel
    return max(rows, key=lambda r: parse_ts(r["ts"]))["сессия"]


def session_count(item, col, session):
    """Число, «за_час» и «последнее» Смены: толчки её сессии вместе с толчками без сессии."""
    key = f"{item['id']}#{session}"
    total = item["за_час"] + hour_total(col.hour["объекты"].get(key) or {})
    own, mine = item["последнее"], col.recent["объекты"].get(key)
    last = max((x for x in (own, mine) if x), key=lambda x: parse_ts(x["ts"]), default=None)
    item.update({"число": total, "за_час": total,
                 "последнее": {"ts": last["ts"], "фраза": last["фраза"]} if last else None})


def shift_object(item, col, now):
    """Смена: сессия и её начало, режим, замена и молчание владельцу."""
    lead = shift_lead(col.objects)
    rows = [r for r in col.shift["rows"] if r["событие"] in lead]
    if not rows:
        return item
    session = shift_session(rows, now)
    session_count(item, col, session)
    rows = [r for r in rows if r["сессия"] == session]
    started = col.shift["starts"].get(session) or min((r["ts"] for r in rows), key=parse_ts)
    marks = [r for r in col.shift["rows"] if r["событие"] in REPLACE_MARKS]
    replacing = bool(marks) and max(marks, key=lambda r: parse_ts(r["ts"]))["событие"] == "rotation_flag_set"
    kicks = [r["ts"] for r in rows if r["событие"] in SILENCE_KICKS]
    sent = col.day["sent"]
    silent = bool(kicks) and (not sent or (parse_ts(max(kicks, key=parse_ts)) - parse_ts(sent)).total_seconds()
                              > setting("LIVE_MAP_SILENT_S", 1800))
    mode = col.shift["mode"]
    item["внутри"] = {"сессия": session, "с": started, "замена": replacing,
                      "режим": mode and mode["режим"], "задач": mode and mode["задач"]}
    begun = parse_ts(started).astimezone()
    stamp = "%H:%M" if begun.date() == now.date() else "%d.%m %H:%M"
    item["строки"].append(f"смена {session[:8]} с {begun.strftime(stamp)}")
    if mode:
        item["строки"].append(f"режим: {mode['режим']}, задач {mode['задач']}")
    if item["последнее"]:
        item["строки"].append(f"последний толчок {minutes_ago(item['последнее']['ts'], now)}")
    item["состояние"] = "error" if silent else "waiting" if replacing else "active"
    return item


def status_moves(old, new):
    """Переходы статуса карточек между двумя разрезами {id: статус}; первый разрез — не переход."""
    return [(key, old.get(key), status) for key, status in new.items() if old and old.get(key) != status]


def status_column(statuses, status):
    return (statuses.get(status) or {}).get("колонка", "прочее")


def tasks_object(item, col, now):
    """Задачи: карточки по колонкам статуса; переходы считает сборщик (task.move)."""
    names = col.objects.get("статусы_задач") or {}
    counts = dict.fromkeys([v.get("колонка") for v in names.values()] + ["прочее"], 0)
    for card in col.tasks.values():
        counts[status_column(names, card.get("status"))] += 1
    item["внутри"] = {"статусы": counts}
    item["строки"] = [f"в работе {counts.get('wip', 0)} · ждут проверки {counts.get('test', 0)} · план {counts.get('plan', 0)}",
                      f"беклог {counts.get('беклог', 0)}"]
    return item


OBJECT_BUILDERS.update({"owner": owner_object, "shift": shift_object, "tasks": tasks_object})


def heartbeat_periods():
    """HEARTBEAT_PERIODS: «имя:минуты» через пробел → [(имя, минуты)] в порядке записи."""
    return [(name, int(minutes)) for name, minutes in
            (pair.rsplit(":", 1) for pair in (conf_value("HEARTBEAT_PERIODS") or "").split())]


def mark_age_s(path, now):
    try:
        return now.timestamp() - path.stat().st_mtime
    except FileNotFoundError:
        return math.inf


def watch_marks(periods, hb_dir, now):
    """Сторожа по меткам свежести: молчит тот, чья метка старше периода × HEARTBEAT_MULT."""
    silent = [name for name, minutes in periods
              if mark_age_s(Path(hb_dir) / name, now) > minutes * 60 * HEARTBEAT_MULT]
    return {"живы": len(periods) - len(silent), "молчат": silent}


def runner_state(col, now):
    """Runner: выключен → идёт → последнее событие журнала runner (писатель прогонов — срез 5)."""
    if not conf_value("REMOTE_RUNNER"):
        return {"идёт": 0, "состояние": "выключен", "причина": None}
    running = len(list((Path(config.конфиг()["STATE_DIR"]) / "runner" / "идут").glob("*")))
    if running:
        return {"идёт": running, "состояние": "идёт", "причина": None}
    last = col.day["runner"]
    if last:
        return {"идёт": 0, "состояние": "отказ", "причина": last["причина"]}
    return {"идёт": 0, "состояние": "нет данных", "причина": None}


def runner_line(state):
    if state["состояние"] == "выключен":
        return "runner: выключен"
    if state["состояние"] == "идёт":
        return f"runner: идёт {state['идёт']}"
    if state["состояние"] == "отказ":
        return f"runner: отказ — {state['причина']}"
    return "runner: включён, событий нет"


def machine_object(item, col, now):
    """Машина: нагрузка, места пула, сторожа по меткам, runner."""
    load1, cores, seats = (machine()[k] for k in ("load1", "ядер", "места"))
    watch = watch_marks(heartbeat_periods(), config.heartbeat_dir(), now)
    runner = runner_state(col, now)
    hot = load1 > cores
    busy = load1 > MACHINE_BUSY * cores or seats["занято"] >= seats["всего"]
    item["состояние"] = "error" if hot or watch["молчат"] else "waiting" if busy else "active"
    item["число"] = f"{load1:.1f}".replace(".", ",") + f" из {cores}"
    silent = (f"{count_words(len(watch['молчат']), 'молчит', 'молчат', 'молчат')} ({', '.join(watch['молчат'])})"
              if watch["молчат"] else "молчащих нет")
    item["строки"] = [f"места {seats['занято']}/{seats['всего']}",
                      f"сторожа: {count_words(watch['живы'], 'жив', 'живы', 'живы')}, " + silent,
                      runner_line(runner)]
    item["внутри"] = {"нагрузка": round(load1, 2), "ядер": cores, "места": seats, "сторожа": watch, "runner": runner}
    return item


def limit_rates(panel_dir, now):
    """Окна лимита подписки из записи смены с числовыми долей и сроком; записи нет — пусто.
    Записи других сессий не берутся: дорабатывающая смена идёт на другом аккаунте."""
    snapshot = account_status.session_snapshots(panel_dir).get(panel_session(now)) or {}
    rates = snapshot.get("rate_limits") or {}
    number = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool)  # noqa: E731
    return {key: v for key, v in rates.items()
            if isinstance(v, dict) and number(v.get("used_percentage")) and number(v.get("resets_at"))}


def subscription_limits(panel_dir, now):
    """Несброшенное окно лимита подписки с наибольшей долей: (доля, окно, сброс); данных нет — None."""
    rates = limit_rates(panel_dir, now)
    live = [(v["used_percentage"], key, v["resets_at"]) for key, v in rates.items() if key in LIMIT_WINDOWS and v["resets_at"] > now.timestamp()]
    return max(live, default=None)


def human_count(n):
    """Токены словами: миллионы — «3,3 млн», тысячи — «12 тыс»."""
    if n >= 1e6:
        return f"{n / 1e6:.1f}".replace(".", ",") + " млн"
    if n >= 1e3:
        return f"{round(n / 1e3)} тыс"
    return str(n)


def account_label(name):
    return str((accounts.профиль(name) or {}).get("подпись") or name)


def account_rows(state, window, now):
    """Все профили: подпись (имя файла ключа, орг и отпечаток наружу не идут — И-3), идёт ли,
    в лимите ли и до когда. Долю знает только файл лимитов, и только у идущего аккаунта."""
    limits = state.get("лимиты") or {}
    rows = []
    for profile in accounts.профили():
        name = profile.get("имя")
        hit = limits.get(name) or {}
        reset = hit.get("сброс")
        held = isinstance(reset, int) and reset > now.timestamp()
        row = {"имя": account_label(name), "сейчас": name == state.get("идёт"), "в_лимите": held,
               "сброс": dt.datetime.fromtimestamp(reset).astimezone().isoformat(timespec="seconds") if held else None,
               "окно": LIMIT_WINDOWS.get(hit.get("окно")) if held else None, "доля": None}
        if row["сейчас"] and window and not held:
            share, key, end = window
            row.update(доля=share, окно=LIMIT_WINDOWS[key],
                       сброс=dt.datetime.fromtimestamp(end).astimezone().isoformat(timespec="seconds"))
        rows.append(row)
    return rows


def planned_switch(state):
    """Куда уйдёт смена: идущее переключение важнее заранее выбранного кандидата готовности."""
    going = state.get("переключение") or {}
    if going.get("куда"):
        return {"куда": account_label(going["куда"]), "идёт": True, "когда": going.get("начало")}
    ready = state.get("готовность") or {}
    if ready.get("кандидат") and ready["кандидат"] != state.get("идёт"):
        return {"куда": account_label(ready["кандидат"]), "идёт": False, "когда": ready.get("когда")}
    return None


def fuel_object(item, col, now):
    """Топливо: доля лимита подписки, сброс окна, аккаунты, токены за час; придержано лимитом — красное."""
    window = subscription_limits(config.конфиг()["PANEL_STATE_DIR"], now)
    held = hour_outcomes(col, now, "придержано-лимитом", "tg.held")
    item["состояние"] = "error" if held else "quiet" if window is None else "waiting" if window[0] >= FUEL_WARN else "fuel"
    state = accounts.состояние() or {}
    account = state.get("идёт")
    item["внутри"] = {"доля": None, "окно": None, "сброс": None, "аккаунт": account,
                      "аккаунты": account_rows(state, window, now), "переход": planned_switch(state)}
    if window is None:
        item["число"] = None
        item["строки"] = ["лимит: нет свежих данных"]
    else:
        share, key, reset = window
        begun = dt.datetime.fromtimestamp(reset).astimezone()
        item["число"] = f"{round(share)} %"
        item["строки"] = [f"сброс {begun.strftime('%d.%m %H:%M')} · окно {LIMIT_WINDOWS[key]}"]
        item["внутри"].update({"доля": share, "окно": LIMIT_WINDOWS[key], "сброс": begun.isoformat(timespec="seconds")})
    if account:
        item["строки"].append(f"аккаунт {account}")
    tokens = col.token_field
    if tokens:
        item["строки"].append(f"токенов {human_count(tokens['за_час'])} за час")
    return item


def link_list(doc, collector):
    out = []
    for link in doc.get("связи") or []:
        seen = collector.recent["связи"].get(link["id"]) or {}
        out.append({"id": link["id"], "имя": link.get("имя"), "отрезки": link.get("отрезки"),
                    "цвет": link.get("цвет"), "знак": link.get("знак"), "пунктир": bool(link.get("пунктир")),
                    "за_час": hour_total(collector.hour["связи"].get(link["id"]) or {}),
                    "последнее": seen.get("ts")})
    return out


# --- строки объектов: слова для владельца ------------------------------------

class Summary:
    """Всё, из чего части строят сводку: сутки, часы снимка, журналы, исполнители."""
    def __init__(self, day, now, journals, agents):
        self.day, self.now, self.journals, self.agents = day, now, journals, agents

    def has_journals(self, names):
        return all(n in self.journals for n in names)


def short_title(title, limit=MAX_TITLE):
    """Название по слову, с «…»: длинное съедает блок и его соседей."""
    if len(title) <= limit:
        return title
    cut = title[:limit - 1]
    return (cut.rsplit(" ", 1)[0] if " " in cut else cut) + "…"


def agent_line(group):
    """Одна строка на задачу, этап и модель: название, «×N» если таких помощников несколько."""
    first = group[0]
    times = f" ×{len(group)}" if len(group) > 1 else ""
    title = short_title(first['название']) if first['название'] not in NO_TASK else "без задачи"
    return clip(f"{title} — {first['этап']}, {first['модель']}{times}")


# Число помощников — крупная цифра блока, поэтому строк счёта и хвоста «и ещё K» нет.
def executors_summary(ctx):
    groups = {}
    for agent in ctx.agents:
        groups.setdefault((agent["задача"], agent["этап"], agent["модель"]), []).append(agent)
    return [agent_line(g) for g in list(groups.values())[:MAX_AGENT_LINES]]


def ago_words(seconds):
    minutes = max(0, int(seconds // 60))
    if minutes < 1:
        return "меньше минуты назад"
    if minutes < 60:
        return f"{minutes} мин назад"
    return f"{minutes // 60} ч назад" if minutes < 2880 else f"{minutes // 1440} дн назад"


def button_carrier():
    """Срок кнопки берётся из конфига ЭТОЙ копии, не машины: сборщик не судит право."""
    ttl = conf_value("CONSENT_BUTTON_TTL_MIN")
    return owner_word.Носитель(папка=Path(events.log_dir()), uid=None, паспорт={}, граница=Path("/"),
                               окно_мин=0, срок_кнопки_мин=int(ttl) if ttl else None, ручки=conf_file())


def pending_asks(day, now):
    """Вопросы владельцу без ответа и не старше срока кнопки своего вида."""
    carrier = button_carrier()
    return [a for nonce, a in day["asks"].items() if nonce not in day["closed"]
            and age_s(a["ts"], now) <= 60 * owner_word.срок_кнопки_мин(a["вид"], carrier)]


def train_line(ctx):
    """Строка про выпуск — только из шагов поезда; None — выпуска за сутки нет."""
    done = ctx.day["release"]
    return f"выпуск {done['тег']} — {ago_words(age_s(done['ts'], ctx.now))}" if done else None


def evolution_net():
    """Состояние сети копий от читателя evolution-net.py; нет файла — None."""
    subdir = conf_value("EVOLUTION_STATE_SUBDIR")
    if not subdir:
        return None
    try:
        return json.loads((Path(config.agent_state_path(subdir)) / EVOLUTION_NET_FILE).read_text())
    except (OSError, ValueError, KeyError):
        return None


def letter_dates(net):
    """Копия → дата свежей находки из путей принятых и заведённых в карточки."""
    found = {}
    for path in list(net.get("accepted") or {}) + list(net.get("carded") or {}):
        hit = FINDING_PATH.search(path)
        if hit:
            found[hit["copy"]] = max(found.get(hit["copy"], ""), hit["date"])
    return found


def network_summary():
    """Строка на копию сети; нет сети — строк нет: «нет данных» уже говорит строка поезда."""
    net = evolution_net()
    if net is None:
        return []
    copies = sorted({k.get("copy") for k in (net.get("keys") or {}).values() if k.get("copy")})
    dates = letter_dates(net)
    return [f"{name} — письмо {dates[name][8:10]}.{dates[name][5:7]}" if name in dates else f"{name} — писем не было"
            for name in copies]


def hour_outcomes(collector, now, journal, event="*", outcomes=None):
    """События журнала за час по исходам: счёт отдельного вида, не всего объекта."""
    edge, total = hour_edge(now), 0
    for key, bucket in collector.outcomes.items():
        name, ev, outcome = key.split("|")
        if name == journal and event in ("*", ev) and (outcomes is None or outcome in outcomes):
            total += sum(n for minute, n in bucket.items() if minute >= edge)
    return total


def helpers_object(item, collector, now):
    agents = running_agents(collector.launches, collector.tasks, collector.stages, collector.stage_by_type)
    alive = {agent["вызов"] for agent in agents}
    ctx = Summary(collector.day, now, collector.journals, agents)
    tree = []
    for agent in agents:
        node = {"вызов": agent["вызов"],
                "родитель": agent["родитель"] if agent["родитель"] in alive else "shift",
                "этап": agent["этап"], "модель": agent["модель"]}
        if agent["родитель"] and agent["родитель"] not in alive:
            node["пометка"] = "родитель закончил"
        tree.append(node)
    item.update({"число": len(agents), "за_час": hour_outcomes(collector, now, "вызовы-агентов", "agent.launch"),
                 "строки": executors_summary(ctx),
                 "внутри": {"дерево": tree}})
    item["состояние"] = "active" if agents else "quiet"
    return item


def checks_object(item, collector, now):
    green = hour_outcomes(collector, now, "gates", "gate.verdict", ("ok",))
    red = hour_outcomes(collector, now, "gates", "gate.verdict", ("refused", "error"))
    denied = hour_outcomes(collector, now, "guard", "guard.verdict", ("refused",))
    item.update({"число": green + red, "за_час": green + red,
                 "строки": [f"за час {green} зелёных, {red} красных"]})
    if denied:
        item["строки"].append(f"сторож отказал {count_words(denied, 'раз', 'раза', 'раз')}")
    item["состояние"] = "error" if red else "waiting" if denied else "active" if green else "quiet"
    return item


def queue_counts(folders):
    """Записи в каталогах очереди слияния: число файлов в каждом."""
    root = Path(events.log_dir()) / "merge-queue"
    return {name: len(list((root / name).glob("*.json"))) for name in folders}


def merge_object(item, collector, now):
    dirs = collector.objects.get("каталоги_очереди") or {}
    queued_dirs, held_dir = dirs.get("в_очереди") or [], dirs.get("держатся")
    counts = queue_counts([*queued_dirs, *([held_dir] if held_dir else [])])
    queued = sum(counts[name] for name in queued_dirs)
    held = counts.get(held_dir, 0)
    merged = hour_outcomes(collector, now, "merge-queue", "mq.слито")
    refusal = collector.day["merge_refusal"]
    refused = refusal and parse_ts(refusal["ts"]).astimezone().strftime(MINUTE) >= hour_edge(now)
    item.update({"число": merged, "за_час": merged, "внутри": {"очередь": queued, "держится": held},
                 "строки": [f"в очереди {queued}, держится {held}"]})
    if refused:
        item["строки"].insert(0, f"последний отказ: {refusal['итог']}, {ago_words(age_s(refusal['ts'], now))}")
    item["состояние"] = "error" if refused else "waiting" if queued or held else "active" if merged else "quiet"
    return item


def release_object(item, collector, now):
    ctx = Summary(collector.day, now, collector.journals, [])
    released = len(collector.day["releases"])
    last_hour = sum(1 for ts in collector.day["releases"] if age_s(ts, now) <= HOUR.total_seconds())
    line = train_line(ctx) or ("выпусков не было" if ctx.has_journals(RELEASE_JOURNALS) else "нет данных")
    item.update({"число": released, "за_час": last_hour,
                 "строки": [line] + network_summary()})
    item["состояние"] = "release" if released else "quiet"
    return item


OBJECT_BUILDERS.update({"helpers": helpers_object, "checks": checks_object, "merge": merge_object,
                        "release": release_object,
                        "machine": machine_object, "fuel": fuel_object})


# Журналы, без которых строка выпуска — «нет данных».
RELEASE_JOURNALS = ("release-train",)


# --- сутки: что видно за день, пока окно держит минуту ---------------------

def note_ask(day, ev):
    data = ev.data or {}
    day["asks"][data.get("nonce")] = {"ts": ev.time.isoformat(), "вид": data.get("вид")}


def note_closed(day, ev):
    day["closed"][(ev.data or {}).get("nonce")] = ev.time.isoformat()


def is_newer(old_ts, ev):
    """Сутки подгружаются из журналов вразнобой: позднее событие не затирается ранним."""
    return old_ts is None or parse_ts(old_ts) <= ev.time


def note_sent(day, ev):
    if is_newer(day["sent"], ev):
        day["sent"] = ev.time.isoformat()


def note_inbox(day, ev):
    if is_newer(day["inbox"], ev):
        day["inbox"] = ev.time.isoformat()


def note_release(day, ev):
    data = ev.data or {}
    if data.get("состояние") != "выпущен":
        return
    day["releases"].append(ev.time.isoformat())
    if is_newer((day["release"] or {}).get("ts"), ev):
        day["release"] = {"ts": ev.time.isoformat(), "тег": clip(data.get("тег"))}


def note_merge_refusal(day, ev):
    """Отказ слияния: событие mq.<итог> с исходом error; итог — в data.итог, не в имени события."""
    if ev.outcome in ("error", "refused") and is_newer((day["merge_refusal"] or {}).get("ts"), ev):
        day["merge_refusal"] = {"ts": ev.time.isoformat(), "итог": clip((ev.data or {}).get("итог"))}


def note_runner(day, ev):
    """Отказ runner: в какой час и почему; прогонов здесь нет — их пишет срез 5."""
    if is_newer((day["runner"] or {}).get("ts"), ev):
        day["runner"] = {"ts": ev.time.isoformat(), "событие": ev.event, "причина": clip((ev.data or {}).get("причина"))}


DAY_NOTES = {"consent.request": note_ask, "consent.yes": note_closed, "consent.no": note_closed,
             "inbox.received": note_inbox, "tg.sent": note_sent, "train.step": note_release,
             "runner.fallback": note_runner}


# Заметки по журналу, когда имя события не называет вид (mq.<итог>).
JOURNAL_NOTES = {"merge-queue": note_merge_refusal}


def empty_day():
    return {"asks": {}, "closed": {}, "sent": None, "inbox": None, "release": None, "releases": [],
            "merge_refusal": None, "runner": None, "loaded": False}


def expire_day(day, now):
    horizon = day_seconds()
    fresh = lambda ts: age_s(ts, now) <= horizon  # noqa: E731
    day["asks"] = {k: v for k, v in day["asks"].items() if fresh(v["ts"])}
    day["closed"] = {k: v for k, v in day["closed"].items() if fresh(v)}
    day["sent"] = day["sent"] if day["sent"] and fresh(day["sent"]) else None
    day["inbox"] = day["inbox"] if day["inbox"] and fresh(day["inbox"]) else None
    day["releases"] = [ts for ts in day["releases"] if fresh(ts)]


def running_agents(launches, tasks, stages, by_type):
    out = []
    for call, launch in launches.items():
        data = launch["data"] or {}
        card = tasks.get(launch["task"]) or {}
        out.append({"вызов": clip(call), "агент": launch.get("агент"), "название": clip(card.get("title") or launch["task"]),
                    "описание": clip(data.get("описание")),
                    "этап": stage_of(data, stages, by_type), "тип": clip(data.get("тип")), "модель": clip(data.get("модель")),
                    "задача": clip(launch["task"]),
                    "родитель": clip(data.get("родитель")), "управляющий": clip(data.get("управляющий")),
                    "с": launch["ts"]})
    return out


def fit_size(snapshot):
    """Снимок уходит каждые 5 с: лишнее обрезается с давних событий."""
    while len(json.dumps(snapshot, ensure_ascii=False).encode()) > MAX_SNAPSHOT_BYTES and snapshot["события"]:
        snapshot["события"] = snapshot["события"][10:]


def private_names():
    """Имя копии или аккаунта → слово, которое увидит страница вместо него. «harness» — сам харнес."""
    net = evolution_net() or {}
    copies = {k.get("copy") for k in (net.get("keys") or {}).values()} | set(letter_dates(net))
    try:
        profiles = accounts.профили()
    except (OSError, ValueError):
        profiles = []
    labels = {str(p.get(key)) for p in profiles for key in ("имя", "подпись") if p.get(key)}
    return {**{name: "аккаунт" for name in labels}, **{name: "копия" for name in copies if name and name != "harness"}}


class Collector:
    def __init__(self):
        self.journals = events.load_registry().get("journals") or {}
        table = load_table(edges_path())
        self.objects = table
        self.tasks = devmap_tasks()
        phrases = load_phrases()
        self.phrases = phrases.get("фразы") or {}
        self.stages = phrases.get("этапы") or []
        self.stage_by_type = phrases.get("этап_типа") or {}
        self.token_field = None
        self.flow = None
        self.limits = yaml_load(os.environ.get("SPEED_MODE_DATA") or CONF / "speed-modes.yaml")
        self.state_path = own_state_dir() / "live-map.state.json"
        self.load_state()

    def load_state(self):
        try:
            state = json.loads(self.state_path.read_text())
        except (OSError, ValueError):
            state = {}
        self.cursor = {k: tuple(v) for k, v in (state.get("cursor") or {}).items()}
        self.window = state.get("window") or []
        self.calls = self.known_calls()
        self.launches = {}
        self.token_state = state.get("tokens") or {}
        self.day = {**empty_day(), **(state.get("day") or {})}
        self.hour = {"объекты": {}, "связи": {}}
        self.hour.update(state.get("hour") or {})
        self.outcomes = state.get("outcomes") or {}
        self.recent = {"объекты": {}, "связи": {}}
        self.recent.update(state.get("recent") or {})
        self.shift = {"rows": [], "mode": None, "starts": {}, **(state.get("shift") or {})}
        self.statuses = state.get("statuses") or {}

    def known_calls(self):
        """Учёт вызовов — заново из журнала: сборщик живёт минуту, а запуск бывает и за окном суток."""
        entry = self.journals.get(living_helpers.JOURNAL)
        since = time.time() - self.limits["открытый_запуск_макс_мин"] * 60
        return living_helpers.read_calls(Path(events.journal_file(entry)), since) if entry else {}

    def note_living(self, now):
        """Работающие сейчас — ответ общего судьи; запуску без записи задачу называет метка поручения."""
        helpers, _ = living_helpers.living(self.calls, now.timestamp(), self.limits)
        self.launches = {}
        for helper in helpers:
            row = helper.row
            marked = launch_plan_lib.mark_task(row)
            task = marked if row["task"] in NO_TASK and marked in self.tasks else row["task"]
            self.launches[helper.call] = {"ts": row["ts"], "task": task, "data": row["data"], "агент": helper.agent or None}

    def save_state(self):
        # 0600: в состоянии сырые строки журналов, в том числе журналов 0600.
        state = {"cursor": self.cursor, "window": self.window,
                 "tokens": self.token_state, "day": self.day, "hour": self.hour, "outcomes": self.outcomes,
                 "recent": self.recent, "shift": self.shift, "statuses": self.statuses}
        write_atomic(self.state_path, json.dumps(state, ensure_ascii=False), 0o600)

    def take(self, found):
        """Новые события — в окно; запуски, окончания и продолжения помощников — в учёт вызовов."""
        for name, ev in found:
            if name == living_helpers.JOURNAL:
                living_helpers.note(self.calls, {"ts": ev.time.isoformat(), "event": ev.event, "outcome": ev.outcome,
                                                 "task": ev.task, "session": ev.session, "data": ev.data})
            self.window.append({"ts": ev.time.isoformat(), "src": ev.src, "событие": ev.event,
                                "исход": ev.outcome, "журнал": name, "task": ev.task,
                                "фраза": clip(phrase_of(self.phrases, ev.event, ev.data))})
            self.note_day(ev)
            JOURNAL_NOTES.get(name, lambda day, ev: None)(self.day, ev)
            self.count_outcome(name, ev)
            self.note_shift(name, ev)
            self.count_hour("объекты", count_key(self.objects, name, ev), ev)
            self.count_hour("связи", link_of(self.objects, name, ev.event), ev)

    def note_shift(self, name, ev):
        """Строки rotation, решающие смену, и последнее решение о режиме скорости."""
        if name == "режим-скорости" and ev.event == "mode.decision":
            data = ev.data or {}
            if is_newer((self.shift["mode"] or {}).get("ts"), ev):
                self.shift["mode"] = {"ts": ev.time.isoformat(), "режим": clip(data.get("выбранный")),
                                      "задач": data.get("выбранный_задач")}
        elif name == "rotation" and ev.session and ev.event in shift_lead(self.objects) | set(REPLACE_MARKS):
            self.shift["rows"].append({"ts": ev.time.isoformat(), "событие": ev.event, "сессия": ev.session})
            self.note_shift_start(ev)

    def note_shift_start(self, ev):
        """Начало смены — первое ts её сессии; хранится отдельно, окно суток и число строк его не режут."""
        starts = self.shift["starts"]
        first = starts.get(ev.session)
        if first is None or ev.time < parse_ts(first):
            starts[ev.session] = ev.time.isoformat()
        for old in sorted(starts, key=lambda k: parse_ts(starts[k]))[:-MAX_SHIFT_STARTS]:
            del starts[old]

    def note_moves(self, now):
        """Переходы статуса карточек с прошлого снимка — событиями task.move; состояние
        {id: статус} хранится между запусками, иначе обмен двух карточек не виден."""
        new = {key: card.get("status") for key, card in self.tasks.items()}
        names = self.objects.get("статусы_задач") or {}
        word = lambda status: (names.get(status) or {}).get("слово", status or "нет")  # noqa: E731
        found = []
        for key, was, status in status_moves(self.statuses, new):
            data = {"карточка": clip(self.tasks[key].get("title") or key), "из": word(was), "в": word(status)}
            found.append((OWN_JOURNAL, events.Event(now, OWN_JOURNAL, "scripts/live-map.py", "task.move", "ok",
                                                    task=key, data=data)))
        self.take(found)
        self.statuses = new or self.statuses

    def count_hour(self, kind, key, ev):
        """Событие — в минутную корзину объекта или связи; последнее и ошибка — рядом."""
        if key is None:
            return
        minute = ev.time.astimezone().strftime(MINUTE)
        bucket = self.hour[kind].setdefault(key, {})
        bucket[minute] = bucket.get(minute, 0) + 1
        seen = self.recent[kind].setdefault(key, {})
        if is_newer(seen.get("ts"), ev):
            seen.update({"ts": ev.time.isoformat(), "фраза": clip(phrase_of(self.phrases, ev.event, ev.data))})
        if ev.outcome == "error" and minute >= (seen.get("ошибка") or ""):
            seen["ошибка"] = minute

    def count_outcome(self, journal, ev):
        """Счёт по журналу, событию и исходу — для чисел, которые не весь объект (прогоны ворот, слито)."""
        if object_of(self.objects, journal, ev.event) is None:
            return
        minute = ev.time.astimezone().strftime(MINUTE)
        bucket = self.outcomes.setdefault(f"{journal}|{ev.event}|{ev.outcome}", {})
        bucket[minute] = bucket.get(minute, 0) + 1

    def expire_hour(self, now):
        edge = hour_edge(now)
        for kind in [*self.hour.values(), self.outcomes]:
            for key, bucket in list(kind.items()):
                kind[key] = {minute: n for minute, n in bucket.items() if minute >= edge}
        # Корзины ушедших сессий не копятся: пустая корзина сессии уходит вместе с «последним».
        for key in [k for k, b in self.hour["объекты"].items() if "#" in k and not b]:
            del self.hour["объекты"][key]
            self.recent["объекты"].pop(key, None)

    def note_day(self, ev):
        """Факты суток для Владельца, Слияния и Выпуска."""
        DAY_NOTES.get(ev.event, lambda day, ev: None)(self.day, ev)

    def backfill_day(self, now):
        """Сутки при старте без состояния: из хвостов журналов, не с нуля — иначе
        Канал и Выпуск сутки твердили бы «нет данных». Курсор встаёт на конец
        прочитанного, и следующее чтение не разбирает те же строки второй раз."""
        horizon = dt.timedelta(seconds=day_seconds())
        found = read_day_back(self.journals, self.cursor)
        self.take(sorted((p for p in found if now - p[1].time <= horizon), key=lambda p: p[1].time))
        self.day["loaded"] = True

    def tokens(self, now, sources):
        """Токены за час: журнал месяца на своём курсоре, строки часа — в состоянии.
        → (поле снимка, прочитано байт)."""
        name = now.strftime("tokens-%Y-%m")
        entry = month_entry(self.journals, name, sources)
        if not entry:
            return None, 0
        try:
            st = os.stat(events.journal_file(entry))
        except OSError:
            sources.append({"имя": name, "беда": "файла нет"})
            return None, 0
        saved = self.token_state
        with open(events.journal_file(entry), "rb") as fh:
            if same_file(saved, name, st):
                lines, cut, nbytes = read_complete(fh, saved["offset"])
                rows, end = last_hour(saved["rows"] + token_rows(name, entry, lines)), saved["offset"] + cut
            else:
                rows, end, nbytes = read_hour_back(name, entry, fh, st.st_size)
        self.token_state = {"name": name, "ino": st.st_ino, "offset": end, "rows": rows}
        if not rows:
            sources.append({"имя": name, "беда": "строк нет"})
            return None, nbytes
        last = max(parse_ts(t) for t, _ in rows).astimezone()
        total = sum(n for _, n in rows)
        return {"за_час": total, "до": last.isoformat(timespec="seconds"), "источник": name}, nbytes

    def expire(self, now):
        win = setting("LIVE_MAP_WINDOW_S", 60)
        self.window = [e for e in self.window if age_s(e["ts"], now) <= win]
        horizon = day_seconds()
        self.shift["rows"] = [r for r in self.shift["rows"] if age_s(r["ts"], now) <= horizon][-MAX_SHIFT_ROWS:]
        return win

    def build(self, period, now, sources, token_field):
        win = self.expire(now)
        self.expire_hour(now)
        self.note_living(now)
        snap = {"v": 1, "снято": now.isoformat(timespec="seconds"), "период_с": period, "окно_с": win,
                "сборка_мс": 0, "машина": machine(), "токены": token_field}
        placed = place_events(self.window, self.phrases, self.objects)
        agents = running_agents(self.launches, self.tasks, self.stages, self.stage_by_type)
        self.token_field = token_field
        expire_day(self.day, now)
        snap.update({"объекты": object_list(self.objects, self, now), "связи": link_list(self.objects, self),
                     "события": placed[-MAX_EVENTS:],
                     "исполнители": agents,
                     "источники": sources})
        return snap

    def snap(self, period, report=False):
        started, cpu = time.perf_counter(), time.process_time()
        now = dt.datetime.now().astimezone()
        cold = not self.day["loaded"]
        if not self.day["loaded"]:
            self.backfill_day(now)
        found, size, count = read_new(self.journals, self.cursor)
        self.take(found)
        self.note_moves(now)
        sources = []
        token_field, token_bytes = self.tokens(now, sources)
        snapshot = self.build(period, now, sources, token_field)
        fit_size(snapshot)
        snapshot["сборка_мс"] = int((time.perf_counter() - started) * 1000)
        write_atomic(Path(config.конфиг()["PANEL_STATE_DIR"]) / "live-map.json",
                     json.dumps(snapshot, ensure_ascii=False), 0o640)
        self.save_state()
        # Запуск без состояния читает сутки журналов и сам стоит почти весь свой предел: вкладка — со следующего снимка.
        flow_ms = None if cold else self.snap_flow(period, now)
        if report:
            # цп_мс — процессорное время снимка: стена под load 8–19 судит соседей.
            print(f"прочитано_байт={size + token_bytes} событий={len(found)} журналов={count} "
                  f"сборка_мс={snapshot['сборка_мс']} цп_мс={int((time.process_time() - cpu) * 1000)} из_них_ветки_мс={flow_ms}")

    def snap_flow(self, period, now):
        """Вкладка веток — после карты; её сбой карту не роняет, а её снимок стареет, и страница это скажет."""
        try:
            self.flow = self.flow or FlowTab(own_state_dir(), private_names(), release_on=bool(conf_value("RELEASE_TRAIN_AT")),
                                             own_deploys=bool(conf_value("STACK_BUILD_CMD")))
            return self.flow.snap(period, now, self.tasks, self.launches)
        except Exception as err:  # noqa: BLE001 — вкладка не роняет живую карту
            events.emit("scripts/live-map.py", "live-map.flow", "error", journal=OWN_JOURNAL,
                        data={"ошибка": f"{type(err).__name__}: {err}"[:300]})
            return None


# --- демон --------------------------------------------------------------------

def viewer_mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return 0


def life_end(start):
    """Демон живёт до 58-й секунды минуты: крон запустит следующего."""
    limit = os.environ.get("LIVE_MAP_DEADLINE_S")
    return start + int(limit) if limit else start - (start % 60) + 58


def publish_accounts():
    """Сводка аккаунтов для коннектора виджета (harness/panel/mcp_connector.py) — раз в жизнь
    демона, то есть раз в минуту: панель каталог аккаунтов не читает, пишет агент."""
    try:
        path = account_status.publish()
        account_usage.start_if_due(json.loads(Path(path).read_text(encoding="utf-8")))
    except Exception as err:  # noqa: BLE001 — сводка аккаунтов не роняет живую карту
        events.emit("scripts/live-map.py", "account-status.publish", "error", journal=OWN_JOURNAL,
                    data={"ошибка": f"{type(err).__name__}: {err}"[:300]})


def panel_dir():
    return Path(config.конфиг()["PANEL_STATE_DIR"])


class History:
    """История нагрузки для диспетчера задач: идёт всегда, смотрят на карту или нет."""

    def __init__(self):
        self.ring, self.due = None, 0.0

    def turn(self):
        """Из оборота карты. Сбой записи карту не роняет: следующая попытка — в свой срок."""
        if time.monotonic() < self.due:
            return
        self.due = time.monotonic() + load_history.EVERY_S
        try:
            self.ring = self.ring or load_history.Ring(panel_dir() / load_history.FILE, past=lambda now: load_history.past_cpu(events.log_dir(), now))
            self.ring.add(load_history.take())
        except Exception as err:  # noqa: BLE001 — история не роняет живую карту
            self.ring = None
            events.emit("scripts/live-map.py", "live-map.history", "error", journal=OWN_JOURNAL,
                        data={"ошибка": f"{type(err).__name__}: {err}"[:300]})


def daemon():
    lock = open(own_state_dir() / "live-map.lock", "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return 0       # живой сборщик уже есть
    publish_accounts()
    end = life_end(time.time())
    collector = Collector()
    viewer = panel_dir() / "live-map.viewer"
    idle, fast, hold = setting("LIVE_MAP_IDLE_S", 60), setting("LIVE_MAP_PERIOD_S", 5), setting("LIVE_MAP_VIEWER_S", 120)
    mode, last, history = idle, 0, History()
    while time.time() < end:
        history.turn()
        watching = time.time() - viewer_mtime(viewer) <= hold
        due = time.time() - last >= mode
        # Будильник: зритель пришёл при медленном режиме — снимок сразу, не через минуту.
        alarm = watching and mode == idle and viewer_mtime(viewer) > last
        if due or alarm:
            mode = fast if watching else idle
            collector.snap(mode)
            last = time.time()
        second_server_load.start_if_due()
        agents_index.turn(collector.launches, mode)
        time.sleep(0.2)
    if collector.flow:
        collector.flow.start_writer()
    return 0


def selftest():
    doc = load_table(edges_path())
    claims = object_claims(doc, events.load_registry().get("journals") or {})
    for claim in claims:
        print("претензия:", claim)
    print(f"объектов {len(doc.get('объекты') or [])}, связей {len(doc.get('связи') or [])}")
    return 1 if claims else 0


def main(argv):
    if "--selftest" in argv:
        return selftest()
    if "--один-снимок" in argv:
        Collector().snap(setting("LIVE_MAP_IDLE_S", 60), "--отчёт" in argv)
        return 0
    return events.run("scripts/live-map.py", daemon, journal="live-map", name="live-map", heartbeat="live-map")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
