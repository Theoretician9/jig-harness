#!/usr/bin/env python3
"""Что агент ревизии сделал с картой: разность двух карт, а не вера в промпт.

Откуда взят. Три улики ревью спеки ежемесячной ревизии:

* «число задач не уменьшилось» у ДОБАВЛЯЮЩЕГО демона не значит ничего: удалил
  пять, завёл двенадцать — счёт вырос, а пять задач исчезли молча (C-10).
  Поэтому сверяется МНОЖЕСТВО id.
* Потолок находок, записанный словами в промпте, держится ровно до первого
  раза, когда агент решит иначе (I-14). Поэтому потолок — арифметика здесь.
* Дубли находок агент по промпту не ловит (I-11): месяц спустя та же дыра
  описывается другими словами. Поэтому у находки есть КЛЮЧ, и сверку по ключу
  делает скрипт, а не внимание.

Разбор карточек берётся ИМПОРТОМ из `archive-map.py`: второй разбор блоков
карты разъехался бы с первым при первой же правке формата.

Запуск:
    revision-findings.py --до <снимок> --после <копия агента> --карта <живая> --линия <id> --валидатор <файл>
                         --максимум N --максимум-знаков M [--остаток <куда записать невнесённые>]
    revision-findings.py --из-разности <находки.diff>      # отложенные находки — карточками, для --после
    revision-findings.py --устаревшие <карта> --срок 90
Лок карты держит вызывающий (harness/demons/project-revision.sh), замену — cards.update_map.
Код возврата: 0 — карта записана, 4 — её отверг валидатор, 5 — карту меняли при каждой
попытке, 1 — находки не вставляются; при любом отказе карта прежняя.
Негодная находка остальных не губит: она названа в stderr и в поле «негодные»; отказ — когда годных нет.
"""
from __future__ import annotations

import datetime
import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

import yaml

КОРЕНЬ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(КОРЕНЬ / "scripts" / "lib"))
import cards  # noqa: E402

_спец = importlib.util.spec_from_file_location("архив", КОРЕНЬ / "scripts" / "archive-map.py")
_архив = importlib.util.module_from_spec(_спец)
_спец.loader.exec_module(_архив)
_спец_прополки = importlib.util.spec_from_file_location("прополка", КОРЕНЬ / "scripts" / "weed-the-map.py")
прополка = importlib.util.module_from_spec(_спец_прополки)
_спец_прополки.loader.exec_module(прополка)

КЛЮЧ_НАХОДКИ = re.compile(r"^\s+источник:\s*(ревизия:\S.*)$", re.M)
ЗАВЕДЕНО = re.compile(r'^\s+заведено:\s*"?(\d{4}-\d{2}-\d{2})"?', re.M)
ID_LINE = re.compile(r"^([ \t]+- id:)[ \t]*(.*?)[ \t]*$")
ID_MAX = 120
CARD_INDENT = 6      # на нём cards.insert_cards ищет место задачи
СТАТУС = re.compile(r"^(\s+)status:\s*\S+\s*$", re.M)


def ключ_находки(блок: str) -> str | None:
    """Ключ вида `ревизия:<область>:<файл>:<заголовок>` либо None."""
    совпало = КЛЮЧ_НАХОДКИ.search(блок)
    return совпало.group(1).strip() if совпало else None


def область_ключа(ключ: str) -> str:
    части = ключ.split(":")
    return части[1] if len(части) > 1 else ""


def _карточки(текст: str) -> dict[str, str]:
    """{id: блок} только по ЛИСТЬЯМ дерева карты.

    `блоки()` отдаёт и направление (`- id: harness`), чей блок содержит все
    свои задачи: без фильтра «изменённой» считалась бы вся ветка, а возврат
    её блока из «до» затирал бы новые карточки разом.
    """
    все = _архив.блоки(текст)
    листья = {}
    for ид, блок, начало, конец in все:
        если_внутри = [и for и, _, н, _ in все if и != ид and начало < н < конец]
        if not если_внутри:
            листья[ид] = блок
    return листья


