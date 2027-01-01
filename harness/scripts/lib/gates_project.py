#!/usr/bin/env python3
"""Проверки проекта для ворот копии с папкой версии: gates-project.yaml и слой копии.

    gates_project.py <gates-project.yaml>      имя\\0команда\\0… ; команда есть только у своих проверок копии

Слой объявляет copy-layer.yaml; не объявлен — читается только файл харнеса. Кривой слой не прячет
свои проверки копии молча: вместо них идёт одна красная с причиной.
"""
import shlex
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import copy_layer  # noqa: E402

REGISTRY = "gates-project"
SECTION = "проверки"
BROKEN = "слой проверок проекта"


def own_rows(taken: set) -> list:
    """Свои проверки копии из слоя. Читается сам слой, а не load_registry: та на кривом слое молча
    отдаёт реестр харнеса, и проверки копии пропали бы без следа."""
    entry = copy_layer._entry(REGISTRY)
    path = copy_layer._layer_file(REGISTRY, entry)
    layer = copy_layer._read_layer(path, entry) if path else {}
    own = [(row["имя"], row["команда"]) for row in copy_layer.merge({}, layer or {}, entry["разделы"]).get(SECTION, [])]
    broken = [name for name, command in own if name in taken or not str(command or "").strip()]
    if broken:
        raise copy_layer.CopyLayerError(f"имя занято харнесом или нет команды: {', '.join(broken)}")
    return own


def rows(path: Path) -> list:
    """[(имя, команда или пусто)]. Команды харнеса здесь нет: его проверки зовёт gates.sh."""
    names = [(row["имя"], "") for row in yaml.safe_load(path.read_text(encoding="utf-8"))[SECTION]]
    try:
        if REGISTRY not in copy_layer.registry_names():
            return names
        return names + own_rows({name for name, _ in names})
    except (*copy_layer.LAYER_FAULTS, KeyError) as why:
        return names + [(BROKEN, f"echo {shlex.quote(f'слой не прочитан: {why}')}; exit 1")]


if __name__ == "__main__":
    for name, command in rows(Path(sys.argv[1])):
        sys.stdout.write(f"{name}\0{command}\0")
