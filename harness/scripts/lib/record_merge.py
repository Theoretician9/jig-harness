"""Слияние файлов данных по записям: трёхстороннее, по id.

Реестры (probe-mutations.yaml, mechanisms.yaml) растут вставками: две стороны
дописывают РАЗНЫЕ записи в одно место, и построчное слияние git видит в этом конфликт.
Здесь файл режется на записи и «прокладки» (всё между записями: шапка, заголовки разделов,
комментарии), записи сливаются по id: добавленная одной стороной берётся, правленая одной
стороной берётся, одинаковая с двух сторон — одна. Один id, по-разному тронутый обеими
сторонами, — Conflict без автовыбора. Карта задач и её архив — тем же порядком, запись там —
карточка целиком; унесённая в архив против правленой — Conflict. Разные поля одной карточки сводятся:
суточная приёмка ставит отметки на те же карточки, что правят ветки.
"""
from __future__ import annotations

import re
import subprocess
import tempfile
from collections import Counter
from pathlib import Path
from typing import NamedTuple

import yaml

MUTATIONS = "harness/config/probe-mutations.yaml"
MECHANISMS = "harness/config/mechanisms.yaml"
CARDS = "dev-map.yaml"
CARD_ARCHIVE = "docs/dev-map-archive.yaml"
CARD_FILES = (CARDS, CARD_ARCHIVE)
MUTATION_SECTIONS = ("пробы", "без_мутаций")

MECHANISM_LINE = re.compile(r"^(\s*)- файл:\s*(.+?)\s*$")
PROBE_KEY = re.compile(r"""^  (["']?)([^\s#"'][^:]*?)\1:(?:\s|$)""")
ID_LINE = re.compile(r"""^( *)- *\{? *id: *["']?([^\s,}"']+)""")
# Отступ карточек: первая строка списка под первым непустым `tasks:`.
FIRST_CARD = re.compile(r"^ *tasks:[ \t]*(?:#.*)?\n(?:[ \t]*(?:#.*)?\n)*( *)- ", re.M)
STATUS = re.compile(r"""\bstatus: *["']?([^\s,}"']+)""")
SAFE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
SECTION_LINE = re.compile(r"^([^\s#-][^:]*):")


class Conflict(Exception):
    """Слияние отказано: ids — записи, которые нельзя свести без выбора человека."""

    def __init__(self, ids, message: str = ""):
        self.ids = sorted(map(str, ids))
        super().__init__(message or "записи правлены обеими сторонами по-разному: " + ", ".join(self.ids))


class Item(NamedTuple):
    key: tuple          # ("запись", id, №повтора) или ("прокладка", текст, №повтора)
    text: str

    @property
    def record(self) -> bool:
        return self.key[0] == "запись"


def built_docs(registry: bytes | str | None, whole: bool = False) -> dict[str, str]:
    """{собранный документ: его генератор} — записи реестра механизмов с полем `собирает:`.
    whole — без записей `собирает_частично:`: прочее в таком документе пишут руками."""
    try:
        records = (yaml.load(registry, Loader=SAFE_LOADER) or {}).get("механизмы", []) if registry else []
    except yaml.YAMLError:
        # Собранных документов не узнать, а о красном реестре скажут ворота.
        return {}
    # `собирает:` — строка или список: один генератор может собирать несколько документов
    # (build-docs.py). Строку оборачиваем в список, дальше одна форма.
    return {doc: item["файл"] for item in records if item.get("собирает") and not (whole and item.get("собирает_частично"))
            for doc in ([item["собирает"]] if isinstance(item["собирает"], str) else item["собирает"])}


def indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def is_trivia(line: str) -> bool:
    return not line.strip() or line.lstrip().startswith("#")


class Direction(NamedTuple):
    """Раздел карты: направление, в чьём списке карточек идёт разбор."""
    depth: int          # отступ карточек файла
    name: str | None    # None — вне lines: там `- id:` не карточки, а вехи и слои


def first_section(path: str, text: str):
    if path not in CARD_FILES:
        return None
    found = FIRST_CARD.search(text)
    return Direction(len(found.group(1)) if found else 0, None)


def next_section(path: str, line: str, section):
    """Раздел после строки, которая не открыла запись."""
    top = SECTION_LINE.match(line)
    if path in CARD_FILES:
        if top:
            return section._replace(name="" if top.group(1) == "lines" else None)
        found = ID_LINE.match(line) if section.name is not None else None
        return section._replace(name=found.group(2)) if found else section
    return top.group(1).strip() if path == MUTATIONS and top else section


