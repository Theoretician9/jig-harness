#!/usr/bin/env python3
"""Переключатель режима харнеса: хакатон / обычный / экономный.

    python3 scripts/harness-mode.py <режим> [--корень P] [--показать]
    python3 scripts/harness-mode.py                       # режим и что он выключает; ничего не пишет
    python3 scripts/harness-mode.py --подключить <id>     # разрешить одно задание в текущем режиме
    python3 scripts/harness-mode.py --отключить <id>

Режим — значения ключей harness.conf, models.yaml и pipeline.yaml (данные —
harness/config/modes.yaml). Писатель один: правка идёт ТЕКСТОМ по якорю ключа, а не
yaml.dump (он стирает комментарии), через lib/panel_writer.py (копия до записи, атомарная
запись). Под замком $STATE_DIR/live-config.lock — тем же, что держит install-new.py.

Уходя из режима, скрипт сохраняет слепок значений ВСЕХ ключей любого режима в
$PANEL_STATE_DIR/modes/<режим>.json; входя, берёт значения образцов пакета по ВСЕМ ключам
режимов (пакета не видно, как службе панели под ProtectHome, — их копию, что обновление
кладёт в $PANEL_STATE_DIR/образцы-режимов.json) и поверх них запись нового режима (у
хакатона ключей нет — одни образцы), а слепок, если он есть, — поверх всего. Пустой
HARNESS_MODE — обычный: под этим именем снимается слепок. HARNESS_MODE пишется последним:
оборванная смена не выдаёт себя за совершённую. После смены владельцу уходит одна весть
через <корень>/scripts/tg_send.sh.

Коды: 0 — готово (или --показать), 1 — не записано, 2 — неизвестный режим или доводы.
"""
import argparse
import datetime
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import config                                              # noqa: E402
import events                                              # noqa: E402
import harness_modes                                        # noqa: E402
import live_config                                          # noqa: E402
import panel_writer as писатель                             # noqa: E402
from roots import project_root  # noqa: E402

YAML_FILES = ("models.yaml", "pipeline.yaml")


class ModeError(Exception):
    pass


# Под sudo значения приходят из каталога, куда пишет служба панели (образцы, слепки), а
# harness.conf исполняется source: пропускается только ключ реестра режимов со значением
# простой формы.
CONF_VALUE = re.compile(r"[A-Za-z0-9_./:@ -]*")   # пробел — для MODE_EXTRA_JOBS; внутри "…" безопасен
YAML_WORD = re.compile(r"[\w./:@-]*")             # \w — кириллица имён шагов


def plain(value) -> bool:
    if value is None or isinstance(value, (bool, int, float)):
        return True
    if isinstance(value, str):
        return bool(YAML_WORD.fullmatch(value))
    if isinstance(value, list):
        return all(plain(item) for item in value)
    if isinstance(value, dict):
        return all(plain(k) and plain(v) for k, v in value.items())
    return False


def check_changes(changes: dict, keys: list) -> None:
    known = set(map(tuple, keys))
    for name, part in changes.items():
        for key, value in part.items():
            fits = CONF_VALUE.fullmatch(str(value)) if name == "harness.conf" else plain(value)
            if (name, key) not in known or not fits:
                raise ModeError(f"запись отказана: {name}:{key}={value!r} — не ключ режимов "
                                f"или значение не простой формы (буквы, цифры, _./:@- и пробел)")


# --- значения ключей --------------------------------------------------------------------
def read_values(keys: list, conf_path: Path, cfg_dir: Path) -> dict:
    """{файл: {ключ: значение}} живых файлов; нет ключа — None."""
    conf = config.из_файла(str(conf_path))
    docs = {name: live_config.load(name.removesuffix(".yaml"), cfg_dir / name) for name in YAML_FILES}
    out: dict = {}
    for name, key in keys:
        value = conf.get(key) if name == "harness.conf" else harness_modes.dotted(docs[name], key)
        out.setdefault(name, {})[key] = value
    return out


def entry_values(entry: dict) -> dict:
    return {name: dict(entry.get(name) or {}) for name in harness_modes.FILES}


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
        if harness_modes.dotted(parsed, path) != value:
            raise ModeError(f"после правки «{path}» читается иначе — запись отменена")
    return text


