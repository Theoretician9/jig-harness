#!/usr/bin/env python3
"""Слой копии для реестров-данных: файл пакета + свой файл установки.

Раскладка пакета перезаписывает harness/config/<реестр>.yaml целиком, поэтому запись
копии в нём живёт до первого обновления. Своё копия держит в
<COPY_LAYER_DIR>/<реестр>.local.yaml — того же вида, что файл пакета, только с
нужными разделами. Читатель реестра берёт оба через load_registry().

Как сливать — данные, раздел «реестры» harness/config/copy-layer.yaml: для реестра —
его разделы (поле верхнего уровня) и поле-id записи. Раздел-словарь: ключ словаря и
есть id, запись слоя с тем же ключом заменяет пакетную. Раздел-список: запись слоя
с тем же значением поля id заменяет пакетную на её месте, новая дописывается в конец.
Раздел «строки: true» — список строк: слой только дописывает свои.
Разделы, не объявленные в «реестрах», слой задать не может: молча подменённое
скалярное поле реестра (потолок, маска) судья не отличил бы от пакетного. Записи из
перечня «неизменны» раздела, а при «только_новые: true» — любые, слой не заменяет: ими держатся запреты харнеса.

Перенос: carry() дописывает в слой записи копии, найденные в файле ПАКЕТА, — их зовёт
обновление до раскладки. Своя запись — та, чьего id нет в прежней сборке; правка
пакетной записи своей не считается: слой навсегда закрыл бы ею новую запись пакета.
Раздел «перенос: папка версии» ждёт RELEASE_DIR=1: файлами раскладки записи копии остаются в её
файле — его читает и тот, кто слоя не знает (инварианты в harness/CLAUDE.md).

Каталог слоя: дверь HARNESS_COPY_LAYER_DIR → ключ COPY_LAYER_DIR harness.conf →
<корень установки>/agent. Под HARNESS_SELFTEST без двери слой не читается: стенд с
образцом harness.conf назвал бы слой живой машины.

CLI:
  copy_layer.py --check   разбор раздела «реестры» против файлов пакета; rc 1 — претензии
"""
import errno
import json
import os
import re
import stat
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402

LAYER_DIR_KEY = "COPY_LAYER_DIR"
LAYER_DIR_DOOR = "HARNESS_COPY_LAYER_DIR"
LAYER_SUFFIX = ".local.yaml"
SPEC_SECTION = "реестры"
CARRIED_ON_RELEASE = "папка версии"
# Слой читает и сторож команд с пределом 15 с на хук: 256 КБ — около 2700 записей и 0,6 с разбора,
# мегабайт — больше 3 с. Реестр пакета предела не знает: его размер держит раскладка, а не копия.
LAYER_LIMIT = 256 * 1024
# Размер разбора не держит: 40 КБ скобок вешали его дольше минуты, 351 байт «<<» со ссылками — 2,4 с
# и вдевятнадцатеро на каждую ступень, число «1:1:…» дорожает квадратом. Реестры пакета укладываются
# в глубину 6 и ссылок не знают.
LAYER_DEPTH = 32
SCALAR_COLONS = 1000
# Чем кончается чтение битого слоя. ValueError — не UTF-8 (UnicodeDecodeError), дата 2026-13-45 и
# сам CopyLayerError; TypeError — id записи списком или разделы с ключами разных типов.
LAYER_FAULTS = (OSError, yaml.YAMLError, ValueError, TypeError)


class CopyLayerError(ValueError):
    """Раздел «реестры» или слой копии не по форме."""


def config_dir() -> Path:
    return config.корень_дерева(__file__) / "harness" / "config"


def spec_path() -> Path:
    return config_dir() / "copy-layer.yaml"


def own_masks(package: Path) -> list:
    """Маски мест копии в проекте. Таблица — выпуска: маска, вписанная копией, укрыла бы любой её файл."""
    table = Path(package) / "harness" / "config" / spec_path().name
    return [place["маска"] for place in _read_yaml(table)["места"] if place.get("маска")]


# Реестр журналов читается на каждый вызов events.py: C-загрузчик в разы быстрее.
LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def _open_nonblocking(path, flags: int) -> int:
    return os.open(path, flags | os.O_NONBLOCK)


