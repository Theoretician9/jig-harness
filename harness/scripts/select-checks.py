#!/usr/bin/env python3
"""Выбор проверок gates.sh, задетых изменёнными файлами (поезд выпусков, спека §7.2).

Зачем. Очередь слияния и ворота выпуска не должны гнать все проверки ради правки одного
скрипта, но и не должны пропускать проверку, которую правка могла сломать. Выбор — данные и
разбор, а не память о том, «что с чем связано»: имена проверок берутся РАЗБОРОМ gates.sh.

Проверка задета файлом F, если любое из правил:
  1. F — файл проверки (первый довод её команды) или его самотест `test_<имя>`;
  2. F входит во `входы:` механизма этого файла в mechanisms.yaml (так же читает кэш ворот)
     или во `входы_проб:` этого файла в release-train.yaml (имена и шаблоны путей);
  3. граф «кто зовёт» (check-who-calls.py): F — файл, который файл проверки зовёт сам или
     через звено (глубина ≤ 2: импорт, исполнитель, строка-путь; комментарий не вызов);
  4. файл проверки или код, который она зовёт (граф правила 3), читает F: строковый литерал
     кончается хвостом пути F. Правило для F вне населения графа (не код) — файлов данных, у
     которых вызывающего нет. Путь сегментами `"harness" / "config" / "x.yaml"` — три литерала,
     хвост последнего — голое имя: оно берёт F, только если такое имя в дереве (git) одно.
     Читателей больше `читатели_потолок:` (release-train.yaml) — F не раскрывается, судит
     полный прогон. F из `читатели_по_ключу:` (файл КЛЮЧ=значение, harness.conf) при
     `--диапазон` судят только читатели, чей текст называет изменённый ключ; правка одних
     комментариев — никто; ключ без читателя по имени или иная строка — все читатели F;
  Общий узел из `всегда_всё:` (release-train.yaml) судят только правила 1–3, как любой файл;
  граф через такой узел не раскрывается (он звено-посредник, а не вызов проверкой);
  и для проверок без файла (`bash -c '…'`): путь F упомянут в тексте команды;
  5. F — цель записи реестра проверки или сам реестр: `цели_реестров:` (release-train.yaml) —
     файл проверки → {реестр, раздел, поле}; значение поля (строка или список) у записи
     раздела — путь, который проверка судит по данным («мутации стоят» сверяет тексты мутаций
     с их файлами-целями). Путь с подстановкой `${…}` — не путь дерева.
  6. диапазон ДОБАВИЛ или переименовал F (git diff --diff-filter=AR), а файл проверки — в
     `новые_файлы_судят:` (release-train.yaml): новый файл без паспорта судит сверщик реестра.
     `новые_файлы_шаблоны:` (файл проверки → шаблоны) сужает её до новых файлов по шаблону.
     Правило входит и в `--прямые`; у `--файлы` статуса нет — правило молчит.
  7. F едет в пакет (compare-with-package.py) — берётся весь список `сходимость:`
     (copy-subject-checks.yaml), и тяжёлые его проверки, и в `--прямые`: тем же списком замок 6г
     судит выпуск, и красную иначе находил бы поезд. При `--поезд` молчит — список гонит сам замок.
  8. файл проверки называет F умолчанием двери подмены — `${ПЕРЕМЕННАЯ:-$DEMONS/имя.sh}` или
     `os.environ.get("ПЕРЕМЕННАЯ") or HERE / "имя.py"`: дверь
     заводят ради мутаций предмета, поэтому F — предмет пробы. Комментарий не считается; тёзок
     различает путь. Правило входит и в `--прямые`. Тяжёлую пробу (раздел `--всё`) оно берёт, если
     медиана её замеров не больше `выбор: тяжёлая_до_с` (release-train.yaml); дольше или без
     замера — называет в stderr строкой `не прогнано, тяжёлые…`: её гонит постоянный прогон master.
     Так же берётся тяжёлая проба, которая кладёт F в свой стенд поимённо: «кто зовёт» тяжёлых не берёт.
     Общие данные из `двери_общих_данных:` (release-train.yaml: проба → файл → записи) берут пробу, когда
     правлена запись, где названо хоть одно из слов; список пуст — никогда; без диапазона, вне записей — всегда.
     При `--поезд` правило молчит; `--поезд --тяжёлые-предметы` — только тяжёлые пробы правила,
     отдельная ступень прогона master. Файлы `читатели_по_ключу:` правило не судит — их судят читатели ключа.
  9. диапазон добавил в F импорт (import, source) файла дерева, а проба кладёт в свой стенд поимённо
     (cp, shutil.copy, ссылка) сам F или файл, который импортирует F: нового соседа в стенде нет.
     Правка F без нового импорта пробу не берёт. Правило входит и в `--прямые`; берёт пробы с медианой
     замеров не больше `выбор: стенд_до_с` (release-train.yaml). Дольше или без замера — строка
     `не прогнано, долгие…` в stderr: цена неизвестна, а новую пробу и так берёт правило 1. С `--всё`
     порога нет; при `--поезд` и без диапазона (`--файлы`, `--наборы`) правило молчит.
 10. проба на Python сама обходит каталог F по шаблону с расширением кода (`(HERE / "lib").glob("*.py")`)
     и судит найденное: F она по имени не называет. Обход, чьи файлы уходят в копию, — раскладка стенда.
     Входит и в `--прямые`; порог, строка `не прогнано, долгие…` и молчание при `--поезд` — как у правила 9.
 11. проба называет F — данные из `данные_по_имени:` (release-train.yaml; stand_copies.named_data). Входит в
     `--прямые` и `--поезд`, тяжёлые — по `тяжёлая_до_с:`. Реестр с читателями сверх потолка судит `входы_проб:`.
Исключение — gates.sh при `--диапазон`, если все его изменённые строки — комментарии и
объявления верхнего уровня (нулевой отступ, вне раздела флага, хвост — простая команда): его
судят объявленная проверка и `объявления_читают:` (release-train.yaml), одни комментарии —
никто. Иная строка или правка без строк (бит, имя) — правила выше.

Берутся проверки обычного прогона gates.sh. Тяжёлые — раздел `--всё` — идут только по
флагу `--всё` или названные во `входы_проб:`; тогда запускать `gates.sh --только "<имена>"
--всё` (порядок важен).

`--поезд` — выбор для ворот выпуска: без тяжёлых, кроме названных во `входы_проб:`; и без
проверок из `harness/config/gates-live.yaml: живое:` — они судят машину (журналы, процессы,
индекс), а не коммит, и в дереве среза краснели бы чужим голосом. Ещё без проверок из
`вне_поезда:` (release-train.yaml, у каждой причина): их красное в поезде — нагрузка, не дефект;
шарды уходят вместе с проверкой по базовому имени.

`--живое` — те же правила поезда, но остаются ТОЛЬКО проверки из `живое:` с полем `выпуск:`
(значение — причина): поезд гонит их отдельной выборкой в живом дереве проекта. Живое без поля
судит машину и смену (память, inbox, журналы), а не то, что едет копиям, — поезд его не гонит
вовсе, его судят pre-commit и gates.sh. Нет файла gates-live.yaml — список пуст.

Проверки из `вне_выбора:` (release-train.yaml) правило 2 «входы механизма» не выбирает ни в
каком режиме; прежний ключ `очередь_без_входов:` (имена проверок) в конфиге копии значит то же.

    select-checks.py --диапазон A..B [--диапазон C..D …] [--имена] [--поезд]
    select-checks.py --файлы f1 f2 … [--имена] [--поезд] [--живое] [--читатели-имена] [--прямые]
    select-checks.py --наборы --всё --имена < наборы.json
    select-checks.py --selftest

`--прямые` — только правила, где проверка названа самой правкой (DIRECT_RULES). Граф вызовов, читатели и
входы механизмов при нём не считаются, и строки `читатели:` нет: её правило здесь не судит.

`--наборы` — много независимых выборов по одному дереву: в stdin список списков файлов, в stdout
по строке на набор, та же, что у `--файлы <набор> --всё --имена`. Дерево разбирается один раз
(это почти всё время выбора), правила те же. Зовёт стоп-линия: набор — коммит диапазона.

Код 0 — выбор готов (пустой выбор — пустая строка); при отказе правила 4 в stderr строка
`читатели: F — N проверок, судит полный прогон` (stdout читают очередь, поезд и стоп-линия);
с `--читатели-имена` рядом вторая строка `читатели-имена: F — имя1|имя2|…` (имена как в воротах:
память очереди сбрасывает итоги только этих читателей); 2 — разбора проверок нет, ключ
`входы_проб:` или `живое:` не называет проверку, gates-live.yaml не читается или git не ответил: это провал, а не «ничего не задето».
"""
from __future__ import annotations

import argparse
import fnmatch
import functools
import importlib.util
import json
import os
import re
import shlex
import statistics
import subprocess
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import config  # noqa: E402
import demon_parts  # noqa: E402
import stand_copies  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
GATES = "scripts/gates.sh"
MECHANISMS = "harness/config/mechanisms.yaml"
# Так данные реестров называют корень пакета: предмет судится там, где его кладёт раскладка.
PACKAGE_ROOT = "${STARTER_DIR}/"
TRAIN = "harness/config/release-train.yaml"
LIVE = "harness/config/gates-live.yaml"
CONVERGE = "harness/config/copy-subject-checks.yaml"

INTERPRETERS = {"python3", "python", "bash", "sh"}
# Имя в кавычках без подстановки: `проверка "$NAME"` — динамическое имя, его в разборе нет.
DECLARATION = re.compile(r'^\s*проверка\s+"([^"$]+)"\s*(.*)$')
# Раздел gates.sh по флагу — от `if` в нулевой колонке до первого `fi` в нулевой. «--всё» —
# тяжёлые проверки; «--selftest» — проверки-подделки самотеста ворот («падающая»), настоящими
# они не являются и в выбор попасть не должны; остальные разделы флагов (--хакатон) — не обычный прогон.
SECTION_OPEN = re.compile(r'^if \[ "\$\{1:-\}" = "(--[\w-]+)" \]; then\s*$')
# Объявление верхнего уровня для узкого выбора: нулевой отступ (тела разделов gates.sh с отступом).
TOP_DECLARATION = re.compile(r'^проверка\s+"([^"$]+)"\s+(.*)$')
SHELL_OPERATORS = set("();<>|&")
FILE_LIKE = re.compile(r"[\w./-]+")


@dataclass(frozen=True)
class Check:
    name: str
    words: tuple
    text: str
    heavy: bool


def split_words(command: str) -> tuple:
    # Команда с незакрытой кавычкой не должна ронять разбор: слова тогда грубые,
    # но проверка остаётся в списке и ловится правилом упоминания в тексте.
    try:
        return tuple(shlex.split(command, comments=True))
    except ValueError:
        return tuple(command.split())


def read_command(first: str, lines: list, start: int) -> tuple:
    """Команда проверки с продолжениями через «\\». Возвращает (текст, следующая строка)."""
    command, i = first, start
    while command.endswith("\\") and i < len(lines):
        command = command[:-1] + " " + lines[i].strip()
        i += 1
    return command, i


def line_sections(lines: list) -> list:
    """Раздел флага каждой строки gates.sh; None — верхний уровень (строка `fi` — уже он)."""
    sections, section = [], None
    for line in lines:
        opened = SECTION_OPEN.match(line)
        if opened:
            section = opened.group(1)
        elif section and re.match(r"fi\b", line):
            section = None
        sections.append(section)
    return sections


