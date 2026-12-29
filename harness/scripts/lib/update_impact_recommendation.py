# Часть scripts/update_impact.py: класс рекомендации по таблице правил.
# Исполняется в пространстве имён update_impact.py (exec), а не импортом: имена частей и точки
# входа общие, порядок частей — кортеж PARTS точки входа.

# ── класс рекомендации (§3.5): первое сработавшее правило по порядку ─────────
# Правка нашего кода нужна, только когда имени, которым он пользуется, больше нет: «поведение» и «новое»
# код не ломают — по ним карточек не заводим.
CODE_CHANGES = ("удалено", "переименовано")
ANALYSIS_FAILED = ("не_вместилось", "имён_нет", "нет_изменений_источника", "модель_отказала")
RESTART_CLASSES = {"ничего": "сейчас_без_перезапуска", "сессия": "с_перезапуском_сессии",
                   "служба": "с_перезапуском_службы", "машина": "в_окно_перезагрузки"}


class Facts(NamedTuple):
    record: dict
    part: dict
    owner_no: bool
    night: object                   # вызов → True | False | None: ночной карман читается, только если до него дошло
    card: Optional[str] = None      # открытая карточка правки кода части (строка 1)
    card_days: Optional[int] = None  # суток в plan, когда напоминание идёт в этом прогоне


def fresh_breaking(record):
    """Ломающие пункты с нашими именами, не снятые карточкой в test или закрытой."""
    return [hit for hit in record["задетые"] if hit["ломающий"] and hit["запись"] not in record["снято_карточкой"]]


def open_card_reason(facts):
    days = f" {facts.card_days} суток" if facts.card_days else ""
    return f"ждёт правки кода{days}: {facts.card}"


def restart_kind(facts):
    return (facts.part.get("перезапуск") or "").split(":")[0]


def environment_reason(facts):
    need = facts.record["нужна_среда"]
    return f"нужна {need['часть']} {need['условие']} (стоит {need['текущая']})"


RECOMMENDATION_RULES = [
    (lambda f: f.owner_no, "отложить", lambda f: "владелец ответил «нет» на эту версию"),
    (lambda f: f.card, "правка_кода", open_card_reason),
    (lambda f: f.record["состояние"] in ("модель_отказала", "не_вместилось")
     and fresh_breaking(f.record), "правка_кода",
     lambda f: "ломающий пункт с нашим именем, модель его не разобрала"),
    (lambda f: f.record["подтверждено_моделью"], "правка_кода",
     lambda f: "модель подтвердила изменение нашего имени"),
    (lambda f: f.record["нужна_среда"], "отложить", environment_reason),
    (lambda f: f.record["состояние"] in ANALYSIS_FAILED and "безопасность" not in f.record["классы"], "отложить",
     lambda f: f.record["причина"] or f.record["состояние"]),
    (lambda f: f.night() is True, "поставит_ночью", None),
    (lambda f: restart_kind(f) == "ничего", RESTART_CLASSES["ничего"], None),
    (lambda f: restart_kind(f) == "сессия", RESTART_CLASSES["сессия"], None),
    (lambda f: restart_kind(f) == "служба", RESTART_CLASSES["служба"], None),
    (lambda f: restart_kind(f) == "машина", RESTART_CLASSES["машина"], None),
    (lambda f: True, "отложить", lambda f: "в реестре у части нет поля «перезапуск»"),
]


def recommend(facts):
    record = facts.record
    record["перезапуск"] = facts.part.get("перезапуск")
    for condition, klass, reason in RECOMMENDATION_RULES:
        if condition(facts):
            record["класс"] = klass
            if reason:
                record["причина"] = reason(facts)
            break
    record["срочность"] = "высокая" if "безопасность" in record["классы"] else None
    pin = ((facts.part.get("установка") or {}).get("закрепление") or {}).get("ключ")
    if pin and record["класс"] in RESTART_CLASSES.values():
        record["смена_закрепления"] = pin