def сверить(до: str, после: str, максимум: int, максимум_знаков: int, предел_summary: int = 10**9) -> dict:
    """Разность двух карт: что пропало, что изменено, что заведено сверх правил.
    summary принятой находки длиннее предела_summary режется: иначе гейт «прополка карты»
    отказывает коммит карты, и очередь слияния встаёт."""
    было, стало = _карточки(до), _карточки(после)
    итог = {"текст": после, "новых": 0, "пропавшие": sorted(set(было) - set(стало)),
            "изменённые": [], "без_ключа": [], "дубли": [], "длинные": [],
            "сверх_потолка": [], "урезанные": [], "по_областям": {}, "заголовки": []}
    # Пропажа — стоп: такая правка в карту не идёт.
    if итог["пропавшие"]:
        return итог

    текст = после
    # Чужая карточка, которую агент переписал, возвращается из «до»: ему велено
    # ТОЛЬКО добавлять, и молчаливая правка чужого — это потеря работы.
    for ид, блок in было.items():
        if стало[ид] != блок:
            итог["изменённые"].append(ид)
            текст = текст.replace(стало[ид], блок, 1)

    # По тексту, а не по блокам: карточку с пробелом в id разбор блоков не видит.
    ключи_до = {ключ.strip() for ключ in КЛЮЧ_НАХОДКИ.findall(до)}
    видели: set[str] = set()
    принятые: list[str] = []
    # Порядок сита важен: карточка попадает в ОДИН список причин, не в два.
    for ид, блок in стало.items():
        if ид in было:
            continue
        ключ = ключ_находки(блок)
        if ключ is None:
            итог["без_ключа"].append(ид)
        elif ключ in ключи_до or ключ in видели:
            итог["дубли"].append(ид)
        elif len(блок) > максимум_знаков:
            итог["длинные"].append(ид)
        else:
            видели.add(ключ)
            принятые.append(ид)

    # Потолок — арифметикой по порядку в файле, а не просьбой в промпте.
    сверх = принятые[максимум:]
    принятые = принятые[:максимум]
    итог["сверх_потолка"] = сверх  # порядок файла, а не алфавита

    for список in ("без_ключа", "дубли", "длинные"):
        итог[список] = sorted(итог[список])
    for ид in sorted(set(итог["без_ключа"] + итог["дубли"] + итог["длинные"] + сверх)):
        текст = текст.replace(стало[ид], "", 1)

    for ид in принятые:
        блок = стало[ид]
        # Находка — предложение, а не работа: статус всегда plan.
        новый = СТАТУС.sub(lambda м: f"{м.group(1)}status: plan", блок, count=1)
        найдено = прополка.строка_summary(новый)
        if найдено and len(найдено[2]) > предел_summary:
            строки = новый.splitlines(keepends=True)
            строки[найдено[0]] = f'{найдено[1]}summary: "{прополка.обрезать(найдено[2], предел_summary)}"\n'
            новый = "".join(строки)
            итог["урезанные"].append(ид)
        if новый != блок:
            текст = текст.replace(блок, новый, 1)
        область = область_ключа(ключ_находки(блок) or "")
        итог["по_областям"][область] = итог["по_областям"].get(область, 0) + 1
        совпало = re.search(r'^\s+title:\s*"(.*)"\s*$', блок, re.M)
        if совпало and len(итог["заголовки"]) < 3:
            итог["заголовки"].append(совпало.group(1))

    текст = re.sub(r"\n{3,}", "\n\n", текст)
    итог["текст"] = текст
    итог["новых"] = len(принятые)
    return итог


def _pieces(text: str) -> list[str]:
    """Текст кусками: до первого id, затем по куску на каждую строку «- id:». Склейка даёт тот же текст."""
    pieces = [""]
    for line in text.splitlines(keepends=True):
        if ID_LINE.match(line):
            pieces.append("")
        pieces[-1] += line
    return pieces


def _raw_id(piece: str) -> str:
    return ID_LINE.match(piece.splitlines()[0]).group(2)


def _fresh(before: str, pieces: list[str]) -> list[int]:
    """Номера новых карточек копии. Прежняя — одна на id: та, что не менялась, а переписана — первая."""
    known = {_raw_id(piece): piece.strip() for piece in _pieces(before)[1:]}
    old: dict[str, int] = {}
    for number, piece in enumerate(pieces):
        raw = _raw_id(piece)
        if raw in known and (raw not in old or piece.strip() == known[raw] != pieces[old[raw]].strip()):
            old[raw] = number
    return [number for number, piece in enumerate(pieces) if old.get(_raw_id(piece)) != number]