def parse_checks(gates_text: str) -> list:
    """Проверки gates.sh в порядке объявления. Разбор, а не список: список разошёлся бы с файлом."""
    checks, i = [], 0
    lines = gates_text.splitlines()
    sections = line_sections(lines)
    while i < len(lines):
        line, section = lines[i], sections[i]
        i += 1
        found = DECLARATION.match(line)
        if found:
            command, i = read_command(found.group(2), lines, i)
            if section in (None, "--всё"):
                checks.append(Check(found.group(1), split_words(command), command, section == "--всё"))
    return checks


# Проверки-циклы раздела `--всё`: `for f in a.py b.py; do проверка "$(basename "$f" .py)" …; done`.
# Имя не в кавычках-литерале, parse_checks его не видит, но тяжёлой проверка от этого быть не
# перестаёт — решение «нужен ли --всё» обязано знать и такие имена.
HEAVY_LOOP = re.compile(r"^[ \t]*for (\w+) in ((?:[^;\n]|\\\n)+?);\s*do\s*\n(.*?)^[ \t]*done\b", re.S | re.M)


def heavy_names(gates_text: str, root: Path = ROOT) -> set:
    """Имена тяжёлых проверок: объявленные в разделе `--всё`, порождённые циклом по файлам
    с `basename` и шарды тех и других — выбор называет проверку шардами. Единственный источник
    «что тяжёлое» для очереди слияния. root — дерево, чьи шарды."""
    names = {c.name for c in parse_checks(gates_text) if c.heavy}
    section = re.search(r'^if \[ "\$\{1:-\}" = "--всё" \]; then\s*$(.*?)^fi\b', gates_text, re.S | re.M)
    for var, files, body in HEAVY_LOOP.findall(section.group(1) if section else ""):
        declared = re.search(rf'проверка\s+"\$\(basename "\${var}"(?: (\S+))?\)"', body)
        if declared:
            suffix = declared.group(1) or ""
            for word in files.replace("\\\n", " ").split():
                base = Path(word).name
                names.add(base[:-len(suffix)] if suffix and base.endswith(suffix) else base)
    return names | {shard for name in names for shard in shard_names(name, root)}


@functools.cache
def check_file(words: tuple) -> str | None:
    """Файл проверки — первый довод после интерпретатора; у `bash -c '…'` файла нет."""
    rest = list(words)
    while rest and "=" in rest[0] and not rest[0].startswith("-"):
        rest.pop(0)                      # префикс среды: NAME=значение
    if rest and rest[0] in INTERPRETERS:
        rest.pop(0)
    if not rest or rest[0].startswith("-") or not FILE_LIKE.fullmatch(rest[0]):
        return None
    return rest[0]


@functools.cache
def selftest_names(path: str) -> set:
    """Самотест проверки лежит рядом и зовётся test_<имя>: дефис в имени становится «_»."""
    stem = Path(path).stem.replace("-", "_")
    folder = str(Path(path).parent)
    return {f"{folder}/test_{stem}{ext}" for ext in (".py", ".sh")}


def load_yaml(path: Path):
    # Сишный разбор: реестр мутаций (14 тыс. строк) чистым Python читается 2 с на каждую подачу очереди.
    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    return yaml.load(path.read_text(encoding="utf-8"), Loader=loader) or {}


