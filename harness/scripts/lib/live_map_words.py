# Часть scripts/live-map.py: карта задач, фразы и сборка строк снимка.
# Исполняется в пространстве имён live-map.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции сборщика в пробе видна каждой части.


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
