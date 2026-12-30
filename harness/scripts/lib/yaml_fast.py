"""Чтение YAML — одна функция на весь харнес.

`yaml.safe_load` разбирает чистым Python и на карте в пять-семь раз дороже libyaml
при тех же данных. Без libyaml работает SafeLoader.
"""
import datetime
import hashlib
import json
import re
import tempfile
from pathlib import Path

import yaml

LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def load(source):
    """Данные из текста или открытого файла; битый YAML — yaml.YAMLError."""
    return yaml.load(source, Loader=LOADER)


class ComposeLoader(LOADER):
    """Метки docker compose: !reset снимает значение, !override оставляет его как есть."""


def _untagged(loader, _suffix, node):
    # Тип скаляра узнаётся заново: иначе `!override true` стал бы строкой «true».
    plain = isinstance(node, yaml.ScalarNode) and not node.style
    tag = loader.resolve(type(node), node.value, (plain, not plain))
    return loader.construct_object(type(node)(tag, node.value, node.start_mark, node.end_mark), deep=True)


ComposeLoader.add_multi_constructor("!", _untagged)
ComposeLoader.add_constructor("!reset", lambda _loader, _node: None)


def load_compose(source):
    """Данные файла docker compose; битый файл — yaml.YAMLError."""
    return yaml.load(source, Loader=ComposeLoader)


# Карточка карты: строка «      - id:» и всё, что глубже неё, пусто или комментарий.
CARD = re.compile(r"^      - id:.*\n(?:(?!      - id:)(?: {7}.*|[ \t]*(?:#.*)?)\n)*", re.M)
MAP_PROCESSES = 6
SMALL_MAP = 200
# JSON не знает дат; карточка с таким ключом в памяти не окажется — она не вернётся той же.
DATE_KEY = "$date"


def parse_cards(pieces: list) -> list:
    """Карточки по их текстам: много — несколькими процессами, мало — на месте."""
    if len(pieces) < SMALL_MAP:
        return load("".join(pieces)) or []
    # Здесь, а не вверху: читателей у модуля десятки, а процессы нужны одной функции.
    from concurrent.futures import ProcessPoolExecutor
    with ProcessPoolExecutor(MAP_PROCESSES) as pool:
        parts = list(pool.map(load, ["".join(pieces[n::MAP_PROCESSES]) for n in range(MAP_PROCESSES)]))
    if sum(map(len, parts)) != len(pieces):
        raise ValueError("карточек разобрано не столько, сколько подано")
    return [parts[n % MAP_PROCESSES][n // MAP_PROCESSES] for n in range(len(pieces))]


def _plain(value):
    if isinstance(value, datetime.date) and not isinstance(value, datetime.datetime):
        return {DATE_KEY: value.isoformat()}
    raise TypeError(f"в памяти карты нет места для {type(value).__name__}")


def _dated(found: dict):
    return datetime.date.fromisoformat(found[DATE_KEY]) if DATE_KEY in found else found


def remembered_cards(memory: Path) -> dict:
    """{отпечаток текста: карточка}; нет памяти или она испорчена — пусто."""
    try:
        found = json.loads(memory.read_text(encoding="utf-8"), object_hook=_dated)
    except (OSError, ValueError, TypeError):
        return {}
    return found if isinstance(found, dict) else {}


def remember_cards(memory: Path, cards: dict) -> None:
    """Запоминаются только карточки, которые JSON возвращает теми же. Диск не дал — не беда."""
    kept = {}
    for key, card in cards.items():
        try:
            text = json.dumps(card, ensure_ascii=False, default=_plain)
        except (TypeError, ValueError):
            continue
        if json.loads(text, object_hook=_dated) == card:
            kept[key] = text
    try:
        memory.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", dir=memory.parent, delete=False, encoding="utf-8") as draft:
            draft.write("{" + ",\n".join(f'"{key}": {text}' for key, text in kept.items()) + "}")
        Path(draft.name).replace(memory)
    except OSError:
        pass


def load_map(text: str, memory: Path | None = None) -> dict:
    """Данные карты задач, то же, что load(text), но разбираются только карточки не из памяти.

    Карта в 2,5 МБ стоит 4–10 с одного ядра, а меняется в ней карточка-другая. Любое сомнение
    (другой отступ, якоря между карточками, сбой процесса) — обычный разбор всего текста.
    """
    pieces = CARD.findall(text)
    if len(pieces) < SMALL_MAP:
        return load(text)
    keys = [hashlib.blake2b(piece.encode(), digest_size=16).hexdigest() for piece in pieces]
    known = remembered_cards(memory) if memory else {}
    new = {key: piece for key, piece in zip(keys, pieces) if key not in known}
    places = iter(range(len(pieces)))
    try:
        frame = load(CARD.sub(lambda _: f"      - {next(places)}\n", text))
        known.update(zip(new, parse_cards(list(new.values())), strict=True))
        for line in frame["lines"]:
            if line.get("tasks"):
                line["tasks"] = [known[keys[n]] for n in line["tasks"]]
    except (yaml.YAMLError, OSError, RuntimeError, KeyError, IndexError, TypeError, ValueError):
        return load(text)
    if memory and new:
        remember_cards(memory, {key: known[key] for key in keys})
    return frame