def mechanism_inputs(root: Path, only: set | None = None) -> dict:
    """Файл механизма → множество путей его входов. Шаблоны раскрывает тот же код, что у кэша ворот.
    only — только эти файлы механизмов: раскрытие шаблонов всего реестра идёт секунды."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import gates_cache  # noqa: PLC0415 — каталог скриптов добавлен строкой выше
    result = {}
    for mech in load_yaml(root / MECHANISMS).get("механизмы") or []:
        if not mech.get("файл") or (only is not None and mech["файл"] not in only):
            continue
        result[mech["файл"]] = gates_cache.expand_inputs(mech.get("входы"), str(root))
    return result


def probe_inputs(root: Path, spec: dict) -> dict:
    """Файл проверки → её входы_проб: имя — как есть (правка могла удалить файл), шаблон — по дереву."""
    import gates_cache  # noqa: PLC0415 — путь добавил mechanism_inputs
    return {own: {str(p) for p in paths or ()} | gates_cache.expand_inputs(paths, str(root))
            for own, paths in spec.items()}


@functools.lru_cache(maxsize=1)
def package_map():
    """Карта «проект ↔ пакет» — та же, что у сверки с пакетом (compare-with-package.py)."""
    spec = importlib.util.spec_from_file_location(
        "compare_with_package", Path(__file__).resolve().parent / "compare-with-package.py")
    compare = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(compare)
    return compare


def tree_path(target: str) -> str | None:
    """Предмет из данных реестра → путь в дереве проекта; None — живёт только в пакете.
    Одно место на выбор и на предпроверку очереди (merge-queue.py)."""
    if not target.startswith(PACKAGE_ROOT):
        return target
    return package_map().место_в_проекте(target.removeprefix(PACKAGE_ROOT))


def registry_targets(root: Path, spec: dict) -> dict:
    """Файл проверки → пути из полей записей её реестров и сами реестры.

    Нечитаемый реестр — отказ, а не пустота: пустой выбор молча пропустил бы проверку."""
    result = {}
    for own, sources in spec.items():
        found = set()
        for source in sources:
            path = root / source["реестр"]
            if not path.is_file():
                raise LookupError(f"цели_реестров в {TRAIN}: нет реестра {source['реестр']}")
            records = load_yaml(path).get(source["раздел"]) or []
            for record in records.values() if isinstance(records, dict) else records:
                value = (record or {}).get(source["поле"])
                found.update(tree_path(v) for v in (value if isinstance(value, list) else [value])
                             if isinstance(v, str))
            found.add(source["реестр"])
        result[own] = {os.path.normpath(p) for p in found - {None}}
    return result


def rule_file(check: Check, f: str, inputs: dict) -> bool:
    return f == check_file(check.words)


def rule_selftest(check: Check, f: str, inputs: dict) -> bool:
    own = check_file(check.words)
    return own is not None and f in selftest_names(own)


def rule_inputs(check: Check, f: str, inputs: dict) -> bool:
    own = check_file(check.words)
    # Перепись всего дерева (вход `scripts/**`) не различает ветки: её судит ночь, а не выбор.
    return own is not None and own not in inputs["outside"] and f in inputs["mechanism"].get(own, ())


def rule_probe_inputs(check: Check, f: str, inputs: dict) -> bool:
    own = check_file(check.words)
    return own is not None and f in inputs["probes"].get(own, ())


def rule_registry(check: Check, f: str, inputs: dict) -> bool:
    own = check_file(check.words)
    return own is not None and f in inputs["registry"].get(own, ())


def rule_added(check: Check, f: str, inputs: dict) -> bool:
    patterns = inputs["added_judges"].get(check_file(check.words), ())
    return f in inputs["added"] and any(fnmatch.fnmatchcase(f, p) for p in patterns)


def added_judges(train_data: dict) -> dict:
    """Файл проверки из `новые_файлы_судят:` → шаблоны новых файлов, которые она судит; без шаблонов — любой."""
    patterns = train_data.get("новые_файлы_шаблоны") or {}
    return {own: patterns.get(own, ["*"]) for own in train_data.get("новые_файлы_судят") or ()}


def rule_called(check: Check, f: str, inputs: dict) -> bool:
    own = check_file(check.words)
    return own is not None and f in inputs["calls"].get(own, ())


def rule_mention(check: Check, f: str, inputs: dict) -> bool:
    return check_file(check.words) is None and f in check.text


def rule_reads(check: Check, f: str, inputs: dict) -> bool:
    return check.name in inputs["read_by"].get(f, ())


def rule_converge(check: Check, f: str, inputs: dict) -> bool:
    return check.name in inputs["converge"] and f in inputs["package_files"]


def rule_door(check: Check, f: str, inputs: dict) -> bool:
    return f in inputs["doors"].get(check_file(check.words), ())


def rule_stand(check: Check, f: str, inputs: dict) -> bool:
    return f in inputs["stands"].get(check.name, ())


def rule_scan(check: Check, f: str, inputs: dict) -> bool:
    return f in inputs["scans"].get(check.name, ())


def rule_named(check: Check, f: str, inputs: dict) -> bool:
    return f in inputs["named"].get(check.name, ())


DECLARED_LABEL, READS_LABEL = "объявление ворот", "читает объявления"
CONVERGE_RULE = ("сходимость", rule_converge)


def rule_declared(check: Check, f: str, inputs: dict) -> bool:
    return inputs["declared"].get(check.name) == DECLARED_LABEL


def rule_reads_declarations(check: Check, f: str, inputs: dict) -> bool:
    return inputs["declared"].get(check.name) == READS_LABEL


# Правка gates.sh одними строками объявления судится только этими правилами: остальные видели бы
# в файле узел «кто зовёт» с десятками «звавших», у которых "scripts/gates.sh" — строка стенда.
DECLARATION_RULES = (
    (DECLARED_LABEL, rule_declared),
    (READS_LABEL, rule_reads_declarations),
    CONVERGE_RULE,
)

RULES = (
    ("файл проверки", rule_file),
    ("самотест", rule_selftest),
    ("входы механизма", rule_inputs),
    ("входы проб", rule_probe_inputs),
    ("цели реестра", rule_registry),
    ("новый файл", rule_added),
    ("упомянут в команде", rule_mention),
    ("кто зовёт", rule_called),
    ("читает файл", rule_reads),
    ("предмет двери", rule_door),
    ("кладёт в стенд", rule_stand),
    ("судит обходом", rule_scan),
    ("называет данные", rule_named),
    CONVERGE_RULE,
)


# Правила, где проверка названа самой правкой: файл пробы, её самотест, входы проб, новый файл
# (сверщики реестров судят его дёшево), предмет двери подмены, новый импорт файла стенда, обход каталога. «Кто зовёт» и входы механизма сюда не входят — они дают
# основную массу выбора.
DIRECT_RULES = tuple(r for r in RULES if r[0] in ("файл проверки", "самотест", "предмет двери", "кладёт в стенд",
                                                   "судит обходом", "называет данные", "входы проб", "новый файл")) + (CONVERGE_RULE,)

# Правила без графа вызовов, переписи читателей и дверей — одна секунда на всё дерево. Ими предпроверка
# очереди (merge-queue.py) решает, какие из `предпроверка_по_входам:` звать: сверка реестра, чей вход
# ветка задела, краснела только в воротах очереди через 7–25 минут (25.12).
CHEAP_RULES = tuple(r for r in RULES if r[0] in ("файл проверки", "самотест", "входы механизма", "входы проб",
                                                  "новый файл"))


def picked_cheaply(root: Path, names: list, files: list, added: set) -> list:
    """Имена из names (в порядке gates.sh дерева root), задетые files дешёвыми правилами; added — файлы,
    которые ветка добавила. Данные выбора — из root, как у обычного выбора очереди."""
    checks = [c for c in parse_checks((root / GATES).read_text(encoding="utf-8")) if c.name in names]
    train_data = load_yaml(root / TRAIN)
    probe_spec = {**(train_data.get("входы_проб") or {}), **(train_data.get("входы_проб_очереди") or {})}
    inputs = {"mechanism": mechanism_inputs(root, {check_file(c.words) for c in checks}),
              "probes": probe_inputs(root, probe_spec),
              "outside": set(train_data.get("вне_выбора") or ()), "added": set(added),
              "added_judges": added_judges(train_data)}
    return [c.name for c in checks if any(rule(c, f, inputs) for _, rule in CHEAP_RULES for f in files)]


def first_reason(check: Check, files: list, inputs: dict, direct: bool = False):
    if direct:
        # Прямое правило ищется по ВСЕМ файлам: файл с непрямой связью не заслоняет прямую.
        for label, rule in DIRECT_RULES:
            for f in files:
                if rule(check, f, inputs):
                    return label, f
        return None
    for f in files:
        narrow = f == GATES and inputs["gates_narrow"]
        for label, rule in (DECLARATION_RULES if narrow else RULES):
            if rule(check, f, inputs):
                return label, f
    return None


def select(checks: list, files: list, always_all: list, inputs: dict, heavy: bool, direct: bool = False) -> list:
    """Строки (проверка, правило, файл) в порядке gates.sh."""
    regular = [c for c in checks if heavy or not c.heavy or c.name in inputs["converge"]]
    regular += [c for c in checks if c.name in inputs["heavy_doors"] or c.name in inputs["stands"]
                or c.name in inputs["scans"] or c.name in inputs["named"]]
    # Пробу, названную в данных судьёй узла, выбрал человек, а не догадка правил: тяжесть её не
    # снимает, иначе правку двери согласия в поезде не судил бы никто.
    pool = [c for c in checks if c in regular or check_file(c.words) in inputs["probes"]]
    rows = []
    for check in pool:
        reason = first_reason(check, files, inputs, direct)
        if reason:
            rows.append((check, *reason))
    return rows


def changed_files(root: Path, spans: list) -> list:
    """Файлы всех диапазонов: объединение, порядок первого появления."""
    found = {}
    for span in spans:
        out = subprocess.run(["git", "-c", "core.quotepath=false", "-C", str(root), "diff", "--name-only", "-z", span],
                             capture_output=True, text=True, check=True).stdout
        found.update(dict.fromkeys(p for p in out.split("\0") if p))
    return list(found)


def added_files(root: Path, spans: list | None) -> set:
    """Файлы, которые диапазоны добавили или переименовали (статус A, R); без диапазона — пусто."""
    found = set()
    for span in spans or ():
        out = subprocess.run(["git", "-c", "core.quotepath=false", "-C", str(root), "diff", "--name-only", "-z",
                              "--diff-filter=AR", span], capture_output=True, text=True, check=True).stdout
        found.update(p for p in out.split("\0") if p)
    return found


def changed_lines(root: Path, spans: list, f: str) -> list:
    """Текст изменённых строк (добавленных и удалённых) файла F во всех диапазонах."""
    lines = []
    for span in spans:
        diff = subprocess.run(["git", "-c", "core.quotepath=false", "-C", str(root), "diff", "-U0", "--no-color",
                               span, "--", f], capture_output=True, text=True, check=True).stdout
        lines += [line[1:] for line in diff.partition("\n@@")[2].splitlines() if line[:1] in ("+", "-")]
    return lines


# Для git diff -G: строка, которая подключает другой файл.
IMPORT_LINE = r"^[[:space:]]*(from|import|source|\.)[[:space:]]"


def files_with_new_import(root: Path, spans: list) -> list:
    """Файлы кода, в которые диапазоны добавили импорт файла дерева; переставленная строка — не новый."""
    found, names = {}, None
    for span in spans:
        diff = ["git", "-c", "core.quotepath=false", "-C", str(root), "diff", "--no-color"]
        listed = subprocess.run([*diff, "--name-only", "-z", "--diff-filter=M", "-G", IMPORT_LINE, span,
                                 "--", "*.py", "*.sh"], capture_output=True, text=True, check=True).stdout
        for f in filter(None, listed.split("\0")):
            whole = subprocess.run([*diff, "-U1000000", span, "--", f], capture_output=True, text=True, errors="replace",
                                   check=True).stdout.partition("\n@@")[2].splitlines()[1:]
            before, after = (stand_copies.imported_names(
                who_module().без_слов("\n".join(line[1:] for line in whole if line[:1] in (" ", side)), Path(f).suffix),
                Path(f).suffix) for side in "-+")
            names = names or tree_names(root)
            if any(Path(name).name in names for name in after - before):
                found[f] = True
    return list(found)


def is_blank_or_comment(line: str) -> bool:
    return not line.strip() or line.lstrip().startswith("#")


def plain_declaration(line: str, in_sections: set) -> str | None:
    """Имя проверки, если строка — одно объявление верхнего уровня: нулевой отступ, вне раздела
    флага, хвост — простая команда: shlex разбирает её целиком (одинокий `\\` переноса он
    отвергает сам) и операторов оболочки в ней нет."""
    found = TOP_DECLARATION.match(line)
    if not found or line in in_sections:
        return None
    lexer = shlex.shlex(found.group(2), posix=True, punctuation_chars=True)
    lexer.commenters = ""
    try:
        tokens = list(lexer)
    except ValueError:
        return None
    return None if any(t and set(t) <= SHELL_OPERATORS for t in tokens) else found.group(1)


def gates_declarations(root: Path, spans: list, gates_text: str) -> list | None:
    """Имена из изменённых строк gates.sh, если правка — одни объявления верхнего уровня и
    комментарии. None — судит прежнее правило: иная строка или правка без строк (бит, имя файла)."""
    changed = changed_lines(root, spans, GATES)
    if not changed:
        return None
    lines = gates_text.splitlines()
    in_sections = {line for line, section in zip(lines, line_sections(lines)) if section}
    names = [plain_declaration(line, in_sections) for line in changed if not is_blank_or_comment(line)]
    return None if None in names else names


def declaration_marks(names: list, checks: list, list_readers: list) -> dict:
    """Имя проверки → метка правила. Одни комментарии (имён нет) — никто. Удалённое объявление
    имени в нынешнем gates.sh не имеет — остаются читатели. Объявленный читатель — «объявление ворот»."""
    marks = {reader: READS_LABEL for reader in list_readers} if names else {}
    marks.update({c.name: DECLARED_LABEL for c in checks if c.name in names})
    return marks


# Без ключа в данных — глубина 2: звено «файл → вызванный» и ещё одно за ним.
DEFAULT_CALL_DEPTH = 2


@functools.cache
def who_module():
    spec = importlib.util.spec_from_file_location("check_who_calls", Path(__file__).resolve().parent / "check-who-calls.py")
    who = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(who)
    return who


def code_texts(root: Path) -> dict:
    """Файл кода харнеса → текст без комментариев."""
    who = who_module()
    return {str(p.relative_to(root)): who.без_слов(p.read_text(encoding="utf-8", errors="replace"), p.suffix)
            for p in who.файлы_населения(root)}


def call_graph(root: Path, starts: set, depth: int, hubs: set = frozenset(), texts: dict | None = None) -> dict:
    """Файл проверки → файлы, которые он зовёт, глубина ≤ depth, обход в ширину.

    Звено «A зовёт B» — то же, что считает check-who-calls.py: в тексте A без комментариев
    есть форма вызова имени B. Множество посещённых режет цикл (B зовёт A обратно).
    """
    who = who_module()
    texts = texts or code_texts(root)
    lines_by_word = {rel: stand_copies.index_lines(text) for rel, text in texts.items()}
    by_word = {}
    for rel in texts:
        by_word.setdefault(Path(rel).name.split(".")[0], []).append(rel)
    edges = {}

    def calls(rel: str, callee: str) -> bool:
        lines = lines_by_word[rel].get(Path(callee).name.split(".")[0])
        if not lines:
            return False
        name = Path(callee).name
        forms = [(label, rf"""["'][^"'\n]*/{re.escape(name)}["']""" if label == "строкой-путём" else pattern)
                 for label, pattern in who.формы_вызова(name)]
        return any(re.search(pattern, "\n".join(lines), re.M) for _, pattern in forms)

    def callees(rel: str) -> list:
        if rel not in edges:
            named = (g for word in lines_by_word[rel] for g in by_word.get(word, ()))
            edges[rel] = sorted(g for g in set(named) if g != rel and calls(rel, g))
        return edges[rel]

    graph = {}
    for start in starts & set(texts):
        seen, level = {start}, [start]
        for _ in range(depth):
            level = [g for rel in level if rel == start or rel not in hubs
                     for g in callees(rel) if g not in seen]
            seen.update(level)
        graph[start] = seen - {start}
    return graph


# Без ключа в данных — восемь читателей: больше — файл общий, его судит полный прогон.
DEFAULT_READERS_CEILING = 8
literal_tails, STRING_LITERAL = stand_copies.literal_tails, stand_copies.STRING_LITERAL

def probe_texts(root: Path, owns: set, texts: dict | None) -> dict:
    """texts и тексты проб owns, которых среди кода харнеса нет."""
    texts = texts or code_texts(root)
    return texts | {own: who_module().без_слов((root / own).read_text(encoding="utf-8", errors="replace"), Path(own).suffix)
                    for own in owns - set(texts) if (root / own).is_file()}


def door_subjects(root: Path, owns: set, files: list, texts: dict | None = None) -> dict:
    """Файл проверки → изменённые файлы, названные умолчанием его двери подмены."""
    return stand_copies.door_subjects(probe_texts(root, owns, texts), owns, files, tree_paths(root))


def named_data(root: Path, checks: list, files: list, texts: dict, keys_of: dict, spec: dict) -> tuple[dict, dict]:
    """(реестры, образцы): имя проверки → файлы данных из files, которые называет её проба или самотест."""
    owns = {c.name: [own, *sorted(selftest_names(own))] for c in checks if (own := check_file(c.words))}
    return stand_copies.named_data(probe_texts(root, {p for own in owns.values() for p in own}, texts), owns, files, keys_of, spec)


SHARED_DOORS = "двери_общих_данных"


def whole_diffs(root: Path, spans: list, f: str) -> list:
    """Дифф F каждого диапазона с полным текстом файла вокруг правок."""
    return [subprocess.run(["git", "-c", "core.quotepath=false", "-C", str(root), "diff", "-U1000000", "--no-color", span, "--", f],
                           capture_output=True, text=True, errors="replace", check=True).stdout for span in spans]


def subjects_of(root: Path, checks: list, files: list, texts: dict | None, parse) -> dict:
    """Имя проверки → файлы из files, которые назвал разбор её пробы parse (stand_copies.py)."""
    owns = {check_file(c.words) for c in checks} - {None}

    def source(path: str) -> str:
        return (root / path).read_text(encoding="utf-8", errors="replace")

    subjects = parse(probe_texts(root, owns, texts), owns, files, tree_paths(root), source)
    return {c.name: subjects[check_file(c.words)] for c in checks if check_file(c.words) in subjects}


def stands_of(root: Path, checks: list, files: list, texts: dict | None = None) -> dict:
    """Имя проверки → файлы из files, которые её проба кладёт в стенд."""
    return subjects_of(root, checks, files, texts, stand_copies.stand_subjects)


def placed_by_heavy(root: Path, checks: list, files: list, texts: dict) -> dict:
    """Тяжёлая проверка → файлы из files, которые её проба сама кладёт в стенд поимённо."""
    parse = functools.partial(stand_copies.stand_subjects, imports_too=False)
    return subjects_of(root, [c for c in checks if c.heavy], files, texts, parse)


def tree_paths(root: Path) -> list:
    """Пути дерева git; не репозиторий — пусто."""
    done = subprocess.run(["git", "-c", "core.quotepath=false", "-C", str(root), "ls-files", "-z"],
                          capture_output=True, text=True)
    return [p for p in done.stdout.split("\0") if p] if done.returncode == 0 else []


def tree_names(root: Path) -> Counter:
    """Имя файла → сколько файлов с таким именем в дереве git."""
    return Counter(Path(p).name for p in tree_paths(root))


def words(text: str) -> set:
    return set(re.findall(r"\w+", text))


def readers(root: Path, checks: list, graph: dict, hubs: set, skip: set, marks=literal_tails) -> dict:
    """Метка (хвост литерала или слово) → имена проверок, чей файл или прямо вызываемый им код
    её содержит вне комментариев."""
    who = who_module()
    tails_of = {}
    found = {}
    for check in checks:
        own = check_file(check.words)
        if own is None or check.name in skip:
            continue
        scanned = [rel for rel in (own, *sorted(graph.get(own, ()))) if rel not in hubs]
        for rel in scanned:
            path = root / rel
            if rel not in tails_of:
                tails_of[rel] = (marks(who.без_слов(path.read_text(encoding="utf-8", errors="replace"), path.suffix))
                                 if path.is_file() else set())
            for tail in tails_of[rel]:
                found.setdefault(tail, set()).add(check.name)
    return found


def tail_fits(tail: str, f: str, names: Counter) -> bool:
    """Хвост литерала — хвост пути F; голое имя — если такое имя в дереве одно или F лежит в
    корне: путь к корню собирают сегментами (БУМАГИ / "dev-map.yaml"), а тёзка в подкаталоге
    (шаблон) не отнимает у корневого файла его читателей."""
    if f != tail and not f.endswith("/" + tail):
        return False
    return "/" in tail or f == tail or names.get(tail, 0) <= 1


# Строка файла ключей: КЛЮЧ=значение — формат, который читают и bash source, и мини-парсер.
KEY_LINE = re.compile(r"(?:export\s+)?([A-Za-z_]\w*)=")


def changed_keys(root: Path, spans: list, f: str) -> set | None:
    """Ключи, чьи строки диапазоны правят в F; комментарии и пустые строки — не правка ключа.
    None — правлена строка не вида КЛЮЧ=значение или правка без строк (бит, имя файла): по
    ключам F не судится — пустое множество не выбрало бы ни одного читателя."""
    lines = changed_lines(root, spans, f)
    if not lines:
        return None
    keys = set()
    for line in lines:
        text = line.strip()
        if is_blank_or_comment(text):
            continue
        found = KEY_LINE.match(text)
        if not found:
            return None
        keys.add(found.group(1))
    return keys


def reads_of(root: Path, checks: list, files: list, graph: dict, always_all: set, skip: set, ceiling: int,
             keys_of: dict, name_readers: bool = False) -> dict:
    """Файл F → имена проверок, которые его читают; F с читателями сверх потолка не раскрывается.
    keys_of: F → изменённые ключи (changed_keys) — читатели сужаются до читателей ключа."""
    population = {str(p.relative_to(root)) for p in who_module().файлы_населения(root)}
    judged = [f for f in files if f not in population and f not in always_all]
    if not judged:
        return {}
    by_tail = readers(root, checks, graph, always_all, skip)
    by_word = readers(root, checks, graph, always_all, skip, words) if keys_of else {}
    names = tree_names(root)
    result = {}
    for f in judged:
        found = set().union(*(who for tail, who in by_tail.items() if tail_fits(tail, f, names)))
        found = stand_copies.narrowed(found, keys_of.get(f), by_word)
        if len(found) > ceiling:
            print(f"читатели: {f} — {len(found)} проверок, судит полный прогон", file=sys.stderr)
            if name_readers:
                named = sorted(n for c in found for n in shard_names(c, root))
                print(f"читатели-имена: {f} — {'|'.join(named)}", file=sys.stderr)
        elif found:
            result[f] = found
    return result


def live_names(root: Path, known: set) -> set:
    """Имена из `живое:` gates-live.yaml; нет файла — пусто. Имя вне gates.sh — LookupError:
    переименованная проверка молча выпала бы и из вычитания, и из живой выборки."""
    path = root / LIVE
    if not path.is_file():
        return set()
    try:
        data = load_yaml(path)
    except yaml.YAMLError as err:
        raise LookupError(f"{LIVE} не разобран: {err}")
    items = data.get("живое") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise LookupError(f"{LIVE}: ключ «живое» — не список")
    names = {i.get("проверка") for i in items if isinstance(i, dict)}
    absent = sorted(n for n in names if n not in known)
    if absent:
        raise LookupError(f"живое в {LIVE}: нет проверки {', '.join(map(str, absent))} в {GATES}")
    return names


def live_release_names(root: Path) -> set:
    """Живые с дверью `выпуск:` — их вердикт касается и того, что едет копиям. Дверь без
    причины — LookupError: пустое поле молча вернуло бы проверку в поезд или выбросило из него."""
    path = root / LIVE
    items = ((load_yaml(path) or {}).get("живое") or []) if path.is_file() else []
    doors = {i.get("проверка"): i.get("выпуск") for i in items if isinstance(i, dict) and "выпуск" in i}
    empty = sorted(str(n) for n, why in doors.items() if not isinstance(why, str) or not why.strip())
    if empty:
        raise LookupError(f"выпуск в {LIVE}: нет причины у {', '.join(empty)}")
    return set(doors)


def convergence_names(root: Path) -> set:
    """Имена списка «сходимость»; нет файла или раздела (стенд, старая раскладка) — пусто."""
    path = root / CONVERGE
    listed = load_yaml(path).get("сходимость") if path.is_file() else None
    return {entry["имя"] for entry in listed or ()}


def package_files(files: list) -> set:
    """Файлы, что едут в пакет: судит та же карта соответствий, что и сверка с пакетом."""
    return {f for f in files if package_map().место_в_пакете(f)}


def off_train_names(train_data: dict, known: set) -> set:
    """Имена из `вне_поезда:` — поезд их не гонит, очередь и полный прогон гонят. Имя вне
    gates.sh или пустая причина — LookupError: опечатка молча вернула бы шум в поезд."""
    items = train_data.get("вне_поезда") or []
    doors = {i.get("проверка"): i.get("почему") for i in items}
    absent = sorted(str(n) for n in doors if n not in known)
    if absent:
        raise LookupError(f"вне_поезда в {TRAIN}: нет проверки {', '.join(absent)} в {GATES}")
    mute = sorted(str(n) for n, why in doors.items() if not isinstance(why, str) or not why.strip())
    if mute:
        raise LookupError(f"вне_поезда в {TRAIN}: нет причины у {', '.join(mute)}")
    return set(doors)


# Медиана — по последним ходам: прежняя скорость пробы о нынешней не говорит.
MEDIAN_OF_LAST = 15
JOURNAL_NAME = re.compile(r'"name": "([^"]*)"')


def median_seconds(root: Path, names: list) -> dict:
    """Проверка → медиана секунд из журналов ворот; скорость runner, где идёт очередь, старше местной.
    Имени без замера (или без замера одного из шардов) в ответе нет."""
    import gates_cache  # noqa: PLC0415 — путь добавил mechanism_inputs
    logs = config.конфиг().get("LOG_DIR")
    measured = {}
    shards = {name: shard_names(name, root) for name in names}
    wanted = {shard for own in shards.values() for shard in own}

    def ours(line: str) -> bool:            # в журнале сотни тысяч строк: разбираются только строки своих имён
        named = JOURNAL_NAME.search(line)
        return named is None or "\\" in named.group(1) or named.group(1) in wanted

    for journal in (Path(logs, "gates-timing.jsonl"), Path(logs, "runner/gates-timing.jsonl")) if logs else ():
        if journal.is_file():
            with journal.open(encoding="utf-8", errors="replace") as lines:
                measured.update({n: statistics.median(v[-MEDIAN_OF_LAST:])
                                 for n, v in gates_cache.pool_seconds(filter(ours, lines)).items()})
    return {name: sum(measured[s] for s in own) for name, own in shards.items() if all(s in measured for s in own)}


def unrun_line(head: str, names: list, seconds: dict, root: Path) -> str:
    """Строка о пробах, которых выбор не взял по цене. Обещание прогона master — только там, где он включён."""
    master = os.environ.get("MASTER_GATES") or config.из_файла(config.путь_harness_conf()).get("MASTER_GATES")
    promise = ", уйдут в прогон master" if master == "1" and head == UNRUN_HEAVY else ""
    shown = [n + ("" if name in seconds else " (без замера)") for name in names for n in shard_names(name, root)]
    return f"{head}{promise}: {'|'.join(shown)}"


def with_entries(files: list) -> list:
    """Правка части демона задевает всё, что задевает правка его точки входа: пробы называют её."""
    return files + [entry for entry in demon_parts.entries_of(files) if entry not in files]


@dataclass
class Gathered:
    """Прочитанное дерево: всё, что правилам нужно знать о файлах files."""
    checks: list
    train_data: dict
    inputs: dict
    doored: list      # тяжёлые пробы, чья дверь называет один из файлов
    stood: list       # пробы, которые кладут в стенд файл с новым импортом или обходят каталог файла, при любой цене
    seconds: dict     # медианы тех и других; пусто, когда берутся и без замера


def gather(root: Path, files: list, heavy: bool, train: bool = False, spans: list | None = None,
           name_readers: bool = False, heavy_subjects: bool = False, direct: bool = False) -> Gathered:
    gates_text = (root / GATES).read_text(encoding="utf-8")
    checks = parse_checks(gates_text)
    if not checks:
        raise LookupError(f"в {GATES} не разобрано ни одной проверки")
    train_data = load_yaml(root / TRAIN)
    always_all = train_data.get("всегда_всё") or []
    legacy = set(train_data.get("очередь_без_входов") or ())  # прежний ключ в конфигах копий
    # `входы_проб_очереди:` — те же входы, но поезд их не видит: его выбор ими не растёт.
    probe_spec = {**(train_data.get("входы_проб") or {}), **({} if train else train_data.get("входы_проб_очереди") or {})}
    # Прямые правила не читают ни входов механизмов, ни графа вызовов, ни читателей: это больше половины цены выбора.
    inputs = {"mechanism": mechanism_inputs(root, set() if direct else None), "probes": probe_inputs(root, probe_spec),
              "outside": set(train_data.get("вне_выбора") or ()) | {
                  check_file(c.words) for c in checks if c.name in legacy and check_file(c.words)}}
    list_readers = list(train_data.get("объявления_читают") or [])
    absent = sorted(set(list_readers) - {c.name for c in checks})
    if absent:
        raise LookupError(f"объявления_читают в {TRAIN}: нет проверки {', '.join(absent)} в {GATES}")
    declared = gates_declarations(root, spans, gates_text) if spans and GATES in files else None
    inputs["gates_narrow"] = declared is not None
    inputs["declared"] = declaration_marks(declared or [], checks, list_readers)
    # Ключ без проверки с таким файлом (проба переименована или удалена) молча не выбирал бы ничего.
    # И при правке одних объявлений: другого судьи у сироты в очереди нет.
    stale = sorted(set(inputs["probes"]) - {check_file(c.words) for c in checks})
    if stale:
        raise LookupError(f"входы_проб в {TRAIN}: нет проверки с файлом {', '.join(stale)}")
    files_of_checks = {check_file(c.words) for c in checks}
    unknown = sorted(inputs["outside"] - files_of_checks)
    if unknown:
        raise LookupError(f"вне_выбора в {TRAIN}: нет проверки с файлом {', '.join(unknown)}")
    registries = train_data.get("цели_реестров") or {}
    orphan = sorted(set(registries) - files_of_checks)
    if orphan:
        raise LookupError(f"цели_реестров в {TRAIN}: нет проверки с файлом {', '.join(orphan)}")
    inputs["registry"] = registry_targets(root, registries)
    inputs["added_judges"] = added_judges(train_data)
    lost = sorted(set(inputs["added_judges"]) - files_of_checks)
    if lost:
        raise LookupError(f"новые_файлы_судят в {TRAIN}: нет проверки с файлом {', '.join(lost)}")
    inputs["added"] = added_files(root, spans)
    inputs["converge"] = set() if train else convergence_names(root)
    unlisted = sorted(inputs["converge"] - {c.name for c in checks})
    if unlisted:
        raise LookupError(f"сходимость в {CONVERGE}: нет проверки {', '.join(unlisted)} в {GATES}")
    inputs["package_files"] = package_files(files) if inputs["converge"] else set()
    depth = train_data.get("выбор_глубина_вызовов", DEFAULT_CALL_DEPTH)
    texts = code_texts(root)
    inputs["calls"] = {} if direct else call_graph(root, files_of_checks - {None}, depth, set(always_all), texts)
    skip = {c.name for c in checks if check_file(c.words) in inputs["outside"]}
    ceiling = train_data.get("читатели_потолок", DEFAULT_READERS_CEILING)
    # Ключи видны только в диффе: у `--файлы` диапазона нет, файл ключей судят все его читатели.
    key_files = set(train_data.get("читатели_по_ключу") or ())
    by_key = set(train_data.get("читатели_по_ключу") or ()) if spans else set()
    keys_of = {f: changed_keys(root, spans, f) for f in files if f in by_key}
    inputs["read_by"] = {} if direct else reads_of(root, checks, files, inputs["calls"], set(always_all), skip,
                                                   ceiling, keys_of, name_readers)
    # gates.sh, правленый одними объявлениями, пробы ворот не касается (правила объявлений).
    subjects = [f for f in files if f not in key_files and not (f == GATES and inputs["gates_narrow"])]
    inputs["doors"] = ({} if train and not heavy_subjects
                       else door_subjects(root, files_of_checks - {None}, subjects, texts))
    shared = train_data.get(SHARED_DOORS) or {}
    gone = sorted(set(shared) - files_of_checks)
    if gone:
        raise LookupError(f"{SHARED_DOORS} в {TRAIN}: нет проверки с файлом {', '.join(gone)}")
    stand_copies.drop_shared_doors(inputs["doors"], shared, lambda f: whole_diffs(root, spans or [], f))
    code = [f for f in subjects if f in texts and f not in always_all]
    placed = placed_by_heavy(root, checks, code, texts) if code and (heavy_subjects or not train) else {}
    doored = [c.name for c in checks if c.heavy and (check_file(c.words) in inputs["doors"] or c.name in placed)]
    importing = files_with_new_import(root, spans) if spans and not train else []
    stands = stands_of(root, checks, importing, texts) if importing else {}
    scanning = [c for c in checks if check_file(c.words) not in inputs["outside"]]
    scans = subjects_of(root, scanning, code, texts, stand_copies.scan_subjects) if code and not train else {}
    named, samples = named_data(root, scanning, files, texts, keys_of, data_spec := train_data.get("данные_по_имени") or {})
    heavy_named = [c.name for c in checks if c.heavy and not heavy and c.name in named]
    price = median_seconds(root, heavy_named) if heavy_named else {}
    dear = [n for n in heavy_named if price.get(n, float("inf")) > data_spec.get("тяжёлая_до_с", 0)]
    # С --всё проба двери и стенда берётся при любой медиане: журналы замеров читать незачем.
    seconds = median_seconds(root, [*doored, *stands, *scans]) if (doored or stands or scans) and not train and not heavy else {}
    limits = train_data.get("выбор") or {}
    limit = limits.get("тяжёлая_до_с", 0)
    inputs["heavy_doors"] = {n for n in doored if (heavy_subjects if train else seconds.get(n, limit + 1) <= limit)}
    inputs["named"] = {n: (set() if n in dear else named.get(n, set())) | samples.get(n, set()) for n in {**named, **samples}}
    doored, seconds = list(dict.fromkeys([*doored, *dear])), {**price, **seconds}
    # Положенный файл — такой же предмет, как файл двери, но только в пределах порога: пробу из `входы_проб:`
    # выбор держит при любой цене, и иначе она шла бы от каждого файла своего стенда.
    for check in checks:
        if check.name in placed and (heavy or check.name in inputs["heavy_doors"]):
            inputs["doors"].setdefault(check_file(check.words), set()).update(placed[check.name])
    inputs["stands"], inputs["scans"] = (
        {n: put for n, put in found.items()
         if heavy or (n in seconds and seconds[n] <= limits.get("стенд_до_с", 0))} for found in (stands, scans))
    return Gathered(checks, train_data, inputs, doored, list({**stands, **scans}), seconds)


def run_sets(root: Path, sets: list) -> list:
    """Имена проверок каждого набора файлов — те же, что дал бы run(набор, heavy=True).

    Дерево читается один раз на объединение наборов: каждое правило судит один файл, и сведения
    о чужом файле его ответа не меняют. Файл, повторённый в наборах, судится один раз."""
    sets = [with_entries(files) if files else [] for files in sets]
    union = list(dict.fromkeys(f for files in sets for f in files))
    if not union:
        return [[] for _ in sets]
    tree = gather(root, union, heavy=True)
    hit = {f: {i for i, check in enumerate(tree.checks) if first_reason(check, [f], tree.inputs)} for f in union}
    shown = [shard_names(check.name, root) for check in tree.checks]
    return [[name for i in sorted(set().union(*(hit[f] for f in files))) for name in shown[i]] for files in sets]


def run(root: Path, files: list, heavy: bool, train: bool = False,
        live: bool = False, spans: list | None = None, name_readers: bool = False,
        direct: bool = False, heavy_subjects: bool = False) -> list:
    train = train or live
    files = with_entries(files)
    tree = gather(root, files, heavy, train, spans, name_readers, heavy_subjects, direct)
    checks, train_data, inputs = tree.checks, tree.train_data, tree.inputs
    rows = select(checks, files, train_data.get("всегда_всё") or [], inputs, heavy and not train, direct)
    if not train:
        picked = {c.name for c, _, _ in rows}
        for head, names in ((UNRUN_HEAVY, tree.doored), (UNRUN_LONG, [n for n in tree.stood if n not in tree.doored])):
            unrun = [n for n in names if n not in picked]
            if unrun:
                print(unrun_line(head, unrun, tree.seconds, root), file=sys.stderr)
        return rows
    if heavy_subjects:
        rows = [r for r in rows if r[0].name in inputs["heavy_doors"]]
    quiet = off_train_names(train_data, {c.name for c in checks})
    rows = [r for r in rows if r[0].name not in quiet]
    living = live_names(root, {c.name for c in checks})
    if live:
        living &= live_release_names(root)
        return [r for r in rows if r[0].name in living]
    return [r for r in rows if r[0].name not in living]


# Начала строк stderr о непрогнанных пробах задетого предмета и стенда; очередь переносит их в свой итог.
UNRUN_HEAVY = "не прогнано, тяжёлые"
UNRUN_LONG = "не прогнано, долгие"
SHARDS = "harness/config/check-shards.yaml"


@functools.lru_cache(maxsize=1)
def shard_data(path: Path) -> dict:
    """Разобранный список шардов: его спрашивают на каждую проверку выбора."""
    return load_yaml(path) if path.is_file() else {}


def shard_names(name: str, root: Path) -> list:
    """Имена, под которыми проверка идёт в воротах: шарды «{проверка} {i}/{n}» при числе > 1
    в check-shards.yaml (путь стенда — HARNESS_CHECK_SHARDS), иначе прежнее имя.
    Раскрывается на выводе: внутри разбора имя проверки остаётся базовым (по нему ключи входов)."""
    data = shard_data(Path(os.environ.get("HARNESS_CHECK_SHARDS") or root / SHARDS))
    count = next((int(s.get("число") or 1) for s in data.get("шарды") or [] if s.get("проверка") == name), 1)
    if count <= 1:
        return [name]
    return [data["имя"].format(проверка=name, i=i, n=count) for i in range(1, count + 1)]


def render(rows: list, names_only: bool, root: Path = ROOT) -> str:
    shards = [(n, label, f) for c, label, f in rows for n in shard_names(c.name, root)]
    if names_only:
        return "|".join(n for n, _, _ in shards)
    return "\n".join(f"{n} ← {label} ← {f}" for n, label, f in shards)


def cli(argv: list) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--диапазон", dest="spans", action="append")
    parser.add_argument("--файлы", dest="files", nargs="+")
    parser.add_argument("--имена", dest="names", action="store_true")
    parser.add_argument("--всё", dest="heavy", action="store_true")
    parser.add_argument("--поезд", dest="train", action="store_true")
    parser.add_argument("--живое", dest="live", action="store_true")
    parser.add_argument("--читатели-имена", dest="name_readers", action="store_true")
    parser.add_argument("--прямые", dest="direct", action="store_true")
    parser.add_argument("--тяжёлые-предметы", dest="heavy_subjects", action="store_true")
    parser.add_argument("--наборы", dest="sets", action="store_true")
    parser.add_argument("--корень", dest="root", default=str(ROOT))
    args = parser.parse_args(argv)
    root = Path(args.root)
    others = (args.spans, args.files, args.train, args.live, args.direct, args.name_readers, args.heavy_subjects)
    if args.sets and (any(others) or not (args.heavy and args.names)):
        parser.error("--наборы идёт только с --всё --имена (и --корень)")
    try:
        if args.sets:
            print("\n".join("|".join(names) for names in run_sets(root, json.load(sys.stdin))))
            return 0
        files = args.files if args.files is not None else changed_files(root, args.spans)
        rows = run(root, files, args.heavy, args.train, args.live, args.spans,
                    args.name_readers, args.direct, args.heavy_subjects)
    except (LookupError, subprocess.CalledProcessError) as err:
        print(f"select-checks: {err}", file=sys.stderr)
        return 2
    print(render(rows, args.names, root))
    return 0


# ── самотест ─────────────────────────────────────────────────────────────────

STAND_GATES = """\
if [ "${1:-}" = "--selftest" ]; then
    проверка "падающая" bash -c 'exit 3'
    exit 0