def record_start(path: str, line: str, section) -> tuple[int, str] | None:
    """(отступ, id) если строка открывает запись реестра path. Id мутаций и карточек несёт раздел: перенос
    пробы из без_мутаций в пробы, карточки в другое направление — удаление одной записи и добавление
    другой, а не правка на старом месте."""
    if path in CARD_FILES:
        found = ID_LINE.match(line) if section.name else None
        opens = found and len(found.group(1)) == section.depth
        return (section.depth, f"{section.name}/{found.group(2)}") if opens else None
    if path == MUTATIONS:
        found = PROBE_KEY.match(line) if section in MUTATION_SECTIONS else None
        return (2, f"{section}/{found.group(2)}") if found else None
    if path != MECHANISMS:
        raise ValueError(f"для {path} нет вида записей")
    found = MECHANISM_LINE.match(line)
    return (len(found.group(1)), found.group(2).strip("\"'")) if found else None


def split_records(path: str, text: str) -> list[Item]:
    """Текст → записи и прокладки. Комментарий в конце записи — своя прокладка, а не хвост
    записи: вставка соседа сразу после него не должна «править» предыдущую запись."""
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    spans: list[tuple[str | None, list[str]]] = []
    section = first_section(path, text)
    i = 0
    while i < len(lines):
        start = record_start(path, lines[i], section)
        if start is None:
            opened, section = section, next_section(path, lines[i], section)
            spans.append((None if section == opened else "", [lines[i]]))
            i += 1
            continue
        depth, name = start
        j = i + 1
        while j < len(lines) and record_start(path, lines[j], section) is None and \
                (is_trivia(lines[j]) or indent_of(lines[j]) > depth):
            j += 1
        body = lines[i:j]
        tail = len(body)
        while tail > 1 and is_trivia(body[tail - 1]):
            tail -= 1
        while tail < len(body) and not body[tail].strip():   # пустые строки остаются записи
            tail += 1
        spans.append((name, body[:tail]))
        if tail < len(body):
            spans.append((None, body[tail:]))
        i = j
    return number_repeats(merge_adjacent_fillers(spans))


def merge_adjacent_fillers(spans: list) -> list:
    """Имя прокладки — None, у заголовка раздела — "": он начинает свою прокладку, иначе удаление последней
    записи раздела склеило бы его с соседней, и добавленное следом ушло бы под чужой раздел."""
    out: list = []
    for name, chunk in spans:
        if out and name is None and not out[-1][0]:
            out[-1] = ("", out[-1][1] + chunk)
        else:
            out.append((name, list(chunk)))
    return out


def number_repeats(spans: list) -> list[Item]:
    """Повтор несёт номер: в архиве карты один id бывает дважды, и без номера второй текст затёр бы первый."""
    seen: Counter = Counter()
    items = []
    for name, chunk in spans:
        text = "".join(chunk)
        kind = ("прокладка", text) if not name else ("запись", name)
        items.append(Item((*kind, seen[kind]), text))
        seen[kind] += 1
    return items


def load_checked(path: str, label: str, text: str):
    try:
        return yaml.load(text, Loader=SAFE_LOADER)  # то же, что safe_load, на C: реестр — мегабайты
    except yaml.YAMLError as error:
        raise Conflict([], f"{label} не читается yaml.safe_load ({path}): {error}") from error


def count_records(path: str, doc) -> int:
    """Записи глазами yaml, независимо от разбора текста: сверка счёта."""
    if path == MECHANISMS:
        return sum(1 for row in (doc or {}).get("механизмы") or [] if isinstance(row, dict) and "файл" in row)
    if path in CARD_FILES:
        return sum(len(line.get("tasks") or []) for line in (doc or {}).get("lines") or [])
    return sum(len((doc or {}).get(section) or {}) for section in MUTATION_SECTIONS)


def anchored_additions(items: list[Item], base_keys: set) -> dict:
    """{ключ предшественника из базы или None: [добавленные подряд записи]} по одной стороне."""
    out: dict = {}
    anchor = None
    for item in items:
        if item.key in base_keys:
            anchor = item.key
        else:
            out.setdefault(anchor, []).append(item)
    return out


def join_card(base: str, ours: str, theirs: str) -> str | None:
    """Карточка, в которой стороны правили разные строки; None — правки спорят или поле вышло дважды."""
    with tempfile.TemporaryDirectory() as raw:
        files = [Path(raw) / name for name in ("ours", "base", "theirs")]
        for file, text in zip(files, (ours, base, theirs)):
            file.write_bytes(text.encode("utf-8", "surrogateescape"))
        done = subprocess.run(["git", "merge-file", "-p", *map(str, files)], capture_output=True)
    if done.returncode:
        return None
    text = done.stdout.decode("utf-8", "surrogateescape")
    return None if key_repeats(yaml.compose(text, Loader=SAFE_LOADER)) else text