def left_over(before: str, copy: str, live: str) -> str:
    """Новые карточки копии, которых в карте нет, — разностью, какую читает from_diff; "" — внесены все."""
    _, *pieces = _pieces(copy)
    landed = {key.strip() for key in КЛЮЧ_НАХОДКИ.findall(live)}
    lines: list[str] = []
    for number in _fresh(before, pieces):
        first, *rest = pieces[number].splitlines()
        if ключ_находки(pieces[number]) in landed:
            continue
        # Карточка кончается строкой с отступом не глубже своего: дальше идёт чужой раздел карты.
        indent = len(first) - len(first.lstrip())
        end = next((n for n, row in enumerate(rest) if row.strip() and len(row) - len(row.lstrip()) <= indent), len(rest))
        lines += [first, *rest[:end]]
    return f"0a1,{len(lines)}\n" + "".join(f"> {line}\n" for line in lines) if lines else ""


def readable_ids(before: str, copy: str, live: str) -> str:
    """Копия агента, где id каждой новой карточки читается целиком и ни у кого не занят.

    Пустой, занятый и слишком длинный id получает хвост от ключа находки: он не зависит от соседей
    по кругу. Повтор судит ключ, а не id, поэтому занятый id находку не губит."""
    head, *pieces = _pieces(copy)
    taken = {cards.card_id(_raw_id(piece)) for piece in _pieces(before)[1:] + _pieces(live)[1:]}
    for number in _fresh(before, pieces):
        piece = pieces[number]
        raw = _raw_id(piece)
        clean = cards.card_id(re.sub(r"\s+#.*$", "", raw))
        card = clean[:ID_MAX] if re.search(r"\w", clean) else "hr.ревизия-без-имени"
        if card != clean or card in taken:
            source = ключ_находки(piece) or piece
            card += "-" + hashlib.sha1(source.encode("utf-8")).hexdigest()[:6]
        taken.add(card)
        line, *rest = piece.splitlines(keepends=True)
        pieces[number] = f"{ID_LINE.match(line).group(1)} {card}\n" + "".join(rest)
    return head + "".join(pieces)


def card_fault(card: str, block: str) -> str:
    """Чем карточка негодна сама по себе, без остальной карты; "" — годна."""
    try:
        data = yaml.safe_load(block)
    except (yaml.YAMLError, ValueError) as fault:
        return f"не YAML: {' '.join(str(fault).split())[:160]}"
    if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict) or data[0].get("id") != card:
        return "не читается одной карточкой"
    fields = re.findall(rf"^ {{{CARD_INDENT + 2}}}([^\s#:-][^:]*):", block, re.M)
    twice = sorted({field for field in fields if fields.count(field) > 1})
    return f"поле «{twice[0]}» задано дважды" if twice else ""


def split_faulty(before: str, copy: str) -> tuple[str, dict[str, str]]:
    """(копия без негодных новых карточек, {id: чем негодна})."""
    before_ids = {card for card, *_ in _архив.блоки(before)}
    faulty: dict[str, str] = {}

    def fresh() -> list[tuple[str, str, int, int, bool]]:
        return [(card, block, start, end, len(block) - len(block.lstrip(" ")) == CARD_INDENT)
                for card, block, start, end in _архив.блоки(copy) if card not in before_ids]

    # Чужой отступ — первым: такая карточка лежит внутри блока соседней и портит и его.
    while stray := next((item for item in fresh() if not item[4]), None):
        card, _, start, end, _ = stray
        faulty[card] = "стоит не на месте карточки: чужой отступ"
        copy = copy[:start] + copy[end:]
    for card, block, start, end, _ in reversed(fresh()):
        if fault := card_fault(card, block):
            faulty[card] = fault
            copy = copy[:start] + copy[end:]
    return copy, faulty


def from_diff(diff_text: str) -> str:
    """Карточки из «находки.diff» (`diff до после`), который оставил отложенный круг.

    Добавленное между похожими карточками diff показывает со сдвигом: кусок начинается хвостом
    прежней карточки, а такой же хвост последней новой в него не вошёл. Поэтому строки до
    первого id уходят в конец куска."""
    hunks: list[list[str]] = []
    for line in diff_text.splitlines():
        if re.match(r"\d", line):
            hunks.append([])
        elif line.startswith(">") and hunks:
            hunks[-1].append(line[2:] + "\n")
    text = ""
    for hunk in hunks:
        first = next((n for n, row in enumerate(hunk) if ID_LINE.match(row)), None)
        if first is not None:
            text += "".join(hunk[first:] + hunk[:first]).rstrip("\n") + "\n\n"
    return text


