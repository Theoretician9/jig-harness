#!/usr/bin/env python3
"""Переключатель режима харнеса: лёгкий / средний / полный.

    python3 scripts/harness-mode.py <режим> [--корень P] [--показать]

Режим — значения ключей harness.conf, models.yaml и pipeline.yaml (данные —
harness/config/modes.yaml). Писатель один: правка идёт ТЕКСТОМ по якорю ключа, а не
yaml.dump (он стирает комментарии), через lib/panel_writer.py (копия до записи, атомарная
запись). Под замком $STATE_DIR/live-config.lock — тем же, что держит install-new.py.

Уходя из режима, скрипт сохраняет слепок значений ВСЕХ ключей любого режима в
$PANEL_STATE_DIR/modes/<режим>.json; входя, берёт слепок нового режима, иначе запись modes.yaml,
а у «полного» (записи ключей нет) — значения образцов пакета. HARNESS_MODE пишется
последним: оборванная смена не выдаёт себя за совершённую.

Коды: 0 — готово (или --показать), 1 — не записано, 2 — неизвестный режим или доводы.
"""
import argparse
import datetime
import json
import os
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import config                                              # noqa: E402
import events                                              # noqa: E402
import harness_modes                                        # noqa: E402
import panel_writer as писатель                             # noqa: E402

FULL = "полный"
YAML_FILES = ("models.yaml", "pipeline.yaml")


class ModeError(Exception):
    pass


# --- значения ключей --------------------------------------------------------------------
def dotted(data: dict, path: str):
    section, _, key = path.partition(".")
    if not key:
        return data.get(section)
    value = data.get(section)
    return value.get(key) if isinstance(value, dict) else None


def read_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def read_values(keys: list, conf_path: Path, cfg_dir: Path) -> dict:
    """{файл: {ключ: значение}} живых файлов; нет ключа — None."""
    conf = config.из_файла(str(conf_path))
    docs = {name: read_yaml(cfg_dir / name) for name in YAML_FILES}
    out: dict = {}
    for name, key in keys:
        value = conf.get(key) if name == "harness.conf" else dotted(docs[name], key)
        out.setdefault(name, {})[key] = value
    return out


def entry_values(entry: dict) -> dict:
    return {name: dict(entry.get(name) or {}) for name in harness_modes.FILES}


def package_values(keys: list) -> dict:
    """Значения образцов пакета — то, к чему «полный» возвращается без слепка."""
    sample_dir = config.katalog_paketa() / "harness" / "config"
    conf = config.из_файла(str(sample_dir / "harness.conf"))
    docs = {name: read_yaml(sample_dir / name) for name in YAML_FILES}
    out: dict = {}
    for name, key in keys:
        value = conf.get(key) if name == "harness.conf" else dotted(docs[name], key)
        out.setdefault(name, {})[key] = value
    return out


def all_keys(data: dict) -> list:
    """Ключи ЛЮБОГО режима: слепок и «полный» без слепка покрывают их все."""
    seen = []
    for entry in (data.get("режимы") or {}).values():
        for name in harness_modes.FILES:
            for key in (entry or {}).get(name) or {}:
                if (name, key) not in seen:
                    seen.append((name, key))
    return seen


# --- слепок -----------------------------------------------------------------------------
def snapshot_path(state_dir: Path, mode: str) -> Path:
    return state_dir / "modes" / f"{mode}.json"


def save_snapshot(state_dir: Path, mode: str, values: dict) -> None:
    path = snapshot_path(state_dir, mode)
    path.parent.mkdir(parents=True, exist_ok=True)
    писатель.записать_атомарно(path, json.dumps(values, ensure_ascii=False, indent=1) + "\n")


