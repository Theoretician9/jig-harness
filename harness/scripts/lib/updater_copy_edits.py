# Часть scripts/update.py: сор прогона, правки копии, перенос записей реестров.
# Исполняется в пространстве имён update.py (exec), а не импортом: имена частей и точки
# входа общие, и подмена update.<имя> в пробе видна каждой части.

def _содержимое(коммит: str, путь: str, каталог: Path):
    """Файл на указанной ревизии или None, если его там не было."""
    готово = _гит("show", f"{коммит}:{путь}", где=каталог)
    return готово.stdout if готово.returncode == 0 else None


# Код харнеса в пакете: его файлы идут парами (ворота ↔ реестр механизмов), половину не кладут.
ПУТИ_КОДА_ХАРНЕСА = ("harness/scripts/", "harness/config/", "harness/hooks/")
# Файлы данных: перестановка и повтор строк в них не меняют смысл, в коде меняют.
DATA_SUFFIXES = (".yaml", ".yml", ".json")
# Харнес у копии только для чтения: её правка кода харнеса уходит сюда и к нам находкой.
ПАПКА_ПРАВОК = "правки-копии"


def _load_data(path: str, text: str):
    """Дерево файла данных; битый текст бросает исключение разбора."""
    return json.loads(text) if path.endswith(".json") else yaml.safe_load(text)


def _normalize_data(node):
    """Дерево без порядка и повторов в списках; ключи словаря сравниваются как есть."""
    if isinstance(node, dict):
        return {ключ: _normalize_data(значение) for ключ, значение in node.items()}
    if isinstance(node, list):
        по_ключу = {}
        for элемент in map(_normalize_data, node):
            по_ключу.setdefault(
                json.dumps(элемент, sort_keys=True, ensure_ascii=False, default=str), элемент)
        return [по_ключу[ключ] for ключ in sorted(по_ключу)]
    return node


def litter_verdict(path: str, reference, disk) -> str:
    """"litter" | "meaning" | "unparsed" | "not_data".

    Мусор прогона — файл данных, равный эталону после нормализации списков (так прогон
    мутаций оставил дубли в probe-mutations.yaml копии сети, 24.11.2026): смысл тот же,
    держать им обновление незачем. Код и непонятное — не мусор."""
    if not path.endswith(DATA_SUFFIXES):
        return "not_data"
    if reference is None or disk is None:
        return "meaning"
    try:
        прежнее, нынешнее = _load_data(path, reference), _load_data(path, disk)
    except Exception:
        return "unparsed"
    return "litter" if _normalize_data(прежнее) == _normalize_data(нынешнее) else "meaning"


def _keep_litter_copies(каталог: Path, archive: Path, пути: list, папка: str = "мусор-прогона") -> str:
    """Копии файлов-мусора в <архив>/мусор-прогона/<путь>, сверенные байтами; пусто — легли.

    Файл выходит из «сберечь» только после этого: без копии прежний вид пропал бы (И-1)."""
    for путь in пути:
        откуда, куда = каталог / путь, archive / папка / путь
        try:
            куда.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(откуда, куда)
            if куда.read_bytes() != откуда.read_bytes():
                return "байты разошлись"
        except OSError as сбой:
            return сбой.strerror or str(сбой)
    return ""


def _дополнить_извлечение() -> None:
    """Обновлятор исполняется из извлечения — довезти весь harness/scripts своего коммита.
    Извлекает ПРЕЖНИЙ обновлятор копии (или команда перехода) своим списком путей:
    update.py, lib, config. Список — договор между версиями, новым его не расширить,
    а соседи-гейты, которых зовёт обновлятор, в него не входят (поезд 09.12.2026)."""
    извлечение = Path(__file__).resolve().parents[2]
    if not извлечение.name.startswith(ПРЕФИКС_ИЗВЛЕЧЕНИЯ):
        return
    коммит = os.environ.get(МЕТКА_ПЕРЕЗАПУСКА) or "FETCH_HEAD"
    архив = subprocess.run(["git", "archive", "--format=tar", коммит, "--", "harness/scripts"],
                           cwd=str(пакет()), capture_output=True, timeout=120)
    if архив.returncode == 0:
        with tarfile.open(fileobj=io.BytesIO(архив.stdout)) as tar:
            tar.extractall(извлечение, filter="data")


def _соседний(имя: str, файл: str):
    путь = Path(__file__).resolve().with_name(файл)
    if not путь.is_file():
        _дополнить_извлечение()
    спека = importlib.util.spec_from_file_location(имя, путь)
    модуль = importlib.util.module_from_spec(спека)
    спека.loader.exec_module(модуль)
    return модуль


def _добавленные_правками_копии(каталог: Path, база: str, добавленные_строки) -> list:
    """[(путь пакета, строка, текст)]: что копия добавила в пакет от публичной базы —
    свои коммиты, незакоммиченное и новые файлы вне git; всё это раскладка понесёт в проект."""
    дифф = _гит("diff", "-U0", "--no-color", "--no-ext-diff", "--diff-filter=d", база, где=каталог).stdout
    строки = добавленные_строки(дифф)
    новые = _гит("ls-files", "--others", "--exclude-standard", "-z", где=каталог).stdout
    for путь in filter(None, новые.split("\0")):
        try:
            текст = (каталог / путь).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        строки += [(путь, номер, с) for номер, с in enumerate(текст.splitlines(), 1)]
    return строки


