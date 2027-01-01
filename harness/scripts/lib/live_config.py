#!/usr/bin/env python3
"""Настройки копии: файл пакета, прежнее место проекта и слой копии — один вход.

Список — разделы «настройки» и «записи» harness/config/copy-layer.yaml.
  настройки  pipeline, queue, models, audit: что слой вправе менять, названо поключно. Слой —
             <COPY_LAYER_DIR>/<имя>.local.yaml, только изменённое: словарь сливается вглубь,
             список и значение заменяются, null снимает ключ пакета.
  записи     файлы, которые целиком ведёт копия (личность, итоги живой проверки).

Старшинство: слой → прежнее место (<проект>/harness/config) → файл пакета. Пока папки версии нет,
прежнее место и есть файл пакета, и писатели пишут туда; с папкой версии — только в слой.
Битый слой читателя не роняет: строка в stderr и настройки без слоя. Писатель битый слой не трогает.

CLI:
  live_config.py --check                     список против файлов пакета; 1 — претензии
  live_config.py --файл <имя> [<путь>]       настройки целиком, YAML
  live_config.py --значение <имя> <ключ> [<путь>]  верхний ключ: простое значение как есть, прочее — JSON
  live_config.py --путь <запись>             где лежит запись копии
  live_config.py --перенести <прежний config> --прежний-пакет <config прежней сборки>
                 правки копии → слой; 1 — есть ключи без места, они названы; прежние файлы целы
"""
import json
import os
import shutil
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config  # noqa: E402
import copy_layer  # noqa: E402
import roots  # noqa: E402
import yaml_fast  # noqa: E402

CONFIG = Path("harness") / "config"
# В пакете код лежит в harness/scripts, у установки — в scripts: корень ищется вверх по дереву.
CODE = config.корень_дерева(__file__)


def _entries(section: str) -> dict:
    return {e["имя"]: e for e in copy_layer._read_yaml(copy_layer.spec_path()).get(section) or []}


def _spec(section: str, name: str) -> dict:
    entries = _entries(section)
    if name not in entries:
        raise ValueError(f"«{name}» нет в разделе «{section}» {copy_layer.spec_path()}")
    return entries[name]


def released() -> bool:
    return roots.project_root(CODE) != CODE


def _standard_places(relative: Path) -> list:
    """Файл пакета, затем прежнее место проекта, если это другой файл."""
    package, old = CODE / relative, roots.project_root(CODE) / relative
    return [package] if os.path.realpath(old) == os.path.realpath(package) else [package, old]


def _is_standard(path, relative: Path) -> bool:
    return os.path.realpath(path) in {os.path.realpath(p) for p in _standard_places(relative)}


def layer_path(name: str):
    folder = copy_layer.layer_dir()
    return Path(folder) / f"{name}{copy_layer.LAYER_SUFFIX}" if folder else None


# --- слияние ------------------------------------------------------------------------------
def _overlay(base, top, keep_null: bool = False):
    """top поверх base; null снимает ключ, а при keep_null остаётся: слой хранит его как снятие."""
    if not isinstance(top, dict):
        return top
    merged = dict(base) if isinstance(base, dict) else {}
    for key, value in top.items():
        if value is None and not keep_null:
            merged.pop(key, None)
        else:
            merged[key] = _overlay(merged.get(key), value, keep_null)
    return merged


def _change(before: dict, after: dict) -> dict:
    """Чем after отличается от before: _overlay(before, _change(before, after)) == after."""
    changed = {key: None for key in before if key not in after}
    for key, value in after.items():
        old = before.get(key)
        if key in before and old == value:
            continue
        nested = isinstance(old, dict) and isinstance(value, dict)
        changed[key] = _change(old, value) if nested else value
    return changed


# --- чтение -------------------------------------------------------------------------------
def _read(path: Path) -> dict:
    data = yaml_fast.load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise yaml.YAMLError(f"{path}: верхний уровень — не словарь")
    return data


def _base(name: str) -> dict:
    package, *old = _standard_places(CONFIG / f"{name}.yaml")
    old = [path for path in old if path.is_file()]
    data = {} if old and not package.exists() else _read(package)
    for path in old:
        data = _overlay(data, _read(path))
    return data


def _layer(name: str) -> dict:
    """Слой как есть; нет файла — пусто; битый — ошибка из copy_layer.LAYER_FAULTS."""
    path = layer_path(name)
    data = (copy_layer._read_layer(path, {}) if path else None) or {}
    if not isinstance(data, dict):
        raise copy_layer.CopyLayerError(f"слой — {type(data).__name__}, а нужен словарь")
    return data