def layer_text(name: str, changes: dict) -> tuple:
    """(файл слоя копии, его новый текст): в папку версии харнес не пишет."""
    data = live_config.load(name)
    for path, value in changes.items():
        section, _, key = path.partition(".")
        data[section] = {**(data.get(section) or {}), key: value} if key else value
    try:
        return live_config.prepared(name, data)
    except ValueError as why:
        raise ModeError(str(why)) from why


# --- смена режима -----------------------------------------------------------------------
def differences(target: dict, current: dict) -> dict:
    """{файл: {ключ: значение}}: то, что надо записать. Ключ без значения в цели не трогаем."""
    return {name: {key: value for key, value in keys.items()
                   if value is not None and current.get(name, {}).get(key) != value}
            for name, keys in target.items()}


def overlay(base: dict, top: dict) -> dict:
    """base, поверх него значения top; ключ без значения (None) верхний слой не перекрывает."""
    return {name: {**base.get(name, {}), **{k: v for k, v in (top.get(name) or {}).items() if v is not None}}
            for name in {*base, *top}}


def choose_target(mode: str, current_mode: str, entry: dict, snapshot, keys: list) -> dict:
    """Повтор текущего режима — только его запись. Вход в другой — образцы по всем ключам,
    поверх них запись режима, поверх всего слепок в пределах all_keys (ключ, ушедший из режимов,
    например LIVE_MAP_ENABLED в слепке старого вида, не возвращается): ключ, которого нет в старом слепке
    (MODE_EXTRA_JOBS), так получает значение записи, а не остаётся от прежнего режима."""
    if current_mode == mode:
        return entry_values(entry)
    target = overlay(harness_modes.sample_values(keys), entry_values(entry))
    if not snapshot:
        return target
    known = set(map(tuple, keys))
    inside = {name: {k: v for k, v in (part or {}).items() if (name, k) in known}
              for name, part in snapshot.items()}
    return overlay(target, inside)


def write_files(changes: dict, conf_path: Path, cfg_dir: Path, mode: str, log_dir: Path) -> None:
    """Сначала собираются все новые тексты (отказ — до первой записи), потом пишутся;
    HARNESS_MODE — последним."""
    check_changes(changes, harness_modes.all_keys(harness_modes.load()))
    texts = {}
    for name in YAML_FILES:
        if changes.get(name):
            path = cfg_dir / name
            if live_config.layer_target(path.stem, path):
                path, text = layer_text(path.stem, changes[name])
            else:
                text = new_yaml_text(path.read_text(encoding="utf-8"), changes[name])
            texts[path] = text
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


def names_text(ids: list) -> str:
    shown = ", ".join(ids[:12]) + (f" … (+{len(ids) - 12})" if len(ids) > 12 else "")
    return f"{len(ids)} ({shown})" if ids else "0"


def announce(root: Path, before: dict, after: dict) -> None:
    """Одна весть о смене: разность картин «до» и «после». Сбой канала смену не отменяет."""
    was = {row["id"] for row in before["выключено"]}
    now = {row["id"] for row in after["выключено"]}
    text = (f"Режим: {before['режим']} → {after['режим']}. Включилось: {names_text(sorted(was - now))}; "
            f"выключилось: {names_text(sorted(now - was))}.")
    sender = root / "scripts" / "tg_send.sh"
    try:
        # 30 с: смена с вестью обязана уложиться в 60 с подъёма прав (panel_writer.поднять_права).
        done = subprocess.run(["bash", str(sender), text, "--вид", "ответ"], capture_output=True, text=True, timeout=30,
                              env={**os.environ, "HARNESS_SENDER": "scripts/harness-mode.py"})
    except subprocess.TimeoutExpired:
        print("весть о смене не ушла (tg_send.sh завис)", file=sys.stderr)
        return
    if done.returncode != 0:
        print(f"весть о смене не ушла (rc={done.returncode})", file=sys.stderr)


def print_state() -> int:
    """Режим и строка на каждое выключенное; ничего не пишет."""
    current = harness_modes.current_mode() or harness_modes.DEFAULT_MODE
    picture = harness_modes.picture(current)
    print(f"режим: {current}")
    for row in picture["выключено"]:
        later = ", ".join(row["включится_в"]) or "нигде"
        print(f"  {row['id']} — {row['название']} (включится в: {later})")
    return 0