def key_repeats(node) -> bool:
    """Ключ дважды в одном словаре на любой глубине: yaml молча оставил бы последний."""
    if isinstance(node, yaml.MappingNode):
        names = [key.value for key, _ in node.value]
        return len(names) != len(set(names)) or any(key_repeats(value) for _, value in node.value)
    return isinstance(node, yaml.SequenceNode) and any(map(key_repeats, node.value))


def classify(base: dict, ours: dict, theirs: dict, join=None) -> tuple[dict, set]:
    """→ ({ключ: текст оставшейся записи}, id в Conflict). Ключи только записей и прокладок.
    join сводит запись, которую правили обе стороны; без него такая запись — Conflict. Повтор id не сводится:
    вставка сдвигает номера, и под одним ключом у сторон лежат разные тексты."""
    resolved: dict = {}
    clashes: set = set()
    keys = {*base, *ours, *theirs}
    for key in keys:
        b, o, t = base.get(key), ours.get(key), theirs.get(key)
        if b is None:
            sides = {text for text in (o, t) if text is not None}
            if len(sides) > 1:
                clashes.add(key)
            elif sides:
                resolved[key] = sides.pop()
        elif o == t:
            if o is not None:
                resolved[key] = o
        elif o == b or t == b:
            kept = t if o == b else o          # трогала одна сторона
            if kept is not None:
                resolved[key] = kept
        elif join and None not in (o, t) and not key[2] and (*key[:2], 1) not in keys and (joined := join(b, o, t)) is not None:
            resolved[key] = joined
        else:
            clashes.add(key)                   # обе тронули по-разному, в том числе удаление против правки
    return resolved, clashes


def fillers_replaced_twice(base: dict, ours: dict, theirs: dict) -> set:
    """Прокладку (заголовок раздела, скаляр шапки) обе стороны убрали и заменили каждая своей:
    автовыбор тут дал бы два значения одного ключа."""
    fillers = [{k for k in side if k[0] == "прокладка"} for side in (base, ours, theirs)]
    gone = fillers[0] - fillers[1] - fillers[2]
    return gone if gone and fillers[1] - fillers[0] and fillers[2] - fillers[0] else set()


def fillers_raced(base_items: list[Item], ours: list[Item], theirs: list[Item]) -> set:
    """Обе стороны дописали в одно место РАЗНЫЙ текст без записей (комментарий в конец файла):
    порядка по id у него нет, и выбрать, чей текст выше, нечем."""
    base_keys = {item.key for item in base_items}
    mine, other = (anchored_additions(side, base_keys) for side in (ours, theirs))
    raced: set = set()
    for anchor in mine.keys() & other.keys():
        both = mine[anchor] + other[anchor]
        if not any(item.record for item in both) and {i.key for i in mine[anchor]} != {i.key for i in other[anchor]}:
            raced |= {item.key for item in both}
    return raced


def order_items(base_items: list[Item], ours: list[Item], theirs: list[Item], resolved: dict) -> list[Item]:
    base_keys = {item.key for item in base_items}
    adds = [anchored_additions(side, base_keys) for side in (ours, theirs)]
    out: list[Item] = []
    placed: set = set()

    def put(anchor) -> None:
        for side in adds:
            for item in side.get(anchor, []):
                if item.key in resolved and item.key not in placed:
                    placed.add(item.key)
                    out.append(Item(item.key, resolved[item.key]))

    put(None)
    for item in base_items:
        if item.key in resolved:
            out.append(Item(item.key, resolved[item.key]))
        put(item.key)
    return out


def duplicate_ids(path: str, text: str) -> set:
    names = Counter(item.key[1] for item in split_records(path, text) if item.record)
    return {name for name, n in names.items() if n > 1}


def card_ids(path: str, text: str) -> Counter:
    """{id карточки: сколько раз}, без направления."""
    return Counter(item.key[1].split("/", 1)[1] for item in split_records(path, text) if item.record)


