# Часть scripts/live-map.py: сутки: что видно за день, и размер снимка.
# Исполняется в пространстве имён live-map.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции сборщика в пробе видна каждой части.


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
