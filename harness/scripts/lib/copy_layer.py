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
Разделы, не объявленные в «реестрах», слой задать не может: молча подменённое
скалярное поле реестра (потолок, маска) судья не отличил бы от пакетного.

Каталог слоя: дверь HARNESS_COPY_LAYER_DIR → ключ COPY_LAYER_DIR harness.conf →
<корень установки>/agent. Под HARNESS_SELFTEST без двери слой не читается: стенд с
образцом harness.conf назвал бы слой живой машины.

CLI:
  copy_layer.py --check   разбор раздела «реестры» против файлов пакета; rc 1 — претензии
"""
import os
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402

LAYER_DIR_KEY = "COPY_LAYER_DIR"
LAYER_DIR_DOOR = "HARNESS_COPY_LAYER_DIR"
LAYER_SUFFIX = ".local.yaml"
SPEC_SECTION = "реестры"


class CopyLayerError(ValueError):
    """Раздел «реестры» или слой копии не по форме."""


def config_dir() -> Path:
    return config.корень_дерева(__file__) / "harness" / "config"


def spec_path() -> Path:
    return config_dir() / "copy-layer.yaml"


def _read_yaml(path: Path):
    # Реестр журналов читается на каждый вызов events.py: C-загрузчик в разы быстрее.
    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    with open(path, encoding="utf-8") as fh:
        return yaml.load(fh, Loader=loader)


def _parse_sections(entry, where: str) -> list:
    sections = entry.get("разделы") if isinstance(entry, dict) else None
    if not isinstance(sections, list) or not sections:
        raise CopyLayerError(f"{where}: нет списка «разделы»")
    for section in sections:
        if not isinstance(section, dict) or not isinstance(section.get("ключ"), str):
            raise CopyLayerError(f"{where}: раздел {section!r} без строки «ключ»")
        if "id" in section and not isinstance(section["id"], str):
            raise CopyLayerError(f"{where}: раздел {section['ключ']}: «id» не строка")
    return sections


def _parse_specs(path=None) -> tuple:
    """({имя реестра: [раздел…]}, [изъян…]); раздел — {ключ, id?}. Изъяны копятся, а не
    обрывают разбор: проба раздела должна назвать все сразу."""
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
            specs[name] = _parse_sections(entry, f"{path}: реестр {name}")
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


def registry_spec(name: str, path=None) -> list:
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


def layer_path(name: str):
    folder = layer_dir()
    return folder / f"{name}{LAYER_SUFFIX}" if folder else None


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
    declared = {s["ключ"]: s.get("id") for s in sections}
    unknown = sorted(set(layer) - set(declared))
    if unknown:
        raise CopyLayerError(f"разделы {', '.join(map(str, unknown))} слою не объявлены "
                             f"(объявлены: {', '.join(declared)})")
    merged = dict(document)
    for key, own in layer.items():
        id_field = declared[key]
        if id_field:
            merged[key] = _merge_list(document.get(key) or [], own or [], id_field, key)
        elif isinstance(own or {}, dict):
            merged[key] = {**(document.get(key) or {}), **(own or {})}
        else:
            raise CopyLayerError(f"раздел {key}: в слое {type(own).__name__}, а нужен словарь")
    return merged


def with_layer(name: str, document: dict, spec=None) -> dict:
    """Реестр с наложенным слоем копии. Слой правит копия руками, а читают его гейты и
    демоны: битый слой не должен ронять их, поэтому — строка в stderr и реестр пакета."""
    sections = registry_spec(name, spec)
    path = layer_path(name)
    if path is None:
        return document
    try:
        return merge(document, _read_yaml(path), sections)
    except FileNotFoundError:
        return document
    except (OSError, yaml.YAMLError, CopyLayerError) as error:
        print(f"copy_layer: слой копии {path} не прочитан ({type(error).__name__}: {error}) — "
              f"беру реестр {name} пакета без слоя", file=sys.stderr)
        return document


def load_registry(name: str, path=None, spec=None) -> dict:
    """harness/config/<name>.yaml пакета (или path — дверь пробы) со слоем копии."""
    # Сперва объявление: необъявленный реестр — ошибка слоя, а не «файла нет».
    registry_spec(name, spec)
    document = _read_yaml(Path(path or config_dir() / f"{name}.yaml")) or {}
    return with_layer(name, document, spec)


def _section_claims(name: str, document: dict, section: dict) -> list:
    key, id_field = section["ключ"], section.get("id")
    value = document.get(key)
    if value is None:
        return [f"{name}: раздела «{key}» нет в реестре пакета"]
    if not id_field:
        return [] if isinstance(value, dict) else [f"{name}: «{key}» — {type(value).__name__}: у списка нужен «id»"]
    if not isinstance(value, list):
        return [f"{name}: «{key}» — {type(value).__name__}, а «id» есть только у списка"]
    ids = [r.get(id_field) for r in value if isinstance(r, dict)]
    if len(ids) != len(value) or None in ids:
        return [f"{name}: в «{key}» есть запись без поля «{id_field}»"]
    if len(set(map(str, ids))) != len(ids):
        return [f"{name}: поле «{id_field}» в «{key}» не уникально — замена по id неоднозначна"]
    return []


def check_specs(spec=None) -> list:
    """Претензии к разделу «реестры»: форма, файл пакета, ключ и вид каждого раздела."""
    try:
        specs, claims = _parse_specs(spec)
    except (OSError, yaml.YAMLError) as error:
        return [f"раздел «{SPEC_SECTION}» не разобран: {error}"]
    for name, sections in specs.items():
        try:
            document = _read_yaml(config_dir() / f"{name}.yaml") or {}
        except OSError as error:
            claims.append(f"{name}: файла реестра пакета нет ({error.strerror})")
            continue
        for section in sections:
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