fi
проверка "альфа" python3 scripts/alpha.py --flag
проверка "бета" bash scripts/beta.sh
# проверка "закомментированная" python3 scripts/ghost.py
проверка "гамма" bash -c 'echo scripts/gamma-thing.py; exit 0'
проверка "дельта" python3 scripts/check-delta.py
проверка "длинная" python3 scripts/long.py \\
    --продолжение scripts/tail-arg.py
проверка "с средой" HARNESS_X=1 python3 scripts/envy.py
проверка "самотест обёртки" bash scripts/lib/gates_check.sh --selftest
проверка "зовёт обёртку" bash scripts/uses-wrapper.sh
проверка "эпсилон" python3 scripts/epsilon.py
проверка "имена-данные" python3 scripts/check-names.py
проверка "эта" bash scripts/check-eta.sh
if [ "${1:-}" = "--всё" ]; then
    проверка "тяжёлая" python3 scripts/heavy.py
    проверка "тяжёлая проба двери" python3 scripts/test_door.py
fi
проверка "после тяжёлых" python3 scripts/after.py
"""
# Раздел --всё с циклом: имена из `basename "$f" .py` — динамические; ".py" снимается, чужое расширение нет.
LOOP_GATES = """\
проверка "обычная" python3 scripts/o.py
if [ "${1:-}" = "--всё" ]; then
    проверка "цикл-а" python3 scripts/a.py
    for f in scripts/b-two.py \\
             scripts/c.sh; do
        проверка "$(basename "$f" .py)" python3 "$f" --selftest
    done
