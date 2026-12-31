# Часть scripts/status-report.py: исполняется в его пространстве имён.
# Задачи окна: семья карточек, сделано или делается, кто делал, название.


def has_window_work(key: str, members: list, carry: set, commits: dict) -> bool:
    """Работа в окне: свежий запуск, коммит «Dev-Map» после среза или несообщённое с прошлой сборки."""
    return key in carry or key in commits or any(m.fresh for m in members)


def window_tasks(tasks: dict, gone: set, carry: set, commits: dict, cards: dict) -> list:
    """Задачи с работой в окне. Коммит без запуска считается только у известной карточки."""
    found = []
    for key in list(tasks) + [k for k in commits if k in cards and k not in tasks]:
        members = [m for m in tasks.get(key, []) if m.call not in gone]
        if not has_window_work(key, members, carry, commits):
            continue
        fresh = [m for m in members if m.fresh]
        found.append(Task(key, members, [m for m in members if not m.done], fresh or (members if key in carry else [])))
    return found


def family_root(key: str, cards: dict) -> str:
    """Зонтик семьи: карточка, в чьей папке .tasks/<X>/ лежит спека этой карточки; иначе она сама."""
    found = SPEC_FOLDER.search(str((cards.get(key) or {}).get("spec") or ""))
    return found.group(1) if found and found.group(1) != key and found.group(1) in cards else key


def work_time(task: Task, commits: dict, now: datetime) -> datetime:
    """Когда в задаче последний раз работали: идущий запуск — сейчас, иначе конец запуска или коммит."""
    moments = [m.finished_at or now for m in task.window] + [c.ts for c in commits.get(task.key, [])]
    return max(moments, default=datetime.min.replace(tzinfo=timezone.utc))


def one_per_family(found: list, cards: dict, commits: dict) -> list:
    """Семья — одна строка: член с последней работой; зонтик — только если у детей работы нет."""
    now = datetime.now(timezone.utc)
    groups = {}
    for task in found:
        groups.setdefault(family_root(task.key, cards), []).append(task)
    picked = []
    for root, group in groups.items():
        pool = [t for t in group if t.key != root] or group
        picked.append(max(pool, key=lambda t: work_time(t, commits, now)))
    return picked


def is_finished(task: Task, cards: dict) -> bool:
    """Карточка решает: test/done/принято — сделано, иначе делается, хоть никто и не работает. Задача без
    карточки («дело:…») — по запускам: идущих нет — сделана."""
    card = cards.get(task.key)
    if card:
        return card.get("status") in FINISHED_CARD_STATUSES
    return not task.running


def split_tasks(found: list, cards: dict) -> tuple:
    done = [t for t in found if is_finished(t, cards)]
    return done, [t for t in found if not is_finished(t, cards)]


def who_line(members: list, labels: dict) -> str:
    """«Подпись (роль, роль), …»: одна запись на модель, роли без повторов в порядке ROLE_ORDER."""
    roles = {}
    for member in members:
        roles.setdefault(label_of(labels, member.model), set()).add(member.role)
    return ", ".join(f"{label} ({', '.join(sorted(found, key=ROLE_ORDER.get))})"
                     for label, found in roles.items())


def card_index(dev_map: dict) -> dict:
    return {t.get("id"): t for line in dev_map.get("lines") or [] for t in line.get("tasks") or []}


def evolution_title(title: str) -> str:
    """Заголовок карточки сети копий «<вид> от <копия>: <ярлык>» — по-человечески: латинский ярлык и «?»
    владельцу ничего не говорят. Другой заголовок возвращается как есть."""
    found = EVOLUTION_TITLE.match(title)
    if not found:
        return title
    kind, sender = found.groups()
    sender = "" if sender == EVOLUTION_KIND_UNKNOWN else f" {sender}"
    if kind == EVOLUTION_KIND_UNKNOWN:
        return f"Находка копии{sender}, не разобрана"
    return f"{kind.capitalize()} от копии{sender}"


def short_title(card: dict) -> str:
    """Подпись для строки: поле «коротко»; иначе целый заголовок, а длинный — часть до « — » или «: »."""
    own = str(card.get("коротко") or "").strip()
    title = evolution_title(str(card.get("title") or "").strip())
    if own or len(title) <= LINE_MAX - NUMBER_ROOM:
        return own or title
    # Тире отделяет суть от пояснения грубее, чем двоеточие: «Скорость: харнес … — мощность по …».
    sep = next((s for s in TITLE_SPLITS if s in title), "")
    return title.split(sep, 1)[0] if sep else title


def title_of(key: str, members: list, cards: dict) -> str:
    """Название карточки, если оно русское; иначе — описание запуска без латиницы и ярлыка роли."""
    card = short_title(cards.get(key) or {})
    if CYRILLIC.search(card):
        return card
    text = next((t for t in (russian_only(m.desc) for m in members) if t), DEFAULT_TITLE)
    return text[0].upper() + text[1:]