def set_extra_job(job: str, join: bool) -> int:
    """Подключить/отключить одно задание: список — ключ MODE_EXTRA_JOBS, слепок несёт его с режимом."""
    if job not in {r["id"] for r in harness_modes.background_records()}:
        print(f"нет такого фонового задания: «{job}»", file=sys.stderr)
        return 2
    conf_path = Path(config.путь_harness_conf())
    names = sorted((harness_modes.extra_jobs() - {job}) | ({job} if join else set()))
    value = " ".join(names)
    text = conf_path.read_text(encoding="utf-8") if conf_path.is_file() else ""
    писатель.снять_копию(conf_path, Path(config.log_dir()))
    писатель.записать_атомарно(conf_path, set_conf_key(text, "MODE_EXTRA_JOBS", value))
    mode = harness_modes.current_mode() or harness_modes.DEFAULT_MODE
    log_change(mode, mode, ["harness.conf:MODE_EXTRA_JOBS"])
    print(f"{'подключено' if join else 'отключено'}: {job}; MODE_EXTRA_JOBS=«{value}»")
    return 0


def switch(mode: str, root: Path, show_only: bool) -> int:
    cfg_dir = root / "harness" / "config"
    conf_path = Path(config.путь_harness_conf())
    state_dir = Path(config.panel_state_dir())
    log_dir = Path(config.log_dir())
    data = harness_modes.load()
    entry = harness_modes.entry_of(data, mode)
    keys = harness_modes.all_keys(data)
    current_mode = config.из_файла(str(conf_path)).get("HARNESS_MODE") or harness_modes.DEFAULT_MODE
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
    before = harness_modes.picture(current_mode)
    code = apply_changes(changes, listed, current_mode, mode, root)
    if code == 0:
        announce(root, before, harness_modes.picture(mode))
    return code


def switch_or_refuse(mode: str, root: Path, show_only: bool) -> int:
    try:
        return switch(mode, root, show_only)
    except (harness_modes.SamplesError, ModeError) as why:
        print(why, file=sys.stderr)
        return 1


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
    argv = [a for a in argv if a != "--под-sudo"]
    parser = argparse.ArgumentParser(description="режим харнеса")
    parser.add_argument("режим", nargs="?")
    parser.add_argument("--корень")
    parser.add_argument("--показать", action="store_true")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--подключить", metavar="id")
    group.add_argument("--отключить", metavar="id")
    args = parser.parse_args(argv)
    # Строка sudoers отдаёт root любые доводы: под sudo — только имя режима, иначе чужой
    # --корень подсунул бы свой modes.yaml и root записал бы его ключи в живой harness.conf.
    if "--под-sudo" in sys.argv and argv != [args.режим]:
        print("под sudo принимается только имя режима", file=sys.stderr)
        return 2
    root = Path(args.корень) if args.корень else project_root(config.корень_дерева())
    os.environ.setdefault("HARNESS_MODES", str(harness_modes.modes_path(root)))
    if args.подключить or args.отключить:
        with harness_modes.live_config_lock():
            return set_extra_job(args.подключить or args.отключить, bool(args.подключить))
    if not args.режим:
        return print_state()
    entry = harness_modes.entry_of(harness_modes.load(), args.режим)
    if not entry or entry.get("статус") == "черновик":
        known = [m for m, e in (harness_modes.load().get("режимы") or {}).items()
                 if e and e.get("статус") != "черновик"]
        print(f"неизвестный режим «{args.режим}»; есть: {', '.join(known)}", file=sys.stderr)
        return 2
    if args.показать:
        return switch_or_refuse(args.режим, root, True)
    # Кнопку жмёт служба панели под пользователем без права записи в конфиги: как у
    # write-key.py, подъём — своей строкой sudoers, признак «уже поднимались» — доводом.
    files = [root / "harness" / "config" / n for n in YAML_FILES]
    targets = [Path(config.путь_harness_conf())] + [live_config.layer_target(p.stem, p) or p for p in files]
    if писатель.надо_поднять_права(targets) and "--под-sudo" not in sys.argv:
        return писатель.поднять_права(Path(__file__).resolve(), argv)
    with harness_modes.live_config_lock():
        return switch_or_refuse(args.режим, root, False)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