def cards_adrift(base: dict, ours: dict, theirs: dict, merged: dict) -> list[str]:
    """Карточки, которые итог потерял, размножил или поставил под направление, где их не держала ни одна
    сторона, — по карте и архиву вместе; стороны — {путь: текст}. Каждый файл порознь может сойтись."""
    was, mine, other, got = (sum((card_ids(path, text) for path, text in side.items()), Counter())
                             for side in (base, ours, theirs, merged))
    lost = {name for name in mine | other
            if not got[name] and (name not in was or (mine[name] and other[name]))}
    known, placed = ({(path, item.key[1]) for side in sides for path, text in side.items()
                      for item in split_records(path, text) if item.record} for sides in ((ours, theirs), (merged,)))
    misplaced = {name.split("/", 1)[1] for _, name in placed - known}
    return sorted(lost | misplaced | {name for name in got if got[name] > max(mine[name], other[name])})


def closed_over_edit(base: dict, ours: dict, theirs: dict, closed: tuple) -> list[str]:
    """Карточки, которые одна сторона закрыла, а другая правила: вердикт вынесен о прежнем тексте."""
    found = set()
    for path in CARD_FILES:
        was, mine, other = ({item.key: item.text for item in split_records(path, side[path]) if item.record}
                            for side in (base, ours, theirs))
        for key in was.keys() & mine.keys() & other.keys():
            texts = was[key], mine[key], other[key]
            shut = [bool(status and status.group(1) in closed) for status in map(STATUS.search, texts)]
            if len(set(texts)) == 3 and not shut[0] and shut[1] != shut[2]:
                found.add(key[1].split("/", 1)[1])
    return sorted(found)


def merge(path: str, base: str, ours: str, theirs: str) -> str:
    """Слитый текст файла данных path; Conflict — записи, которые решает человек."""
    docs = [load_checked(path, label, text) for label, text in (("база", base), ("наша", ours), ("чужая", theirs))]
    parts = [split_records(path, text) for text in (base, ours, theirs)]
    if path in CARD_FILES and any(sum(item.record for item in items) != count_records(path, doc)
                                  for items, doc in zip(parts, docs)):
        raise Conflict([], f"не все карточки видны построчному разбору ({path})")
    maps = [{item.key: item.text for item in items} for items in parts]
    resolved, clashes = classify(*maps, join=join_card if path in CARD_FILES else None)
    clashes |= fillers_replaced_twice(*maps) | fillers_raced(*parts)
    if clashes:
        shown = [key[1] if key[0] == "запись" else key[1].strip().splitlines()[0] for key in clashes]
        raise Conflict(shown)
    merged = "".join(item.text for item in order_items(parts[0], parts[1], parts[2], resolved))

    placed = Counter(item.key[1] for item in split_records(path, merged) if item.record)
    if placed != Counter(key[1] for key in resolved if key[0] == "запись"):
        raise Conflict([], f"запись попала в чужой раздел ({path})")

    base_ids = {k for k in maps[0] if k[0] == "запись"}
    kept_ids = {k for k in resolved if k[0] == "запись"}
    expected = len(base_ids) + len(kept_ids - base_ids) - len(base_ids - kept_ids)
    got_doc = load_checked(path, "итог", merged)
    got_records = sum(placed.values())
    delta = count_records(path, got_doc) - count_records(path, docs[0])
    if got_records != expected or delta != expected - len(base_ids):
        raise Conflict([], f"счёт записей не сошёлся ({path}): ждали {expected}, в тексте {got_records}, "
                           f"yaml видит {delta:+d} к базе")
    repeated = duplicate_ids(path, merged) - set().union(*(duplicate_ids(path, text) for text in (base, ours, theirs)))
    if repeated:
        raise Conflict(repeated, f"id повторяется в итоге ({path}): " + ", ".join(sorted(repeated)))
    return merged


def raced_records(path: str, fork: str, master: str, top: str, own: str, merged: str) -> list[str]:
    """Записи, которые ветка (fork → own) и соседи по пачке (master → top) тронули по-разному либо чью
    правку сведённый текст merged не несёт. Нужна и после чистого слияния git: две правки разных строк
    одной записи он сводит молча. Запись, что правили ветка и сам master, — не спор соседей."""
    before, base, above, mine, got = (
        {item.key[1]: item.text for item in split_records(path, text) if item.record}
        for text in (fork, master, top, own, merged))
    raced = duplicate_ids(path, merged)
    for name in {*before, *base, *above, *mine, *got}:
        ours, theirs = mine.get(name), above.get(name)
        if ours == before.get(name):
            expected = theirs
        elif theirs != base.get(name) and ours != theirs:
            raced.add(name)
            continue
        elif base.get(name) != before.get(name):
            continue
        else:
            expected = ours
        if got.get(name) != expected:
            raced.add(name)
    return sorted(raced)
