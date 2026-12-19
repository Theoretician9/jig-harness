#!/usr/bin/env python3
"""Режимы харнеса: единственный разбор harness/config/modes.yaml.

Его зовут run-background.sh (погасить ли фоновое задание), install-new.py (какие ключи
обновление не правит) и harness-mode.py (что писать). Режим текущей установки — ключ
HARNESS_MODE из ФАЙЛА harness.conf, не из окружения: окружению режим не хозяин.

    python3 scripts/lib/harness_modes.py gated <id>        # «режим <имя>» или пусто
    python3 scripts/lib/harness_modes.py check-name <имя>  # 0 есть, 2 нет, 3 черновик
    python3 scripts/lib/harness_modes.py current           # HARNESS_MODE из harness.conf или пусто
    python3 scripts/lib/harness_modes.py save-samples      # образцы пакета по ключам режимов -> PANEL_STATE_DIR
"""
import contextlib
import fcntl
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config                                              # noqa: E402

FILES = ("harness.conf", "models.yaml", "pipeline.yaml")
# Пустой HARNESS_MODE — обычный (решение владельца 18.12): так его зовут картина, порядок
# «тяжелее» и писатель режима; гасит по режиму обёртка только при записанном ключе.
DEFAULT_MODE = "обычный"


def modes_path(root=None) -> Path:
    given = os.environ.get("HARNESS_MODES")
    if given:
        return Path(given)
    return Path(root or config.корень_дерева()) / "harness" / "config" / "modes.yaml"


_parsed: dict = {}


