#!/usr/bin/env python3
"""Режимы харнеса: единственный разбор harness/config/modes.yaml.

Его зовут run-background.sh (погасить ли фоновое задание), install-new.py (какие ключи
обновление не правит) и harness-mode.py (что писать). Режим текущей установки — ключ
HARNESS_MODE из ФАЙЛА harness.conf, не из окружения: окружению режим не хозяин.

    python3 scripts/lib/harness_modes.py gated <id>   # «режим <имя>» или пусто
"""
import contextlib
import fcntl
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config                                              # noqa: E402

FILES = ("harness.conf", "models.yaml", "pipeline.yaml")


def modes_path() -> Path:
    given = os.environ.get("HARNESS_MODES")
    if given:
        return Path(given)
    return config.корень_дерева() / "harness" / "config" / "modes.yaml"


def load() -> dict:
    import yaml     # лениво: обёртка зовёт разбор при каждом запуске, а режима чаще всего нет
    return yaml.safe_load(modes_path().read_text(encoding="utf-8")) or {}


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


def conf_keys_of_current() -> set:
    prefix = "harness.conf:"
    return {key[len(prefix):] for key in mode_keys() if key.startswith(prefix)}


def gated(job_id: str) -> str:
    """«режим <имя>», если текущий режим не пускает задание; иначе пусто."""
    mode = current_mode()
    if not mode:
        return ""
    data = load()
    entry = entry_of(data, mode)
    if "задания" not in entry:
        return ""
    allowed = set(data.get("обязательные_задания") or [])
    allowed |= {str(j) for j in entry["задания"] or [] if not str(j).startswith("+")}
    allowed |= set(entry.get("службы_проверок") or [])
    return "" if job_id in allowed else f"режим {mode}"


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
    print("harness_modes.py gated <id>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
