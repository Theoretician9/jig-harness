# Часть scripts/update_impact.py: классы записей и деление записи на пункты.
# Исполняется в пространстве имён update_impact.py (exec), а не импортом: имена частей и точки
# входа общие, порядок частей — кортеж PARTS точки входа.

# ── классы ──────────────────────────────────────────────────────────────────
class Rules(NamedTuple):
    words: dict
    cve: re.Pattern
    settings: dict                  # прочие разделы файла данных


def load_rules(path):
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return Rules({cls: [re.compile(p) for p in patterns] for cls, patterns in data["слова"].items()},
                 re.compile(data["cve"]), {"имена": data["имена"], "модель": data["модель"],
                                           "карточка": data["карточка"], "отчёт": data["отчёт"]})


def has_words(rules, cls, text):
    return any(p.search(text) for p in rules.words.get(cls, []))


def upstream_major(version):
    """Первое число версии автора пакета: без эпохи `N:` и без ревизии дистрибутива после первого `-`."""
    return re.match(r"\d*", re.sub(r"^\d+:", "", version).split("-")[0]).group()


def structural_class(shape, version, current):
    """Класс по смене номера. У debian «новое» по номеру не ставится (политика SRU), а смена старшего
    номера автора — исключение из SRU, то есть «ломающее»; эпоха и ревизия дистрибутива ничего не значат."""
    if shape == "debian":
        return "ломающее" if upstream_major(version) != upstream_major(current) else None
    now, was = sf.numeric_key(version), sf.numeric_key(current)
    if now[:1] != was[:1]:
        return "ломающее"
    return "новое" if now[:2] != was[:2] else None


def breaking_item(rules, text):
    """Ломающее слово в пункте исправления («Fixed … no longer crashes») не ломает: пункт чинит, а не убирает."""
    return has_words(rules, "ломающее", text) and not has_words(rules, "исправление", text)


def without_fixes(rules, text):
    """Текст записи без пунктов исправления; заголовки остаются — «## BREAKING» ломает и без слова в пункте."""
    items = split_items(text)
    return "\n".join(list(dict.fromkeys(item.header for item in items))
                     + [item.text for item in items if not has_words(rules, "исправление", item.text)])


def entry_classes(shape, entry, current, rules):
    found = {structural_class(shape, entry.version, current)} - {None}
    found |= {"ломающее"} if has_words(rules, "ломающее", without_fixes(rules, entry.text)) else set()
    found |= {"новое"} if has_words(rules, "новое", entry.text) else set()
    if entry.security or any(p.endswith("-security") for p in entry.pocket.split()) \
            or has_words(rules, "безопасность", entry.text):
        found.add("безопасность")
    if not found & {"ломающее", "новое"}:
        found.add("исправление")
    return sorted(found, key=CLASS_ORDER.index)


def ordered(classes):
    return sorted(set(classes), key=CLASS_ORDER.index)


# ── пункты записи (§3.4) ────────────────────────────────────────────────────
BULLET = re.compile(r"^ *[-*] ")
HEADING = re.compile(r"^#+\s")
AUTHOR = re.compile(r"^ -- ")


class Item(NamedTuple):
    number: int
    header: str                     # ближайший предшествующий заголовок записи: он решает смысл пункта
    text: str


def split_items(text):
    """Пункт — строка-маркер и всё глубже её отступа; маркер не глубже начала текущего пункта открывает новый.

    Свободная строка вне пункта — пункт сама по себе. Одно правило для markdown выпусков и записей Ubuntu.
    """
    groups, header, current = [], "", None
    for line in map(str.rstrip, text.splitlines()):
        indent = len(line) - len(line.lstrip())
        if not line or AUTHOR.match(line):
            current = None
        elif HEADING.match(line):
            header, current = line, None
        elif current and indent > current[0]:
            current[2].append(line)
        else:
            group = [indent, header, [line]]
            groups.append(group)
            current = group if BULLET.match(line) else None
    return [Item(number, group[1], "\n".join(group[2])) for number, group in enumerate(groups, 1)]