def load() -> dict:
    """Разбор modes.yaml один раз на правку файла: панель спрашивает про каждый процесс."""
    import yaml     # лениво: обёртка зовёт разбор при каждом запуске, а режима чаще всего нет
    path = modes_path()
    stamp = (str(path), path.stat().st_mtime_ns)
    if _parsed.get("stamp") != stamp:
        _parsed.update(stamp=stamp, data=yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    return _parsed["data"]


def current_mode() -> str:
    return config.из_файла(config.путь_harness_conf()).get("HARNESS_MODE", "")


def entry_of(data: dict, mode: str) -> dict:
    return (data.get("режимы") or {}).get(mode) or {}


def mode_keys(mode: str = "") -> set:
    """Множество "<файл>:<ключ>" режима; пусто, если режима нет или он не задаёт ключей."""
    mode = mode or current_mode()
    if not mode:
        return set()
    entry = entry_of(load(), mode)
    return {f"{name}:{key}" for name in FILES for key in (entry.get(name) or {})}


def all_keys(data: dict) -> list:
    """[(файл, ключ)] ЛЮБОГО режима: слепок и вход без слепка покрывают их все."""
    seen = []
    for entry in (data.get("режимы") or {}).values():
        for name in FILES:
            for key in (entry or {}).get(name) or {}:
                if (name, key) not in seen:
                    seen.append((name, key))
    return seen


class SamplesError(Exception):
    pass


def samples_path() -> Path:
    """Образцы ключей режимов лежат и в каталоге состояния панели: служба панели живёт с
    ProtectHome=yes, и поднятый ею через sudo root пакета в /home не видит (улика 05.12)."""
    return Path(config.panel_state_dir()) / "образцы-режимов.json"


def package_samples(keys: list) -> dict:
    """{файл: {ключ: значение}} из образцов пакета; пакета не видно — OSError."""
    import yaml
    sample_dir = config.katalog_paketa() / "harness" / "config"
    conf = config.из_текста((sample_dir / "harness.conf").read_text(encoding="utf-8"))
    docs = {name: yaml.safe_load((sample_dir / name).read_text(encoding="utf-8")) or {}
            for name in FILES if name != "harness.conf"}
    out: dict = {}
    for name, key in keys:
        out.setdefault(name, {})[key] = conf.get(key) if name == "harness.conf" else dotted(docs[name], key)
    return out


def dotted(data: dict, path: str):
    section, _, key = path.partition(".")
    if not key:
        return data.get(section)
    value = data.get(section)
    return value.get(key) if isinstance(value, dict) else None


def save_samples() -> Path:
    """Сохранить образцы пакета по всем ключам режимов туда, где их видит служба панели.
    Зовёт обновление (install-new.py) после каждой раскладки: пакет тогда виден и свеж."""
    import json
    import panel_writer
    path = samples_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(package_samples(all_keys(load())), ensure_ascii=False, indent=1) + "\n"
    panel_writer.записать_атомарно(path, text)
    return path


def sample_values(keys: list) -> dict:
    """Образцы пакета, если он виден; иначе — сохранённые обновлением. Ключа, которого нет в
    сохранённых (режим получил его позже обновления), нет и в ответе: смена его не трогает."""
    import json
    try:
        return package_samples(keys)
    except OSError:
        pass
    try:
        saved = json.loads(samples_path().read_text(encoding="utf-8"))
    except (OSError, ValueError) as why:
        raise SamplesError(
            f"образцы режимов не прочитаны: пакета {config.katalog_paketa()} не видно, а в "
            f"{samples_path()} их нет ({why.__class__.__name__}); положить: "
            f"python3 scripts/lib/harness_modes.py save-samples (от агента, вне песочницы панели)")
    return {name: {key: (saved.get(name) or {}).get(key) for n, key in keys if n == name}
            for name in {n for n, _ in keys}}


def conf_keys_of_current() -> set:
    prefix = "harness.conf:"
    return {key[len(prefix):] for key in mode_keys() if key.startswith(prefix)}


def extra_jobs() -> set:
    """Задания, подключённые к режиму по одному: ключ из ФАЙЛА harness.conf, имена через пробел."""
    return set(config.из_файла(config.путь_harness_conf()).get("MODE_EXTRA_JOBS", "").split())


def allowed(job_id: str, mode: str, data: dict, extra=None) -> bool:
    """Единственное «разрешено ли»: обязательные ∪ задания ∪ службы проверок ∪ подключённые.
    У записи без ключа «задания» (хакатон) разрешено всё, кроме её «кроме_заданий». extra — уже
    прочитанные подключённые: чтение harness.conf дорого, а картина спрашивает десятки раз."""
    entry = entry_of(data, mode)
    if "задания" not in entry:
        return job_id not in set(entry.get("кроме_заданий") or [])
    names = set(data.get("обязательные_задания") or [])
    names |= {str(j) for j in entry["задания"] or [] if not str(j).startswith("+")}
    names |= set(entry.get("службы_проверок") or [])
    return job_id in names | (extra_jobs() if extra is None else extra)


def gated(job_id: str, mode: str | None = None) -> str:
    """«режим <имя>», если режим не пускает задание; иначе пусто. Режим, уже прочитанный
    звонящим, передаётся сюда: цикл по процессам не разбирает конфиг на каждом."""
    mode = current_mode() if mode is None else mode
    if not mode:
        return ""
    return "" if allowed(job_id, mode, load()) else f"режим {mode}"


def ready_modes(data: dict) -> list:
    """Имена режимов без черновиков, в порядке файла."""
    return [name for name, entry in (data.get("режимы") or {}).items()
            if (entry or {}).get("статус") != "черновик"]


def heavier(target: str, current: str, data: dict) -> bool:
    """Переход в более тяжёлый режим — его подтверждают «да» (спека §6.3). Записи modes.yaml
    идут от тяжёлого к лёгкому; пустой текущий — обычный, как у картины."""
    order = list(data.get("режимы") or {})
    return order.index(target) < order.index(current or DEFAULT_MODE)


def background_records() -> list:
    """Вселенная «разрешено ли» — фоновые записи библиотеки процессов (её разбирает process_library)."""
    import process_library
    return [r for r in process_library.registry().get("процессы") or []
            if isinstance(r, dict) and r.get("класс") == "фоновый"]


def off_row(record: dict, mode: str, data: dict, extra: set, mechanisms: dict) -> dict:
    import process_library
    return {
        "id": record["id"], "название": record.get("название", ""),
        "зачем": process_library.what_it_does(record, mechanisms), "файлы": list(record.get("файлы") or []),
        "модель": (record.get("зовёт_модель") or {}).get("модель"),
        "включится_в": [m for m in ready_modes(data) if m != mode and allowed(record["id"], m, data, extra)],
        "подключено": record["id"] in extra,
    }


def picture(mode: str = "") -> dict:
    """Что режим выключает: одна картина для карты, статуса, вести и печати. Подключённое
    по одному (MODE_EXTRA_JOBS) уже разрешено и в «выключено» не попадает."""
    data = load()
    mode = mode or current_mode() or DEFAULT_MODE
    entry = entry_of(data, mode)
    extra = extra_jobs()
    import process_library
    mechanisms = process_library.mechanisms_by_file()      # один разбор на картину: файл большой
    off = [off_row(r, mode, data, extra, mechanisms) for r in background_records()
           if not allowed(r["id"], mode, data, extra)]
    return {"режим": mode, "смысл": entry.get("смысл", ""), "режимы": ready_modes(data),
            "ключи": {f"{name}:{key}": value for name in FILES for key, value in (entry.get(name) or {}).items()},
            "карта_серым": list(entry.get("карта_серым") or []), "выключено": off}


def check_name(name: str) -> int:
    """0 — режим есть и не черновик, 2 — нет такого, 3 — черновик."""
    entry = entry_of(load(), name)
    if not entry:
        return 2
    return 3 if entry.get("статус") == "черновик" else 0


@contextlib.contextmanager
def live_config_lock():
    """Замок живых конфигов: им держат запись режима и доустановку (install-new.py), чтобы
    две правки одних файлов не шли вперемешку."""
    # Каталог состояния панели, а не STATE_DIR: STATE_DIR принадлежит root, агенту в нём замка не завести.
    lock_dir = Path(config.panel_state_dir())
    lock_dir.mkdir(parents=True, exist_ok=True)
    with open(lock_dir / "live-config.lock", "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def main(argv: list) -> int:
    if len(argv) == 2 and argv[0] == "gated":
        print(gated(argv[1]))
        return 0
    if len(argv) == 2 and argv[0] == "check-name":
        return check_name(argv[1])
    if argv == ["current"]:
        print(current_mode())
        return 0
    if argv == ["save-samples"]:
        print(save_samples())
        return 0
    print("harness_modes.py gated <id> | check-name <имя> | current | save-samples", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
