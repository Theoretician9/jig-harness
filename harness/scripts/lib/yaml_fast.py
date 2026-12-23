"""Чтение YAML — одна функция на весь харнес.

`yaml.safe_load` разбирает чистым Python и на карте в пять-семь раз дороже libyaml
при тех же данных. Без libyaml работает SafeLoader.
"""
import yaml

LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def load(source):
    """Данные из текста или открытого файла; битый YAML — yaml.YAMLError."""
    return yaml.load(source, Loader=LOADER)