def load(name: str, path=None) -> dict:
    """Действующие настройки. path — файл, названный вызывающим: чужой читается как есть, без слоя.
    Файл пакета не прочитан — OSError или yaml.YAMLError, как у прямого чтения."""
    if path is not None and not _is_standard(path, CONFIG / f"{name}.yaml"):
        return _read(Path(path))
    base = _base(name)
    try:
        layer = _layer(name)
        allowed = _spec("настройки", name)["ключи"] if layer else ()
    except copy_layer.LAYER_FAULTS as error:
        print(f"live_config: слой {layer_path(name)} не прочитан ({type(error).__name__}: {error}) — "
              f"настройки {name} без слоя", file=sys.stderr)
        return base
    foreign = [str(key) for key in layer if key not in allowed]
    if foreign:
        print(f"live_config: {layer_path(name)}: ключи {', '.join(foreign)} копия не меняет, "
              "беру их из пакета", file=sys.stderr)
    return _overlay(base, {key: value for key, value in layer.items() if key in allowed})


# --- запись -------------------------------------------------------------------------------
def layer_target(name: str, path=None):
    """Файл слоя, если писать надо в него; None — писатель правит файл path на прежнем месте."""
    layer = layer_path(name)
    if layer is None or (path is not None and not _is_standard(path, CONFIG / f"{name}.yaml")):
        return None
    return layer if released() or layer.exists() else None


def _with_section(text: str, key: str, value, present: bool) -> str:
    """Раздел верхнего уровня заменён, дописан или снят; прочий текст слоя, с комментариями, цел."""
    block = yaml.safe_dump({key: value}, allow_unicode=True, sort_keys=False, width=4096) if present else ""
    root = yaml.compose(text, Loader=copy_layer.LOADER)
    if root and root.flow_style:
        raise ValueError("слой записан одной строкой {…}: разложите его по строкам")
    for key_node, value_node in root.value if root else ():
        if key_node.value != key:
            continue
        lines = text.splitlines(keepends=True)
        start, end = key_node.start_mark.line, value_node.end_mark.line + (value_node.end_mark.column > 0)
        # Конец блока YAML считает до следующего ключа: пустые строки и комментарий перед ним — уже его.
        while end > start + 1 and (not lines[end - 1].strip() or lines[end - 1].startswith("#")):
            end -= 1
        return "".join(lines[:start]) + block + "".join(lines[end:])
    return text + ("" if not text or text.endswith("\n") else "\n") + block


def _layer_text(name: str, layer: dict, wanted: dict) -> str:
    path = layer_path(name)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    for key in {**layer, **wanted}:
        if key not in wanted or key not in layer or layer[key] != wanted[key]:
            text = _with_section(text, key, wanted.get(key), key in wanted)
    if (yaml_fast.load(text) or {}) != wanted:
        raise ValueError(f"слой {path} после правки читается иначе — запись отменена")
    if len(text.encode("utf-8")) > copy_layer.LAYER_LIMIT:
        raise ValueError(f"слой {path} больше предела {copy_layer.LAYER_LIMIT} байт")
    copy_layer._refuse_costly(text)
    return text


def _own_layer(name: str) -> dict:
    """Слой для записи: битый — отказ с именем файла, а не настройки без слоя, как у читателя."""
    try:
        return _layer(name)
    except copy_layer.LAYER_FAULTS as error:
        raise ValueError(f"слой {layer_path(name)} не разобран, запись отменена: {error}") from error


def prepared(name: str, data: dict) -> tuple:
    """(файл слоя, его новый текст), с которым load(name) вернёт data. Писатель нескольких файлов
    собирает все тексты до первой записи. Отказ — ValueError."""
    if layer_path(name) is None:
        raise ValueError("каталога слоя нет: самотест без двери HARNESS_COPY_LAYER_DIR")
    layer = _own_layer(name)
    change = _change(load(name), data)
    foreign = [str(key) for key in change if key not in _spec("настройки", name)["ключи"]]
    if foreign:
        raise ValueError(f"{name}: ключи {', '.join(foreign)} копия не меняет")
    return layer_path(name), _layer_text(name, layer, _overlay(layer, change, keep_null=True))


def save(name: str, data: dict) -> Path:
    import panel_writer
    path, text = prepared(name, data)
    path.parent.mkdir(parents=True, exist_ok=True)
    panel_writer.записать_атомарно(path, text)
    return path


# --- записи копии -------------------------------------------------------------------------
def record_path(name: str) -> Path:
    """Файл, который целиком ведёт копия: с папкой версии — в слое; прежнее место читается, пока цело."""
    relative = Path(_spec("записи", name)["файл"])
    package, *old = _standard_places(relative)
    folder = copy_layer.layer_dir()
    if not released() or folder is None:
        return package
    own = Path(folder) / relative.name
    standing = [path for path in old if path.is_file()]
    return standing[0] if standing and not own.exists() else own