fi
проверка "после" python3 scripts/p.py
"""
STAND_MECHANISMS = """\
механизмы:
- файл: scripts/alpha.py
  входы:
  - data/alpha-*.json
- файл: scripts/beta.sh
"""
STAND_TRAIN = """\
всегда_всё:
  - scripts/lib/gates_check.sh
  - scripts/gates.sh
входы_проб:
  scripts/beta.sh: [scripts/lib/door.py]
  scripts/check-delta.py: [scripts/lib/door.py]
  scripts/test_door.py: [scripts/lib/door.py]
  scripts/check-eta.sh: ["data/eta-*.json"]
"""
# Граф «кто зовёт» (правило 3): цепочка от файла альфы. Глубина 1 — импорт, 2 — исполнитель
# в строке-пути, 3 — дальше предела; последнее звено зовёт файл альфы обратно (цикл не
# должен зацикливать обход). У дельты форма вызова стоит в комментарии: без снятия
# комментариев она звеном выбрала бы дельту.
STAND_CALLS = {
    "scripts/alpha.py": "import alpha_lib\n\nalpha_lib.run()\n",
    "scripts/alpha_lib.py": ('import subprocess\n\n\ndef run():\n'
                             '    subprocess.run(["bash", "scripts/alpha-deep.sh"], check=True)\n'),
    "scripts/alpha-deep.sh": "#!/usr/bin/env bash\npython3 scripts/alpha-deepest.py\n",
    "scripts/alpha-deepest.py": 'import subprocess\n\nsubprocess.run(["python3", "scripts/alpha.py"])\n',
    "scripts/check-delta.py": "# python3 scripts/alpha_lib.py\nprint('дельта')\n",
    # Общий узел (К-1 ревью фазы 4): обёртку зовёт файл проверки — правка узла выбирает его.
    "scripts/lib/gates_check.sh": "#!/usr/bin/env bash\nproverka() { :; }\n",
    "scripts/uses-wrapper.sh": "#!/usr/bin/env bash\nsource scripts/lib/gates_check.sh\n",
    # Строка-данные (И-1): множество голых имён — не вызов, хотя имя в кавычках (как `долг`
    # в lib/config.py). Строка-путь с каталогом — вызов: её форма должна остаться звеном.
    "scripts/check-names.py": ('import subprocess\n\nimport names_data\n\n'
                               'RUNNER = "scripts/kappa.sh"\n'
                               'subprocess.run(["bash", RUNNER] if names_data.DEBT else [], check=False)\n'),
    "scripts/names_data.py": 'DEBT = {"epsilon.py", "other-name.sh"}\n',
    "scripts/epsilon.py": "print('эпсилон')\n",
    "scripts/kappa.sh": "#!/usr/bin/env bash\necho kappa\n",
    # Перевод строки (Н-5): кавычка одной строки и `имя"` другой — не строка-путь. Обе строки
    # несут слово zeta, поэтому индекс строк склеивает их через «\n». Имя в первой строке —
    # вне кавычек: `'zeta'` было бы формой importlib, то есть звеном по делу.
    "scripts/check-eta.sh": "#!/usr/bin/env bash\necho zeta '%s'\ncat <<EOF\nzeta: scripts/zeta.py\"\nEOF\n",
    "scripts/zeta.py": "print('z')\n",
}
# Узел gates.sh, который зовёт файл проверки (И-1, второй узел): через узел граф не ходит,
# иначе правка любой проверки тянет всех, кто зовёт gates.sh. Свой стенд — в общем такой
# файл менял бы выбор старых случаев.
HUB_GATES_LINE = 'проверка "зовёт ворота" bash scripts/runs-gates.sh\n'
HUB_FILES = {"scripts/runs-gates.sh": "#!/usr/bin/env bash\nbash scripts/gates.sh --только альфа\n"}

# Глубина графа — данные: через узел-хаб (tg_send.sh
# зовут 76 файлов) глубина 2 брала ветке из 12 файлов 67 проверок, глубина 1 — 34. Цепочка
# A → H → F: при глубине 1 из release-train.yaml правка F проверку A не задевает, правка H — да.
DEPTH_FILES = {
    GATES: 'проверка "А" python3 scripts/check-a.py\n',
    MECHANISMS: "механизмы: []\n",
    "scripts/check-a.py": "import h_mid\n\nh_mid.run()\n",
    "scripts/h_mid.py": ('import subprocess\n\n\ndef run():\n'
                         '    subprocess.run(["bash", "scripts/f_leaf.sh"], check=True)\n'),
    "scripts/f_leaf.sh": "#!/usr/bin/env bash\necho f\n",
}
# Правило «читает файл»: путь файла данных строится сегментами — литерал без слеша, как у
# «реестра стека»; граф «кто зовёт» файл данных не видит, ловит только правило 4.
READS_FILES = {
    GATES: 'проверка "реестр" python3 scripts/check-reg.py\n',
    MECHANISMS: "механизмы: []\n",
    "scripts/check-reg.py": ('from pathlib import Path\n\nROOT = Path(__file__).resolve().parent.parent\n'
                             'REG = ROOT / "harness" / "config" / "reg.yaml"\n'),
    "harness/config/reg.yaml": "x: 1\n",
}
DEPTH_TRAIN = "выбор: {{ потолок_мин: 30 }}\nвыбор_глубина_вызовов: {depth}\nвсегда_всё: []\n"
# Переписи всего дерева (вход `scripts/**`) вне выбора: такой вход не различает ветки — любая
# правка scripts/ брала «кто зовёт» и «обновление» (~30 мин на двоих при потолке 30). Список —
# данными; «обычная» с тем же входом, но не в списке, остаётся выбираемой: вычёркивает список,
# а не шаблон `**`.
CENSUS_FILES = {
    GATES: 'проверка "перепись" python3 scripts/check-census.py\nпроверка "обычная" python3 scripts/plain.py\n',
    MECHANISMS: ('механизмы:\n- файл: scripts/check-census.py\n  входы: ["scripts/**"]\n'
                 '- файл: scripts/plain.py\n  входы: ["scripts/**"]\n'),
    "scripts/check-census.py": "print('перепись')\n",
    "scripts/plain.py": "print('обычная')\n",
    "scripts/x.py": "print('x')\n",
}
CENSUS_TRAIN = "выбор: { потолок_мин: 30 }\nвсегда_всё: []\nвне_выбора:\n  - scripts/check-census.py\n"
CENSUS_STALE_TRAIN = "выбор: { потолок_мин: 30 }\nвсегда_всё: []\nвне_выбора:\n  - scripts/nobody.py\n"


def make_files(root: Path, files: dict) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def make_stand(root: Path, gates: str = STAND_GATES, train: str = STAND_TRAIN) -> None:
    for rel, text in ((GATES, gates), (MECHANISMS, STAND_MECHANISMS), (TRAIN, train),
                      ("data/alpha-1.json", "{}"), ("data/eta-1.json", "{}"), ("docs/readme.md", "x"), *STAND_CALLS.items()):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def names_for(root: Path, files: list, heavy: bool = False, train: bool = False) -> list:
    return [c.name for c, _, _ in run(root, files, heavy, train)]


def cli_in(root: Path, *args: str, stdin: str | None = None):
    return subprocess.run([sys.executable, str(Path(__file__).resolve()), "--корень", str(root), *args],
                          capture_output=True, text=True, input=stdin)


# Наборы режима --наборы: по одному на правило, повтор файла, документ, пустой и смешанный.
STAND_SETS = [["scripts/beta.sh", "scripts/alpha.py"], ["docs/readme.md"], ["scripts/heavy.py", "docs/readme.md"], [],
              ["scripts/lib/door.py"], ["data/alpha-1.json", "scripts/beta.sh"], ["scripts/alpha-deep.sh"],
              ["scripts/gamma-thing.py"], ["scripts/lib/gates_check.sh", "scripts/gates.sh"]]


def git_in(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                   check=True, capture_output=True)


def narrow_cases(depth1: Path, depth2: Path, census: Path, census_stale: Path, reads: Path) -> list:
    """Выбор не раздут хабами и переписями всего дерева."""
    stale_out = cli_in(census_stale, "--файлы", "scripts/x.py")
    return [
        ('БОЛЬНОЙ: литерал без слеша — путь из сегментов "harness" / "config" / "reg.yaml" — '
         "правка harness/config/reg.yaml выбирает проверку",
         names_for(reads, ["harness/config/reg.yaml"]) == ["реестр"]),
        ("БОЛЬНОЙ: глубина 1 из release-train.yaml — правка F (A зовёт H, H зовёт F) не выбирает A",
         names_for(depth1, ["scripts/f_leaf.sh"]) == []),
        ("глубина 1 из данных: правка H (A зовёт H) выбирает A",
         names_for(depth1, ["scripts/h_mid.py"]) == ["А"]),
        ("глубина 2 из данных: правка F выбирает A — глубина читается из данных, не константа",
         names_for(depth2, ["scripts/f_leaf.sh"]) == ["А"]),
        ("БОЛЬНОЙ: перепись `scripts/**` из вне_выбора — правка постороннего scripts/x.py её не "
         "выбирает (обычная с тем же входом — выбирает)",
         names_for(census, ["scripts/x.py"]) == ["обычная"]),
        ("вне_выбора: правка САМОГО файла переписи выбирает её (правило «файл проверки»)",
         "перепись" in names_for(census, ["scripts/check-census.py"])),
        ("БОЛЬНОЙ: ключ вне_выбора без проверки с таким файлом — код 2 и имя файла",
         stale_out.returncode == 2 and "scripts/nobody.py" in stale_out.stderr),
    ]


def selftest_cases(root: Path, empty: Path, repo: Path, stale: Path, hub: Path, own: Path) -> list:
    """(описание, условие) — больной случай первым."""
    n = lambda files, heavy=False, train=False: names_for(root, files, heavy, train)  # noqa: E731
    n_hub = lambda files, train=False: names_for(hub, files, False, train)  # noqa: E731
    shared_table = cli_in(root, "--файлы", "scripts/lib/gates_check.sh")
    cli_names = cli_in(root, "--файлы", "scripts/beta.sh", "scripts/alpha.py", "--имена")
    nothing = cli_in(root, "--файлы", "docs/readme.md", "--имена")
    broken = cli_in(empty, "--файлы", "scripts/beta.sh", "--имена")
    ranged = cli_in(repo, "--диапазон", "HEAD~1..HEAD", "--имена")
    table = cli_in(root, "--файлы", "data/alpha-1.json")
    train_cli = cli_in(root, "--файлы", "scripts/lib/gates_check.sh", "scripts/heavy.py", "--имена", "--поезд", "--всё")
    probe_table = cli_in(root, "--файлы", "scripts/lib/door.py", "--поезд")
    stale_key = cli_in(stale, "--файлы", "docs/readme.md", "--поезд")
    live = cli_in(ROOT, "--файлы", "docs/readme.md", "--поезд")
    graph_table = cli_in(root, "--файлы", "scripts/alpha-deep.sh")
    own_inputs = cli_in(own, "--файлы", "data/alpha-1.json", "--имена")
    own_file = cli_in(own, "--файлы", "scripts/alpha.py", "--имена")
    batch = cli_in(root, "--наборы", "--всё", "--имена", stdin=json.dumps(STAND_SETS))
    batch_light = cli_in(root, "--наборы", "--имена", stdin="[]")
    direct = cli_in(root, "--файлы", "scripts/alpha_lib.py", "scripts/beta.sh", "data/alpha-1.json",
                    "scripts/lib/door.py", "--имена", "--прямые")
    direct_table = cli_in(root, "--файлы", "scripts/alpha_lib.py", "scripts/alpha.py", "--прямые")
    return [
        ("БОЛЬНОЙ: --наборы — строка набора та же, что у отдельного выбора по его файлам",
         batch.returncode == 0
         and batch.stdout.removesuffix("\n").split("\n") == ["|".join(n(s, heavy=True)) for s in STAND_SETS]),
        ("--наборы без --всё — отказ кодом 2: тяжёлые там отбираются по всему набору", batch_light.returncode == 2),
        # 18.12: пачка из одной ветки шла на runner 55–57 мин — «кто зовёт» и входы механизма
        # тянули 30–80 проверок. Хакатон судит только пробы своего коммита.
        ("БОЛЬНОЙ: --прямые — только файл проверки, самотест и входы проб, без «кто зовёт» и входов механизма",
         direct.returncode == 0 and direct.stdout.strip() == "бета|дельта|тяжёлая проба двери"),
        ("БОЛЬНОЙ: --прямые — прямое правило ищется по всем файлам: альфа по своему файлу, а не "
         "«кто зовёт» первого файла",
         direct_table.returncode == 0
         and direct_table.stdout.strip() == "альфа ← файл проверки ← scripts/alpha.py"),
        # 21.11.2026: «обновление» и «население кода» выбирались входами scripts/** на каждую
        # подачу очереди — 950–2100 с дважды; без своих файлов их судит ночь.
        ("БОЛЬНОЙ: прежний ключ очередь_без_входов — проверку входы механизма не выбирают",
         own_inputs.returncode == 0 and own_inputs.stdout.strip() == ""),
        ("прежний ключ: свой файл проверки выбирает её",
         own_file.returncode == 0 and own_file.stdout.strip() == "альфа"),
        # К-1 (решение оркестратора 20.11, вариант 2): «всё» шло 32–87 мин при потолке 30 —
        # ветку на общий узел очередь не сливала никогда. Узел судят правила 1–3, промах — ночь.
        ("БОЛЬНОЙ: правка gates_check.sh без --поезд — не «всё», а её самотест и звавшие её",
         n(["scripts/lib/gates_check.sh"]) == ["самотест обёртки", "зовёт обёртку"]),
        ("таблица: общий узел назван правилами 1–3, не «всегда_всё»",
         shared_table.returncode == 0
         and shared_table.stdout.strip() == "самотест обёртки ← файл проверки ← scripts/lib/gates_check.sh"
                                            "\nзовёт обёртку ← кто зовёт ← scripts/lib/gates_check.sh"),
        ("правка gates.sh без звавших — пусто, не «всё»", n(["scripts/gates.sh"]) == []),
        ("правка gates.sh с --всё — не «всё»: тяжёлая не берётся", n(["scripts/gates.sh"], heavy=True) == []),
        ("правка gates.sh, который зовёт файл проверки, — только звавшая",
         n_hub(["scripts/gates.sh"]) == ["зовёт ворота"]),
        # И-1: живьём 2 файла давали 173 проверки (013fd791..b4d9304c) ложными звеньями.
        ("БОЛЬНОЙ: множество голых имён в файле данных — не вызов: правка эпсилона не тянет "
         "проверку, импортирующую файл данных", n(["scripts/epsilon.py"]) == ["эпсилон"]),
        ("строка-путь с каталогом — звено: правка kappa.sh выбирает проверку, где путь в строке",
         n(["scripts/kappa.sh"]) == ["имена-данные"]),
        ("БОЛЬНОЙ: через узел gates.sh граф не ходит — правка файла проверки не тянет звавшую "
         "gates.sh", n_hub(["scripts/alpha.py"]) == ["альфа"]),
        ("строка-путь не идёт через перевод строки: кавычка одной строки и `имя\"` другой — "
         "не звено (Н-5)", n(["scripts/zeta.py"]) == []),
        ("БОЛЬНОЙ: граф «кто зовёт» — файл, который файл проверки зовёт через звено (глубина 2), "
         "выбирает её", n(["scripts/alpha-deep.sh"]) == ["альфа"]),
        ("граф: глубина 1 (импорт) выбирает; упоминание в комментарии дельты — не вызов",
         n(["scripts/alpha_lib.py"]) == ["альфа"]),
        ("граф: глубина 3 — за пределом, не выбирает (и цикл не зацикливает обход)",
         n(["scripts/alpha-deepest.py"]) == []),
        ("граф и в --поезд: правила 1–3 там действуют (§4.1)",
         n(["scripts/alpha-deep.sh"], train=True) == ["альфа"]),
        ("таблица: граф назван своим правилом «кто зовёт»",
         graph_table.returncode == 0
         and graph_table.stdout.strip() == "альфа ← кто зовёт ← scripts/alpha-deep.sh"),
        ("--поезд, правка gates_check.sh — тот же выбор, что в очереди: самотест и звавшие",
         n(["scripts/lib/gates_check.sh"], train=True) == ["самотест обёртки", "зовёт обёртку"]),
        ("--поезд: правка gates.sh без своей проверки — пусто, не «всё»",
         n(["scripts/gates.sh"], train=True) == []),
        ("БОЛЬНОЙ: --поезд, правка библиотеки двери — пробы, названные в входы_проб",
         n(["scripts/lib/door.py"], train=True) == ["бета", "дельта", "тяжёлая проба двери"]),
        ("входы_проб и без --поезд", n(["scripts/lib/door.py"]) == ["бета", "дельта", "тяжёлая проба двери"]),
        ("БОЛЬНОЙ: входы_проб шаблоном — файл, который проверка берёт обходом каталога, выбирает её",
         n(["data/eta-1.json"]) == ["эта"]),
        ("таблица: входы_проб названы своим правилом",
         probe_table.stdout.strip() == "бета ← входы проб ← scripts/lib/door.py\nдельта ← входы проб ← scripts/lib/door.py"
                                       "\nтяжёлая проба двери ← входы проб ← scripts/lib/door.py"),
        ("--поезд: тяжёлая не берётся и с флагом --всё",
         n(["scripts/heavy.py"], heavy=True, train=True) == []),
        ("--поезд в командной строке: самотест обёртки, без тяжёлой",
         train_cli.returncode == 0 and train_cli.stdout.strip() == "самотест обёртки|зовёт обёртку"),
        ("файл проверки — её имя", n(["scripts/beta.sh"]) == ["бета"]),
        ("самотест test_<имя> — её имя", n(["scripts/test_beta.sh"]) == ["бета"]),
        ("самотест при дефисе в имени: test_check_delta.py", n(["scripts/test_check_delta.py"]) == ["дельта"]),
        ("входы механизма — имя", n(["data/alpha-1.json"]) == ["альфа"]),
        ("документ — пусто", n(["docs/readme.md"]) == []),
        ("bash -c: путь в тексте команды", n(["scripts/gamma-thing.py"]) == ["гамма"]),
        ("команда с продолжением строки: файл первого довода", n(["scripts/long.py"]) == ["длинная"]),
        ("префикс среды не мешает найти файл", n(["scripts/envy.py"]) == ["с средой"]),
        ("закомментированная проверка не разобрана", n(["scripts/ghost.py"]) == []),
        ("проверки-подделки раздела --selftest не разобраны",
         "падающая" not in [c.name for c in parse_checks(STAND_GATES)]),
        ("heavy_names: объявленная в разделе --всё — тяжёлая, обычная — нет",
         "тяжёлая" in heavy_names(STAND_GATES) and "альфа" not in heavy_names(STAND_GATES)),
        ("БОЛЬНОЙ: heavy_names видит имя, порождённое циклом по файлам (parse_checks его не видит)",
         heavy_names(LOOP_GATES) == {"цикл-а", "b-two", "c.sh"}),
        ("тяжёлая без флага не берётся", n(["scripts/heavy.py"]) == []),
        ("тяжёлая с флагом берётся", n(["scripts/heavy.py"], heavy=True) == ["тяжёлая"]),
        ("проверка после раздела тяжёлых — обычная", n(["scripts/after.py"]) == ["после тяжёлых"]),
        ("--имена: имена через «|» в порядке gates.sh, ровно для --только",
         cli_names.returncode == 0 and cli_names.stdout.strip() == "альфа|бета"),
        ("пустой выбор — пустая строка и код 0",
         nothing.returncode == 0 and nothing.stdout.strip() == ""),
        # Причина — своим словом: у пустого стенда код 2 дал бы и устаревший ключ входы_проб.
        ("пустой разбор проверок — код 2",
         broken.returncode == 2 and "ни одной проверки" in broken.stderr),
        ("диапазон git: файлы из git diff", ranged.returncode == 0 and ranged.stdout.strip() == "бета"),
        ("таблица: проверка ← правило ← файл",
         table.stdout.strip() == "альфа ← входы механизма ← data/alpha-1.json"),
        ("БОЛЬНОЙ: ключ входы_проб без проверки с таким файлом — код 2 и имя ключа",
         stale_key.returncode == 2 and "scripts/gone.py" in stale_key.stderr),
        ("боевой release-train.yaml: каждый ключ входы_проб — файл проверки gates.sh",
         bool(load_yaml(ROOT / TRAIN).get("входы_проб")) and live.returncode == 0),
    ]


# Правка gates.sh одними строками объявления `проверка "имя" …` (6 из 7 самых широких подач
# очереди 08–10.12) тянула правилом «кто зовёт» 34–38 файлов, где "scripts/gates.sh" — строка
# стенда или журнала: ≈3380 с медиан на подачу, 59 % стены выбора за 48 ч. Объявление меняет
# список проверок, а не машину ворот: судят его сама объявленная проверка и читатели списка
# (`объявления_читают:`). Ключ — данные; без диапазона (`--файлы`) строк не видно — как прежде.
DECL_TRAIN = STAND_TRAIN + "объявления_читают: [альфа]\n"
DECL_STALE_TRAIN = STAND_TRAIN + "объявления_читают: [нет-такой]\n"


def decl_repo(where: Path, train: str, edit, extra: dict | None = None, mode: bool = False,
              base: str = STAND_GATES + HUB_GATES_LINE) -> None:
    """Стенд узла ворот под git: коммит «основа» (gates.sh — base), затем правка gates.sh функцией
    edit(текст), файлы extra (путь → текст) и, при mode, бит исполнения gates.sh — одним коммитом."""
    make_stand(where, gates=base, train=train)
    make_files(where, HUB_FILES)
    git_in(where, "init", "-q")
    git_in(where, "add", "-A")
    git_in(where, "commit", "-q", "-m", "основа")
    gates = where / GATES
    gates.write_text(edit(gates.read_text(encoding="utf-8")), encoding="utf-8")
    make_files(where, extra or {})
    if mode:
        gates.chmod(0o755)
    git_in(where, "add", "-A")
    git_in(where, "commit", "-q", "-m", "правка")


def declaration_cases(tmp: Path) -> list:
    """(описание, условие): узел gates.sh по строкам объявления."""
    stands = {
        "объявление": (DECL_TRAIN, lambda t: t.replace("scripts/epsilon.py\n", "scripts/epsilon.py --x\n")),
        "удалено": (DECL_TRAIN, lambda t: t.replace("проверка \"гамма\" bash -c 'echo scripts/gamma-thing.py; exit 0'\n", "")),
        "сирота": (DECL_TRAIN, lambda t: t.replace('проверка "бета" bash scripts/beta.sh\n', "")),
        "комментарий": (DECL_TRAIN, lambda t: t + "# заметка о проверках\n"),
        "машина": (DECL_TRAIN, lambda t: t + 'echo "итог"\n'),
        "продолжение": (DECL_TRAIN, lambda t: t.replace("--продолжение scripts/tail-arg.py", "--продолжение scripts/tail-arg.py --y")),
        "устаревший": (DECL_STALE_TRAIN, lambda t: t.replace("scripts/epsilon.py\n", "scripts/epsilon.py --x\n")),
    }
    plain = 'проверка "эпсилон" python3 scripts/epsilon.py'
    # Хвосты, которые shlex не разбирает целиком или которые несут машину оболочки: строка тогда
    # не одно объявление, и судит прежнее правило.
    for label, tail in (("и", " && echo x"), ("или", " || true"), ("точка с запятой", "; echo x"),
                        ("документ", " <<EOF"), ("кавычка", " 'незакрыта"), ("перенос", " \\"),
                        ("решётка в слове", " --x=#1 && echo x")):
        stands[f"хвост {label}"] = (DECL_TRAIN, lambda t, tail=tail: t.replace(plain + "\n", plain + tail + "\n"))
    # Объявления блока самотеста ворот (отступ, раздел --selftest) — подделки: их правку судят
    # читатели самотеста gates.sh, а не объявленная проверка.
    stands["блок самотеста"] = (DECL_TRAIN, lambda t: t.replace("bash -c 'exit 3'", "bash -c 'exit 0'"))
    # Нулевой отступ не выводит строку из раздела флага: судит раздел, а не отступ.
    stands["раздел без отступа"] = (DECL_TRAIN, lambda t: t.replace(
        "    exit 0\nfi\n", "    exit 0\nпроверка \"подделка\" bash -c 'exit 0'\nfi\n", 1))
    stands["смесь"] = (DECL_TRAIN, lambda t: t.replace("scripts/epsilon.py\n", "scripts/epsilon.py --x\n")
                       + 'echo "итог"\n')
    stands["порядок меток"] = (DECL_TRAIN, lambda t: t.replace("scripts/alpha.py --flag", "scripts/alpha.py --flag --y"))
    out = {}
    for label, (train, edit) in stands.items():
        where = Path(tmp, f"объявления-{label}")
        decl_repo(where, train, edit)
        out[label] = cli_in(where, "--диапазон", "HEAD~1..HEAD", "--имена")
    for label, extra, mode in (("бит", None, True), ("с другим файлом", {"scripts/beta.sh": "echo b\n"}, False)):
        where = Path(tmp, f"объявления-{label}")
        edit = stands["объявление"][1] if extra else (lambda t: t)
        decl_repo(where, DECL_TRAIN, edit, extra, mode)
        out[label] = cli_in(where, "--диапазон", "HEAD~1..HEAD", "--имена")
    # Отступ вне раздела флага (тело условия верхнего уровня) — строка не верхнего уровня.
    where = Path(tmp, "объявления-отступ вне раздела")
    decl_repo(where, DECL_TRAIN, lambda t: t.replace("scripts/epsilon.py\nfi\n", "scripts/epsilon.py --x\nfi\n"),
              base=STAND_GATES + HUB_GATES_LINE + 'if [ -n "${X:-}" ]; then\n'
              '    проверка "условная" python3 scripts/epsilon.py\nfi\n')
    out["отступ вне раздела"] = cli_in(where, "--диапазон", "HEAD~1..HEAD", "--имена")
    order = cli_in(Path(tmp, "объявления-порядок меток"), "--диапазон", "HEAD~1..HEAD")
    plain = cli_in(Path(tmp, "объявления-объявление"), "--файлы", GATES, "--имена")
    table = cli_in(Path(tmp, "объявления-объявление"), "--диапазон", "HEAD~1..HEAD")
    spans = Path(tmp, "объявления-диапазоны")
    make_stand(spans)
    git_in(spans, "init", "-q")
    git_in(spans, "add", "-A")
    git_in(spans, "commit", "-q", "-m", "основа")
    for rel in ("scripts/beta.sh", "scripts/alpha.py"):
        (spans / rel).write_text("# правка\n", encoding="utf-8")
        git_in(spans, "add", "-A")
        git_in(spans, "commit", "-q", "-m", rel)
    two = cli_in(spans, "--диапазон", "HEAD~2..HEAD~1", "--диапазон", "HEAD~1..HEAD", "--имена")
    ok = lambda name, want: out[name].returncode == 0 and out[name].stdout.strip() == want  # noqa: E731
    wide = lambda name: out[name].returncode == 0 and "зовёт ворота" in out[name].stdout.strip().split("|")  # noqa: E731
    readers = load_yaml(ROOT / TRAIN).get("объявления_читают") or []
    real_checks = parse_checks((ROOT / GATES).read_text(encoding="utf-8"))
    gates_names = {c.name for c in real_checks}
    # Файл, несущий регулярку объявления, разбирает строки `проверка "…"` gates.sh — их правка
    # может его покраснить. Признак достаточный, не необходимый: читатели без регулярки
    # (стенд-функция `проверка`, прогон gates.sh) этим случаем не проверяются.
    parsers = {c.name for c in real_checks if (f := check_file(c.words)) and (ROOT / f).is_file()
               and "проверка\\s" in (ROOT / f).read_text(encoding="utf-8", errors="replace")}
    tails = [label for label in stands if label.startswith("хвост ")]
    return [
        ("БОЛЬНОЙ: правка строки объявления gates.sh — объявленная проверка и читатели объявлений, "
         "не «зовёт ворота»", ok("объявление", "альфа|эпсилон")),
        ("удалённое объявление — только читатели объявлений", ok("удалено", "альфа")),
        ("БОЛЬНОЙ: удалённое объявление оставило ключ входы_проб сиротой — код 2 и имя ключа, "
         "как без объявлений", out["сирота"].returncode == 2 and "scripts/beta.sh" in out["сирота"].stderr),
        *((f"объявление с хвостом «{label[6:]}» — не одно объявление: звавшие gates.sh выбраны", wide(label))
          for label in tails),
        ("объявление в блоке самотеста gates.sh (отступ, раздел) — прежнее правило", wide("блок самотеста")),
        ("правка без строк (бит исполнения) — прежнее правило, не пусто", wide("бит")),
        ("объявление и иная строка в одном диапазоне — прежнее правило", wide("смесь")),
        ("объявление и правка другого файла — другой файл судят его правила",
         ok("с другим файлом", "альфа|бета|эпсилон")),
        ("объявленная проверка из объявления_читают — метка «объявление ворот»",
         order.returncode == 0 and order.stdout.strip() == "альфа ← объявление ворот ← scripts/gates.sh"),
        ("боевой release-train.yaml: объявления_читают непуст, каждое имя — проверка gates.sh",
         bool(readers) and set(readers) <= gates_names),
        ("боевой: проверка, чей файл разбирает объявления регуляркой `проверка\\s`, — в объявления_читают",
         bool(parsers) and parsers <= set(readers)),
        ("объявление с нулевым отступом внутри раздела флага — прежнее правило", wide("раздел без отступа")),
        ("объявление с отступом вне раздела флага (тело условия) — прежнее правило", wide("отступ вне раздела")),
        ("правка одних комментариев gates.sh — пусто", ok("комментарий", "")),
        ("строка не-объявление в gates.sh — прежнее правило: звавшие gates.sh выбраны",
         out["машина"].returncode == 0 and "зовёт ворота" in out["машина"].stdout.strip().split("|")),
        ("правка строки-продолжения объявления — не объявление: звавшие gates.sh выбраны",
         out["продолжение"].returncode == 0 and "зовёт ворота" in out["продолжение"].stdout.strip().split("|")),
        ("--файлы без диапазона: строк не видно — звавшие gates.sh выбраны, как прежде",
         plain.returncode == 0 and "зовёт ворота" in plain.stdout.strip().split("|")),
        ("таблица: объявленная — «объявление ворот», читатель — «читает объявления»",
         table.returncode == 0
         and table.stdout.strip() == "альфа ← читает объявления ← scripts/gates.sh"
                                     "\nэпсилон ← объявление ворот ← scripts/gates.sh"),
        ("БОЛЬНОЙ: имя в объявления_читают без проверки в gates.sh — код 2 и имя",
         out["устаревший"].returncode == 2 and "нет-такой" in out["устаревший"].stderr),
        ("--диапазон дважды (очередь — цепочка диапазонов): файлы обоих", two.returncode == 0
         and two.stdout.strip() == "альфа|бета"),
    ]


def selftest() -> int:
    with tempfile.TemporaryDirectory(prefix="select-checks-") as tmp:
        root, empty, repo = Path(tmp, "стенд"), Path(tmp, "пустой"), Path(tmp, "репо")
        stale, hub = Path(tmp, "устаревший-ключ"), Path(tmp, "узел-ворот")
        own = Path(tmp, "очередь-без-входов")
        make_stand(root)
        make_stand(own, train=STAND_TRAIN + "очередь_без_входов: [альфа]\n")
        make_stand(hub, gates=STAND_GATES + HUB_GATES_LINE)
        for rel, text in HUB_FILES.items():
            (hub / rel).write_text(text, encoding="utf-8")
        make_stand(empty, gates="# проверок нет\n")
        make_stand(stale, train=STAND_TRAIN + "  scripts/gone.py: [scripts/lib/door.py]\n")
        make_stand(repo)
        git_in(repo, "init", "-q")
        git_in(repo, "add", "-A")
        git_in(repo, "commit", "-q", "-m", "один")
        (repo / "scripts").mkdir(exist_ok=True)
        (repo / "scripts/beta.sh").write_text("echo\n", encoding="utf-8")
        git_in(repo, "add", "-A")
        git_in(repo, "commit", "-q", "-m", "два")
        cases = selftest_cases(root, empty, repo, stale, hub, own)
        depth1, depth2 = Path(tmp, "глубина-1"), Path(tmp, "глубина-2")
        census, census_stale = Path(tmp, "перепись"), Path(tmp, "перепись-устаревшая")
        reads = Path(tmp, "читает-файл")
        for where, files in ((depth1, {**DEPTH_FILES, TRAIN: DEPTH_TRAIN.format(depth=1)}),
                             (depth2, {**DEPTH_FILES, TRAIN: DEPTH_TRAIN.format(depth=2)}),
                             (census, {**CENSUS_FILES, TRAIN: CENSUS_TRAIN}),
                             (census_stale, {**CENSUS_FILES, TRAIN: CENSUS_STALE_TRAIN}),
                             (reads, {**READS_FILES, TRAIN: DEPTH_TRAIN.format(depth=1)})):
            make_files(where, files)
        cases += narrow_cases(depth1, depth2, census, census_stale, reads)
        cases += declaration_cases(Path(tmp))
    failed = [name for name, ok in cases if not ok]
    for name in failed:
        print(f"САМОТЕСТ ПРОВАЛЕН: {name}")
    if failed:
        return 1
    print(f"САМОТЕСТ ПРОЙДЕН: {len(cases)} случаев (больной первым: правка gates_check.sh — самотест и звавшие, не «всё»)")
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "--selftest":
        sys.exit(selftest())
    sys.exit(cli(sys.argv[1:]))