def _read_text(path: Path, limit: int = -1) -> str:
    """Текст обычного файла не больше limit байт (-1 — без предела)."""
    # O_NONBLOCK: open() канала (FIFO) без писателя иначе ждёт его вечно, до проверки вида файла.
    with open(path, "rb", opener=_open_nonblocking) as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise OSError(errno.EINVAL, "не обычный файл", str(path))
        raw = fh.read(limit + 1 if limit >= 0 else -1)
    if 0 <= limit < len(raw):
        raise OSError(errno.EFBIG, f"файл больше предела {limit} байт", str(path))
    return raw.decode("utf-8")


def _read_yaml(path: Path):
    return yaml.load(_read_text(path), Loader=LOADER)


def _refuse_costly(text: str) -> None:
    """Отказ слою, чей разбор может не кончиться за предел хука. События идут потоком: обход
    обрывается на первом же превышении, до построения дерева."""
    depth = 0
    for event in yaml.parse(text, Loader=LOADER):
        if isinstance(event, yaml.CollectionStartEvent):
            depth += 1
            if depth > LAYER_DEPTH:
                raise CopyLayerError(f"вложенность больше предела {LAYER_DEPTH}")
        elif isinstance(event, yaml.CollectionEndEvent):
            depth -= 1
        elif isinstance(event, yaml.AliasEvent):
            raise CopyLayerError(f"ссылка *{event.anchor}: ссылки YAML в слое не читаются, впишите значение")
        elif isinstance(event, yaml.ScalarEvent) and event.value.count(":") > SCALAR_COLONS:
            raise CopyLayerError(f"в одном значении больше {SCALAR_COLONS} двоеточий")


def _parse_sections(entry, where: str) -> list:
    sections = entry.get("разделы") if isinstance(entry, dict) else None
    if not isinstance(sections, list) or not sections:
        raise CopyLayerError(f"{where}: нет списка «разделы»")
    for section in sections:
        if not isinstance(section, dict) or not isinstance(section.get("ключ"), str):
            raise CopyLayerError(f"{where}: раздел {section!r} без строки «ключ»")
        if section.get("перенос", CARRIED_ON_RELEASE) != CARRIED_ON_RELEASE:
            raise CopyLayerError(f"{where}: раздел {section['ключ']}: «перенос» бывает только «{CARRIED_ON_RELEASE}»")
        if "id" in section and not isinstance(section["id"], str):
            raise CopyLayerError(f"{where}: раздел {section['ключ']}: «id» не строка")
        if not isinstance(section.get("неизменны", []), list):
            raise CopyLayerError(f"{where}: раздел {section['ключ']}: «неизменны» не список")
        if not isinstance(section.get("только_новые", False), bool):
            raise CopyLayerError(f"{where}: раздел {section['ключ']}: «только_новые» не true и не false")
    return sections


def _parse_specs(path=None) -> tuple:
    """({имя реестра: запись}, [изъян…]); запись — {разделы: [{ключ, id?, неизменны?, только_новые?}], носитель?}.
    Изъяны копятся, а не обрывают разбор: проба раздела должна назвать все сразу."""
    path = Path(path or spec_path())
    entries = (_read_yaml(path) or {}).get(SPEC_SECTION)
    if not isinstance(entries, list):
        return {}, [f"{path}: нет списка «{SPEC_SECTION}»"]
    specs, defects = {}, []
    for entry in entries:
        name = entry.get("имя") if isinstance(entry, dict) else None
        if not isinstance(name, str) or not name:
            defects.append(f"{path}: запись {entry!r} без «имя»")
            continue
        try:
            _parse_sections(entry, f"{path}: реестр {name}")
            specs[name] = entry
        except CopyLayerError as error:
            defects.append(str(error))
    return specs, defects


def _specs(path=None) -> dict:
    specs, defects = _parse_specs(path)
    if defects:
        raise CopyLayerError("; ".join(defects))
    return specs


def registry_names(path=None) -> list:
    return sorted(_specs(path))


def _entry(name: str, path=None) -> dict:
    specs = _specs(path)
    if name not in specs:
        raise CopyLayerError(f"реестра «{name}» нет в разделе «{SPEC_SECTION}» {path or spec_path()}: "
                             f"слой ему не объявлен (объявлены: {', '.join(sorted(specs))})")
    return specs[name]