def own_place(path) -> Path:
    """Путь записи копии вместо её обычного места; любой другой путь — как есть."""
    if released():
        for name, entry in _entries("записи").items():
            if _is_standard(path, Path(entry["файл"])):
                return record_path(name)
    return Path(path)


# --- перенос ------------------------------------------------------------------------------
def adopt(old: Path, previous: Path) -> tuple:
    """Правки копии из прежнего каталога настроек → слой: ([что перенесено], [что осталось без места]).
    Стоящее в слое старше переносимого: повторный перенос не возвращает прежнее."""
    import panel_writer
    moved, homeless, texts = [], [], []
    for name, entry in _entries("настройки").items():
        if not (old / f"{name}.yaml").is_file():
            continue
        change = _change(_read(previous / f"{name}.yaml"), _read(old / f"{name}.yaml"))
        homeless += [f"{name}: {key}" for key in change if key not in entry["ключи"]]
        own = {key: value for key, value in change.items() if key in entry["ключи"]}
        layer = _own_layer(name)
        wanted = _overlay(own, layer, keep_null=True)
        if wanted != layer:
            texts.append((layer_path(name), _layer_text(name, layer, wanted)))
            moved.append(f"{name}: {', '.join(map(str, own))}")
    folder = Path(copy_layer.layer_dir())
    folder.mkdir(parents=True, exist_ok=True)
    for path, text in texts:
        panel_writer.записать_атомарно(path, text)
    for entry in _entries("записи").values():
        relative = Path(entry["файл"])
        source, target = old / os.path.relpath(relative, CONFIG), folder / relative.name
        if source.is_file() and not target.exists():
            draft = target.with_name(target.name + ".tmp")
            shutil.copy2(source, draft)
            os.replace(draft, target)
            moved.append(str(relative))
    return moved, homeless


def layer_files() -> list:
    """Файлы слоя, которые пишет переезд: реестры, настройки и записи копии."""
    folder = Path(copy_layer.layer_dir())
    files = [copy_layer.layer_path(name) for name in copy_layer.registry_names()]
    files += [layer_path(name) for name in _entries("настройки")]
    return sorted({*files, *(folder / Path(entry["файл"]).name for entry in _entries("записи").values())})


# --- список -------------------------------------------------------------------------------
def check_spec() -> list:
    settings, records = _entries("настройки"), _entries("записи")
    claims = [] if settings and records else ["раздел «настройки» или «записи» пуст"]
    for name, entry in settings.items():
        allowed, fixed = set(entry["ключи"]), set(entry.get("только_пакет") or ())
        if allowed & fixed:
            claims.append(f"{name}: {', '.join(sorted(allowed & fixed))} — и у копии, и только у пакета")
        try:
            unnamed = set(_read(CODE / CONFIG / f"{name}.yaml")) - allowed - fixed
        except (OSError, yaml.YAMLError) as error:
            claims.append(f"{name}: файл пакета не прочитан: {error}")
            continue
        if unnamed:
            claims.append(f"{name}: ключи {', '.join(sorted(unnamed))} не названы ни в «ключи», ни в «только_пакет»")
    return claims


def main(argv: list) -> int:
    match argv:
        case ["--check"]:
            claims = check_spec()
            print("\n".join(claims) or f"настроек {len(_entries('настройки'))}, "
                                       f"записей {len(_entries('записи'))}, претензий нет")
            return 1 if claims else 0
        case ["--файл", name, *path] if len(path) < 2:
            print(yaml.safe_dump(load(name, *path), allow_unicode=True, sort_keys=False, width=4096), end="")
        case ["--значение", name, key, *path] if len(path) < 2:
            value = load(name, *path).get(key)
            if value is None:
                return 1
            plain = isinstance(value, (str, int, float)) and not isinstance(value, bool)
            print(value if plain else json.dumps(value, ensure_ascii=False, default=str))
        case ["--путь", name]:
            print(record_path(name))
        case ["--перенести", old, "--прежний-пакет", previous]:
            moved, homeless = adopt(Path(old), Path(previous))
            print("\n".join([f"перенесено — {line}" for line in moved]
                            + [f"НЕТ МЕСТА — {line}" for line in homeless]) or "своих правок нет")
            return 1 if homeless else 0
        case _:
            print(__doc__, file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, yaml.YAMLError, ValueError) as error:
        print(f"live_config: {error}", file=sys.stderr)
        sys.exit(2)
