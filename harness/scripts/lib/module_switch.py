"""Судья выключателя модуля: включён ли модуль из modules.yaml.

Ключ MODULE_<ID> в harness.conf: выключает ТОЛЬКО точное "0". Опечатка или пустое
значение трубу не останавливают — отказ жёсткий, поэтому срабатывать он должен
лишь на явное слово владельца. Нет ключа — по_умолчанию модуля.
"""
from __future__ import annotations

import os
from pathlib import Path

import yaml

import config

ROOT = Path(__file__).resolve().parent.parent.parent
OFF = "0"
ON = "1"
DEFAULT_ON = "включён"


class UnknownModule(LookupError):
    """Модуля нет в modules.yaml: молчаливое «включён» скрыло бы опечатку в id."""


def modules_path() -> Path:
    return Path(os.environ.get("HARNESS_MODULES") or ROOT / "harness" / "config" / "modules.yaml")


def find_module(module_id: str) -> dict:
    data = yaml.safe_load(modules_path().read_text(encoding="utf-8")) or {}
    for module in data.get("модули") or []:
        if module.get("id") == module_id:
            return module
    raise UnknownModule(module_id)


def enabled(module_id: str, values: dict | None = None) -> bool:
    module = find_module(module_id)
    if module.get("никогда_не_выключается") is True or module.get("выключаемый") is not True:
        return True
    if values is None:
        values = config.конфиг(config.путь_harness_conf())
    value = str(values.get(f"MODULE_{module_id.upper()}") or "")
    if value == OFF:
        return False
    if value == ON:
        return True
    return module.get("по_умолчанию") == DEFAULT_ON
