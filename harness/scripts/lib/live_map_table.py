# Часть scripts/live-map.py: настройки, время и таблица объектов и связей.
# Исполняется в пространстве имён live-map.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена функции сборщика в пробе видна каждой части.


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
