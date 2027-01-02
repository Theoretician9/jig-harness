# Часть scripts/live-map.py: объекты работы: помощники, проверки, слияние, выпуск, сеть копий.
# Исполняется в пространстве имён live-map.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции сборщика в пробе видна каждой части.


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