def layer_dir():
    door = os.environ.get(LAYER_DIR_DOOR)
    if door:
        return Path(door)
    if os.environ.get("HARNESS_SELFTEST") == "1":
        return None
    configured = config.из_файла(config.путь_harness_conf()).get(LAYER_DIR_KEY)
    return Path(configured or f"{config.корень()}/agent")


def _layer_file(name: str, entry: dict, folder=None):
    """Файл слоя реестра; None — слоя нет. «носитель» — реестр, чьи записи копии уже живут
    в файле другого ключа: второй файл завёл бы двух судей одного факта."""
    carrier = entry.get("носитель")
    if not carrier:
        folder = folder or layer_dir()
        return Path(folder) / f"{name}{LAYER_SUFFIX}" if folder else None
    door = os.environ.get(f"HARNESS_{carrier['ключ']}")
    if door:
        return Path(door)
    if os.environ.get("HARNESS_SELFTEST") == "1":
        return None
    configured = config.из_файла(config.путь_harness_conf()).get(carrier["ключ"])
    return Path(configured or f"{config.корень()}/agent/{carrier['файл']}")


def layer_path(name: str):
    return _layer_file(name, _entry(name))


def _read_layer(path: Path, entry: dict):
    """Слой как есть; у общего носителя — только разделы этого реестра. Файла нет — пусто."""
    try:
        text = _read_text(path, LAYER_LIMIT)
    except FileNotFoundError:
        return {}
    _refuse_costly(text)
    layer = yaml.load(text, Loader=LOADER)
    if entry.get("носитель") and isinstance(layer, dict):
        layer = {s["ключ"]: layer[s["ключ"]] for s in entry["разделы"] if layer.get(s["ключ"])}
    return layer


def _refuse_fixed(own_ids, package_ids, section: dict) -> None:
    fixed = sorted(set(own_ids) & set(package_ids if section.get("только_новые") else section.get("неизменны") or ()))
    if fixed:
        raise CopyLayerError(f"раздел {section['ключ']}: записи {', '.join(fixed)} держат запрет харнеса — "
                             "слой их не заменяет")


def _merge_list(records: list, own: list, id_field: str, key: str) -> list:
    if not isinstance(own, list):
        raise CopyLayerError(f"раздел {key}: в слое {type(own).__name__}, а нужен список")
    if not all(isinstance(r, dict) and id_field in r for r in own):
        raise CopyLayerError(f"раздел {key}: запись слоя без поля «{id_field}»")
    by_id = {r[id_field]: r for r in own}
    merged = [by_id.pop(r.get(id_field), r) if isinstance(r, dict) else r for r in records]
    return merged + list(by_id.values())


def merge(document: dict, layer, sections: list) -> dict:
    """Новый реестр: пакет + слой по правилам разделов. Документ пакета не меняется."""
    if not isinstance(layer, dict):
        raise CopyLayerError(f"слой — {type(layer).__name__}, а нужен словарь разделов")
    declared = {s["ключ"]: s for s in sections}
    unknown = sorted(set(layer) - set(declared))
    if unknown:
        raise CopyLayerError(f"разделы {', '.join(map(str, unknown))} слою не объявлены "
                             f"(объявлены: {', '.join(declared)})")
    merged = dict(document)
    for key, own in layer.items():
        id_field = declared[key].get("id")
        if declared[key].get("строки"):
            merged[key] = list({**_by_id(document.get(key), declared[key]), **_by_id(own, declared[key])})
        elif id_field:
            records = document.get(key) or []
            merged[key] = _merge_list(records, own or [], id_field, key)
            _refuse_fixed((r[id_field] for r in own or []), (r.get(id_field) for r in records), declared[key])
        elif isinstance(own or {}, dict):
            merged[key] = {**(document.get(key) or {}), **(own or {})}
            _refuse_fixed(own or {}, document.get(key) or {}, declared[key])
        else:
            raise CopyLayerError(f"раздел {key}: в слое {type(own).__name__}, а нужен словарь")
    return merged


def _overlay(name: str, document: dict, entry: dict, folder=None) -> dict:
    """Слой правит копия руками, а читают его гейты и демоны: битый слой не должен ронять
    их, поэтому — строка в stderr и реестр пакета."""
    path = _layer_file(name, entry, folder)
    if path is None:
        return document
    try:
        return merge(document, _read_layer(path, entry), entry["разделы"])
    except LAYER_FAULTS as error:
        print(f"copy_layer: слой копии {path} не прочитан ({type(error).__name__}: {error}) — "
              f"беру реестр {name} пакета без слоя", file=sys.stderr)
        return document