def load_snapshot(state_dir: Path, mode: str):
    try:
        return json.loads(snapshot_path(state_dir, mode).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# --- правка текста по якорю -------------------------------------------------------------
def conf_value_text(old_raw: str, value: str) -> str:
    if old_raw[:1] != '"' and re.fullmatch(r"[A-Za-z0-9_./:@-]+", value):
        return value
    return f'"{value}"'


def set_conf_key(text: str, key: str, value: str) -> str:
    """Значение последней строки ключа заменено (комментарий строки цел); ключа нет — строка в конец."""
    pattern = re.compile(rf"""^(\s*{re.escape(key)}\s*=\s*)("[^"]*"|'[^']*'|[^#\s]*)(.*)$""")
    lines = text.splitlines(keepends=True)
    for number in range(len(lines) - 1, -1, -1):
        body = lines[number].rstrip("\n")
        found = pattern.match(body)
        if found:
            ending = lines[number][len(body):]
            lines[number] = found.group(1) + conf_value_text(found.group(2), value) + found.group(3) + ending
            return "".join(lines)
    tail = text if text.endswith("\n") or not text else text + "\n"
    return tail + f'{key}="{value}"\n'


def flow(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(flow(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{key}: {flow(item)}" for key, item in value.items()) + "}"
    plain = re.fullmatch(r"[\w][\w.-]*", value) and yaml.safe_load(value) == value
    return value if plain else json.dumps(value, ensure_ascii=False)


def set_yaml_key(text: str, path: str, value) -> str:
    """Значение ключа «раздел.ключ» (или верхнего ключа) заменено на месте; комментарий строки цел."""
    section, _, key = path.partition(".")
    lines = text.splitlines(keepends=True)
    start, indent = 0, ""
    if key:
        anchor = next((i for i, line in enumerate(lines)
                       if re.match(rf"{re.escape(section)}:\s*(#.*)?$", line.rstrip("\n"))), None)
        if anchor is None:
            raise ModeError(f"нет якоря «{section}:»")
        start, indent = anchor + 1, r"[ \t]+"
    else:
        key = section
    pattern = re.compile(rf"^({indent}{re.escape(key)}:[ \t]*)(.*)$")
    for number in range(start, len(lines)):
        body = lines[number].rstrip("\n")
        if indent and body and not body[0].isspace() and not body.startswith("#"):
            break
        found = pattern.match(body)
        if not found:
            continue
        rest = found.group(2)
        comment = re.search(r"\s+#", rest)
        tail = rest[comment.start():] if comment else ""
        if not rest[:comment.start() if comment else None].strip():
            raise ModeError(f"у ключа «{path}» значение не в одной строке")
        lines[number] = found.group(1) + flow(value) + tail + lines[number][len(body):]
        return "".join(lines)
    raise ModeError(f"нет ключа «{path}»")


def new_yaml_text(text: str, changes: dict) -> str:
    for path, value in changes.items():
        text = set_yaml_key(text, path, value)
    parsed = yaml.safe_load(text) or {}
    for path, value in changes.items():
        if dotted(parsed, path) != value:
            raise ModeError(f"после правки «{path}» читается иначе — запись отменена")
    return text


# --- смена режима -----------------------------------------------------------------------
def differences(target: dict, current: dict) -> dict:
    """{файл: {ключ: значение}}: то, что надо записать. Ключ без значения в цели не трогаем."""
    return {name: {key: value for key, value in keys.items()
                   if value is not None and current.get(name, {}).get(key) != value}
            for name, keys in target.items()}


def choose_target(mode: str, current_mode: str, entry: dict, snapshot, keys: list) -> dict:
    if current_mode == mode:
        return entry_values(entry)
    if snapshot:
        target = snapshot
    elif any(entry_values(entry).values()):
        target = entry_values(entry)
    else:
        target = package_values(keys)
    return target


def write_files(changes: dict, conf_path: Path, cfg_dir: Path, mode: str, log_dir: Path) -> None:
    """Сначала собираются все новые тексты (отказ — до первой записи), потом пишутся;
    HARNESS_MODE — последним."""
    texts = {}
    for name in YAML_FILES:
        if changes.get(name):
            path = cfg_dir / name
            texts[path] = new_yaml_text(path.read_text(encoding="utf-8"), changes[name])
    conf_text = conf_path.read_text(encoding="utf-8") if conf_path.is_file() else ""
    for key, value in (changes.get("harness.conf") or {}).items():
        conf_text = set_conf_key(conf_text, key, str(value))
    if config.из_текста(conf_text).get("HARNESS_MODE") != mode:
        conf_text = set_conf_key(conf_text, "HARNESS_MODE", mode)
    for path, text in texts.items():
        писатель.снять_копию(path, log_dir)
        писатель.записать_атомарно(path, text)
    писатель.снять_копию(conf_path, log_dir)
    писатель.записать_атомарно(conf_path, conf_text)


def log_change(source: str, mode: str, keys: list) -> None:
    now = datetime.datetime.now().isoformat(timespec="seconds")
    events.emit("scripts/harness-mode.py", "mode.change", "ok", journal="mode-changes",
                data={"время": now, "откуда": source, "куда": mode, "ключи": keys})


def switch(mode: str, root: Path, show_only: bool) -> int:
    cfg_dir = root / "harness" / "config"
    conf_path = Path(config.путь_harness_conf())
    state_dir = Path(config.panel_state_dir())
    log_dir = Path(config.log_dir())
    data = harness_modes.load()
    entry = harness_modes.entry_of(data, mode)
    keys = all_keys(data)
    current_mode = config.из_файла(str(conf_path)).get("HARNESS_MODE") or FULL
    current_values = read_values(keys, conf_path, cfg_dir)
    snapshot = load_snapshot(state_dir, mode) if current_mode != mode else None
    target = choose_target(mode, current_mode, entry, snapshot, keys)
    changes = differences(target, current_values)
    listed = [f"{name}:{key}" for name, part in changes.items() for key in part]
    if show_only:
        for name, part in changes.items():
            for key, value in part.items():
                print(f"{name} {key}: {current_values[name][key]!r} -> {value!r}")
        if current_mode != mode:
            print(f"HARNESS_MODE: {current_mode} -> {mode}")
        print(f"расхождений с режимом «{mode}»: {len(listed)}")
        return 0
    if current_mode == mode:
        return apply_changes(changes, listed, current_mode, mode, root)
    save_snapshot(state_dir, current_mode, current_values)
    return apply_changes(changes, listed, current_mode, mode, root)


def apply_changes(changes: dict, listed: list, current_mode: str, mode: str, root: Path) -> int:
    if not listed and current_mode == mode:
        return 0
    write_files(changes, Path(config.путь_harness_conf()), root / "harness" / "config", mode,
                Path(config.log_dir()))
    log_change(current_mode, mode, listed)
    print(f"режим {current_mode} -> {mode}: записано ключей {len(listed)}")
    if "harness.conf:MAP_FROM_MESSAGE_ENABLED" in listed:
        print("MAP_FROM_MESSAGE_ENABLED подхватит диспетчер после перезапуска")
    return 0


def main(argv: list) -> int:
    parser = argparse.ArgumentParser(description="режим харнеса")
    parser.add_argument("режим")
    parser.add_argument("--корень")
    parser.add_argument("--показать", action="store_true")
    args = parser.parse_args(argv)
    root = Path(args.корень) if args.корень else config.корень_дерева()
    os.environ.setdefault("HARNESS_MODES", str(root / "harness" / "config" / "modes.yaml"))
    entry = harness_modes.entry_of(harness_modes.load(), args.режим)
    if not entry or entry.get("статус") == "черновик":
        known = [m for m, e in (harness_modes.load().get("режимы") or {}).items()
                 if e and e.get("статус") != "черновик"]
        print(f"неизвестный режим «{args.режим}»; есть: {', '.join(known)}", file=sys.stderr)
        return 2
    if args.показать:
        return switch(args.режим, root, True)
    with harness_modes.live_config_lock():
        return switch(args.режим, root, False)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