def перенести(до: str, копия: str, живая: str, линия: str, максимум: int, максимум_знаков: int,
              предел_summary: int) -> dict:
    """Новые карточки копии агента — в свежую карту. Итог — как у `сверить`.

    Дубль ищется по живой карте: пока агент читал, ту же находку мог завести сосед."""
    было, стало, сейчас = _карточки(до), _карточки(копия), _карточки(живая)
    занятые = [ид for ид in стало if ид not in было and ид in сейчас]
    новые = [блок.rstrip("\n") + "\n\n" for ид, блок in стало.items() if ид not in было and ид not in сейчас]
    с_находками = cards.insert_cards(живая, линия, новые) if новые else живая
    итог = сверить(живая, с_находками, максимум, максимум_знаков, предел_summary)
    if not итог["новых"]:
        итог["текст"] = живая
    итог["дубли"] = sorted(итог["дубли"] + занятые)
    итог["пропавшие"] = sorted(set(было) - set(стало))
    итог["изменённые"] = [ид for ид, блок in было.items() if стало.get(ид, блок).strip() != блок.strip()]
    return итог


def устаревшие(текст: str, срок_суток: int, сегодня: datetime.date) -> list[str]:
    """id находок ревизии в статусе plan, заведённых раньше срока."""
    старые = []
    for ид, блок, _, _ in _архив.блоки(текст):
        if not ключ_находки(блок) or _архив.статус(блок) != "plan":
            continue
        когда = ЗАВЕДЕНО.search(блок)
        if когда and (сегодня - datetime.date.fromisoformat(когда.group(1))).days > срок_суток:
            старые.append(ид)
    return старые


def _довод(имя: str, умолчание=None):
    return sys.argv[sys.argv.index(имя) + 1] if имя in sys.argv else умолчание


def main() -> int:
    if "--устаревшие" in sys.argv:
        карта = Path(_довод("--устаревшие"))
        срок = int(_довод("--срок", "90"))
        for ид in устаревшие(карта.read_text(encoding="utf-8"), срок, datetime.date.today()):
            print(ид)
        return 0
    if "--из-разности" in sys.argv:
        print(from_diff(Path(_довод("--из-разности")).read_text(encoding="utf-8")), end="")
        return 0

    до, копия = (Path(_довод(имя)).read_text(encoding="utf-8") for имя in ("--до", "--после"))
    итог: dict = {}
    отвергнутые: dict[str, str] = {}    # {id: строка валидатора}

    def собрать(живая: str) -> str:
        чистая, негодные = split_faulty(до, readable_ids(до, копия, живая))
        карточки = _карточки(чистая)
        новые = set(карточки) - set(_карточки(до))
        for ид in новые & set(отвергнутые):
            чистая = чистая.replace(карточки[ид], "", 1)
        негодные |= {ид: отвергнутые[ид] for ид in новые & set(отвергнутые)}
        новые -= set(отвергнутые)
        if негодные and not новые:
            raise cards.MapInvalid("; ".join(f"{ид} — {беда}" for ид, беда in негодные.items()))
        if not новые:
            try:
                yaml.safe_load(копия)
            except yaml.YAMLError:
                raise cards.MapInvalid("рабочая копия карты — не YAML, и находок в ней не видно") from None
        итог.clear()
        итог.update(перенести(до, чистая, живая, _довод("--линия"), int(_довод("--максимум", "12")),
                              int(_довод("--максимум-знаков", "1500")), прополка.потолок()))
        итог["негодные"] = негодные
        итог["новые_ид"] = новые
        return итог.pop("текст")

    while True:
        try:
            cards.update_map(_довод("--карта"), собрать, _довод("--валидатор"))
            break
        except cards.MapInvalid as причина:
            # Виноватых называет сам валидатор; не назвал или годных не осталось — отказ всему.
            ещё = {ид: строка for ид in итог.get("новые_ид", ()) for строка in причина.reasons
                   if f"задача {ид}:" in строка and ид not in отвергнутые}
            if not ещё:
                print(причина, file=sys.stderr)
                return 4
            отвергнутые.update(ещё)
        except cards.MapChanged as причина:
            print(причина, file=sys.stderr)
            return 5
    del итог["новые_ид"]
    for ид, беда in итог["негодные"].items():
        print(f"находка не принята: {ид} — {беда}", file=sys.stderr)
    итог["негодные"] = sorted(итог["негодные"])
    итог["не_внесено"] = sum(len(итог[имя]) for имя in ("негодные", "без_ключа", "длинные", "сверх_потолка"))
    if _довод("--остаток"):
        остаток = left_over(до, копия, Path(_довод("--карта")).read_text(encoding="utf-8"))
        Path(_довод("--остаток")).write_text(остаток, encoding="utf-8")
    print(json.dumps(итог, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