def with_layer(name: str, document: dict, spec=None) -> dict:
    """Уже прочитанный реестр с наложенным слоем копии."""
    return _overlay(name, document, _entry(name, spec))


def load_registry(name: str, path=None, spec=None, folder=None) -> dict:
    """harness/config/<name>.yaml пакета (или path — дверь пробы) со слоем копии.
    folder — каталог слоя, названный читателем: судья согласия берёт его у машины, не у окружения."""
    # Сперва объявление: необъявленный реестр — ошибка слоя, а не «файла нет».
    entry = _entry(name, spec)
    document = _read_yaml(Path(path or config_dir() / f"{name}.yaml")) or {}
    return _overlay(name, document, entry, folder)


def _by_id(value, section: dict) -> dict:
    """{id: запись} раздела — словаря или списка; у списка строк id — сама строка."""
    if not value:
        return {}
    if section.get("строки"):
        if isinstance(value, list) and all(isinstance(line, str) for line in value):
            return {line: line for line in value}
        raise CopyLayerError(f"раздел {section['ключ']}: нужен список строк")
    id_field = section.get("id")
    if not id_field and isinstance(value, dict):
        return value
    if id_field and isinstance(value, list) and all(isinstance(r, dict) and id_field in r for r in value):
        return {r[id_field]: r for r in value}
    raise CopyLayerError(f"раздел {section['ключ']} не по форме реестра")


def _is_list(section: dict) -> bool:
    return bool(section.get("id") or section.get("строки"))


def _dump(section: dict, records: dict) -> str:
    """Строки записей без отступа: элементы списка или пары словаря."""
    value = list(records.values()) if _is_list(section) else records
    return yaml.safe_dump(value, allow_unicode=True, sort_keys=False, width=4096)


def _insert(text: str, section: dict, records: dict) -> str:
    """Дописать записи текстом под ключ раздела: пересборка файла стёрла бы комментарии копии."""
    lines, block = text.splitlines(), _dump(section, records).splitlines()
    header = re.compile(rf"""["']?{re.escape(section['ключ'])}["']?:\s*(#.*)?$""")
    at = next((i for i, line in enumerate(lines) if header.match(line)), None)
    if at is None:
        lines.append(f"{section['ключ']}:")
        at = len(lines) - 1
    first = next((line for line in lines[at + 1:] if line.strip() and not line.lstrip().startswith("#")), "")
    indented = first[:1] == " " or (_is_list(section) and first.startswith("- "))
    indent = first[:len(first) - len(first.lstrip())] if indented else "  "
    lines[at + 1:at + 1] = [indent + line for line in block]
    return "\n".join(lines) + "\n"