def copy_edits_dirt(каталог: Path, база: str, проект: Path) -> list:
    """«файл:строка: …» — добавленные копией строки пакета, на которых встанут гейты чистоты
    коммита укладки (харнес_не_чист, карточки_в_коммите). Их же правила и данные: судья,
    разошедшийся с гейтом, пропустил бы то, что тот отвергнет после часа ворот."""
    чистота = _соседний("check_harness_clean", "check-harness-clean.py")
    замок = _соседний("check_commit_map_ids", "check-commit-map-ids.py")
    строки = [(п, н, т, замок.сверка.место_в_проекте(п))
              for п, н, т in _добавленные_правками_копии(каталог, база, замок.добавленные_строки)]
    строки = [с for с in строки if с[3]]   # пути без пары в проекте раскладка не кладёт
    if not строки:
        return []
    имена = чистота.имена_продукта()
    продукт = re.compile("|".join(map(re.escape, имена)), re.IGNORECASE) if имена else None
    try:
        карточки = замок.чистота.образец_карточек(замок.чистота.карточки_проекта(каталог, каталог, проект))
    except замок.чистота.ОтказКарты:
        карточки = None   # карты нет — гейт копии тоже жёлтый, а не красный
    правила_файл = проект / "harness" / "config" / "public-build.yaml"
    правила = (yaml.safe_load(правила_файл.read_text(encoding="utf-8")) or {}
               if правила_файл.is_file() else {})
    скилы = замок.сверка.скилы_наборов(каталог)
    находки = []
    for путь, номер, текст, в_проекте in строки:
        найдено = продукт.search(текст) if продукт and not в_проекте.startswith(чистота.ПРОИЗВОДНЫЕ) else None
        if найдено:
            находки.append(f"{путь}:{номер}: имя продукта «{найдено.group(0)}»")
        if карточки and замок.едет_в_сборку(в_проекте, правила, скилы):
            находки += [f"{путь}:{номер}: карточка={ид}" for ид in dict.fromkeys(карточки.findall(текст))]
    return находки


# Словарь имён пакета: копия дописывала в него слова своего продукта, и обновление вставало
# на чистоте пакета (sample-28 с 12.12.2026). Своим словам копии место — её словарь NAME_WORDS_LOCAL.
NAME_WORDS_PACKAGE = "harness/config/name-words-allowlist.txt"


def name_words_only(dirt: list) -> bool:
    return bool(dirt) and all(entry.startswith(f"{NAME_WORDS_PACKAGE}:") for entry in dirt)


def move_name_words_to_local(каталог: Path, база: str) -> tuple:
    """Слова, добавленные копией в словарь имён пакета, → её словарь; файл пакета — как в базе.
    → (путь словаря копии, перенесённые слова, беда). Сначала запись словаря копии, потом
    возврат файла пакета: упавшая запись не теряет слов. Свои коммиты копии с этими словами
    уходят в ветку-страховку обычным путём постановки."""
    имена = _соседний("check_file_names", "check-file-names.py")
    замок = _соседний("check_commit_map_ids", "check-commit-map-ids.py")
    свой = имена.путь_словаря_копии()
    добавленные = [т for п, _, т in _добавленные_правками_копии(каталог, база, замок.добавленные_строки)
                   if п == NAME_WORDS_PACKAGE]
    были = set(имена.слова_файла(свой))
    новые = [с for с in dict.fromkeys(имена.слова_строк(добавленные)) if с not in были]
    базовый = _гит("show", f"{база}:{NAME_WORDS_PACKAGE}", где=каталог)
    try:
        свой.parent.mkdir(parents=True, exist_ok=True)
        with свой.open("a", encoding="utf-8") as fh:
            fh.writelines(f"{с}\n" for с in новые)
        файл = каталог / NAME_WORDS_PACKAGE
        if базовый.returncode == 0:
            файл.write_text(базовый.stdout, encoding="utf-8")
        else:
            файл.unlink(missing_ok=True)   # файла в базе нет — его завела копия
    except OSError as беда:
        return свой, новые, str(беда)
    return свой, новые, ""


def _carry_registries(folder: Path, base_text) -> list:
    """Свои записи копии из реестров folder/harness/config → в слой копии (copy_layer.carry) →
    пути, где копия ничего кроме своих записей не меняла. base_text(путь) — прежняя сборка
    файла или None. Слой не записан — файл остаётся за копией, обновление идёт."""
    whole = []
    for name in copy_layer.registry_names():
        rel = f"harness/config/{name}.yaml"
        base = base_text(rel)
        if base is None or not (folder / rel).is_file():
            continue
        own_text = (folder / rel).read_text(encoding="utf-8")
        if own_text == base:
            continue
        try:
            ids, complete = copy_layer.carry(name, own_text, base)
        except copy_layer.CopyLayerError as error:
            print(f"[обновление] {rel}: свои записи копии в слой не перенесены: {error}")
            continue
        if ids:
            print(f"[обновление] {rel}: свои записи копии — в слое {copy_layer.layer_path(name)}: "
                  f"{', '.join(map(str, ids))}")
        if complete:
            whole.append(rel)
    return whole


def carry_package_records(каталог: Path, база: str) -> list:
    """Записи, которые копия внесла в хранилище пакета: его обновление кладёт поверх."""
    return _carry_registries(каталог, lambda rel: _содержимое(база, rel, каталог))


def carry_project_records(project: Path) -> list:
    """Записи, которые копия внесла в проект. Прежняя сборка — blob из описи раскладки."""
    try:
        manifest = layout_manifest.parse_bytes((project / layout_manifest.MANIFEST_NAME).read_bytes())
    except OSError:
        return []
    if isinstance(manifest, layout_manifest.ManifestBroken):
        return []

    def laid(rel: str):
        row = manifest.body.get(rel) or manifest.kept.get(rel)
        done = _гит("cat-file", "blob", row[0], где=пакет()) if row else None
        return done.stdout if done is not None and done.returncode == 0 else None
    return _carry_registries(project, laid)