def _write_layer(path: Path, entry: dict, missing: dict) -> None:
    """Дописать в слой записи {ключ раздела: {id: запись}}. Текст пишется, только если он
    разбирается ровно в прежний слой плюс эти записи."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        text = ""
    before = yaml.safe_load(text) or {}
    expected = dict(before)
    for section in entry["разделы"]:
        records = missing.get(section["ключ"])
        if not records:
            continue
        old = before.get(section["ключ"])
        expected[section["ключ"]] = ([*records.values(), *(old or [])] if _is_list(section)
                                     else {**records, **(old or {})})
        if path.suffix != ".json":
            text = _insert(text, section, records)
    if path.suffix == ".json":
        # default=str: дата без кавычек в YAML — объект даты, а JSON знает только строку.
        text = json.dumps(expected, indent=2, ensure_ascii=False, default=str) + "\n"
        expected = json.loads(text)
    if yaml.safe_load(text) != expected:
        raise CopyLayerError(f"в слой {path} записи не дописались без порчи — допишите их руками")
    # Слой больше предела не прочтётся: перенесённые записи пропали бы вместе с прежними.
    if len(text.encode("utf-8")) > LAYER_LIMIT:
        raise CopyLayerError(f"слой {path} с перенесёнными записями больше предела {LAYER_LIMIT} байт")
    _refuse_costly(text)
    path.parent.mkdir(parents=True, exist_ok=True)
    draft = path.with_name(path.name + ".layout-tmp")
    draft.write_text(text, encoding="utf-8")
    os.replace(draft, path)


def _carried_sections(entry: dict) -> list:
    if config.release_dir_on():
        return entry["разделы"]
    return [section for section in entry["разделы"] if "перенос" not in section]


def carry(name: str, own_text: str, base_text: str, spec=None) -> tuple:
    """Свои записи копии из файла реестра пакета → в её слой: ([id своих записей], целиком ли).

    base_text — файл прежней сборки. «Целиком» — кроме своих записей копия в файле ничего не
    меняла: тогда поверх него можно класть новый файл пакета. Беда слоя — CopyLayerError."""
    entry = _entry(name, spec)
    path, sections = _layer_file(name, entry), _carried_sections(entry)
    if path is None:
        return [], False
    try:
        own_doc, base = yaml.safe_load(own_text) or {}, yaml.safe_load(base_text) or {}
        if not isinstance(own_doc, dict) or not isinstance(base, dict):
            raise CopyLayerError(f"реестр {name} — не словарь разделов")
        layer = _read_layer(path, entry)
        merge(base, layer, entry["разделы"])
        ids, missing, whole = [], {}, True
        for section in sections:
            key = section["ключ"]
            here, there = _by_id(own_doc.get(key), section), _by_id(base.get(key), section)
            own = {i: r for i, r in here.items() if i not in there}
            ids += own
            stored = _by_id(layer.get(key), section)
            missing[key] = {i: r for i, r in own.items() if i not in stored}
            whole = whole and {i: r for i, r in here.items() if i in there} == there
        declared = {s["ключ"] for s in sections}
        rest = [{k: v for k, v in d.items() if k not in declared} for d in (own_doc, base)]
        whole = whole and rest[0] == rest[1]
        if any(missing.values()):
            _write_layer(path, entry, missing)
    except CopyLayerError:
        raise
    except LAYER_FAULTS as error:
        raise CopyLayerError(f"{type(error).__name__}: {error}") from error
    return ids, bool(ids) and whole


def _section_claims(name: str, document: dict, section: dict) -> list:
    key, id_field = section["ключ"], section.get("id")
    value = document.get(key)
    if value is None:
        return [f"{name}: раздела «{key}» нет в реестре пакета"]
    if section.get("строки"):
        fits = isinstance(value, list) and all(isinstance(line, str) for line in value)
        return [] if fits else [f"{name}: «{key}» — не список строк"]
    if not id_field:
        return [] if isinstance(value, dict) else [f"{name}: «{key}» — {type(value).__name__}: у списка нужен «id»"]
    if not isinstance(value, list):
        return [f"{name}: «{key}» — {type(value).__name__}, а «id» есть только у списка"]
    ids = [r.get(id_field) for r in value if isinstance(r, dict)]
    if len(ids) != len(value) or None in ids:
        return [f"{name}: в «{key}» есть запись без поля «{id_field}»"]
    absent = sorted(set(section.get("неизменны") or ()) - set(ids))
    if absent:
        return [f"{name}: «неизменны» в «{key}» называет записи, которых нет: {', '.join(absent)}"]
    if len(set(map(str, ids))) != len(ids):
        return [f"{name}: поле «{id_field}» в «{key}» не уникально — замена по id неоднозначна"]
    return []


def check_specs(spec=None) -> list:
    """Претензии к разделу «реестры»: форма, файл пакета, ключ и вид каждого раздела."""
    try:
        specs, claims = _parse_specs(spec)
    except (OSError, yaml.YAMLError) as error:
        return [f"раздел «{SPEC_SECTION}» не разобран: {error}"]
    for name, entry in specs.items():
        try:
            document = _read_yaml(config_dir() / f"{name}.yaml") or {}
        except OSError as error:
            claims.append(f"{name}: файла реестра пакета нет ({error.strerror})")
            continue
        for section in entry["разделы"]:
            claims += _section_claims(name, document, section)
    return claims


def main(argv: list) -> int:
    if argv != ["--check"]:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    claims = check_specs()
    print("\n".join(claims) or f"раздел «{SPEC_SECTION}»: реестров {len(registry_names())}, претензий нет")
    return 1 if claims else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
