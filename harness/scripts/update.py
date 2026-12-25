#!/usr/bin/env python3
"""Обновление харнеса из публичного репозитория: сверка версий.

Владелец 11.09.2026: «А как сделать возможность ручного-автоматического
обновления после изменений в гите публичном где это будет лежать?»
Спека: docs/specs/2026-09-11-обновление-из-гита.md (итерация 2).

Главное решение спеки: обновляется ПАКЕТ (`$STARTER_DIR` — рабочая копия
публичной ветки), а в проект его разносит существующий раскладчик. Прямая
правка файлов проекта развела бы проект с пакетом: следующая раскладка молча
откатила бы обновление, а гейт сверки покраснел бы на первом коммите
(находка C6 разбора спеки).

Здесь — только сверка: на чём стоим и есть ли новее. Сверка НЕ трогает рабочее
дерево (`fetch`, не `pull`): узнать про обновление и поставить его — разные
действия, и второе требует копии, самопроверки и отката.

Прогон:
    python3 scripts/update.py --сверить      # что нового в публичной ветке
    python3 scripts/update.py --оборвана     # то же про незаконченную постановку, без сети
    python3 scripts/update.py --версия       # на чём стоит эта установка
Код возврата --сверить: 4 — прошлая постановка оборвана, 5 — постановка идёт сейчас;
0 — стоит последняя, 3 (КОД_ЕСТЬ_НОВОЕ) — вышла
новая, 2 — спросить не удалось.
"""
import atexit
import contextlib
import difflib
import fcntl
import hashlib
import importlib.util
import io
import itertools
import json
import math
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import traceback
import yaml
from collections import Counter, namedtuple
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import patterns as формы                          # noqa: E402
import config as конф_модуль                              # noqa: E402
import layout_journal                                     # noqa: E402
import layout_manifest                                    # noqa: E402
import harness_modes                                      # noqa: E402
import layout_history                                     # noqa: E402
import release_notes                                      # noqa: E402
import process_library                                    # noqa: E402
import release_key_delivery                               # noqa: E402
import release_signature                                  # noqa: E402
import panel_writer as писатель                           # noqa: E402
import copy_layer                                        # noqa: E402
import config_backfill                                   # noqa: E402
import copy_edit_patch                                   # noqa: E402

КОРЕНЬ = Path(__file__).resolve().parent.parent


def файл_версии() -> Path:
    """Версия — состояние, которое пишет код, а не человек: ей не место в
    конфиге. Путь спрашивается в момент обращения, а не при импорте: проверка
    выставляет своё окружение уже после того, как модуль загружен."""
    return Path(конф_модуль.version_file())


def пакет() -> Path:
    """Рабочая копия публичной ветки. Её путь — данные установки."""
    из_окружения = os.environ.get("HARNESS_STARTER")
    if из_окружения:
        return Path(из_окружения)
    конф = конф_модуль.конфиг(конф_модуль.путь_harness_conf())
    агент = конф_модуль.конфиг().get("AGENT_USER") or "agent"
    return Path(конф.get("STARTER_DIR") or f"/home/{агент}/starter/STARTER-PACKAGE")


def ветка() -> str:
    """Публичная ветка: данные, а не догадка кода."""
    из_окружения = os.environ.get("HARNESS_PUBLIC_BRANCH")
    if из_окружения:
        return из_окружения
    конф = конф_модуль.конфиг(конф_модуль.путь_harness_conf())
    return конф.get("PUBLIC_BRANCH") or "master"


def удалённый(каталог: Path) -> str:
    """Как зовут публичный источник. Имя — ДАННЫЕ: в живом пакете удалённый
    называется «harness», а не «origin», и вшитое имя ломало сверку на нём же
    (живая проверка 11.09.2026)."""
    из_окружения = os.environ.get("HARNESS_PUBLIC_REMOTE")
    if из_окружения:
        return из_окружения
    есть = _гит("remote", где=каталог).stdout.split()
    конф = конф_модуль.конфиг(конф_модуль.путь_harness_conf())
    названный = конф.get("PUBLIC_REMOTE") or ""
    for имя in (названный, "origin"):
        if имя and имя in есть:
            return имя
    return есть[0] if есть else "origin"


def _гит(*доводы, где: Path) -> subprocess.CompletedProcess:
    """Git с выключенным экранированием путей: без core.quotepath=false он
    отдаёт кириллические имена восьмеричными байтами, и сравнение путей молча
    не совпадает ни с чем (поймано первым же прогоном разбора 11.09.2026)."""
    return subprocess.run(["git", "-c", "core.quotepath=false", *доводы],
                          cwd=str(где), capture_output=True, text=True, timeout=120)


def версия_установки() -> dict:
    """На чём стоит эта установка. Пусто — значит ещё не записывали."""
    try:
        return json.loads(файл_версии().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def записать_версию(коммит: str) -> None:
    файл = файл_версии()
    файл.parent.mkdir(parents=True, exist_ok=True)
    врем = файл.with_suffix(".tmp")
    врем.write_text(json.dumps({"коммит": коммит,
                                "дата": time.strftime("%Y-%m-%d %H:%M:%S")},
                               ensure_ascii=False), encoding="utf-8")
    os.replace(врем, файл)


def бытие_из_своего_пакета(каталог) -> bool:
    """Публичный коммит собран из коммита, который уже лежит в этом пакете?

    Контракт с publish.sh: первая строка сообщения сборки — «версия от
    ГГГГ-ММ-ДД, пакет <хэш>». Хэша нет (коммит не наш, старая схема) — обычный
    разбор по предкам.
    """
    # ПЕРВАЯ строка целиком, а не поиск по всему телу: прежняя редакция брала
    # `%B` и искала «пакет <хэш>» где угодно, поэтому любой коммит, в теле
    # которого встретилось это слово и семь hex-символов, признавался своей
    # сборкой — и извещение об обновлении гасло (ревью кода 12.09.2026, №13).
    заголовок = _гит("log", "-1", "--format=%s", "FETCH_HEAD", где=каталог).stdout.strip()
    совпало = формы.ЗАГОЛОВОК_РЕЛИЗА.fullmatch(заголовок)
    if not совпало:
        return False
    return _гит("merge-base", "--is-ancestor", совпало.group(1), "HEAD",
                где=каталог).returncode == 0


def _неполный_клон(каталог: Path) -> bool:
    return _гит("rev-parse", "--is-shallow-repository", где=каталог).stdout.strip() == "true"


def _раскрыть_если_неполный(каталог: Path) -> tuple:
    """Ключ fetch для неполного клона. Затравка раскладки и merge-base «свои
    коммиты / есть новое» судят по истории пакета; на обрезанной они слепы или
    врут. Без проверки нельзя: на полном клоне git отвергает --unshallow."""
    return ("--unshallow",) if _неполный_клон(каталог) else ()


def спросить_обновления() -> dict:
    """Что в публичной ветке против того, что лежит в пакете.

    Ответ всегда называет СОСТОЯНИЕ: «нового нет», «есть новое <коммит>» или
    «спросить не удалось: <причина>». Молчание и ноль — разные вещи, и на
    экране владельца они не должны выглядеть одинаково.
    """
    каталог = пакет()
    if not (каталог / ".git").is_dir():
        return {"есть новое": False, "коммит": "",
                "беда": f"пакета нет или он не репозиторий: {каталог}"}
    # Теги выпусков — отдельным запросом и ДО ветки: ответ ветки должен остаться в FETCH_HEAD.
    # Без force: подвинутый наружу тег не затирает уже взятый (отказ тут не беда — его судит подпись).
    _гит("fetch", "--quiet", удалённый(каталог), "refs/tags/v*:refs/tags/v*", где=каталог)
    добыто = _гит("fetch", "--quiet", *_раскрыть_если_неполный(каталог),
                  удалённый(каталог), ветка(), где=каталог)
    if добыто.returncode != 0:
        строки = [с.strip() for с in (добыто.stderr or добыто.stdout).splitlines()
                  if с.strip()]
        # Первая значимая строка, а не последняя: git заканчивает подсказкой
        # «and the repository exists», из которой причина не видна.
        причина = next((с for с in строки if "fatal" in с.lower()), строки[0] if строки else "?")
        return {"есть новое": False, "коммит": "",
                "беда": f"репозиторий не отвечает: {причина}"}
    if _неполный_клон(каталог):
        return {"есть новое": False, "коммит": "",
                "беда": "история пакета неполная (shallow): fetch её не раскрыл"}
    свой = _гит("rev-parse", "HEAD", где=каталог).stdout.strip()
    чужой = _гит("rev-parse", "FETCH_HEAD", где=каталог).stdout.strip()
    дата = _гит("log", "-1", "--format=%ci", "FETCH_HEAD", где=каталог).stdout.strip()
    номер = _гит("show", "FETCH_HEAD:VERSION", где=каталог).stdout.strip()
    тег = f"v{номер}" if номер else ""
    # «Не равны» — неверный признак: на рабочей машине в пакет коммитят раньше
    # публикации, и сверка кричала «есть новая версия», предлагая откатиться
    # назад (живая проверка 11.09.2026). Новое есть тогда, когда публичный
    # коммит НЕ является предком нашего.
    предок = _гит("merge-base", "--is-ancestor", чужой, свой,
                  где=каталог).returncode == 0 if чужой and свой else False
    # Своя сборка — не новая версия. Публичный коммит собирается ИЗ пакета и
    # ложится потомком публичной ветки, то есть предком нашего HEAD он не
    # станет никогда: на машине-источнике сверка отвечала бы «есть новое»
    # вечно, а сторож обновлений будил бы владельца каждые сутки вестью о том,
    # что он сам и опубликовал. Хэш пакета стоит в сообщении коммита сборки.
    if бытие_из_своего_пакета(каталог):
        return {"есть новое": False, "источник": "свой пакет",
                "коммит": чужой or свой, "свой коммит": свой, "дата": дата, "тег": тег,
                "беда": None}
    return {"есть новое": bool(чужой) and not предок,
            "коммит": чужой or свой, "свой коммит": свой, "дата": дата, "тег": тег,
            "беда": None}


NO_KEY_GAP = "не закреплён: в паспорте нет RELEASE_SIGNERS_FILE, подпись выпуска не проверена"


def _release_key_gap() -> str | None:
    """Ключа в паспорте нет — пробел для хозяина харнеса: журнал постановки и поле «ключ выпуска»
    отчёта установки. Поле своё: пробел root-части делает итог «частично», а ключа пока нет ни у
    одной копии, и каждый отчёт стал бы работой. Владельцу о ключе ни слова, поэтому и сверка
    (`--сверить`) о нём молчит: её вывод update-watch вкладывает в сообщение владельцу."""
    try:
        return NO_KEY_GAP if release_signature.signers_file() is None else None
    except OSError:
        return None   # паспорт не читается: постановку уже остановил _release_refusal


def _pin_release_key() -> str | None:
    """Доставка ключа по записи версии, а не по HEAD пакета: тот бывает слиянием со своими коммитами."""
    try:
        return release_key_delivery.deliver(КОРЕНЬ, пакет(), версия_установки().get("коммит", ""))
    except (OSError, RuntimeError, subprocess.SubprocessError) as беда:
        return f"отказ: {беда}"


def _with_key_gap(слово: str | None) -> str | None:
    """Зовётся после доставки: она пробел и закрывает."""
    return "; ".join(filter(None, (_release_key_gap(), слово))) or None


RELEASE_TRANSITION_STAMP = "release-key-transition-start"
RELEASE_TRANSITION_DAYS = 14
# По 31.03.2027 включительно (UTC) отсутствие ключа не отказ, какой бы старой ни была метка:
# закрепить ключ копиям пока нечем, его доставка ещё не выпущена.
RELEASE_TRANSITION_FLOOR = datetime(2027, 4, 1, tzinfo=timezone.utc).timestamp()
KEY_TERM_OVER = "выпуск не принят: ключ проверки не закреплён в паспорте, переходный срок истёк"


def _transition_left() -> bool:
    """Идёт ли переходный срок без ключа. Начало — в файле метки (не в mtime: касание его
    не продлевает); метка испорчена — остаётся только общий срок RELEASE_TRANSITION_FLOOR."""
    метка = Path(конф_модуль.log_dir()) / RELEASE_TRANSITION_STAMP
    try:
        if not метка.exists():
            метка.parent.mkdir(parents=True, exist_ok=True)
            метка.write_text(str(int(time.time())))
            return True
        начало = int(метка.read_text().strip())
    except (OSError, ValueError):
        начало = 0
    return time.time() < max(начало + RELEASE_TRANSITION_DAYS * 86400, RELEASE_TRANSITION_FLOOR)


def _release_refusal(каталог: Path, ответ: dict) -> str | None:
    """Причина отказа, если выпуск не подписан верно; None — можно ставить.
    Ключа нет в паспорте — переходный режим: обновление идёт как раньше, без освобождений
    от суда; пробел называет `_release_key_gap`."""
    try:
        подписанты = release_signature.signers_file()
    except OSError:
        return "выпуск не принят: паспорт машины не читается"
    if подписанты is None:
        if _transition_left():
            return None
        return KEY_TERM_OVER
    вердикт = release_signature.verify_release(каталог, ответ.get("тег", ""), ответ["коммит"], подписанты)
    return None if вердикт["accepted"] else f"выпуск не принят: {вердикт['reason']}"


def _содержимое(коммит: str, путь: str, каталог: Path):
    """Файл на указанной ревизии или None, если его там не было."""
    готово = _гит("show", f"{коммит}:{путь}", где=каталог)
    return готово.stdout if готово.returncode == 0 else None


# Код харнеса в пакете: его файлы идут парами (ворота ↔ реестр механизмов), половину не кладут.
ПУТИ_КОДА_ХАРНЕСА = ("harness/scripts/", "harness/config/", "harness/hooks/")
# Файлы данных: перестановка и повтор строк в них не меняют смысл, в коде меняют.
DATA_SUFFIXES = (".yaml", ".yml", ".json")
# Харнес у копии только для чтения: её правка кода харнеса уходит сюда и к нам находкой.
ПАПКА_ПРАВОК = "правки-копии"


def _load_data(path: str, text: str):
    """Дерево файла данных; битый текст бросает исключение разбора."""
    return json.loads(text) if path.endswith(".json") else yaml.safe_load(text)


def _normalize_data(node):
    """Дерево без порядка и повторов в списках; ключи словаря сравниваются как есть."""
    if isinstance(node, dict):
        return {ключ: _normalize_data(значение) for ключ, значение in node.items()}
    if isinstance(node, list):
        по_ключу = {}
        for элемент in map(_normalize_data, node):
            по_ключу.setdefault(
                json.dumps(элемент, sort_keys=True, ensure_ascii=False, default=str), элемент)
        return [по_ключу[ключ] for ключ in sorted(по_ключу)]
    return node


def litter_verdict(path: str, reference, disk) -> str:
    """"litter" | "meaning" | "unparsed" | "not_data".

    Мусор прогона — файл данных, равный эталону после нормализации списков (так прогон
    мутаций оставил дубли в probe-mutations.yaml копии сети, 24.11.2026): смысл тот же,
    держать им обновление незачем. Код и непонятное — не мусор."""
    if not path.endswith(DATA_SUFFIXES):
        return "not_data"
    if reference is None or disk is None:
        return "meaning"
    try:
        прежнее, нынешнее = _load_data(path, reference), _load_data(path, disk)
    except Exception:
        return "unparsed"
    return "litter" if _normalize_data(прежнее) == _normalize_data(нынешнее) else "meaning"


def _keep_litter_copies(каталог: Path, archive: Path, пути: list, папка: str = "мусор-прогона") -> str:
    """Копии файлов-мусора в <архив>/мусор-прогона/<путь>, сверенные байтами; пусто — легли.

    Файл выходит из «сберечь» только после этого: без копии прежний вид пропал бы (И-1)."""
    for путь in пути:
        откуда, куда = каталог / путь, archive / папка / путь
        try:
            куда.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(откуда, куда)
            if куда.read_bytes() != откуда.read_bytes():
                return "байты разошлись"
        except OSError as сбой:
            return сбой.strerror or str(сбой)
    return ""


def _дополнить_извлечение() -> None:
    """Обновлятор исполняется из извлечения — довезти весь harness/scripts своего коммита.
    Извлекает ПРЕЖНИЙ обновлятор копии (или команда перехода) своим списком путей:
    update.py, lib, config. Список — договор между версиями, новым его не расширить,
    а соседи-гейты, которых зовёт обновлятор, в него не входят (поезд 09.12.2026)."""
    извлечение = Path(__file__).resolve().parents[2]
    if not извлечение.name.startswith(ПРЕФИКС_ИЗВЛЕЧЕНИЯ):
        return
    коммит = os.environ.get(МЕТКА_ПЕРЕЗАПУСКА) or "FETCH_HEAD"
    архив = subprocess.run(["git", "archive", "--format=tar", коммит, "--", "harness/scripts"],
                           cwd=str(пакет()), capture_output=True, timeout=120)
    if архив.returncode == 0:
        with tarfile.open(fileobj=io.BytesIO(архив.stdout)) as tar:
            tar.extractall(извлечение, filter="data")


def _соседний(имя: str, файл: str):
    путь = Path(__file__).resolve().with_name(файл)
    if not путь.is_file():
        _дополнить_извлечение()
    спека = importlib.util.spec_from_file_location(имя, путь)
    модуль = importlib.util.module_from_spec(спека)
    спека.loader.exec_module(модуль)
    return модуль


def _добавленные_правками_копии(каталог: Path, база: str, добавленные_строки) -> list:
    """[(путь пакета, строка, текст)]: что копия добавила в пакет от публичной базы —
    свои коммиты, незакоммиченное и новые файлы вне git; всё это раскладка понесёт в проект."""
    дифф = _гит("diff", "-U0", "--no-color", "--no-ext-diff", "--diff-filter=d", база, где=каталог).stdout
    строки = добавленные_строки(дифф)
    новые = _гит("ls-files", "--others", "--exclude-standard", "-z", где=каталог).stdout
    for путь in filter(None, новые.split("\0")):
        try:
            текст = (каталог / путь).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        строки += [(путь, номер, с) for номер, с in enumerate(текст.splitlines(), 1)]
    return строки


def copy_edits_dirt(каталог: Path, база: str, проект: Path) -> list:
    """«файл:строка: …» — добавленные копией строки пакета, на которых встанут гейты чистоты
    коммита укладки (харнес_не_чист, карточки_в_коммите). Их же правила и данные: судья,
    разошедшийся с гейтом, пропустил бы то, что тот отвергнет после часа ворот."""
    чистота = _соседний("check_harness_clean", "check-harness-clean.py")
    замок = _соседний("check_commit_map_ids", "check-commit-map-ids.py")
    строки = [(п, н, т, замок.сверка.место_в_проекте(п))
              for п, н, т in _добавленные_правками_копии(каталог, база, замок.добавленные_строки)]
    строки = [с for с in строки if с[3]]   # пути без пары в проекте раскладка не кладёт
    if not строки:
        return []
    имена = чистота.имена_продукта()
    продукт = re.compile("|".join(map(re.escape, имена)), re.IGNORECASE) if имена else None
    try:
        карточки = замок.чистота.образец_карточек(замок.чистота.карточки_проекта(каталог, каталог, проект))
    except замок.чистота.ОтказКарты:
        карточки = None   # карты нет — гейт копии тоже жёлтый, а не красный
    правила_файл = проект / "harness" / "config" / "public-build.yaml"
    правила = (yaml.safe_load(правила_файл.read_text(encoding="utf-8")) or {}
               if правила_файл.is_file() else {})
    скилы = замок.сверка.скилы_наборов(каталог)
    находки = []
    for путь, номер, текст, в_проекте in строки:
        найдено = продукт.search(текст) if продукт and not в_проекте.startswith(чистота.ПРОИЗВОДНЫЕ) else None
        if найдено:
            находки.append(f"{путь}:{номер}: имя продукта «{найдено.group(0)}»")
        if карточки and замок.едет_в_сборку(в_проекте, правила, скилы):
            находки += [f"{путь}:{номер}: карточка={ид}" for ид in dict.fromkeys(карточки.findall(текст))]
    return находки


# Словарь имён пакета: копия дописывала в него слова своего продукта, и обновление вставало
# на чистоте пакета (sample-28 с 12.12.2026). Своим словам копии место — её словарь NAME_WORDS_LOCAL.
NAME_WORDS_PACKAGE = "harness/config/name-words-allowlist.txt"


def name_words_only(dirt: list) -> bool:
    return bool(dirt) and all(entry.startswith(f"{NAME_WORDS_PACKAGE}:") for entry in dirt)


def move_name_words_to_local(каталог: Path, база: str) -> tuple:
    """Слова, добавленные копией в словарь имён пакета, → её словарь; файл пакета — как в базе.
    → (путь словаря копии, перенесённые слова, беда). Сначала запись словаря копии, потом
    возврат файла пакета: упавшая запись не теряет слов. Свои коммиты копии с этими словами
    уходят в ветку-страховку обычным путём постановки."""
    имена = _соседний("check_file_names", "check-file-names.py")
    замок = _соседний("check_commit_map_ids", "check-commit-map-ids.py")
    свой = имена.путь_словаря_копии()
    добавленные = [т for п, _, т in _добавленные_правками_копии(каталог, база, замок.добавленные_строки)
                   if п == NAME_WORDS_PACKAGE]
    были = set(имена.слова_файла(свой))
    новые = [с for с in dict.fromkeys(имена.слова_строк(добавленные)) if с not in были]
    базовый = _гит("show", f"{база}:{NAME_WORDS_PACKAGE}", где=каталог)
    try:
        свой.parent.mkdir(parents=True, exist_ok=True)
        with свой.open("a", encoding="utf-8") as fh:
            fh.writelines(f"{с}\n" for с in новые)
        файл = каталог / NAME_WORDS_PACKAGE
        if базовый.returncode == 0:
            файл.write_text(базовый.stdout, encoding="utf-8")
        else:
            файл.unlink(missing_ok=True)   # файла в базе нет — его завела копия
    except OSError as беда:
        return свой, новые, str(беда)
    return свой, новые, ""


def _carry_registries(folder: Path, base_text) -> list:
    """Свои записи копии из реестров folder/harness/config → в слой копии (copy_layer.carry) →
    пути, где копия ничего кроме своих записей не меняла. base_text(путь) — прежняя сборка
    файла или None. Слой не записан — файл остаётся за копией, обновление идёт."""
    whole = []
    for name in copy_layer.registry_names():
        rel = f"harness/config/{name}.yaml"
        base = base_text(rel)
        if base is None or not (folder / rel).is_file():
            continue
        own_text = (folder / rel).read_text(encoding="utf-8")
        if own_text == base:
            continue
        try:
            ids, complete = copy_layer.carry(name, own_text, base)
        except copy_layer.CopyLayerError as error:
            print(f"[обновление] {rel}: свои записи копии в слой не перенесены: {error}")
            continue
        if ids:
            print(f"[обновление] {rel}: свои записи копии — в слое {copy_layer.layer_path(name)}: "
                  f"{', '.join(map(str, ids))}")
        if complete:
            whole.append(rel)
    return whole


def carry_package_records(каталог: Path, база: str) -> list:
    """Записи, которые копия внесла в хранилище пакета: его обновление кладёт поверх."""
    return _carry_registries(каталог, lambda rel: _содержимое(база, rel, каталог))


def carry_project_records(project: Path) -> list:
    """Записи, которые копия внесла в проект. Прежняя сборка — blob из описи раскладки."""
    try:
        manifest = layout_manifest.parse_bytes((project / layout_manifest.MANIFEST_NAME).read_bytes())
    except OSError:
        return []
    if isinstance(manifest, layout_manifest.ManifestBroken):
        return []

    def laid(rel: str):
        row = manifest.body.get(rel) or manifest.kept.get(rel)
        done = _гит("cat-file", "blob", row[0], где=пакет()) if row else None
        return done.stdout if done is not None and done.returncode == 0 else None
    return _carry_registries(project, laid)


def разбор(эталон: str, новый: str) -> dict:
    """Что делать с каждым файлом: таблица §1 спеки.

    Сравниваются ТРИ стороны: файл на прежней публичной версии (эталон), файл
    на машине сейчас (наш) и файл в обновлении (новый). Затирать молча можно
    только то, чего здесь не трогали, — владелец 11.09.2026 просил, чтобы
    расхождение показывалось, а не исчезало.
    """
    каталог = пакет()
    итог = {"обновить": [], "не трогать": [], "расхождения": [],
            "добавить": [], "удалить": []}
    названные = _гит("diff", "--name-only", эталон, новый, где=каталог).stdout.split("\n")
    for путь in sorted(п.strip() for п in названные if п.strip()):
        если_эталон = _содержимое(эталон, путь, каталог)
        если_новый = _содержимое(новый, путь, каталог)
        живой = каталог / путь
        наш = живой.read_text(encoding="utf-8", errors="replace") if живой.is_file() else None
        if если_эталон is None and если_новый is not None:
            итог["добавить" if наш is None else "расхождения"].append(путь)
        elif если_новый is None:
            # Файл исчез в обновлении. Удаляем только если здесь его не трогали:
            # иначе это правка владельца, и она переживает обновление.
            итог["удалить" if наш == если_эталон else "расхождения"].append(путь)
        elif наш == если_эталон:
            итог["обновить"].append(путь)
        elif наш == если_новый:
            итог["не трогать"].append(путь)
        else:
            итог["расхождения"].append(путь)
    # Файлы, которых обновление не касалось, но которые правлены здесь, в
    # список не попадают вовсе: их никто не собирался трогать.
    # Дерево И индекс против HEAD: правка, добавленная `git add`, тоже правка
    # здесь, и сброс до публичного коммита стёр бы её молча.
    for путь in sorted(_гит("diff", "--name-only", "HEAD", где=каталог).stdout.split("\n")):
        путь = путь.strip()
        if путь and путь not in названные:
            итог["не трогать"].append(путь)
    return итог


def _сказать_владельцу(текст: str) -> None:
    """Сообщение в канал. Молчаливое обновление — худший вид обновления."""
    отправка = КОРЕНЬ / "scripts" / "tg_send.sh"
    if not отправка.exists() or os.environ.get("HARNESS_TG_SEND") == "":
        return
    try:
        subprocess.run(["bash", str(отправка), текст, "--вид", "ответ"], timeout=60,
                       env={**os.environ, "HARNESS_SENDER": "scripts/update.py"}, capture_output=True)
    except (OSError, subprocess.SubprocessError):
        pass


def _спросить_владельца(текст: str) -> int:
    """Вопрос в канал отдельной отправкой → код отправки; 1 — не отправлено.
    Код нужен вызывающему: носитель «вопрос задан» пишется только после 0, а
    `_сказать_владельцу` код глотает."""
    отправка = КОРЕНЬ / "scripts" / "tg_send.sh"
    if not отправка.exists() or os.environ.get("HARNESS_TG_SEND") == "":
        return 1
    try:
        return subprocess.run(["bash", str(отправка), текст, "--вид", "вопрос"], timeout=60,
                              env={**os.environ, "HARNESS_SENDER": "scripts/update.py"}, capture_output=True).returncode
    except (OSError, subprocess.SubprocessError):
        return 1


# Root-часть установки: обновление её не ставит — у него нет root. Чего нет на
# машине, то едет строителю отчётом установки; владельцу о root-части ни слова.
# Каталог sudoers.d агенту закрыт (0750): правила читаются по копии, которую
# установщик кладёт для гейтов (шаг 12).
def timer_enabled(unit: str) -> bool:
    try:
        return subprocess.run(["systemctl", "is-enabled", "--quiet", unit],
                              capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


# Единственный перечень рестартуемых обновлением юнитов: из него и цикл
# _перезапустить_службы, и суд прав в root_part_gaps. Диспетчер последним: он
# держит канал с владельцем, и его перезапуск обрывает разговор (находка C4).
RESTARTED_UNITS = ("harness-panel.service", "harness-sentinel.timer", "harness-dispatcher.service")
RIGHTS_FILES = ("harness-agent-readonly", "harness-agent-units")
# Root-овые двери шага 1б установщика. Без двери среза прогоны помощников идут
# мимо потолка harness-checks.slice, без читателя держателей уборка /tmp мертва —
# и то и другое молча, пока обновление их не назовёт. Без двери журналов агент не видит
# auth.log и nginx (root:adm) — защита хоста слепа (sample-34 security-visibility).
ROOT_DOORS = ("/usr/local/sbin/harness-run-in-checks", "/usr/local/lib/harness/tmp-sweep-holders",
              "/usr/local/lib/harness/read-root-logs")


def _rights_gaps(rights: Path) -> list[str]:
    """Что не так в копии прав агента: файлы прав и право restart на каждый юнит.
    Право даёт любой файл копии, поэтому правило ищется по всей копии, а имя
    юнита — целым словом (за ним запятая, пробел или конец строки)."""
    try:
        text = rights.read_text(encoding="utf-8")
    except OSError:
        return [f"нет копии прав {rights}"]
    absent = [f"/etc/sudoers.d/{name}" for name in RIGHTS_FILES
              if f"# файл: /etc/sudoers.d/{name}" not in text]
    unruled = [unit for unit in RESTARTED_UNITS
               if not re.search(rf"systemctl restart {re.escape(unit)}(?![\w.-])", text)]
    doorless = [door for door in ROOT_DOORS if not re.search(rf"NOPASSWD: .*{re.escape(door)}(?![\w.-])", text)]
    parts = ([f"файлы {', '.join(absent)}"] if absent else []) + \
            ([f"restart юнитов: {', '.join(unruled)}"] if unruled else []) + \
            ([f"дверей {', '.join(doorless)}"] if doorless else [])
    return [f"нет прав агента: {'; '.join(parts)}"] if parts else []


# Права службы панели растут с выпуском (кнопка режима 03.12 привезла harness-mode.py),
# а ставит их только установщик под root. Шаблон — в проекте, подстановки — из паспорта
# копии, как в шаге установщика; сравниваются правила, без комментариев.
PANEL_SUDOERS = "/etc/sudoers.d/harness-panel"
PANEL_SUDOERS_TEMPLATE = Path("harness") / "panel" / "sudoers-paneli.in"


def _sudoers_rules(text: str) -> set[str]:
    return {line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")}


def _rights_section(text: str, file: str) -> str | None:
    """Раздел одного файла в копии прав (между «# файл: …»); None — файла в копии нет."""
    parts = re.split(r"^# файл: (.+)$", text, flags=re.M)
    sections = dict(zip(parts[1::2], parts[2::2]))
    return sections.get(file)


def _rule_names(rules: set[str]) -> str:
    """Имя скрипта правила («… /scripts/harness-mode.py *» → harness-mode.py)."""
    return ", ".join(sorted(Path(rule.removesuffix(" *").split()[-1]).name for rule in rules))


def _panel_rights_gaps(rights: Path) -> list[str]:
    if not rights.is_file():
        return []  # копии прав нет — это уже назвал _rights_gaps
    # Как данные отката (каталоги_данных): в установке шаблон под harness/, в пакете КОРЕНЬ
    # уже harness/. Третьего места (рядом с update.py) нет: шаблон судит копию, не выпуск.
    places = [base.parent / "panel" / PANEL_SUDOERS_TEMPLATE.name for base in каталоги_данных()[:2]]
    template = next((place for place in places if place.is_file()), None)
    if template is None:
        return [f"права панели не сверены: нет шаблона {PANEL_SUDOERS_TEMPLATE.name} в {', '.join(map(str, places))}"]
    text = rights.read_text(encoding="utf-8")
    паспорт = конф_модуль.конфиг()
    wanted = _sudoers_rules(template.read_text(encoding="utf-8").replace("@PROJECT_DIR@", паспорт.get("PROJECT_DIR") or str(КОРЕНЬ))
                            .replace("@AGENT_USER@", паспорт.get("AGENT_USER") or "agent"))
    section = _rights_section(text, PANEL_SUDOERS)
    if section is None:
        return [f"нет прав панели {PANEL_SUDOERS}"]
    have = _sudoers_rules(section)
    missing, extra = wanted - have, have - wanted
    if not missing and not extra:
        return []
    said = ([f"нет правил: {_rule_names(missing)}"] if missing else []) + \
           ([f"лишние правила: {_rule_names(extra)}"] if extra else [])
    return [f"права панели {PANEL_SUDOERS} разошлись с шаблоном {PANEL_SUDOERS_TEMPLATE}: {'; '.join(said)}"]


def root_part_gaps(etc: Path = Path("/etc"), enabled=timer_enabled) -> list[str]:
    """Чего из root-части установки нет — по пункту на пробел."""
    rights = etc / "harness" / "sudo-rights.txt"
    gaps = _rights_gaps(rights) + _panel_rights_gaps(rights)
    if not (etc / "logrotate.d" / "harness").is_file():
        gaps.append(f"нет {etc / 'logrotate.d' / 'harness'}")
    # Без исключения needrestart unattended-upgrade перезапускает harness-agent посреди смены (sample-34).
    if not (etc / "needrestart" / "conf.d" / "harness.conf").is_file():
        gaps.append(f"нет {etc / 'needrestart' / 'conf.d' / 'harness.conf'}")
    # Без неё следующий root-акт снова исполнит под root файлы агента.
    root_act = etc.parent / ROOT_ACT.relative_to("/")
    if not root_act.is_file():
        gaps.append(f"нет двери {root_act}")
    timers = [f"harness-{i}.timer" for i in process_library.checks_ids()] + ["harness-sentinel.timer"]
    off = [unit for unit in timers if not enabled(unit)]
    if off:
        gaps.append(f"не включены таймеры: {', '.join(off)}")
    return gaps + _schedule_gaps(etc)


def _schedule_gaps(etc: Path) -> list[str]:
    """Таймеры службы проверок, чьё OnCalendar разошлось с библиотекой процессов:
    обновление юниты не пишет, новое расписание доезжает до машины только
    root-частью установки. Таймера нет — это судит включённость, не здесь."""
    processes = process_library.load().get("процессы") or {}
    drifted = []
    for pid in process_library.checks_ids():
        unit = etc / "systemd" / "system" / f"harness-{pid}.timer"
        try:
            text = unit.read_text(encoding="utf-8")
        except OSError:
            continue
        found = re.search(r"^OnCalendar=(.*)$", text, re.M)
        installed = found[1].strip() if found else "нет OnCalendar"
        wanted = process_library.on_calendar(processes[pid]["расписание"])
        if installed != wanted:
            drifted.append(f"{unit.name} «{installed}» вместо «{wanted}»")
    return [f"расписание таймеров разошлось с библиотекой процессов: {', '.join(drifted)}"] if drifted else []


ROOT_ACT = Path("/usr/local/lib/harness/root-act")
ROOT_ACT_SIGNERS = Path("/etc/harness/release-signers")


def root_part_command(каталог: Path) -> str:
    """Дверь root-act сверяет подпись выпуска до запуска установщика; без неё, без ключа у root
    или без номера выпуска остаётся прежний акт — он исполняет под root файлы агента."""
    версия = каталог / "VERSION"
    if ROOT_ACT.is_file() and ROOT_ACT_SIGNERS.is_file() and версия.is_file():
        return f"sudo {ROOT_ACT} {каталог} v{версия.read_text(encoding='utf-8').strip()}"
    return f"sudo bash {каталог}/USTANOVIT.sh --resume"


def каталог_копий() -> Path:
    return конф_модуль.backup_dir()


def _снять_копию(каталог: Path) -> Path | None:
    """Копия пакета ДО установки. Без неё установка не начинается (И-1).

    Имя с датой И временем: два обновления за сутки затирали бы копию друг
    друга (находка I10 разбора спеки).
    """
    try:
        основа = каталог_копий() / time.strftime("обновление-%Y%m%d-%H%M%S")
    except LookupError as беда:
        # Копия некуда — установка не начинается; причину видно в журнале, владельцу
        # уходит прежний текст отказа.
        print(f"[обновление] {беда}", file=sys.stderr)
        return None
    # Два обновления в одну секунду — не выдумка: так идут проверки, и второе
    # падало на «каталог уже есть», то есть отказывалось ставиться молча.
    цель, номер = основа, 1
    while цель.exists():
        номер += 1
        цель = основа.with_name(f"{основа.name}-{номер}")
    try:
        цель.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(каталог, цель, symlinks=True,
                        ignore=shutil.ignore_patterns("__pycache__"))
        return цель
    except (OSError, shutil.Error):
        return None


def _вернуть_из_копии(копия: Path, каталог: Path, пути: list) -> None:
    """Правки владельца переживают обновление: их возвращают из копии.

    Владелец 11.09.2026 (карточка задачи): «расхождение должно показываться,
    а не затираться молча». Показ — это отчёт; здесь — вторая половина: файл
    остаётся тем, каким его сделали здесь.
    """
    for путь in пути:
        откуда, куда = копия / путь, каталог / путь
        try:
            if откуда.is_file():
                куда.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(откуда, куда)
        except (OSError, shutil.Error):
            continue


def _занят_выкат() -> bool:
    """Идёт ли выкат. Спрашиваем ЛОК, а не возраст файла: deploy.lock не метка
    свежести и после выката остаётся лежать (находка I6)."""
    лок = Path(конф_модуль.log_dir()) / "locks" / "deploy.lock"
    if not лок.exists():
        return False
    готово = subprocess.run(["flock", "-n", str(лок), "-c", "true"],
                            capture_output=True, timeout=30)
    return готово.returncode != 0


# Ключи прежнего выката копии и их места в эталоне. Старый задан, новый пуст — эталон старого
# не читает и катил бы мимо хранилища (пуш и pull прода идут по STACK_REMOTE) или без снимка
# :previous (его делает дверь по STACK_IMAGES), и всё это — молча.
RETIRED_KEYS = (("STACK_CI_REMOTE", "STACK_REMOTE"), ("STACK_CI_BRANCH", "STACK_BRANCH"),
                  ("STACK_IMAGE_SNAPSHOT_CMD", "STACK_IMAGES"))


def замок_раскладки() -> str:
    """Причина не ставить обновление или пусто (эталонный выкат §6.2 п. 2).

    Копия, катившая своим выкатом с развилкой STACK_ROLLOUT=server, держала в нём тесты
    продукта на стенде. Эталон пакета развилки не знает и без STACK_CHECKS_FILE выкатил бы её
    продукт без тестов. Судится конфиг копии; копию без STACK_ROLLOUT замок не касается.
    """
    путь = конф_модуль.путь_harness_conf()
    ключи = конф_модуль.конфиг(путь)
    moved = [f"{old} → {new}" for old, new in RETIRED_KEYS
               if ключи.get(old) and not ключи.get(new)]
    if moved:
        return (f"в {путь} заданы ключи прежнего выката, а их места в эталоне пусты: "
                f"{', '.join(moved)} — эталон прежних не читает; перенеси значения (прежние можно "
                f"оставить) и обнови снова; раскладка не начата, пакет и проект не тронуты")
    if ключи.get("STACK_ROLLOUT") != "server" or ключи.get("STACK_CHECKS_FILE"):
        return ""
    return (f"в {путь} STACK_ROLLOUT=server, а STACK_CHECKS_FILE пуст: новый выкат продукта идёт "
            f"одним путём и берёт тесты на стенде из файла проверок — задай STACK_CHECKS_FILE "
            f"(с ним STACK_CHECK_MIN_FREE_MB и STACK_CHECK_UID) и обнови снова; раскладка не начата, "
            f"пакет и проект не тронуты")


КРАСНАЯ = "  ПЛОХО · "
# Слова владельца для отката; те же слова — в bot-commands.yaml (update_rollback).
СЛОВА_ОТКАТА = "откати обновление"
СТРОК_ПРИЧИНЫ = 5


class Красные(Counter):
    """Счёт красных имён и рядом — .причины: имя → хвост её вывода."""


def _имя_красной(строка: str) -> str:
    return re.split(r" \(код | — ", строка[len(КРАСНАЯ):], maxsplit=1)[0]


НЕ_ПРОГНАНО = re.compile(r"^  выбрано, не прогнано: [1-9]", re.MULTILINE)


def красные_из_вывода(текст: str) -> Counter | None:
    """Красные ворота из вывода gates.sh: имя → сколько строк; None — итог не
    прочитан.

    Красная — строка ровно с двумя пробелами отступа: вывод красного гейта
    идёт глубже, и его строки красными не считаются. Счёт, а не множество: две
    разные проверки носят одно имя, и вторая красная того же имени — новая."""
    if "=== итог:" not in текст:
        return None
    # Имя выборки, которого в gates.sh нет, печатает обычный итог: это провал набора, не зелёное.
    if НЕ_ПРОГНАНО.search(текст):
        return None
    красные = Красные(_имя_красной(строка) for строка in текст.splitlines()
                      if строка.startswith(КРАСНАЯ))
    красные.причины = причины_красных(текст)
    return красные


# Зелёная строка пробы внутри красного блока: «ок · …», «ok - …».
ЗЕЛЁНАЯ_СТРОКА = re.compile(r"^(ок|ok)\b", re.IGNORECASE)


# Тот же отбор — scripts/lib/gates_check.sh, GATES_FAIL_MARK.
ПРОВАЛ_В_СТРОКЕ = re.compile(r"ПЛОХО|НЕУДАЧА|ПАДЕНИЕ|КРАСНАЯ|Traceback|Error:|FAIL|✗")


def причины_красных(текст: str) -> dict:
    """Имя красной → до пяти строк её блока (строки глубже двух пробелов) без зелёных строк
    пробы: сперва названные провалом, затем начало вывода. По одним первым строкам sample-34
    откатил 67fcc8b, а причиной прислал шапку пробы.

    Находка копии сети 14.11.2026: вывод назвал пять имён и ни одной причины —
    чинится ли это данными копии или нужен пакет, судить было нечем."""
    причины, блок = {}, None
    for строка in текст.splitlines():
        if строка.startswith(КРАСНАЯ):
            блок = причины.setdefault(_имя_красной(строка), [])
        elif строка.startswith("   ") and блок is not None:
            if строка.strip() and not ЗЕЛЁНАЯ_СТРОКА.match(строка.strip()):
                блок.append(строка.strip())
        else:
            блок = None
    return {имя: sorted(строки, key=lambda с: not ПРОВАЛ_В_СТРОКЕ.search(с))[:СТРОК_ПРИЧИНЫ]
            for имя, строки in причины.items()}


# Главные проверки — данные установки: только их новая красная откатывает обновление.
# Прочая красная судит код и среду самой копии, откат пакета её не снимает.
ПРОВЕРКИ_ГЛАВНЫЕ = "update-rollback.yaml"
# В сообщение владельцу — по две строки причины на красную, строка не длиннее этого.
СТРОК_В_СЛОВАХ, ЗНАКОВ_СТРОКИ = 2, 200


def каталоги_данных(корень: Path = None) -> tuple:
    """Где искать данные отката: в установке, затем рядом с самим обновлятором. Команда
    перехода запускает НОВЫЙ update.py из извлечения выпуска над копией, которая старше
    этих файлов, — без третьего каталога набор S у такой копии пуст навсегда."""
    корень = корень or КОРЕНЬ
    return (корень / "harness" / "config", корень / "config",
            Path(__file__).resolve().parent.parent / "config")


def главные_проверки(корень: Path = None) -> set | None:
    """Имена главных проверок из update-rollback.yaml установки; None — файла нет или
    в нём нет ни одного имени (копия старше): тогда откатывает любая новая красная,
    проверка не мягчает."""
    for каталог in каталоги_данных(корень):
        путь = каталог / ПРОВЕРКИ_ГЛАВНЫЕ
        if путь.is_file():
            записи = (yaml.safe_load(путь.read_text(encoding="utf-8")) or {}).get("главные") or []
            return {запись["имя"] for запись in записи} or None
    return None


def check_set_s(корень: Path = None) -> frozenset:
    """Набор S: главные проверки отката ∪ проверки предмета копии. Только они судят
    обновление; пуст — копия старше обоих файлов данных."""
    имена = set()
    for файл, ключ in ((ПРОВЕРКИ_ГЛАВНЫЕ, "главные"), ("copy-subject-checks.yaml", "проверки")):
        for каталог in каталоги_данных(корень):
            путь = каталог / файл
            if путь.is_file():
                записи = (yaml.safe_load(путь.read_text(encoding="utf-8")) or {}).get(ключ) or []
                имена |= {запись["имя"] for запись in записи}
                break
    return frozenset(имена)


def слова_о_причинах(причины: dict) -> str:
    """«имя — строка | строка; …»: гейт и первые строки причины, коротко."""
    return "; ".join(
        f"{имя} — " + (" | ".join(строка[:ЗНАКОВ_СТРОКИ] for строка in строки[:СТРОК_В_СЛОВАХ]) or "вывода нет")
        for имя, строки in причины.items())


# Срок карантина — предел суда карантина (gates-quarantine.py MAX_DAYS).
СРОК_КАРАНТИНА_ДНЕЙ = 7


# Первая строка вывода писателя тревог: «заведена|повтор|беклог <id>»; следом бывают строки notice.
КАРТОЧКА_ИЗ_ВЫВОДА = re.compile(r"^(заведена|повтор|беклог) (\S+)$")
# Код писателя тревог на зов из сессии: карточки заводит только демон.
ПИСАТЕЛЬ_ТОЛЬКО_ДЕМОН = 6


def _писатель_тревог() -> list:
    писатель = os.environ.get("HARNESS_ALERT_TASK")
    return [писатель] if писатель else [sys.executable, str(КОРЕНЬ / "scripts" / "alert-task.py")]


def _файл_карантина() -> Path:
    return Path(os.environ.get("HARNESS_GATES_QUARANTINE")
                or КОРЕНЬ / "harness" / "config" / "gates-quarantine.yaml")


def _завести_карточку(коммит: str, красные: dict) -> str:
    """Одна карточка на обновление через писатель тревог → её id.

    Ключ по версии, а не по имени красной: писатель держит потолок открытых карточек на
    сторожа, и карточка на каждое имя оставила бы часть красных без неё."""
    версия = коммит[:7]
    готово = subprocess.run(
        [*_писатель_тревог(), "--key", f"update:quarantine:{версия}", "--watcher", "update",
         "--title", f"Обновление {версия}: новые красные стоят в карантине копии ({len(красные)})",
         "--text", f"После обновления до {версия} красны проверки, они не главные: обновление встало, "
                   f"карантин на {СРОК_КАРАНТИНА_ДНЕЙ} дней. Причины: {слова_о_причинах(красные)}. "
                   "Починить до конца срока."],
        capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    if готово.returncode == ПИСАТЕЛЬ_ТОЛЬКО_ДЕМОН:
        raise OSError("карточки заводит только демон: обновление запущено из сессии, "
                      "запусти командой бота «обнови»")
    первая = готово.stdout.splitlines()[0].strip() if готово.stdout.strip() else ""
    найдено = КАРТОЧКА_ИЗ_ВЫВОДА.match(первая)
    if готово.returncode != 0 or not найдено:
        raise OSError(f"писатель тревог не завёл карточку (код {готово.returncode}): {первая or 'вывода нет'}")
    return найдено.group(2)


def _снять_тревоги_карантина(зелёные: set, коммит: str) -> None:
    """Погасить тревоги прежних постановок, у которых ни одного гейта под карантином не осталось
    красным: заводит их обновление, и никто, кроме него, причину не пересматривает. Гейт, который
    эта постановка не судила, зелёным не считается — его тревога ждёт; своя тревога не судится."""
    своя = f"update:quarantine:{коммит[:7]}"
    try:
        записи = (yaml.safe_load(_файл_карантина().read_text(encoding="utf-8")) or {}).get("карантин") or []
        открытые = subprocess.run([*_писатель_тревог(), "--open"], capture_output=True, text=True, timeout=60,
                                  stdin=subprocess.DEVNULL).stdout
    except (yaml.YAMLError, OSError, subprocess.SubprocessError) as беда:
        print(f"[обновление] тревоги карантина не пересмотрены: {беда}")
        return
    ждут = {str(з.get("карточка")) for з in записи if з.get("гейт") not in зелёные}
    for строка in открытые.splitlines():
        ключ, _, хвост = строка.partition("\t")
        if ключ.startswith("update:quarantine:") and ключ != своя and хвост.split("\t")[0] not in ждут:
            _позвать_писателя_тревог(["--resolve", ключ])


def _запись_карантина(имя: str, карточка: str, причины: list) -> str:
    сегодня = datetime.now().date()
    причина = (причины[0] if причины else "вывода нет")[:ЗНАКОВ_СТРОКИ]
    return (f"  - гейт: {json.dumps(имя, ensure_ascii=False)}\n    карточка: {карточка}\n"
            f"    заведено: \"{сегодня}\"\n    срок: \"{сегодня + timedelta(days=СРОК_КАРАНТИНА_ДНЕЙ)}\"\n"
            f"    причина: {json.dumps(причина, ensure_ascii=False)}\n")


# Якорь списка: «карантин:» с пустым списком или без него, комментарий в конце строки допустим.
ЯКОРЬ_КАРАНТИНА = re.compile(r"^карантин:\s*(\[\])?\s*(#.*)?$", re.MULTILINE)


def _вставить_в_карантин(текст: str, вставка: str) -> str:
    """Вставка сразу после блока списка под `карантин:`: комментарии и записи копии — на местах.
    Нет якоря — ключ дописывается в конец."""
    якорь = ЯКОРЬ_КАРАНТИНА.search(текст)
    if not якорь:
        return текст.rstrip("\n") + ("\n" if текст.strip() else "") + "карантин:\n" + вставка
    строки = текст.splitlines(keepends=True)
    номер = текст.count("\n", 0, якорь.start())
    if якорь.group(1):   # пустой список `[]` становится блоком
        строки[номер] = "карантин:" + (f" {якорь.group(2)}" if якорь.group(2) else "") + "\n"
    конец = номер + 1
    for след in range(номер + 1, len(строки)):
        if строки[след][:1] in (" ", "\t", "-") and строки[след].strip():
            конец = след + 1
        elif строки[след].strip() and not строки[след].startswith("#"):
            break
    if not строки[конец - 1].endswith("\n"):
        строки[конец - 1] += "\n"
    return "".join(строки[:конец]) + вставка + "".join(строки[конец:])


def _просрочка(запись: dict) -> str:
    """Почему старая запись карантина больше не прикрывает гейт (пусто — прикрывает): суд
    карантина — gates-quarantine.py defect, свой набор правил здесь разошёлся бы с ним."""
    спека = importlib.util.spec_from_file_location("gates_quarantine", КОРЕНЬ / "scripts" / "gates-quarantine.py")
    суд = importlib.util.module_from_spec(спека)
    спека.loader.exec_module(суд)
    return суд.defect(запись, datetime.now().date(), {str(запись.get("карточка"))}, [])


def _в_карантин_копии(прочие: dict, коммит: str) -> tuple:
    """Прочие новые красные → записи в карантин копии на одну карточку → ({имя: карточка}, беды).

    Файл — живая настройка копии: записи вставляются текстом после списка, комментарии и
    свои записи копии остаются. Нет карточки — нет записи: карантин без карточки суд
    карантина всё равно назвал бы бедой. Нечитаемый файл не переписывается."""
    путь = _файл_карантина()
    try:
        текст = путь.read_text(encoding="utf-8") if путь.is_file() else "карантин:\n"
        записи = (yaml.safe_load(текст) or {}).get("карантин") or []
    except (yaml.YAMLError, OSError) as беда:
        return {}, [f"{путь.name} — {str(беда).splitlines()[0]}"]
    есть = {з.get("гейт"): з for з in записи}
    карточки, беды, новые = {}, [], {}
    for имя, причины in прочие.items():
        старая = есть.get(имя)
        просрочка = _просрочка(старая) if старая else ""
        if просрочка:
            беды.append(f"{имя} — запись карантина просрочена ({просрочка}): прикрытия нет")
        elif старая:
            карточки[имя] = str(старая.get("карточка"))
        else:
            новые[имя] = причины
    if not новые:
        return карточки, беды
    try:
        карточка = _завести_карточку(коммит, новые)
        вставка = "".join(_запись_карантина(имя, карточка, причины) for имя, причины in новые.items())
        итог = _вставить_в_карантин(текст, вставка)
        после = (yaml.safe_load(итог) or {}).get("карантин") or []
        if len(после) != len(записи) + len(новые):
            raise OSError(f"счёт записей {len(записи)} → {len(после)}, ждали {len(записи) + len(новые)}")
        путь.write_text(итог, encoding="utf-8")
    except (OSError, subprocess.SubprocessError, yaml.YAMLError) as беда:
        return карточки, [*беды, *(f"{имя} — {str(беда).splitlines()[0]}" for имя in новые)]
    return {**карточки, **{имя: карточка for имя in новые}}, беды


# Код двери evolution-net.py «нет клона, ключа или роли отправителя» (NOT_READY): не тревога.
ДВЕРЬ_НЕ_ГОТОВА = 4
# Потолок записи — EVOLUTION_MAX_ENTRY_BYTES двери; здесь его умолчание и запас на строку «обрезано».
ПОТОЛОК_ЗАПИСИ_УМОЛЧАНИЕ = 16384
ЗАПАС_НА_ОБРЕЗАНО = 200


def _влезть_в_потолок(текст: str) -> str:
    """Строки с конца до потолка двери; в записи — «обрезано N строк», полный текст лежит в архиве."""
    потолок = int(конф_модуль.конфиг(конф_модуль.путь_harness_conf()).get("EVOLUTION_MAX_ENTRY_BYTES")
                  or ПОТОЛОК_ЗАПИСИ_УМОЛЧАНИЕ) - ЗАПАС_НА_ОБРЕЗАНО
    строки = текст.splitlines()
    убрано = 0
    while len("\n".join(строки).encode("utf-8")) > потолок and len(строки) > 1:
        строки.pop()
        убрано += 1
    хвост = f"\n\nобрезано {убрано} строк, полный текст — в архиве прогона" if убрано else ""
    return "\n".join(строки) + хвост + "\n"


def _зов_двери(команда: list, *доводы: str) -> subprocess.CompletedProcess:
    return subprocess.run([*команда, *доводы], capture_output=True, text=True, timeout=120,
                          stdin=subprocess.DEVNULL)


def _послать_находку(текст: str, коммит: str, архив: Path, исход: str = "ok", суть: str = "") -> str:
    """Отчёт обновления в сеть эволюции настоящей дверью: --находка <файл> → sha → --отправить sha.

    Пусто при успехе, иначе слово об отказе. Полный текст ложится в архив прямого прогона
    до отправки: отказ двери не теряет находку. Имя записи проходит FILE_FORM двери; время
    в нём — потому что то же имя дверь принимает только дописью, а повторный прогон законен.
    Исход — ok | rollback | not-started."""
    дверь = os.environ.get("HARNESS_EVOLUTION_FINDING")
    команда = [дверь] if дверь else [sys.executable, str(КОРЕНЬ / "scripts" / "evolution-net.py")]
    сейчас = datetime.now()
    # Суть в имени: красные, укладка, правки и отчёт одного прогона ложатся в одну секунду.
    файл = архив / f"{сейчас:%Y-%m-%d}-update-{коммит[:7]}-{суть + '-' if суть else ''}{сейчас:%H%M%S}-{исход}.md"
    try:
        архив.mkdir(parents=True, exist_ok=True)   # отказ до первой записи раскладчика оставляет архив без каталога
        (архив / f"полный-текст-{файл.name}").write_text(текст, encoding="utf-8")
        # Своё имя в путях архивов судья следов установки двери не пускает; копию называет путь записи.
        имя = конф_модуль.конфиг().get("PROJECT_NAME", "")
        файл.write_text(_влезть_в_потолок(текст.replace(имя, "<копия>") if имя else текст), encoding="utf-8")
        готово = _зов_двери(команда, "--находка", str(файл))
        if готово.returncode == 0:
            sha = (готово.stdout.strip().splitlines() or [""])[-1]
            if not sha:
                return f"находка не отправлена: дверь не назвала sha; текст — {файл}"
            готово = _зов_двери(команда, "--отправить", sha)
    except (OSError, subprocess.SubprocessError) as беда:
        return f"находка не отправлена: {беда}"
    if готово.returncode == 0:
        return ""
    if готово.returncode == ДВЕРЬ_НЕ_ГОТОВА:
        return f"находка не отправлена: у установки нет сети или роль не шлёт отчётов; текст — {файл}"
    строки = [с.strip() for с in (готово.stderr or готово.stdout).splitlines() if с.strip()]
    return f"находка не отправлена: {строки[-1] if строки else 'вывода нет'}"


def _patch_to_builder(каталог: Path, база: str) -> None:
    """Правки копии в пакете — строителю патчем-находкой; отказ двери обновление не роняет."""
    журналы = Path(конф_модуль.log_dir())
    строка = copy_edit_patch.send_once(каталог, база, журналы, lambda текст: _послать_находку(
        текст, база, журналы / "патчи-копии", суть="copy-edits-patch"))
    if строка:
        print(строка)


def _текст_правок(прежний: str, коммит: str, пути: list, каталог: Path, с_диска: dict) -> str:
    """Находка: правки копии в коде харнеса, уступившие обновлению, — дифф к прежней версии."""
    дифф = "".join("".join(difflib.unified_diff(
        (_содержимое(прежний, п, каталог) or "").splitlines(True), (с_диска[п] or "").splitlines(True),
        f"a/{п}", f"b/{п}")) for п in пути)
    return (f"# Обновление {прежний[:7]} → {коммит[:7]}: правки копии в коде харнеса\n\n"
            f"Поставлено по обновлению; прежний вид — в архиве раскладки, папка {ПАПКА_ПРАВОК}.\n\n"
            f"```diff\n{дифф}```\n")


def _report_install(result: dict, before: str, said: list, minutes: int) -> str:
    """Отчёт хозяину после КАЖДОЙ постановки (слово владельца 09.12): блок YAML для счёта
    «встало от каждой копии» и сказанное владельцу. → слово об отказе двери или пусто."""
    layout, root_gaps = result.get("коммит укладки") or {}, result.get("root-часть")
    new_reds = sorted({**(result.get("прочие новые красные") or {}), **(result.get("причины новых красных") or {})})
    clean = layout.get("ок", True) and not root_gaps and not new_reds
    verdict = (("встало" if clean else "частично") if result.get("поставлено")
               else "откат" if result.get("откат") else "не поставлено")
    data = {"отчёт-установки": 1,
            "до": (before or "")[:7], "после": (result.get("коммит") or "")[:7],
            "время": datetime.now().astimezone().isoformat(timespec="seconds"), "минут": minutes,
            "итог": verdict, "беда": result.get("беда"), "проверки": result.get("проверки"), "новые красные": new_reds,
            "коммит укладки": {k: layout.get(k) for k in ("ок", "незакоммичено", "беда")} if layout else None,
            "root-часть": root_gaps, "root-акт хозяина": result.get("довезти"),
            "ключи настроек": result.get("ключи настроек"),
            "находка": result.get("находка") or None}
    if result.get("ключ выпуска"):
        data["ключ выпуска"] = result["ключ выпуска"]
    if result.get("раскладка"):
        data["раскладка"] = result["раскладка"]
    text = (f"# Отчёт установки: {data['до']} → {data['после'] or '—'}, {verdict}\n\n```yaml\n"
            + yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
            + "```\n\n## Сказано владельцу\n\n" + "".join(f"- {line}\n" for line in said))
    outcome = "ok" if result.get("поставлено") else "rollback" if result.get("откат") else "not-started"
    commit = result.get("коммит") or result.get("откачено") or before or "0" * 7
    archive = Path(result.get("архив раскладки") or Path(конф_модуль.log_dir()) / "отчёты-установки")
    return _послать_находку(text, commit, archive, outcome, "report")


def _текст_находки(прежний: str, коммит: str, исход: str, красные: dict) -> str:
    """Находка: версии, исход, каждая красная и до пяти строк её причины."""
    блоки = [f"## {имя}\n" + "".join(f"- {с}\n" for с in строки[:СТРОК_ПРИЧИНЫ] or ["вывода нет"])
             for имя, строки in красные.items()]
    return (f"# Обновление {прежний[:7]} → {коммит[:7]}: новые красные\n\nИсход: {исход}.\n\n"
            + "\n".join(блоки))


# Обычные ворота (без --всё) на свежей 4-ядерной машине шли 44–58 мин: предел —
# данные установки, а не число в коде.
ПРЕДЕЛ_ВОРОТ_УМОЛЧАНИЕ = 5400
# Ключ — пол, а не потолок: у копии сети 15.11.2026 полный прогон шёл 1,5–2,5 ч, и
# 5400 с образца обрывали ворота после обновления — откат. Ворота новой версии бывают
# длиннее прежних: запас к стене прошлого законченного полного прогона этой установки.
ЗАПАС_ПРЕДЕЛА = 1.5


def предел_ворот() -> int:
    значение = конф_модуль.конфиг(конф_модуль.путь_harness_conf()).get("UPDATE_GATES_TIMEOUT_SEC", "")
    ключ = int(значение) if str(значение).isdigit() else ПРЕДЕЛ_ВОРОТ_УМОЛЧАНИЕ
    прошлый = _последний_полный_прогон()
    стена = 0 if прошлый is None else (прошлый[1] - прошлый[0]).total_seconds()
    return max(ключ, math.ceil(ЗАПАС_ПРЕДЕЛА * стена))


def слова_о_пределе_ворот() -> str:
    return (f"предел {предел_ворот()} с — ключ UPDATE_GATES_TIMEOUT_SEC в harness.conf "
            f"или {ЗАПАС_ПРЕДЕЛА:g} × прошлый полный прогон ворот, что больше")


def журнал_ворот() -> Path:
    """Ход ворот постановки: «до» и «после» идут по очереди под замком постановки."""
    журнал = Path(конф_модуль.log_dir()) / "update-gates.log"
    журнал.parent.mkdir(parents=True, exist_ok=True)
    return журнал


def _ворота_в_журнал(журнал: Path, предел: int, только: frozenset = None) -> bool:
    """gates.sh своей группой, вывод в журнал по мере хода → дошли ли в срок.

    Вывод в файл, а не в память: копия сети 14.11.2026 ждала ворота
    30 мин и не видела ни строки. По пределу убивается вся группа: проверки,
    пережившие ворота, жгли бы процессор и писали бы в журнал следующего прогона."""
    свой_журнал = журнал.parent / "update-gates-timing"
    свой_журнал.mkdir(exist_ok=True)
    with open(журнал, "w", encoding="utf-8") as вывод, subprocess.Popen(
            ["bash", str(КОРЕНЬ / "scripts" / "gates.sh"),
             *(["--только", "|".join(sorted(только))] if только else [])], stdout=вывод, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, start_new_session=True,
            env={**os.environ, "GATES_TIMING_DIR": str(свой_журнал),
                 # Свой сторож gates.sh (GATES_RUN_TIMEOUT_SEC) иначе оборвал бы прогон раньше.
                 "GATES_RUN_TIMEOUT_SEC": str(предел)}) as proc:
        try:
            proc.wait(timeout=предел)
            return True
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            return False


ЖУРНАЛЫ_ЭТАПОВ = {"до": "update-gates-before.log", "после": "update-gates.log",
                  "хвост": "update-gates-tail.log", "повтор": "update-gates-retry.log"}


def прогнать_ворота(только: frozenset = None, этап: str = None) -> Counter | None:
    """Самопроверка харнеса: счёт красных имён. Код возврата не судим: жёлтые
    проверки в него не входят. Оборванный пределом прогон — не прочитанный
    итог, то есть None. `только` — набор имён: ворота идут им, а не полным
    прогоном. У каждого этапа постановки свой журнал хода, чтобы следующий
    прогон не затирал предыдущий; без довода этапа выборка — «до», полный — «после»."""
    этап = этап or ("до" if только else "после")
    журнал = журнал_ворот().with_name(ЖУРНАЛЫ_ЭТАПОВ[этап])
    набор = f"этап «{этап}», {len(только)} проверок; " if только else ""
    print(f"[обновление] ворота идут ({набор}{слова_о_пределе_ворот()}); ход — в {журнал}")
    if not _ворота_в_журнал(журнал, предел_ворот(), только):
        return None
    return красные_из_вывода(журнал.read_text(encoding="utf-8", errors="replace"))


# Основа «красных до» — прошлый полный прогон ворот этой установки (ночной или
# ручной), а не свой прогон перед постановкой: владелец 14.11.2026 на копии сети —
# «пару часов была проверка, потом раскатка, а потом самопроверка». Релиз уже
# прошёл полные ворота у хозяина перед публикацией. Прогоны самой постановки
# пишут свой журнал (update-gates-timing): красные откаченной версии иначе стали
# бы основой следующей попытки, и битый релиз встал бы со второго раза.
СВЕЖЕСТЬ_ОСНОВЫ = timedelta(days=7)
# Итог ворот пишется сразу за последней проверкой прогона: так прогон
# узнаётся законченным, а не оборванным.
ЗАЗОР_ИТОГА = timedelta(minutes=5)
ПОЛНЫЕ_РЕЖИМЫ = ("обычный", "всё")


def _строки_jsonl(путь: Path) -> list:
    try:
        текст = путь.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    строки = []
    for строка in текст.splitlines():
        with contextlib.suppress(ValueError):
            строки.append(json.loads(строка))
    return [с for с in строки if isinstance(с, dict)]


def _время(запись: dict):
    """Время записи журнала с поясом; без пояса или битое — None: записи
    без пояса с поясными не сравнить."""
    try:
        когда = datetime.fromisoformat(str(запись.get("ts")))
    except ValueError:
        return None
    return когда if когда.tzinfo else None


def _начало_прогона(прогон: str):
    """Метка прогона gates.sh — «<время начала> <pid>»; без пояса или битая — None."""
    return _время({"ts": str(прогон).split(" ")[0]})


def _прогоны_проверок(записи: list) -> dict:
    """Прогон → (начало, время последней проверки, счёт красных имён). Соло-перепрогон
    красной не считается: имя уже сосчитано общим прогоном."""
    прогоны = {}
    for запись in записи:
        данные = запись.get("data") or {}
        когда = _время(запись)
        if (запись.get("event") != "gate.check" or not данные.get("run") or когда is None
                or данные.get("solo")):
            continue
        начало, последняя, красные = прогоны.get(
            данные["run"], (_начало_прогона(данные["run"]) or когда, когда, Counter()))
        if запись.get("outcome") != "ok":
            красные[данные.get("name")] += 1
        прогоны[данные["run"]] = (min(начало, когда), max(последняя, когда), красные)
    return прогоны


def _последний_полный_прогон(сейчас=None) -> tuple | None:
    """(начало, конец, красные) последнего законченного полного прогона ворот не старше
    СВЕЖЕСТЬ_ОСНОВЫ; None — такого нет."""
    журналы = Path(конф_модуль.log_dir())
    сейчас = сейчас or datetime.now().astimezone()
    итоги = [_время(и) for и in _строки_jsonl(журналы / "ворота-итог.jsonl")
             if и.get("режим", "обычный") in ПОЛНЫЕ_РЕЖИМЫ and _время(и)]
    законченные = [прогон for прогон
                   in _прогоны_проверок(_строки_jsonl(журналы / "gates-timing.jsonl")).values()
                   if сейчас - прогон[1] <= СВЕЖЕСТЬ_ОСНОВЫ
                   and any(timedelta(0) <= итог - прогон[1] <= ЗАЗОР_ИТОГА for итог in итоги)]
    return max(законченные, key=lambda прогон: прогон[1]) if законченные else None


@dataclass
class BaseChoice:
    """Основа «красных до»: reds None — основы нет, тогда reason — почему."""
    reds: Counter | None = None
    sha: str = ""
    when: datetime | None = None
    reason: str = ""
    service: bool = False


def _base_reason(итог: dict, прогоны: dict, project: Path, сейчас) -> str:
    """Почему строка итога не годится в основу; пусто — годится."""
    когда = _время(итог)
    if сейчас - когда > СВЕЖЕСТЬ_ОСНОВЫ:
        return "старше 7 суток"
    sha = str(итог.get("sha") or "")
    if not sha or _гит("merge-base", "--is-ancestor", sha, "HEAD", где=project).returncode != 0:
        return "sha вне линии HEAD"
    if _base_run(итог, прогоны, когда) is None:
        return "прогон не найден"
    return ""


def _base_run(итог: dict, прогоны: dict, когда):
    """Прогон строки итога: по id; у строки без id — по зазору времени (старый gates.sh)."""
    if итог.get("прогон"):
        return прогоны.get(итог["прогон"])
    рядом = [п for п in прогоны.values() if timedelta(0) <= когда - п[1] <= ЗАЗОР_ИТОГА]
    return max(рядом, key=lambda п: п[1]) if рядом else None


def _service_only(project: Path, sha: str) -> bool:
    """Разница от sha до рабочего дерева пуста или служебна — как gates_clean_at_end:
    судья служебности без ключа DAEMON_OWNED_PATHS пустую разницу служебной не зовёт."""
    if (_гит("rev-parse", "HEAD", где=project).stdout.strip() == sha
            and not _гит("status", "--porcelain", где=project).stdout.strip()):
        return True
    done = subprocess.run([sys.executable, str(КОРЕНЬ / "scripts" / "service-only-diff.py"), sha,
                           "--под", "память/"], cwd=str(project), capture_output=True, timeout=120)
    return done.returncode == 0


def choose_base(project: Path, сейчас=None) -> BaseChoice:
    """Основа по sha итога ворот и HEAD проекта. Свежайшая строка обычно — ворота ПОСЛЕ
    прошлой постановки: их проверок в журнале прогонов нет, поэтому отказ одной строки
    не кончает поиск; причина отказа — у свежайшей."""
    журналы = Path(конф_модуль.log_dir())
    сейчас = сейчас or datetime.now().astimezone()
    итоги = sorted((и for и in _строки_jsonl(журналы / "ворота-итог.jsonl")
                    if и.get("режим", "обычный") in ПОЛНЫЕ_РЕЖИМЫ and _время(и)),
                   key=_время, reverse=True)
    if not итоги:
        return BaseChoice(reason="нет итога")
    прогоны = _прогоны_проверок(_строки_jsonl(журналы / "gates-timing.jsonl"))
    первая = ""
    for итог in итоги:
        причина = _base_reason(итог, прогоны, project, сейчас)
        if not причина:
            sha = str(итог["sha"])
            # Ворота шли по грязному дереву: их красные — не красные sha; правку могли
            # с тех пор убрать, и пустая разница сейчас не делает основу верной.
            return BaseChoice(reds=Красные(_base_run(итог, прогоны, _время(итог))[2]), sha=sha,
                              when=_время(итог),
                              service=итог.get("чисто") is not False and _service_only(project, sha))
        первая = первая or причина
    return BaseChoice(reason=первая)


class _ВоротаЭтапов:
    """Умолчание `проверить`: этап ставит постановка, от него зависит журнал хода."""
    этап = "до"

    def __call__(self, только=None):
        return прогнать_ворота(только, self.этап)


def _этап(проверить, имя: str) -> None:
    if isinstance(проверить, _ВоротаЭтапов):
        проверить.этап = имя


def _простить_флейки(проверить, красные_после, красные_до) -> list:
    """Новые красные прогона «после» гоняются ещё раз, один раз и только они.

    Зелёная при повторе (не хуже, чем было до) — флейк: из счёта «после» она уходит, отката
    не даёт. Красная и при повторе остаётся как была. Повтор не дал итога — не прощаем ничего."""
    новые = красные_после - красные_до
    if not новые:
        return []
    _этап(проверить, "повтор")
    повтор = проверить(только=frozenset(новые))
    if повтор is None:
        return []
    флейки = sorted(имя for имя in новые if повтор[имя] <= красные_до[имя])
    for имя in флейки:
        красные_после[имя] = повтор[имя]
    красные_после += Counter()   # нулевые счёты уходят, тип и причины остаются
    if флейки:
        print(f"[обновление] флейки — красные в прогоне «после», зелёные при повторе, не новые: "
              f"{', '.join(флейки)}")
    return флейки


@contextlib.contextmanager
def _замок_постановки():
    """Одна постановка за раз: два прогона ворот разом откатывают друг друга
    под запись версии. Держится до конца постановки; дочерние процессы его не
    наследуют (close_fds)."""
    лок = Path(конф_модуль.log_dir()) / "locks" / "update.lock"
    лок.parent.mkdir(parents=True, exist_ok=True)
    with open(лок, "a+") as файл:
        try:
            fcntl.flock(файл, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(файл, fcntl.LOCK_UN)


def поставить(*, разложить=None, перезапустить=None, проверить=None,
              сказать=None, спросить=None, reset_own=False, host=None,
              сверить_корень=None, despite_reds=False, выбрать_хвост=None) -> dict:
    """Поставить обновление под замком постановки; занят — отказ словами.

    `despite_reds` — слово владельца: новые красные главных проверок не откатывают,
    а уходят в карантин копии вместе с прочими."""
    сказать = сказать or (lambda текст: None)
    with _замок_постановки() as взят:
        if not взят:
            причина = "уже идёт другая постановка обновления"
            сказать(f"Обновление не поставлено: {причина}")
            return {"поставлено": False, "беда": причина}
        if _последняя_постановка()[1].get(UNFINISHED):
            # Новую — следующим запуском: откат кладёт на диск прежний код обновлятора,
            # и постановка тем же процессом смешала бы его с кодом в памяти.
            откат = _rollback_guarded(разложить or _lay_out_and_sweep,
                                      перезапустить or _перезапустить_службы, сказать)
            return {"поставлено": False, "беда": откат.get("беда") or "прошлая постановка была оборвана и откачена"}
        return _поставить_под_замком(разложить=разложить, перезапустить=перезапустить,
                                     проверить=проверить, сказать=сказать, спросить=спросить,
                                     reset_own=reset_own, host=host,
                                     сверить_корень=сверить_корень, despite_reds=despite_reds,
                                     выбрать_хвост=выбрать_хвост or select_tail)


UNFINISHED = "не закончена"
RECORD_NAME = "постановка.json"
UNFINISHED_SUFFIX = ".не-закончена.json"
UNREADABLE_SUFFIX = ".не-читается"
HIDDEN_CGROUP = "cgroup скрыта"
HIDDEN_CGROUP_WORDS = (" Вероятная причина обрыва: обновление не видит, из какой службы запущен его процесс "
                       "(cgroup скрыта), и перезапуск диспетчера оборвал его. Из канала так будет каждый раз; "
                       "по расписанию или из терминала обновление встаёт.")


def _unfinished_file(архив: Path) -> Path:
    """Рядом с архивом, а не в нём: каталог архива создаёт только дверь укладки."""
    return архив.with_name(архив.name + UNFINISHED_SUFFIX)


def _записать_постановку(архив: Path, запись: dict) -> str:
    """Запись, по которой откатывает команда отката. → беда или пусто.

    С меткой UNFINISHED ложится рядом с архивом до первого изменения пакета: обрыв в любом месте
    оставляет её, `--сверить` его видит, откат возвращает. Итоговая — `постановка.json` в архиве; она
    закрывает незаконченную и тогда, когда не легла сама: постановка дошла до конца, и старт
    диспетчера не должен откатить вставшую версию."""
    файл = _unfinished_file(архив) if запись.get(UNFINISHED) else архив / RECORD_NAME
    try:
        файл.parent.mkdir(parents=True, exist_ok=True)
        черновик = файл.with_name(f"{файл.name}.tmp")
        with open(черновик, "w", encoding="utf-8") as поток:
            поток.write(json.dumps(запись, ensure_ascii=False, indent=2) + "\n")
            поток.flush()
            os.fsync(поток.fileno())   # перезагрузка посреди постановки оставила бы пустой файл
        os.replace(черновик, файл)
        неудача = ""
    except OSError as беда:
        print(f"[обновление] {файл.name} не записана: {беда}")
        неудача = str(беда)
    if not запись.get(UNFINISHED):
        _close_record(архив)
    return неудача


def _close_record(архив: Path) -> None:
    """Постановка дошла до итога или откачена: незаконченной записи больше нет."""
    _unfinished_file(архив).unlink(missing_ok=True)


def _последняя_постановка() -> tuple:
    """(архив, запись) последней постановки по времени файла; нет — (None, {}).

    Незаконченная, которую не прочесть, — запись с одной меткой, без версий: пропуск выдал бы
    оборванную установку за последнюю версию."""
    лучшая = None
    try:
        архивы = _layout_root()
    except LookupError:   # каталог копий не задан: постановка без копии не начинается, записи быть не может
        return None, {}
    for файл in (*архивы.glob(f"*/{RECORD_NAME}"), *архивы.glob(f"*{UNFINISHED_SUFFIX}")):
        try:
            метка = файл.stat().st_mtime_ns
        except OSError:   # закрыта между списком и чтением
            continue
        try:
            запись = json.loads(файл.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            запись = None
        if not isinstance(запись, dict):
            if not файл.name.endswith(UNFINISHED_SUFFIX):
                continue
            запись = {UNFINISHED: True}
        if лучшая is None or метка > лучшая[0]:
            архив = файл.parent if файл.name == RECORD_NAME else файл.with_name(файл.name.removesuffix(UNFINISHED_SUFFIX))
            лучшая = (метка, архив, запись)
    return (лучшая[1], лучшая[2]) if лучшая else (None, {})


def откатить_последнюю(*, разложить=None, перезапустить=None, сказать=None) -> dict:
    """Откатить последнюю постановку по записи в её архиве, под замком постановки.

    Пакет должен стоять на её коммите: иначе откат ударил бы по чужим правкам.
    Не вышло — отказ словами, пакет не тронут."""
    сказать = сказать or (lambda текст: None)
    with _замок_постановки() as взят:
        if not взят:
            return _отказ_отката("уже идёт другая постановка обновления", сказать)
        return _rollback_guarded(разложить or _lay_out_and_sweep,
                                 перезапустить or _перезапустить_службы, сказать)


def roll_back_interrupted(say) -> dict | None:
    """Откат по зову сторожа → итог; None — оборванной уже нет. Метка перечитывается под замком: между ответом
    «оборвана» и этим зовом другой процесс мог откатить сам, и последней стала исправная версия."""
    with _замок_постановки() as free:
        if not free or not _последняя_постановка()[1].get(UNFINISHED):
            print("[обновление] оборванной постановки уже нет — откатывать нечего")
            return None
        return _rollback_guarded(_lay_out_and_sweep, _перезапустить_службы, say)


def _rollback_guarded(lay, restart, say) -> dict:
    """Откат, чьё исключение доходит до владельца. Запись остаётся: пакет мог не вернуться."""
    try:
        return _откатить_под_замком(lay, restart, say)
    except Exception as trouble:
        traceback.print_exc()
        return _отказ_отката(f"исключение {type(trouble).__name__}: {trouble}", say)


def _lay_previous(lay, archive: Path, forward: Path) -> tuple:
    """Раскладка отката → (исход, слова владельцу о прерванной). Исключение — неудача раскладки: оно не смеет оставить
    откат без записи, вести и перезапуска."""
    try:
        return lay(archive=archive, rollback_of=forward)[0], ""
    except Exception as trouble:
        words = f"раскладка отката прервана: {type(trouble).__name__}: {trouble}"
        print(f"[обновление] {words}", file=sys.stderr)
        return False, f" Внимание: {words}."


def _paths_laid(record: dict, previous: str, new: str) -> list:
    """Пути коммита укладки оборванной постановки. Обрыв между коммитом и записью путей
    узнаётся по теме HEAD проекта; коммита не было — пусто."""
    project = _layout_project()[0]
    if "уложено" in record:
        return record["уложено"]
    if _гит("log", "-1", "--format=%s", где=project).stdout.strip() != _layout_subject(previous, new):
        return []
    named = _гит("show", "--name-only", "--no-renames", "--format=", "-z", "HEAD", где=project).stdout
    return [path for path in named.split("\0") if path]


def _layout_subject(previous: str, new: str) -> str:
    return f"Укладка харнеса {previous[:7]} → {new[:7]}"


def _отказ_отката(причина: str, сказать) -> dict:
    сказать(f"Откат не сделан: {причина}")
    return {"откат удался": False, "беда": причина}


def _откатить_под_замком(разложить, перезапустить, сказать) -> dict:
    каталог = пакет()
    архив, запись = _последняя_постановка()
    if архив is None:
        return _отказ_отката("записи о постановке обновления нет — откатывать нечего", сказать)
    прежний, коммит = str(запись.get("прежний") or ""), str(запись.get("коммит") or "")
    стоит = _гит("rev-parse", "HEAD", где=каталог).stdout.strip()
    откатный = архив.with_name(архив.name + ROLLBACK_SUFFIX)
    оборвана = bool(запись.get(UNFINISHED))
    if оборвана and not (прежний and коммит):
        файл = _unfinished_file(архив)
        отложена = файл.with_name(файл.name + UNREADABLE_SUFFIX)
        os.replace(файл, отложена)   # на месте она заперла бы обновления навсегда
        return _отказ_отката("обновление оборвалось на середине, а его запись не читается: какая версия была "
                             f"прежней, неизвестно. Пакет на {стоит[:7]}, проект мог остаться между версиями — "
                             f"раскладку надо повторить. Запись отложена: {отложена}", сказать)
    if not прежний or not коммит:
        return _отказ_отката(f"запись постановки {архив.name} без версий", сказать)
    if оборвана:
        # Обрыв возможен и между сбросом пакета и слиянием, и посреди самого отката.
        на_месте = стоит == прежний or _гит("merge-base", "--is-ancestor", стоит, коммит, где=каталог).returncode == 0
        if os.path.lexists(откатный):
            откатный = _layout_archives()[1]
    else:
        на_месте = стоит == коммит and not os.path.lexists(откатный)
    if not на_месте:
        if оборвана:   # пакет увели руками: запись иначе держала бы `--сверить` на коде 4 навсегда
            _close_record(архив)
        return _отказ_отката(f"последняя постановка ({коммит[:7]}) уже не стоит: пакет на {стоит[:7]}", сказать)
    if _занят_выкат():
        return _отказ_отката("идёт выкат — откат подождёт", сказать)
    копия = _снять_копию(каталог)
    if копия is None:
        return _отказ_отката("копия не снята — пакет не тронут", сказать)
    сброшен = _гит("reset", "--hard", прежний, где=каталог)
    if сброшен.returncode != 0:
        return _отказ_отката(f"пакет не вернулся на {прежний[:7]}: "
                             f"{(сброшен.stderr or сброшен.stdout).strip()}", сказать)
    записать_версию(прежний)
    начало = f"Обновление {коммит[:7]} откачено"
    уложено = None
    if оборвана:
        начало = f"Обновление {коммит[:7]} оборвалось на середине и откачено"
        уложено = _paths_laid(запись, прежний, коммит)
        _вернуть_из_копии(Path(запись["копия"]), каталог, запись["вернуть"])
        if layout_journal.read_journal(архив) == (None, None):
            _close_record(архив)
            сказать(f"{начало}: пакет возвращён на {прежний[:7]}, проект не тронут. Копия до отката: {копия}.")
            return {"откат удался": True, "откат": прежний, "откачено": коммит, "копия": str(копия)}
    откат_разложен, прервана = _lay_previous(разложить, откатный, архив)
    слова, исход = _rollback_report(архив, откатный, откат_разложен)
    слова += прервана + _commit_rollback(коммит, прежний, откатный, laid=уложено)
    if оборвана:
        слова += HIDDEN_CGROUP_WORDS if запись.get(HIDDEN_CGROUP) else ""
        clear_rotation_request()
        # Запись — до перезапуска и при любом итоге раскладки: диспетчер при старте ищет оборванную,
        # и незакрытая пустила бы откат по кругу. Неудача названа владельцу словами.
        _close_record(архив)
    сказать(f"{начало}: откат на {прежний[:7]}. Копия до отката: {копия}."
            f"{слова}{_слова_о_снятом_crontab(откатный)}{_слова_о_снятом_конфиге(откатный)}{_слова_о_снятых_юнитах(откатный)}")
    # После вести: своя служба, не узнанная по cgroup, убивает откат здесь.
    перезапустить()
    return {"откат удался": True, "откат": прежний, "откачено": коммит, "копия": str(копия),
            "архив отката": str(откатный), "откат разложен": bool(откат_разложен),
            "откат по журналу": исход}


def _count_own_commits(каталог: Path, public: str) -> int | None:
    """Сколько коммитов пакета нет в публичном; 0 — пакет просто позади.
    None — git не ответил: считать «своих нет» значило бы стереть их сбросом."""
    ancestor = _гит("merge-base", "--is-ancestor", "HEAD", public, где=каталог)
    if ancestor.returncode == 0:
        return 0
    if ancestor.returncode != 1:
        return None
    count = _гит("rev-list", "--count", "HEAD", f"^{public}", где=каталог)
    if count.returncode != 0 or not count.stdout.strip().isdigit():
        return None
    return int(count.stdout.strip())


# Отказ уходит владельцу в канал: двадцать своих коммитов длиннее экрана.
OWN_COMMITS_LISTED = 10


def _own_commits_lines(каталог: Path, public: str) -> list:
    """«sha тема» своих коммитов пакета — тех, которых нет в публичном."""
    вышло = _гит("log", "--format=%h %s", "HEAD", f"^{public}", где=каталог)
    return [с for с in вышло.stdout.splitlines() if с.strip()] if вышло.returncode == 0 else []


def _own_commits_words(каталог: Path, public: str) -> str:
    строки = _own_commits_lines(каталог, public)
    if not строки:
        return ""
    остаток = len(строки) - OWN_COMMITS_LISTED
    хвост = f"; и ещё {остаток}" if остаток > 0 else ""
    return f" Свои коммиты: {'; '.join(строки[:OWN_COMMITS_LISTED])}{хвост}."


def _branch_exists(каталог: Path, name: str) -> bool:
    return _гит("show-ref", "--verify", "--quiet", f"refs/heads/{name}",
                где=каталог).returncode == 0


def _save_own_and_reset(каталог: Path, прежний: str, public: str,
                        host: str | None) -> tuple[str | None, int | None, str | None]:
    """Свои коммиты пакета → ветка-страховка, и только затем пакет встаёт на
    публичный коммит; своих нет — ничего не делает. → (имя | None, число своих | None, причина отказа | None):
    при отказе пакет остался на своём коммите (И-1).

    Число считается здесь, прямо перед веткой: коммит, лёгший за время ворот
    «до», уезжает в ветку вместе с прочими.
    Занятое имя не затирается: `git branch` без -f не перезаписывает ветку,
    поэтому гонка за имя кончается отказом git, а не потерей чужой ветки."""
    own_count = _count_own_commits(каталог, public)
    if own_count is None:
        return None, None, "не удалось сосчитать свои коммиты пакета — пакет не тронут"
    if own_count == 0:
        return None, 0, None
    base_name = (f"server-{host or socket.gethostname()}-local-"
                 f"{time.strftime('%Y%m%d-%H%M')}")
    name = base_name
    for suffix in range(2, 102):
        if not _branch_exists(каталог, name):
            created = _гит("branch", name, прежний, где=каталог)
            if created.returncode == 0:
                break
            if not _branch_exists(каталог, name):
                return None, own_count, (f"ветка-страховка {name} не создалась: "
                                         f"{(created.stderr or created.stdout).strip()}")
        name = f"{base_name}-{suffix}"
    else:
        return None, own_count, f"не нашлось свободного имени ветки-страховки от {base_name}"
    count = _гит("rev-list", "--count", name, f"^{public}", где=каталог)
    if count.returncode != 0 or count.stdout.strip() != str(own_count):
        return name, own_count, (f"в ветке-страховке {name} число своих коммитов не сошлось: "
                                 f"{count.stdout.strip() or '?'} вместо {own_count}")
    reset = _гит("reset", "--hard", public, где=каталог)
    if reset.returncode != 0:
        # Отвергнутый на обновлении ссылки reset уже переписал индекс и дерево.
        restored = _гит("read-tree", "--reset", "-u", прежний, где=каталог)
        restore_note = ("" if restored.returncode == 0 else
                        f"; дерево на свой коммит вернуть не удалось: "
                        f"{(restored.stderr or restored.stdout).strip()}")
        return name, own_count, (f"пакет не встал на публичный коммит: "
                                 f"{(reset.stderr or reset.stdout).strip()}{restore_note}")
    return name, own_count, None


def _plural_ru(count: int, one: str, few: str, many: str) -> str:
    if count % 100 in range(11, 15) or count % 10 not in (1, 2, 3, 4):
        return many
    return one if count % 10 == 1 else few


def _commits_word(count: int) -> str:
    return _plural_ru(count, "коммит", "коммита", "коммитов")


def _branch_words(own_count: int, name: str) -> str:
    return (f" Свои правки пакета ({own_count} {_commits_word(own_count)}) сохранены "
            f"в ветке {name}. Они не потеряны, но в новую версию не перенесены.")


def _группа_без_ключа_владельца() -> str:
    """Причина отказа, если канал — группа, а паспорт не знает id владельца.

    Слово владельца в группе судится по from.id против TG_OWNER_ID. id из данных
    установки не выводим: from.id в них мог оставить любой участник группы, и
    вывод сделал бы владельцем первого написавшего. Поэтому — отказ до копии и
    перезапуска, пока владелец не впишет id сам."""
    паспорт = конф_модуль.из_файла(конф_модуль.путь_install_conf())
    канал = str(паспорт.get("TG_CHAT_ID") or "").strip()
    владелец = str(паспорт.get("TG_OWNER_ID") or "").strip()
    if not канал.startswith("-") or (владелец and not владелец.startswith("-")):
        return ""
    return ("канал — группа (TG_CHAT_ID начинается с «-»), а в install.conf нет TG_OWNER_ID: "
            "без него слово владельца в группе не отличить от слова других участников. "
            "Впиши в install.conf строку TG_OWNER_ID=\"<твой id>\" — свой from.id "
            "(числовой id, не отрицательный id группы; его видно в личке с ботом) — "
            "и повтори обновление. Ничего не тронуто")


def _поставить_под_замком(*, разложить, перезапустить, проверить, сказать,
                          спросить=None, reset_own=False, host=None,
                          сверить_корень=None, despite_reds=False, выбрать_хвост=None) -> dict:
    """Поставить обновление: ворота до → копия → пакет вперёд → раскладка → проверка.

    Не прошло — откат на прежний коммит, версия НЕ меняется, владельцу сказано
    словами. Внешние действия приходят доводами: так их подменяет проверка, а
    живая установка получает умолчания.
    """
    разложить = разложить or _lay_out_and_sweep
    перезапустить = перезапустить or _перезапустить_службы
    проверить = проверить or _ВоротаЭтапов()
    спросить = спросить or _спросить_владельца
    сверить_корень = сверить_корень or root_part_gaps
    начало = datetime.now().astimezone()

    каталог = пакет()

    def отказ(причина: str, **ещё) -> dict:
        """Любой отказ доходит до владельца: молчаливо не поставленное
        обновление выглядит как «всё хорошо» (И-4)."""
        сказать(f"Обновление не поставлено: {причина}")
        return {"поставлено": False, "беда": причина, **ещё}

    ответ = спросить_обновления()
    if ответ.get("беда"):
        return отказ(ответ["беда"])
    if not ответ["есть новое"]:
        return {"поставлено": False, "беда": "нового нет"}   # это не беда, молчим
    # Подпись — до всего, что трогает пакет: копия, сброс, слияние.
    беда_подписи = _release_refusal(каталог, ответ)
    if беда_подписи == KEY_TERM_OVER:
        return {"поставлено": False, "беда": беда_подписи}   # хозяину — отчётом установки, владельцу ни слова
    if беда_подписи:
        return отказ(беда_подписи)
    пробел_ключа = _release_key_gap()
    if пробел_ключа:
        print(f"[обновление] ключ выпуска {пробел_ключа}")
    if _занят_выкат():
        return отказ("идёт выкат — обновление подождёт")
    замок = замок_раскладки()
    if замок:
        return отказ(замок)
    беда_ключа = _группа_без_ключа_владельца()
    if беда_ключа:
        return отказ(беда_ключа)

    if _count_own_commits(каталог, ответ["коммит"]) is None:
        return отказ("не удалось сосчитать свои коммиты пакета — пакет не тронут")
    # Секунды до часа ворот: эти строки уронят коммит укладки, и прогон кончится откатом.
    база = _гит("merge-base", "HEAD", ответ["коммит"], где=каталог).stdout.strip() or "HEAD"
    _patch_to_builder(каталог, база)
    перенесены = carry_package_records(каталог, база)
    грязь = copy_edits_dirt(каталог, база, _layout_project()[0])
    прочая = [с for с in грязь if с.split(":", 1)[0] not in перенесены]
    if len(прочая) < len(грязь) and (not прочая or name_words_only(прочая)):
        # Файл пакета — как в базе: свои записи из него уже в слое, а имя продукта валит чистоту.
        for путь in перенесены:
            (каталог / путь).write_text(_содержимое(база, путь, каталог), encoding="utf-8")
        сказать(f"Свои записи копии из реестров пакета перенесены в её слой {copy_layer.layer_dir()}: "
                f"{', '.join(перенесены)}")
        грязь = прочая
    if name_words_only(грязь):
        свой, слова, беда = move_name_words_to_local(каталог, база)
        if беда:
            return отказ(f"слова копии из {NAME_WORDS_PACKAGE} не перенесены в её словарь {свой} "
                         f"(ключ NAME_WORDS_LOCAL): {беда}. Ворота не запускались")
        сказать(f"Слова копии из словаря имён пакета перенесены в её словарь {свой}: "
                f"{', '.join(слова) or 'все уже были там'}")
        грязь = copy_edits_dirt(каталог, база, _layout_project()[0])
    if грязь:
        # Слова переносятся сами, только когда грязь — одни они: при прочей грязи
        # обновление всё равно стоит, и правка пакета до решения владельца лишняя.
        слова = (f" Слова {NAME_WORDS_PACKAGE} — в словарь копии "
                 f"{_соседний('check_file_names', 'check-file-names.py').путь_словаря_копии()} "
                 f"(ключ NAME_WORDS_LOCAL)." if any(с.startswith(f"{NAME_WORDS_PACKAGE}:") for с in грязь)
                 else "")
        return отказ(
            f"правки копии в пакете нарушают чистоту пакета: {'; '.join(грязь[:12])}"
            f"{f' (и ещё {len(грязь) - 12})' if len(грязь) > 12 else ''}. Имя продукта — из "
            f"PRODUCT_ALIASES, id карточки — в трейлер Dev-Map, не в файл.{слова} Ворота не "
            f"запускались, пакет не тронут")

    # Судим РАЗНИЦУ красных: среда живой установки (срок входа, nginx, журналы) даёт
    # красные всегда, «красных 0» не бывает. Основа — ночные ворота по sha: копия коммитит
    # весь день, так что обычное состояние — HEAD ушёл за основу, и тогда до раскладки идёт
    # только набор S (то, что судит откат), а не полный прогон.
    набор_s = check_set_s()
    _этап(проверить, "до")
    выбор = choose_base(_layout_project()[0])
    if выбор.reds is not None:
        основа = (f"основа — ночные ворота {выбор.when:%Y-%m-%d %H:%M} на {выбор.sha[:7]}: "
                  f"красных {sum(выбор.reds.values())}")
        if выбор.service:
            print(f"[обновление] {основа}; ворота до не гоняю")
            красные_до = Красные(выбор.reds)
        elif not набор_s:
            return отказ("набор S пуст (нет update-rollback.yaml и copy-subject-checks.yaml) — "
                         "ворота до обновления гонять нечем, пакет не тронут")
        else:
            print(f"[обновление] {основа}; дерево ушло дальше — поверх гоняю набор S "
                  f"({len(набор_s)} проверок)")
            исход = проверить(только=набор_s)
            красные_до = None if исход is None else Красные(
                Counter({и: n for и, n in выбор.reds.items() if и not in набор_s}) + исход)
    elif not набор_s:
        return отказ(f"основы нет ({выбор.reason}) и набор S пуст (нет update-rollback.yaml и "
                     f"copy-subject-checks.yaml) — ворота до обновления гонять нечем, пакет не тронут")
    else:
        print(f"[обновление] основы нет ({выбор.reason}) — гоняю набор S "
              f"({len(набор_s)} проверок) до обновления")
        красные_до = проверить(только=набор_s)
    if красные_до is None:
        return отказ(f"ворота до обновления не дали итога ({слова_о_пределе_ворот()}) — пакет не тронут")
    # Выкат мог начаться за время прогона, а первая проверка его не видела.
    if _занят_выкат():
        return отказ("идёт выкат — обновление подождёт")

    копия = _снять_копию(каталог)
    if копия is None:
        return отказ("копия не снята — установка не начата")

    forward_archive, rollback_archive = _layout_archives()
    прежний = _гит("rev-parse", "HEAD", где=каталог).stdout.strip()
    # Что здесь правили — знаем ДО слияния: после него отличить правку
    # владельца от пришедшей строки уже нечем.
    исходы = разбор(прежний, ответ["коммит"])
    свои = [п for п in исходы["расхождения"] if п.startswith(ПУТИ_КОДА_ХАРНЕСА)]
    с_диска = {}
    приговоры = {}
    for п in свои:
        файл = каталог / п
        с_диска[п] = файл.read_text(encoding="utf-8", errors="replace") if файл.is_file() else None
        приговоры[п] = litter_verdict(п, _содержимое(прежний, п, каталог), с_диска[п])
    мусор = [п for п, в in приговоры.items() if в == "litter"]
    # Правка копии больше не держит обновление (находка sample-27 05.12: копия стояла на
    # 0.18.0): копия правки — в архив, дифф — к нам находкой, файл — по обновлению.
    свой_код = [п for п in свои if приговоры[п] != "litter"]
    находка_правок = ""
    if свой_код:
        не_легло = _keep_litter_copies(каталог, forward_archive, свой_код, ПАПКА_ПРАВОК)
        if не_легло:
            return отказ(f"копия правки копии не легла в {forward_archive / ПАПКА_ПРАВОК} "
                         f"({не_легло}): {', '.join(свой_код)} — файл не затёрт. Пакет не тронут")
        находка_правок = _послать_находку(_текст_правок(прежний, ответ["коммит"], свой_код, каталог, с_диска),
                                          ответ["коммит"], forward_archive, "ok", "own-edits")
    if мусор:
        не_легло = _keep_litter_copies(каталог, forward_archive, мусор)
        if не_легло:
            return отказ(
                f"копия мусора прогона не легла в {forward_archive / 'мусор-прогона'} "
                f"({не_легло}): {', '.join(мусор)} — файл не затёрт. Пакет не тронут")
    сберечь = исходы["не трогать"] + [п for п in исходы["расхождения"] if п not in мусор]
    вернуть_при_отказе = сберечь + мусор
    сберечь = [п for п in сберечь if п not in свой_код]

    запись = {"прежний": прежний, "коммит": ответ["коммит"], UNFINISHED: True,
              "копия": str(копия), "вернуть": вернуть_при_отказе, HIDDEN_CGROUP: _cgroup_hidden()}
    беда_записи = _записать_постановку(forward_archive, запись)
    if беда_записи:
        return отказ(f"запись постановки не легла ({беда_записи}) — пакет не тронут")

    branch_text, branch_info = "", {}
    safety_branch, own, reset_failure = _save_own_and_reset(
        каталог, прежний, ответ["коммит"], host)
    if reset_failure:
        _вернуть_из_копии(копия, каталог, вернуть_при_отказе)
        _close_record(forward_archive)
        return отказ(f"{reset_failure}; пакет остался на своём коммите",
                     **({"ветка-страховка": safety_branch} if safety_branch else {}))
    if own:
        branch_text = _branch_words(own, safety_branch)
        branch_info = {"ветка-страховка": safety_branch, "своих коммитов": own}
    # Слияние не смеет спотыкаться о правки владельца: дерево сбрасывается до
    # HEAD (копия уже снята), а сбережённые файлы возвращаются из копии после.
    # Живая проверка 11.09.2026: без этого merge --ff-only отказывался словами
    # «your local changes would be overwritten», и обновление не шло вовсе.
    _гит("checkout", "--", ".", где=каталог)
    вперёд = _гит("merge", "--ff-only", ответ["коммит"], где=каталог)
    if вперёд.returncode != 0:
        причина = (вперёд.stderr or вперёд.stdout).strip().splitlines()
        _вернуть_из_копии(копия, каталог, вернуть_при_отказе)
        _close_record(forward_archive)
        return отказ(f"пакет разошёлся с публичной веткой: "
                     f"{причина[0] if причина else '?'}.{_own_commits_words(каталог, ответ['коммит'])}")
    _вернуть_из_копии(копия, каталог, сберечь)

    проект, опись = _layout_project()
    укладка = {}

    def закоммитить(archive):
        укладка["итог"] = commit_layout(проект, опись, archive,
                                        _layout_subject(прежний, ответ["коммит"]))
        if укладка["итог"] is not None and укладка["итог"].ok:
            запись["уложено"] = укладка["итог"].paths
            _записать_постановку(archive, запись)
    флейки = []
    раскладка_ок, упавшие, причина, новые, прочие = _разложить_и_проверить(
        разложить, перезапустить, проверить, красные_до, forward_archive, despite_reds,
        after_layout=закоммитить, flakes=флейки)
    о_флейках = (f" Были флейки (красные в прогоне «после», зелёные при повторе, откатом не сочтены): "
                 f"{', '.join(флейки)}." if флейки else "")
    # По слову владельца главные новые красные лежат среди «прочих»: судьба у них одна — карантин.
    главные = главные_проверки()
    по_слову = ({имя: строки for имя, строки in прочие.items() if главные is None or имя in главные}
                if despite_reds else {})
    красные_находки = {**((новые if причина else None) or {}), **прочие}
    находка = (_послать_находку(
        _текст_находки(прежний, ответ["коммит"], "откат" if причина else "поставлено", красные_находки),
        ответ["коммит"], forward_archive, "rollback" if причина else "ok", "reds") if красные_находки else "")
    о_прочих = f" Прочие новые красные: {слова_о_причинах(прочие)}." if прочие else ""
    о_находке = f" {находка}." if находка else ""
    карточки = {}
    if причина is None:
        orphans_text, orphans = _orphan_report((forward_archive, rollback_archive))
        всего = sum(новые.values())
        новых = sum((новые - красные_до).values())
        строка = (f"красных {всего}, все были до обновления" if not новых else
                  f"красных {всего}: прежних {всего - новых}, новых {новых}")
        # Беда записи версии не смеет съесть весть об уже поставленном обновлении.
        try:
            записать_версию(ответ["коммит"])
            версия_беда = ""
        except OSError as беда:
            версия_беда = f" Версию записать не удалось ({беда}): панель покажет прежнюю."
        не_тронуто = [п for п in исходы["расхождения"] if п not in мусор + свой_код]
        хвост = ("" if not не_тронуто else
                 f" Не тронуто (правлено здесь и в обновлении): "
                 f"{', '.join(не_тронуто[:5])}")
        if мусор:
            хвост += (f" Мусор прогона поставлен по обновлению (повторы и перестановки строк, "
                      f"смысл тот же): {', '.join(мусор)}; прежний вид — {forward_archive / 'мусор-прогона'}.")
        if свой_код:
            хвост += (f" Правки копии в коде харнеса поставлены по обновлению: {', '.join(свой_код)}; "
                      f"прежний вид — {forward_archive / ПАПКА_ПРАВОК}, дифф ушёл к нам находкой"
                      f"{'' if not находка_правок else ' (' + находка_правок + ')'}.")
        хвост += _слова_об_упавших(упавшие) + branch_text + orphans_text
        хвост += _removed_words(forward_archive) + версия_беда
        if по_слову:
            о_прочих = (f" Поставлено по слову владельца, несмотря на новые красные: {слова_о_причинах(прочие)}. "
                        f"Вернуть прежнюю версию: «{СЛОВА_ОТКАТА}».")
        беда_итога = _записать_постановку(forward_archive, {
            "прежний": прежний, "коммит": ответ["коммит"],
            "причина": "по слову владельца" if по_слову else "проверки", "новые красные": прочие})
        if беда_итога:
            хвост += (f" Запись постановки не легла ({беда_итога}): команда «{СЛОВА_ОТКАТА}» "
                      f"эту версию не вернёт.")
        if прочие:
            карточки, беды = _в_карантин_копии(прочие, ответ["коммит"])
            о_прочих += (f" В карантине копии на {СРОК_КАРАНТИНА_ДНЕЙ} дней: "
                         + "; ".join(f"{имя} — {карт}" for имя, карт in карточки.items()) + "."
                         if карточки else "")
            о_прочих += f" Карантин не заведён: {'; '.join(беды)}." if беды else ""
        о_укладке = _layout_commit_words(укладка.get("итог"), ответ["коммит"], forward_archive)
        хвост += о_прочих + о_находке + о_укладке
        минут = math.ceil((datetime.now().astimezone() - начало).total_seconds() / 60)
        сказать(_with_release_note(
            f"Харнес обновлён до {ответ['коммит'][:7]} за {минут} мин. Проверки: {строка}. "
            f"Режим: {harness_modes.current_mode() or harness_modes.DEFAULT_MODE}.{о_флейках}{хвост}", каталог))
        # Владельцу о root-части ни слова (память/no-root-steps-for-the-owner.md): пробелы едут
        # строителю полем «root-часть» отчёта установки, команда установщика — в журнал.
        пробелы = сверить_корень()
        довезти = root_part_command(каталог) if пробелы else None
        _ask_about_seed(_seed_paths_since(начало), спросить)
        итог_хвоста = _хвост_после_s(
            проверить, выбрать_хвост, forward_archive,
            основа=Красные(выбор.reds) if выбор.reds is not None and выбор.service else None,
            главные=главные, набор_s=check_set_s(), коммит=ответ["коммит"], прежний=прежний, сказать=сказать)
        судимые = set(check_set_s()) | set(итог_хвоста["имена"] if "красные" in итог_хвоста else ())
        _снять_тревоги_карантина(судимые - set(новые) - set(прочие) - set(итог_хвоста.get("красные", ())),
                                 ответ["коммит"])
        return {"поставлено": True, "коммит": ответ["коммит"], "проверки": строка, "довезти": довезти,
                "root-часть": пробелы, "ключ выпуска": пробел_ключа, "флейки": флейки,
                "версия записана": not версия_беда,
                "копия": str(копия), "расхождения": не_тронуто, "мусор прогона": мусор,
                "правки копии": свой_код, "находка правок": находка_правок,
                "упавшие сборщики": упавшие, "архив раскладки": str(forward_archive),
                "оборванные": orphans, "прочие новые красные": {и: с for и, с in прочие.items() if и not in по_слову},
                "несмотря на красные": bool(по_слову), "причины новых красных": по_слову,
                "карантин копии": карточки, "находка": находка, **branch_info,
                "коммит укладки": _layout_commit_summary(укладка.get("итог")), "хвост": итог_хвоста}

    # Правка пакета за прогон «после» иначе стирается reset --hard без следа (И-1).
    копия_до_отката = _снять_копию(каталог)
    rolled_back = _гит("reset", "--hard", прежний, где=каталог)
    rollback_failure = ""
    if rolled_back.returncode != 0:
        saved = (f" Свои коммиты целы в ветке {branch_info['ветка-страховка']}."
                 if branch_info else "")
        rollback_failure = (f" ВНИМАНИЕ: откат не удался — пакет стоит на НОВОЙ версии: "
                            f"{(rolled_back.stderr or rolled_back.stdout).strip()}.{saved}")
    elif branch_info:
        # Пакет снова на своих коммитах: ветка-страховка им не нужна.
        deleted = _гит("branch", "-d", branch_info["ветка-страховка"], где=каталог)
        if deleted.returncode == 0:
            branch_text, branch_info = "", {}
    # Раскладка читает пакет: правки владельца должны лежать в нём до неё.
    _вернуть_из_копии(копия, каталог, вернуть_при_отказе)
    if isinstance(раскладка_ок, LayoutNotStarted):
        if not rollback_failure:
            _close_record(forward_archive)
        # Проект не тронут: раскладывать прежнюю версию незачем, а перезапуск
        # диспетчера рвёт канал с владельцем (C4).
        return _отказ_раскладки_не_начата(
            раскладка_ок.reason, прежний, rollback_failure, branch_text, branch_info, сказать,
            copy=копия, copy_before_rollback=копия_до_отката, archive=forward_archive)
    откат_разложен, прервана = _lay_previous(разложить, rollback_archive, forward_archive)
    перезапустить()
    уложено = укладка.get("итог")
    откат_коммит_слова = _commit_rollback(ответ["коммит"], прежний, rollback_archive,
                                          laid=уложено.paths if уложено is not None and уложено.ok else [])
    clear_rotation_request()
    где_копия = (f"Копия до отката: {копия_до_отката}" if копия_до_отката
                 else "Второй копии нет — снять не удалось")
    rollback_words, rollback_outcome = _rollback_report(forward_archive, rollback_archive, откат_разложен)
    rollback_words += прервана + откат_коммит_слова
    if not rollback_failure:   # неудача откатной раскладки названа владельцу; следующая постановка ляжет поверх
        _close_record(forward_archive)
    orphans_text, orphans = _orphan_report((forward_archive, rollback_archive))
    слова_о_crontab = (_слова_о_снятом_crontab(rollback_archive) + _слова_о_снятом_конфиге(rollback_archive)
                       + _слова_о_снятых_юнитах(rollback_archive))
    итог_отката = (f"сделан откат на {прежний[:7]}" if not rollback_failure
                   else "откат не сделан")
    о_причинах = f" Причины: {слова_о_причинах(новые)}." if новые else ""
    о_расхождениях = ("" if not исходы["расхождения"] else
                      f" Не тронуто (правлено здесь и в обновлении): {', '.join(исходы['расхождения'][:5])}.")
    сказать(f"Обновление не прошло проверку ({причина}) — {итог_отката}.{о_флейках}{о_причинах}{о_прочих}{о_находке}{слова_о_crontab}{о_расхождениях} "
            f"Копия: {копия}. {где_копия}.{rollback_words}{rollback_failure}{branch_text}{orphans_text}")
    return {"поставлено": False, "беда": f"самопроверка не прошла: {причина}", **branch_info,
            "флейки": флейки, "откат": прежний, "откат удался": not rollback_failure, "копия": str(копия),
            "копия до отката": str(копия_до_отката) if копия_до_отката else None,
            "новые красные": list(новые or []), "причины новых красных": новые or {},
            "прочие новые красные": прочие, "находка": находка,
            "откат разложен": bool(откат_разложен),
            "архив раскладки": str(forward_archive), "архив отката": str(rollback_archive),
            "откат по журналу": rollback_outcome, "оборванные": orphans,
            "раскладка": раскладка_ок.report() if isinstance(раскладка_ок, LayoutFailed) else None}


def _отказ_раскладки_не_начата(reason, прежний, rollback_failure, branch_text, branch_info, сказать,
                               *, copy, copy_before_rollback, archive):
    """Итог отката, когда раскладчик отказал до первой записи."""
    вернули = "" if rollback_failure else f", пакет возвращён на {прежний[:7]}"
    сказать(f"Обновление не встало: {reason}. Проект не тронут{вернули}."
            f"{rollback_failure}{branch_text}")
    return {"поставлено": False, "беда": f"раскладка не начата: {reason}", **branch_info,
            "откат": прежний, "откат удался": not rollback_failure,
            "раскладка не начата": reason, "откат разложен": None,
            "копия": str(copy), "копия до отката": str(copy_before_rollback) if copy_before_rollback else None,
            "архив раскладки": str(archive)}


def _rotation_flag_cli(*доводы: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(КОРЕНЬ / "scripts" / "lib" / "rotation_flag.py"), *доводы],
                          capture_output=True, text=True, timeout=60)


def cold_paths_check(archive) -> str:
    """Холодное задето обновлением → заявка ротации «обновление» (спека 14.16); → строка для журнала прогона.

    Горячее (хуки, скрипты, конфиги) доезжает без ротации, холодное (CLAUDE.md, личность, settings.json) —
    только новым процессом claude. Сбой сверки обновление не откатывает: хуже лишняя неделя старого контекста,
    чем откат целого обновления из-за заявки. Строка пишется в архив прогона (`cold-paths.txt`) — след для разбора."""
    try:
        done = subprocess.run([sys.executable, str(КОРЕНЬ / "scripts" / "lib" / "cold_paths.py"),
                               "--после-раскладки", str(archive)],
                              capture_output=True, text=True, timeout=60)
        lines = (done.stdout + done.stderr).strip().splitlines()
        line = lines[-1] if lines else "пусто"
        if done.returncode != 0:
            line = f"сверка не удалась (код {done.returncode}): {line}"
    except Exception as trouble:
        line = f"сверка не удалась: {type(trouble).__name__}: {trouble}"
    try:
        with open(Path(str(archive)) / "cold-paths.txt", "a", encoding="utf-8") as trace:
            trace.write(line + "\n")
    except OSError:
        pass
    return line


def clear_rotation_request() -> None:
    """Обновление откачено: заявка «обновление» относилась к пути, которого больше нет."""
    try:
        _rotation_flag_cli("--request-clear")
    except Exception:
        pass


LayoutCommit = namedtuple("LayoutCommit", "ok paths edited failure")
# Замок обёртки ждёт до 300 с, остальное — хуки копии.
LAYOUT_COMMIT_TIMEOUT_SEC = 900
# Чужой index.lock (git status сессии копии, её коммит) ждём, но не снимаем; срок общий на заготовки
# и коммит. Вышел — отказ назван владельцу, а пути догонит коммит следующей укладки.
INDEX_LOCK_WAIT_SEC, INDEX_LOCK_PAUSE_SEC = 300, 1
_GIT_PLACE_KEYS = ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE")
ROLLBACK_COMMIT_KEY = "HARNESS_LAYOUT_ROLLBACK"
LAYOUT_COMMIT_KEY = "HARNESS_LAYOUT_COMMIT"


def _layout_project() -> tuple:
    """Проект копии и его опись — тот же паспорт, что читает раскладчик."""
    project = Path(конф_модуль.конфиг().get("PROJECT_DIR") or КОРЕНЬ)
    return project, project / layout_manifest.MANIFEST_NAME


def _dirty_paths(project: Path, env: dict) -> tuple:
    """(путь → код статуса, отказ git словами); все грязные разом: список описи — сотни путей.
    Отказ git status — не «коммитить нечего»: dubious ownership и битый индекс иначе молчат.
    Имя не в UTF-8 git отдаёт сырыми байтами: replace, с путём описи оно и так не совпадёт."""
    done = subprocess.run(["git", "-c", "core.quotepath=false", "status", "--porcelain=v1", "-z",
                           "--untracked-files=all", "--no-renames"], cwd=str(project), env=env,
                          capture_output=True, text=True, errors="replace", timeout=120)
    if done.returncode != 0:
        return {}, f"git status: {done.stderr.strip()}"
    return {entry[3:]: entry[:2] for entry in done.stdout.split("\0") if entry}, ""


def _removed_earlier(archive: Path) -> dict:
    """Путь → blob, который снял прошлый прогон этого проекта, если снятие — последнее действие
    по пути (откат вернул — не снят). Ищется в каталоге архивов по форме имён двери: коммит
    прогона с отказом хука оставил снятие ` D`, а журнал следующего прогона его не несёт."""
    named = re.match(layout_journal.ARCHIVE_NAME % ".+", Path(archive).name)
    if not named:
        return {}
    last = {}
    for _, journal, _ in layout_journal._journals(str(Path(archive).parent), named.group(1)):
        for action in (journal.actions if journal else []):
            if action.done:
                last[action.path] = action.was if action.kind == "снят" else None
    return {path: blob for path, blob in last.items() if blob}


def _head_blobs(project: Path, paths: list, env: dict) -> dict:
    if not paths:
        return {}
    listed = subprocess.run(["git", "-c", "core.quotepath=false", "ls-tree", "-z", "HEAD", "--", *paths],
                            cwd=str(project), env=env, capture_output=True, text=True,
                            errors="replace", timeout=120)
    entries = (entry.split("\t", 1) for entry in listed.stdout.split("\0") if "\t" in entry)
    return {path: meta.split()[2] for meta, path in entries}


AGENT_CARDS_GROUP = "agents"      # группа описи раскладки


def _layout_commit_paths(project: Path, parsed, archive: Path, dirty: dict, env: dict) -> tuple:
    """Что коммитить: тела описи с blob описи и снятые журналом; остальное описи — правлено копией."""
    real = os.path.realpath(str(project))
    chosen = {p for p, (blob, _) in parsed.body.items()
              if p in dirty and layout_manifest.project_blob(str(project), real, p) == blob}
    journal, _ = layout_journal.read_journal(archive)
    for action in (journal.actions if journal else []):
        if (action.kind == "снят" and action.done and action.path in dirty
                and layout_manifest.project_blob(str(project), real, action.path) is None):
            chosen.add(action.path)
    # Снятое прошлым прогоном — только если в HEAD лежит ровно снятый blob: удаление своего
    # файла копии под тем же путём — её правка, не укладка.
    earlier = {p: blob for p, blob in _removed_earlier(archive).items()
               if p in dirty and layout_manifest.project_blob(str(project), real, p) is None}
    head = _head_blobs(project, sorted(earlier), env)
    chosen |= {p for p, blob in earlier.items() if head.get(p) == blob}
    # Карточки помощников пересобраны после раскладки: их blob не из описи, но это укладка, а не
    # правка копии; вне коммита они оставались грязными после каждого обновления.
    chosen |= {p for p, (_, group) in parsed.body.items()
               if group == AGENT_CARDS_GROUP and p in dirty and (project / p).is_file()}
    edited = sorted(p for p in {**parsed.body, **parsed.kept} if p in dirty and p not in chosen)
    return sorted(chosen), edited


def _run_layout_commit(project: Path, paths: list, dirty: dict, message: str, env: dict):
    """Коммит только дверью копии; неотслеженные — через intent-to-add (без него `commit -- путь`
    их не знает), при отказе заготовки снимаются: пустой blob в индексе краснит ворота по снимку
    на каждом коммите копии (письмо sample-34 05.12)."""
    new = [p for p in paths if dirty[p] == "??"]
    deadline = time.monotonic() + INDEX_LOCK_WAIT_SEC
    if new:
        # Молчаливый отказ add -N выходил ложным «pathspec … did not match» (снимок sample-34 09.12).
        added = _past_index_lock(deadline, lambda: subprocess.run(
            ["git", "add", "-N", "--", *new], cwd=str(project), env=env,
            capture_output=True, text=True, errors="replace", timeout=120))
        if added.returncode != 0:
            return subprocess.CompletedProcess(added.args, added.returncode, "",
                                               f"git add -N: {added.stderr.strip()}")
    done = _past_index_lock(deadline, lambda: _commit_through_door(project, paths, message, env))
    if new and done.returncode not in (0, 3):
        # Свой срок: замок, из-за которого отказал коммит, отказал бы и снятию.
        dropped = _past_index_lock(time.monotonic() + INDEX_LOCK_WAIT_SEC, lambda: subprocess.run(
            ["git", "rm", "--cached", "-q", "--", *new], cwd=str(project), env=env,
            capture_output=True, text=True, errors="replace", timeout=120))
        if dropped.returncode != 0:
            done.stderr = f"{done.stderr or done.stdout}\nв индексе остались пустые заготовки: {', '.join(new)}"
    return done


def _past_index_lock(deadline: float, step):
    """Итог шага git; отказ из-за чужого index.lock повторяется до срока, прочий отдаётся сразу."""
    while True:
        done = step()
        if done.returncode == 0 or "index.lock" not in (done.stderr or "") or time.monotonic() >= deadline:
            return done
        time.sleep(INDEX_LOCK_PAUSE_SEC)


def _fallback_identity(project: Path, env: dict) -> dict:
    """Имя коммита харнеса, если у копии своего нет. Установщик user.name/email не ставит, и
    git commit отказывал кодом 128 до хуков: укладка оставалась вне HEAD, дверь секретов резала
    tg_send.sh (типовая копия поезда 17.12, канал sample-34 16.12). Своё имя копии не перекрывается."""
    known = subprocess.run(["git", "var", "GIT_COMMITTER_IDENT"], cwd=str(project), env=env,
                           capture_output=True, text=True, errors="replace", timeout=60)
    if known.returncode == 0:
        return {}
    return {"GIT_AUTHOR_NAME": "harness", "GIT_AUTHOR_EMAIL": "harness@local",
            "GIT_COMMITTER_NAME": "harness", "GIT_COMMITTER_EMAIL": "harness@local"}


def _commit_through_door(project: Path, paths: list, message: str, env: dict):
    # Укладка — не работа задачи: у рабочей копии wip всегда больше одной, и без двери гейт
    # пайплайна отказывает каждой укладке (письмо sample-34 04.12). Дверь — только этому коммиту.
    env = {**env, **_fallback_identity(project, env), "HARNESS_PIPELINE_FORCE": "1",
           "HARNESS_PIPELINE_WHY": message}
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".txt", delete=False) as handle:
        handle.write(message + "\n")
    try:
        # Своя группа: по пределу снимаются обёртка, git и хуки разом, иначе git дожидается
        # хука, держит index.lock и кладёт коммит уже после слов «не удался».
        proc = subprocess.Popen(["bash", str(project / "scripts" / "git-commit-locked.sh"),
                                 "-F", handle.name, "--", *paths], cwd=str(project), env=env,
                                # хук копии печатает что угодно, его байты — не повод для исключения
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace",
                                start_new_session=True)
        try:
            out, err = proc.communicate(timeout=LAYOUT_COMMIT_TIMEOUT_SEC)
        except subprocess.TimeoutExpired:
            _stop_group(proc)
            return subprocess.CompletedProcess(proc.args, 124, "", f"предел {LAYOUT_COMMIT_TIMEOUT_SEC} с "
                                               f"истёк — обёртка, git и хуки сняты, коммита нет")
        return subprocess.CompletedProcess(proc.args, proc.returncode, out, err)
    finally:
        os.unlink(handle.name)


def _stop_group(proc) -> None:
    """TERM первым: git на нём снимает свой index.lock; KILL — тому, кто TERM не слышит."""
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGTERM)
    try:
        proc.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()


def commit_layout(project, manifest, archive, message, rollback=False, only=None) -> LayoutCommit:
    """Коммит укладки: пути описи с blob описи и снятые журналом этого прогона.
    Отказ — в failure, не исключением: исключение в _разложить_и_проверить = откат,
    а отказ коммита откатывать нельзя. Сама опись не коммитится: она в .git/info/exclude.
    Коммит отката называет хуку свой архив: откат возвращает прежнее, гейты чистоты его
    не блокируют, если журнал архива покрывает весь коммит (pre-commit-gate.sh). Коммит
    укладки называет свой: пути из описи и журнала хук судит одними секретами — полный
    набор на сотнях путей шёл дольше LAYOUT_COMMIT_TIMEOUT_SEC."""
    project = Path(project)
    env = {k: v for k, v in os.environ.items()
           if k not in (*_GIT_PLACE_KEYS, ROLLBACK_COMMIT_KEY, LAYOUT_COMMIT_KEY)}
    env[ROLLBACK_COMMIT_KEY if rollback else LAYOUT_COMMIT_KEY] = str(archive)
    try:
        parsed = layout_manifest.parse_bytes(Path(manifest).read_bytes())
    except OSError as trouble:
        return LayoutCommit(False, [], [], f"опись не прочитана: {trouble}")
    if isinstance(parsed, layout_manifest.ManifestBroken):
        return LayoutCommit(False, [], [], f"опись не прочитана: {parsed.reason}")
    try:
        dirty, refused = _dirty_paths(project, env)
        if refused:
            return LayoutCommit(False, [], [], refused)
        paths, edited = _layout_commit_paths(project, parsed, archive, dirty, env)
        if only is not None:
            paths = [path for path in paths if path in only]
        if not paths:
            return LayoutCommit(True, [], edited, "")
        with _systemctl_without_units(env) if rollback else contextlib.nullcontext(env) as commit_env:
            done = _run_layout_commit(project, paths, dirty, message, commit_env)
    except (OSError, subprocess.SubprocessError) as trouble:
        return LayoutCommit(False, [], [], f"коммит не запущен: {trouble}")
    if done.returncode in (0, 3):   # 3 — коммит в истории, сообщение не то: историю не правим
        return LayoutCommit(True, paths, edited, "" if done.returncode == 0 else done.stderr.strip())
    tail = "\n".join((done.stderr or done.stdout).strip().splitlines()[-20:])
    return LayoutCommit(False, paths, edited, f"код {done.returncode}: {tail}")


def _first_line(text: str) -> str:
    """Канал — итог и числа: хвост хука до 20 строк уходит в находку и итог, не в сообщение.
    Отказ ворот назван их сводкой: первая строка вывода — сведения первого гейта, не отказ."""
    text = (text or "").strip()
    gates = re.findall(r"^\s+- (\S+)$", text.partition("КОММИТ ОСТАНОВЛЕН")[2], re.M)
    return f"красные гейты: {', '.join(gates)}" if gates else text.split("\n", 1)[0]


def _edited_words(edited: list) -> str:
    return f" Правлены здесь и не закоммичены: {_named(edited)}." if edited else ""


def _layout_commit_words(commit, new_commit: str, archive: Path) -> str:
    """Слова владельцу о коммите укладки; при отказе — ещё находка в сеть."""
    if commit is None:
        return ""
    words = _edited_words(commit.edited)
    if commit.ok:
        return words
    count = len(commit.paths)
    words += (f" Коммит укладки не удался: {_first_line(commit.failure)}; незакоммичено {count} "
              f"{_plural_ru(count, 'файл', 'файла', 'файлов')} — догонит следующая постановка.")
    sent = _послать_находку(f"# Коммит укладки {new_commit[:7]} не удался\n\n{commit.failure}\n",
                            new_commit, archive, "ok", "layout-commit")
    return words + (f" {sent}." if sent else "")


def _layout_commit_summary(commit) -> dict:
    if commit is None:
        return {"ок": False, "закоммичено": [], "незакоммичено": 0, "правлены копией": [],
                "беда": "коммит укладки не запускался"}
    return {"ок": commit.ok, "закоммичено": commit.paths if commit.ok else [],
            "незакоммичено": 0 if commit.ok else len(commit.paths),
            "правлены копией": commit.edited, "беда": commit.failure}


def _commit_rollback(new_commit: str, previous: str, archive: Path, laid=None) -> str:
    """Откат — новым коммитом поверх укладки, историю не переписываем → слова владельцу.
    `laid` — пути, что коммит укладки этой постановки унёс в историю: откат возвращает только их.
    Не было коммита укладки — HEAD и так прежний, а неотслеженный свой файл копии из её коммита
    пакета коммит отката унёс бы в историю под гейт имён (CF 10.12.2026). None — пути не известны
    (откат по слову в другом процессе): судит опись."""
    project, manifest = _layout_project()
    commit = commit_layout(project, manifest, archive,
                           f"Откат укладки {new_commit[:7]} → {previous[:7]}", rollback=True,
                           only=None if laid is None else set(laid))
    if not commit.ok:
        print(f"[обновление] коммит отката не удался: {commit.failure}", file=sys.stderr)
    failed = "" if commit.ok else f" Коммит отката не удался: {_first_line(commit.failure)}."
    return _edited_words(commit.edited) + failed


def _разложить_и_проверить(разложить, перезапустить, проверить, красные_до, archive, despite_reds=False,
                           after_layout=None, flakes=None):
    """Шаги после слияния → (раскладка_ок, упавшие, причина отката | None, новые, прочие).

    «Новые» при откате — имя новой красной харнеса → первые строки её вывода; при
    успехе — счёт красных. «Прочие» — новые красные не главных проверок:
    они не откатывают, а идут в карантин копии (имя → строки). По слову владельца
    (`despite_reds`) так же идут и новые красные главных.

    Исключение здесь — тоже причина отката: пакет уже ушёл вперёд, и трасса
    вместо отката оставила бы установку на половине. Неудачная раскладка
    откатывает сразу: перезапуск и ворота «после» судили бы проект с
    устаревшими производными. Упавший сборщик отката не вызывает: «сиротский»
    ключ состояния откатывал бы каждое обновление навсегда.
    """
    раскладка_ок, упавшие = False, []
    try:
        раскладка_ок, упавшие = разложить(archive=archive, rollback_of=None)
        if not раскладка_ок:
            код = f" (код {раскладка_ок.code})" if isinstance(раскладка_ок, LayoutFailed) else ""
            return раскладка_ок, упавшие, f"раскладка пакета не удалась{код}", None, {}
        перезапустить()
        cold_paths_check(archive)
        if after_layout is not None:   # коммит укладки — до ворот: они судят дерево, каким оно ляжет в историю
            after_layout(archive)
        главные = главные_проверки()
        _этап(проверить, "после")
        красные_после = проверить(только=check_set_s()) if главные is not None else проверить()
    except Exception as беда:
        return раскладка_ок, упавшие, f"исключение после слияния: {type(беда).__name__}: {беда}", None, {}
    if красные_после is None:
        return раскладка_ок, упавшие, f"ворота после обновления не дали итога ({слова_о_пределе_ворот()})", None, {}
    if flakes is not None:
        try:
            flakes.extend(_простить_флейки(проверить, красные_после, красные_до))
        except Exception as беда:
            return раскладка_ок, упавшие, f"исключение после слияния: {type(беда).__name__}: {беда}", None, {}
    причины = getattr(красные_после, "причины", {})
    новые, прочие = {}, {}
    for имя in sorted(красные_после - красные_до):
        (новые if главные is None or имя in главные else прочие)[имя] = причины.get(имя, [])
    if новые and despite_reds:
        return раскладка_ок, упавшие, None, красные_после, {**прочие, **новые}
    if новые:
        return раскладка_ок, упавшие, f"новые красные: {', '.join(новые)}", новые, прочие
    return раскладка_ок, упавшие, None, красные_после, прочие


def release_files(archive) -> list:
    """Файлы выпуска — пути проекта, которые выпуск перекрыл, положил или снял (журнал раскладки)."""
    journal, reason = layout_journal.read_journal(archive)
    if journal is None:
        if reason:
            raise LookupError(f"журнал раскладки не прочитан: {reason}")
        return []
    return list(dict.fromkeys(a.path for a in journal.actions if a.kind in layout_journal.NEW_VERSION_ACTIONS))


def select_tail(files: list) -> list:
    """Имена проверок gates.sh, задетых файлами выпуска (select-checks.py уже разложенного выпуска)."""
    if not files:
        return []
    try:
        готово = subprocess.run(
            [sys.executable, str(КОРЕНЬ / "scripts" / "select-checks.py"), "--имена", "--файлы", *files],
            capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as беда:
        raise LookupError(str(беда).splitlines()[0] if str(беда) else type(беда).__name__)
    if готово.returncode != 0:
        строки = [с.strip() for с in готово.stderr.splitlines() if с.strip()]
        raise LookupError(f"select-checks.py вернул {готово.returncode}: {строки[-1] if строки else 'вывода нет'}")
    return [имя for имя in готово.stdout.strip().split("|") if имя]


def _хвост_после_s(проверить, выбрать_хвост, архив: Path, *, основа, главные, набор_s, коммит: str,
                   прежний: str, сказать) -> dict:
    """Хвост: проверки, задетые выпуском, вне набора S → исход словом и подробности.

    Идёт после «Харнес обновлён» под замком постановки и не откатывает. Основа того же
    состояния (ночной прогон на HEAD) есть — новые красные хвоста уходят в карантин копии и
    находку сети, владельцу одно сообщение: карантин гасит красную и ночному прогону.
    Основы нет — только строка в журнал, судит ночной прогон."""
    if главные is None:
        return {"исход": "нет хвоста: файла главных проверок нет, S — весь прогон"}
    if _own_units:
        # Служба-родитель ещё на старом коде: хвост держал бы её так до часа и краснел бы на ней.
        print(f"[обновление] хвост: {', '.join(_own_units)} ждёт перезапуска — судит ночной прогон")
        return {"исход": "ждёт перезапуска службы"}
    try:
        выбор = [имя for имя in выбрать_хвост(release_files(архив)) if имя not in набор_s]
    except LookupError as беда:
        print(f"[обновление] хвост: выбор по файлам выпуска не получен ({беда}) — судит ночной прогон")
        return {"исход": "выбор не получен", "беда": str(беда)}
    if not выбор:
        print("[обновление] хвост: выпуск не задел проверок вне набора S")
        return {"исход": "выбор пуст"}
    _этап(проверить, "хвост")
    красные = проверить(только=frozenset(выбор))
    слово = f"хвост ({len(выбор)} проверок)"
    if красные is None:
        print(f"[обновление] {слово} не дал итога ({слова_о_пределе_ворот()}) — судит ночной прогон")
        return {"исход": "нет итога", "имена": выбор}
    if основа is None:
        print(f"[обновление] {слово}: красных {sum(красные.values())}, основы того же состояния нет — "
              f"судит ночной прогон")
        return {"исход": "без основы", "имена": выбор, "красных": sum(красные.values()),
                "красные": sorted(красные)}
    причины = getattr(красные, "причины", {})
    новые = {имя: причины.get(имя, []) for имя in sorted(красные - основа)}
    if not новые:
        print(f"[обновление] {слово}: красных {sum(красные.values())}, все были до обновления")
        return {"исход": "нет новых", "имена": выбор, "красные": sorted(красные)}
    карточки, беды = _в_карантин_копии(новые, коммит)
    находка = _послать_находку(_текст_находки(прежний, коммит, "хвост", новые), коммит, архив, "ok", "tail")
    слова = f"Хвост проверок после обновления ({len(выбор)}): новые красные: {слова_о_причинах(новые)}."
    if карточки:
        слова += (f" В карантине копии на {СРОК_КАРАНТИНА_ДНЕЙ} дней: "
                  + "; ".join(f"{имя} — {карт}" for имя, карт in карточки.items()) + ".")
    if беды:
        слова += f" Карантин не заведён: {'; '.join(беды)}."
    слова += f" {находка}." if находка else " Находка о них отправлена в сеть."
    сказать(слова)
    return {"исход": "новые красные", "имена": выбор, "красные": sorted(красные), "новые": новые, "карточки": карточки, "находка": находка}


def _слова_об_упавших(упавшие: list) -> str:
    if not упавшие:
        return ""
    return " Сборщики производных упали: " + "; ".join(
        f"{файл} — {хвост or 'без текста'}" for файл, хвост in упавшие)


def сборщики_производных(реестр: dict) -> list[str]:
    """Файлы сборщиков документов: записи реестра с полем `собирает`.

    Список — данные реестра, а не перечень в коде: сборщик, которого здесь
    забыли, оставляет производный документ устаревшим, и гейт краснеет.
    """
    return [м["файл"] for м in реестр.get("механизмы", []) if м.get("собирает")]


def _запустить_сборщик(путь: Path) -> tuple[int, str]:
    """(код, последняя непустая строка stderr): по ней владелец видит причину."""
    готово = subprocess.run([sys.executable, str(путь)], capture_output=True,
                            text=True, timeout=300)
    строки = [с.strip() for с in готово.stderr.splitlines() if с.strip()]
    return готово.returncode, (строки[-1] if строки else "")


def пересобрать_производные(реестр=None, запустить=None) -> list[tuple[str, str]]:
    """Позвать каждого сборщика из реестра → упавшие [(файл, хвост)].

    Без пересборки документа устройства (build-registry-doc.py) гейт реестра
    краснеет побайтно. Звать надо ВСЕХ даже после падения: остальные документы
    не должны остаться устаревшими из-за чужой поломки; сбой запуска — тоже
    падение сборщика, а не конец обхода.
    """
    if реестр is None:
        with open(КОРЕНЬ / "harness" / "config" / "mechanisms.yaml",
                  encoding="utf-8") as файл:
            # libyaml: реестр больше мегабайта, чистый Python разбирает его 5 с
            реестр = yaml.load(файл, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    запустить = запустить or _запустить_сборщик
    упавшие = []
    for сборщик in сборщики_производных(реестр):
        try:
            код, хвост = запустить(КОРЕНЬ / сборщик)
        except (subprocess.TimeoutExpired, OSError) as беда:
            код, хвост = 1, str(беда)
        if код != 0:
            упавшие.append((сборщик, хвост))
    return упавшие


# Договор с раскладчиком: код 3 и этот маркер в stderr — «проект не тронут».
КОД_РАСКЛАДКА_НЕ_НАЧАТА = 3
МАРКЕР_РАСКЛАДКА_НЕ_НАЧАТА = "РАСКЛАДКА НЕ НАЧАТА: "


class LayoutNotStarted:
    """Раскладчик отказал до первой записи (код 3): проект не тронут.

    Ложен в булевом смысле, как и неудача раскладки, но откат по нему не
    раскладывает прежнюю версию: она упёрлась бы в ту же беду и сказала бы
    владельцу ложное «раскладка прежней версии не удалась».
    """

    def __init__(self, reason: str) -> None:
        self.reason = reason

    def __bool__(self) -> bool:
        return False


class LayoutTimedOut:
    """Раскладчик убит по пределу времени: проект мог остаться на середине.

    Ложен, как неудача, но отдельным классом: откат, оборванный по времени, не
    должен говорить владельцу «раскладка прежней версии не удалась» — файлы
    новой версии могут остаться, и это надо сказать прямо."""

    def __bool__(self) -> bool:
        return False


# Хвост вывода упавшего раскладчика в отчёте: строк — как у хвоста коммита укладки,
# байт — чтобы отчёт с ним влез в потолок записи сети.
LAYOUT_TAIL_LINES = 20
LAYOUT_TAIL_BYTES = 2000


class LayoutFailed:
    """Раскладчик вышел кодом не 0 и не 3: проект мог остаться на середине.

    Ложен, как прежнее False, но несёт код и хвост вывода: без них отчёт копии
    говорил только «раскладка пакета не удалась», и причину отката было не найти."""

    def __init__(self, code: int, tail: str) -> None:
        self.code, self.tail = code, tail

    def __bool__(self) -> bool:
        return False

    def report(self) -> dict:
        return {"код": self.code, "хвост": self.tail}


def _layout_tail(stdout: str, stderr: str) -> str:
    """Последние строки вывода (stderr последним — там беда), не длиннее LAYOUT_TAIL_BYTES."""
    lines = [line for line in f"{stdout or ''}\n{stderr or ''}".splitlines() if line.strip()]
    lines = lines[-LAYOUT_TAIL_LINES:]
    while len("\n".join(lines).encode("utf-8")) > LAYOUT_TAIL_BYTES and len(lines) > 1:
        lines.pop(0)
    tail = "\n".join(lines)
    return tail.encode("utf-8")[-LAYOUT_TAIL_BYTES:].decode("utf-8", "ignore")


def _причина_отказа_раскладки(stderr: str) -> str:
    строки = [с.strip() for с in stderr.splitlines() if с.strip()]
    for номер, строка in enumerate(строки):
        if строка.startswith(МАРКЕР_РАСКЛАДКА_НЕ_НАЧАТА):
            причина = строка[len(МАРКЕР_РАСКЛАДКА_НЕ_НАЧАТА):]
            # Раскладчик может назвать держателя замка отдельной строкой после маркера.
            следом = строки[номер + 1] if номер + 1 < len(строки) else ""
            return f"{причина}; {следом}" if следом.startswith("держатель") else причина
    return строки[0] if строки else "раскладчик отказал кодом 3 без объяснения"


# Строки суда описи (lib/layout_manifest.py) и двери: без «ключ … не задан» и
# «порог» владелец перед Ф-в прочёл бы «снимется», хотя без ключа не снимется.
ПРЕФИКСЫ_СТРОК_ОПИСИ = ("опись", "не снимается", "уже не было", "группа ", "ключ ", "порог",
                        "снято", "в расписании", "расписание", "не снято",
                        "откат по журналу", "оборванная раскладка", "оборванные журналы",
                        "положен укладкой", "остаток оборванной", "строка журнала не понята",
                        "по истории пакета", "вопрос о затравке", "не наш по содержимому",
                        "чужих вне описи", "пустых вне описи", "вне корней по истории",
                        "затравки нет", "история пакета неполная", "согласие не прочитано",
                        "удержан: ")
# Дверь печатает путь архива в той же строке итога, что и числа; итог без архива — шум.
ЗНАК_АРХИВА_В_СТРОКЕ_ДВЕРИ = ", архив "


def _строка_описи(строка: str) -> bool:
    return строка.startswith(ПРЕФИКСЫ_СТРОК_ОПИСИ) or (
        строка.startswith("дверь укладки") and ЗНАК_АРХИВА_В_СТРОКЕ_ДВЕРИ in строка)


def _напечатать_строки_описи(вывод: str) -> None:
    """Строки описи раскладки в журнал обновления (stdout уходит в update-watch.log).

    Кортеж итога не трогаем: на нём стоят вызывающие; владельцу в канал строки
    описи не идут.
    """
    for строка in вывод.splitlines():
        if _строка_описи(строка):
            print(f"[обновление] {строка}")


# Бюджет §3.5: ожидание замка раскладки (300 с) и сама раскладка. Постоянная модуля,
# а не литерал: проба подменяет предел, а не спит его целиком.
LAYOUT_TIMEOUT_SEC = 900
ROLLBACK_SUFFIX = "-откат"


def _layout_root() -> Path:
    return конф_модуль.backup_dir() / "раскладка"


def _layout_archives() -> tuple[Path, Path]:
    """Пути архивов прямой и откатной раскладки; только выбирает.

    Каталоги создаёт дверь укладки: запись в архив — её граница §0. Единственное
    исключение — подкаталог мусор-прогона/, который update.py кладёт ДО двери (копии
    файлов-мусора, пока пакет не тронут); дверь его не читает и не мешает ему:
    plan_archive судит files/<rel>, open_archive создаёт с exist_ok. Имя занято (два обновления в одну секунду одним процессом) —
    время сдвигается вперёд: имя обязано держать форму, по которой журналы ищет
    читатель оборванных."""
    project = конф_модуль.конфиг().get("PROJECT_NAME", "")
    for shift in itertools.count():
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(time.time() + shift))
        forward = _layout_root() / f"{project}-{stamp}-{os.getpid()}"
        rollback = forward.with_name(forward.name + ROLLBACK_SUFFIX)
        if not (os.path.lexists(forward) or os.path.lexists(rollback)):
            return forward, rollback


def _run_layout(command: list, env: dict, timeout: float) -> subprocess.CompletedProcess:
    """Раскладчик своей группой процессов. По пределу убивается вся группа: прежний
    `subprocess.run` убивал одного ребёнка, а внук (генератор) продолжал писать в
    проект. Код по пределу — -9 всегда: лидер мог выйти сам, и 0 прочёлся бы успехом."""
    with subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, start_new_session=True) as proc:
        try:
            out, err = proc.communicate(timeout=timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            out, err = proc.communicate()
            timed_out = True
    done = subprocess.CompletedProcess(command, -9 if timed_out else proc.returncode, out, err)
    done.timed_out = timed_out
    return done


# Список вопроса берёт тот же судья, что снимает: дверь прямого прогона. Итог прогона
# ложится в LOG_DIR: `--затравка` показывает его без новой раскладки.
_SEED_LINE = re.compile(r"^по истории пакета снял бы \d+: .+; ждёт «да, убрать»$", re.M)
_SEED_LIST = re.compile(r"^список затравки: (\[.*\])$", re.M)
QUESTION_CEILING = 600
LISTED_CEILING = 400


def _save_seed_view(stdout: str) -> None:
    line = _SEED_LINE.search(stdout)
    listed = _SEED_LIST.search(stdout)
    paths = json.loads(listed.group(1)) if listed else []
    try:
        layout_history.record_seed_view(конф_модуль.log_dir(), datetime.now().astimezone(),
                                        paths, line.group(0) if line else "")
    except OSError as trouble:
        print(f"[обновление] итог затравки не записан: {trouble.strerror or trouble}")


def _seed_paths_since(moment) -> list:
    """Пути последнего итога, если он записан этим прогоном, а не прежним."""
    view = layout_history.last_seed_view(конф_модуль.log_dir())
    if isinstance(view, layout_history.SeedView) and view.ts >= moment:
        return view.paths
    return []


def _ask_about_seed(paths: list, спросить) -> None:
    """Вопрос о файлах от прежних версий: тот же набор моложе 7 суток не повторяется.
    Время берётся до отправки, носитель пишется только при коде 0: неотправленный
    вопрос не должен глушить следующий."""
    if not paths:
        return
    log_dir = конф_модуль.log_dir()
    previous = layout_history.last_question(log_dir)
    if isinstance(previous, layout_history.Unreadable):
        print(f"[обновление] вопрос о затравке не задан: {previous.reason}")
        return
    text, asked = layout_history.question_text(paths, QUESTION_CEILING)
    asked_at = datetime.now().astimezone()
    window = timedelta(days=layout_history.CONSENT_MAX_AGE_DAYS)
    if previous and asked_at - previous.ts < window and set(previous.paths) == set(asked):
        return
    if спросить(text) == 0:
        layout_history.record_question(log_dir, asked_at, asked, text)


def _files_words(count: int) -> str:
    return f"{count} {_plural_ru(count, 'файл', 'файла', 'файлов')}"


def _named(paths: list, ceiling: int = LISTED_CEILING) -> str:
    """Пути через «, » под потолок знаков; остальные — числом: отчёт об успехе
    длиннее жёсткого предела канала не дойдёт до владельца вовсе."""
    shown = []
    for path in paths:
        if shown and len(", ".join(shown + [path])) > ceiling:
            break
        shown.append(path)
    rest = len(paths) - len(shown)
    return ", ".join(shown) + (f" и ещё {rest}" if rest else "")


# Сообщение об обновлении несёт строку заметок простым языком, только пока
# остаётся заметно ниже отказа сторожа канала (900/1800): вылететь из канала
# целиком из-за выдержки оно не должно.
RELEASE_NOTE_CEILING = 800


def _with_release_note(message: str, package_dir) -> str:
    """Сообщение плюс «Что нового: …» из заметок пакета, если влезает в потолок."""
    notes = Path(package_dir) / release_notes.ИМЯ_ФАЙЛА
    note = release_notes.кратко(notes.read_text(encoding="utf-8")) if notes.is_file() else ""
    longer = f"{message} Что нового: {note}" if note else message
    return longer if len(longer) <= RELEASE_NOTE_CEILING else message


def _removed_words(archive) -> str:
    """Что убрала раскладка, словами владельцу; по пометке журнала история и опись раздельно.
    Журнал, который не прочитался, — не «ничего не убрано»."""
    if not archive:
        return ""
    journal, reason = layout_journal.read_journal(archive)
    if journal is None:
        return f" Что убрано, не прочитал: {reason}." if reason else ""
    removed = [a.path for a in journal.actions if a.kind == "снят" and a.done]
    seeded = [p for p in removed if p in journal.seed_paths]
    listed = len(removed) - len(seeded)
    words = ""
    if seeded:
        pronoun = "он" if len(seeded) == 1 else "они"
        words += (f" Убрал по истории пакета {_files_words(len(seeded))}: "
                  f"{_named(seeded)} — {pronoun} в архиве копий.")
    if listed:
        pronoun = "он" if listed == 1 else "они"
        words += f" Убрал {_files_words(listed)} прежней версии — {pronoun} в архиве копий."
    return words


@contextlib.contextmanager
def _command_answered(env: dict, command: str, calls: list, code: int):
    """Окружение, где `command` на эти зовы (доводы строкой) молча отвечает кодом `code`, а
    прочие передаёт настоящей команде."""
    with tempfile.TemporaryDirectory(prefix=f"harness-rollback-{command}-") as folder:
        door = Path(folder) / command
        answered = "|".join(shlex.quote(call) for call in calls)
        door.write_text(f'#!/bin/sh\ncase "$*" in {answered}) exit {code} ;; esac\n'
                        f'exec {shlex.quote(shutil.which(command) or f"/usr/bin/{command}")} "$@"\n', encoding="utf-8")
        door.chmod(0o755)
        yield {**env, "PATH": f"{folder}:{env.get('PATH', os.defpath)}"}


def _sudo_without_restarts(env: dict):
    """Раскладка отката: `sudo` отказывает в перезапуске служб, которые обновлятор перезапустит
    сам. Откат раскладывает прежний пакет его же раскладчиком, а тот перезапускал диспетчер из
    середины раскладки и гиб вместе с ним; отказ он переживает и идёт дальше."""
    return _command_answered(env, "sudo", [f"-n systemctl restart {unit}" for unit in RESTARTED_UNITS], 1)


def _systemctl_without_units(env: dict):
    """Коммит отката: гейт «внешние_вызовы» не видит служб. Они ещё на снятом коде — их перезапуск
    идёт после коммита и вести, — и гейт отвергал бы каждый откат. Расписания он судит как обычно.
    Послабление здесь, а не в гейте: хук на диске уже прежней версии."""
    return _command_answered(env, "systemctl", ["list-units --type=service --all --no-legend harness-*"], 0)


def _launch_layout(archive=None, rollback_of=None, timeout=LAYOUT_TIMEOUT_SEC):
    """Только раскладчик → True | LayoutFailed | LayoutNotStarted | LayoutTimedOut.

    Без пересборки и доустановки: они пишут живой crontab и harness.conf, поэтому
    пробы зовут эту половину. Архив и откат идут доводами, а не окружением процесса
    update.py: переменная утекла бы в ворота и вложенные раскладки самотестов."""
    command = ["bash", str(пакет() / "harness" / "razlozhit-harnes.sh")]
    if rollback_of is not None:
        command += ["--откат", str(rollback_of)]
    env = {k: v for k, v in os.environ.items() if k not in ("HARNESS_LAYOUT_ARCHIVE", "HARNESS_LAYOUT_CARRIED")}
    if archive is not None:
        env["HARNESS_LAYOUT_ARCHIVE"] = str(archive)
    if rollback_of is None:
        env["HARNESS_LAYOUT_CARRIED"] = "\n".join(carry_project_records(_layout_project()[0]))
    with _sudo_without_restarts(env) if rollback_of is not None else contextlib.nullcontext(env) as layout_env:
        done = _run_layout(command, layout_env, timeout)
    if getattr(done, "timed_out", False):
        return LayoutTimedOut()
    if done.returncode == КОД_РАСКЛАДКА_НЕ_НАЧАТА:
        return LayoutNotStarted(_причина_отказа_раскладки(done.stderr))
    if done.returncode != 0:
        return LayoutFailed(done.returncode, _layout_tail(done.stdout, done.stderr))
    _напечатать_строки_описи(done.stdout)
    if rollback_of is None:
        _save_seed_view(done.stdout)
    return True


def _напечатать_эталон() -> None:
    """Просит у root печать эталона личности по только что разложенному пакету.

    Отказ (права нет, печать упала) оставляет эталон прежним: модели получают
    старую личность, а обновление выглядело бы успешным. Поэтому отказ — сигнал
    писателю тревог (карточка), а не тишина. Удачная печать снимает тревогу. Вывод sudo владельцу не показываем."""
    try:
        done = subprocess.run(["sudo", "-n", "/usr/local/lib/harness/self-seal", str(пакет())],
                              capture_output=True, text=True, timeout=60)
        refused = done.returncode != 0
        detail = f"код {done.returncode}: {(done.stderr or done.stdout).strip()[-300:]}"
    except (OSError, subprocess.SubprocessError) as error:
        refused, detail = True, f"не запущено: {error}"
    if refused:
        _сигнал_отказа_печати(detail)
    else:
        _позвать_писателя_тревог(["--resolve", "update:self-seal-refused"])


def _пересобрать_карточки() -> bool:
    """Карточки несут слой 1: после печати эталона они пересобираются по нему.

    Код 3 — эталона нет, карточки собраны из дерева (не сбой). Любой иной код, таймаут и
    ошибка запуска — сбой: True, если пересборка не удалась. Исключение наружу не выходит."""
    try:
        done = subprocess.run([sys.executable, str(КОРЕНЬ / "scripts" / "self-prompt.py"), "--карточки", "--в",
                               str(КОРЕНЬ / ".claude" / "agents")], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return True
    return done.returncode not in (0, 3)


def _эталон_личности() -> str:
    """Каталог эталона из того же источника, что читает self-prompt.py."""
    return os.environ.get("SELF_ETALON_DIR") or конф_модуль.корень_машины() + "/self"


def _позвать_писателя_тревог(args: list) -> None:
    try:
        subprocess.run(_писатель_тревог() + args, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        pass


def _сигнал_отказа_печати(detail: str) -> None:
    _позвать_писателя_тревог([
        "--key", "update:self-seal-refused", "--watcher", "update",
        "--title", "Обновление: эталон личности не напечатан (self-seal отказал)",
        "--text", f"После раскладки sudo self-seal отказал ({detail}). Модели читают прежний "
                  f"эталон {_эталон_личности()}. Напечатать эталон по кнопке согласия или "
                  "выдать право sudo на self-seal."])


def _разложить_пакет(archive=None, rollback_of=None) -> tuple:
    """Раскладка пакета в проект И пересборка производных → (раскладка_ок, упавшие).

    Пересборка обязательна: документ устройства собирается из реестра, и без
    неё гейт `check-registry.py` краснеет побайтно — то есть КАЖДОЕ
    обновление откатывалось бы самопроверкой. Упавшие сборщики отдаются
    отдельно от успеха раскладки: см. `_разложить_и_проверить`.
    """
    launched = _launch_layout(archive, rollback_of)
    if not launched and not _rollback_finished(launched, archive, rollback_of):
        return launched, []
    if launched:   # откат с кодом 1 не печатает: эталон ставит только удавшаяся раскладка
        _напечатать_эталон()
        карточки_упали = _пересобрать_карточки()
    else:
        карточки_упали = False
    упавшие = пересобрать_производные()
    if карточки_упали:
        упавшие = [*упавшие, ("карточки помощников", "self-prompt.py --карточки не собрал карточки")]
    # Новый демон без строки cron и без периода метки мёртв и незаметен
    # (находка C7): доустановка добавляет недостающее и ничего не удаляет.
    снимать_расписание = launched and archive is not None and rollback_of is None
    if снимать_расписание:
        _записать_снимок(archive / "crontab.до", _crontab_сейчас())
        _записать_снимок(archive / "harness.conf.до", _конфиг_сейчас())
        _записать_юниты_до(archive)
    доставлено = subprocess.run(
        [sys.executable, str(КОРЕНЬ / "scripts" / "install-new.py")],
        capture_output=True, text=True, timeout=300)
    # Перенос — до снимка «после»: откат по снимкам вернёт прежнему коду его имена режима.
    if launched and rollback_of is None:
        _перенести_режим()
    if снимать_расписание:
        _записать_снимок(archive / "crontab.после", _crontab_сейчас())
        _записать_снимок(archive / "harness.conf.после", _конфиг_сейчас())
    elif rollback_of is not None and archive is not None:
        снято, не_снято = _снять_строки_новой_версии(rollback_of)
        _записать_снимок(archive / "crontab.снято", "".join(с + "\n" for с in снято))
        if не_снято:
            _записать_снимок(archive / "crontab.не-снято", не_снято)
        _записать_снимок(archive / "harness.conf.перед-откатом", _конфиг_сейчас())
        снято_к, не_снято_к = _снять_строки_конфига_новой_версии(rollback_of)
        _записать_снимок(archive / "harness.conf.снято", "".join(с + "\n" for с in снято_к))
        if не_снято_к:
            _записать_снимок(archive / "harness.conf.не-снято", не_снято_к)
        снято_ю, не_снято_ю = _снять_юниты_новой_версии(rollback_of)
        _записать_снимок(archive / "юниты.снято", "".join(ю + "\n" for ю in снято_ю))
        if не_снято_ю:
            _записать_снимок(archive / "юниты.не-снято", не_снято_ю)
    if launched and archive is not None and rollback_of is None:
        _записать_шаги_после_двери(archive)
    return bool(launched) and доставлено.returncode == 0, упавшие


def _sweep_orphan_alerts() -> None:
    """Тревоги сторожей, которых откат убрал из раскладки, гасить больше некому (находка sample-34).
    Прежняя версия писателя довода может не знать — откат от этого не хуже."""
    writer = _layout_project()[0] / "scripts" / "alert-task.py"
    if not writer.is_file():
        return
    try:
        done = subprocess.run([sys.executable, str(writer), "--sweep-orphans"], capture_output=True,
                              text=True, timeout=120, stdin=subprocess.DEVNULL)
        print(f"[обновление] {_first_line(done.stdout or done.stderr)}")
    except (OSError, subprocess.SubprocessError) as беда:
        print(f"[обновление] тревоги снятых сторожей не погашены: {беда}", file=sys.stderr)


def _lay_out_and_sweep(archive=None, rollback_of=None) -> tuple:
    """Боевая раскладка: `_разложить_пакет`, а после отката — гашение тревог-сирот."""
    outcome = _разложить_пакет(archive=archive, rollback_of=rollback_of)
    if rollback_of is not None:
        _sweep_orphan_alerts()
    return outcome


# Один переключатель режима (решение владельца 18.12): «полный» дублировал средний,
# ручку скорости считает судья от нагрузки, хакатон — запись режима, а не срок.
OLD_MODE_NAMES = {"полный": "обычный", "средний": "обычный", "лёгкий": "экономный"}
DROPPED_MODE_KEYS = ("HACKATHON_UNTIL", "SPEED_MODE")
# Средний раньше полного: при обоих слепках обычный наследует запись среднего.
OLD_MODE_SNAPSHOTS = (("лёгкий", "экономный"), ("средний", "обычный"), ("полный", "обычный"))
# [ \t], а не \s: у «КЛЮЧ=» без значения \s съел бы перевод строки, и значение легло бы следом.
CONF_KEY_LINE = re.compile(r"""[ \t]*([A-Z][A-Z0-9_]*)[ \t]*=[ \t]*("[^"]*"|'[^']*'|[^#\s]*)""")


def _hackathon_in_force(until: str, now: datetime) -> bool:
    try:
        срок = datetime.fromisoformat(until)
    except ValueError:      # пусто, «0» — срока нет
        return False
    # Без пояса — не в силе, как у прежнего hackathon._deadline_of: время без пояса не сравнить.
    return срок.tzinfo is not None and срок > now


def _renamed_mode(значения: dict) -> str:
    прежний = значения.get("HARNESS_MODE", "")
    # Пусто пишется явно обычным: читатели не гадают об умолчании (решение управляющего).
    return OLD_MODE_NAMES.get(прежний, прежний) or harness_modes.DEFAULT_MODE


def _migrated_mode(text: str, now: datetime) -> str:
    значения = конф_модуль.из_текста(text)
    if _hackathon_in_force(значения.get("HACKATHON_UNTIL", ""), now):
        return "хакатон"
    return _renamed_mode(значения)


def migrate_mode_conf(text: str, now: datetime | None = None) -> str:
    """harness.conf копии на один переключатель — правкой строк, комментарии и прочее целы.

    Удаление HACKATHON_UNTIL — не потеря: срок в силе перенесён в HARNESS_MODE."""
    режим = _migrated_mode(text, now or datetime.now().astimezone())
    строки = []
    for строка in text.splitlines(keepends=True):
        ключ = CONF_KEY_LINE.match(строка)
        имя = ключ.group(1) if ключ else ""
        if имя in DROPPED_MODE_KEYS:
            continue
        if имя == "HARNESS_MODE" and конф_модуль.из_текста(строка)[имя] != режим:
            строка = f'{строка[:ключ.start(2)]}"{режим}"{строка[ключ.end(2):]}'
        строки.append(строка)
    итог = "".join(строки)
    if "HARNESS_MODE" not in конф_модуль.из_текста(итог):
        итог += f'HARNESS_MODE="{режим}"\n'
    return итог


def migrate_mode_snapshots(state_dir: Path) -> list:
    """Слепки режимов старых имён — под новые → ["старое → новое"].

    Занятое новое имя не перетирается, а лишний старый отходит под не-.json именем: удалять
    слепок — решение владельца (И-1), а *.json в каталоге панель читает как режим."""
    каталог = Path(state_dir) / "modes"
    сделано = []
    for старое, новое in OLD_MODE_SNAPSHOTS:
        слепок, цель = каталог / f"{старое}.json", каталог / f"{новое}.json"
        if not слепок.is_file():
            continue
        if цель.exists():
            цель = каталог / f"{слепок.name}.до-переноса-{datetime.now():%Y%m%d%H%M%S%f}"
        слепок.rename(цель)
        сделано.append(f"{слепок.name} → {цель.name}")
    return сделано


def _save_mode_before_hackathon(текст: str, новый: str, state_dir: Path) -> list:
    """Срок в силе ставит метку хакатон, а значения в конфигах остаются прежнего режима:
    их слепок под новым именем прежнего — дорога назад при первом выходе из хакатона.

    Слепок пишет save_snapshot писателя режима, а не сам harness-mode.py: тот при входе
    правит models.yaml и pipeline.yaml, а их откат выката по снимкам «до/после» не
    возвращает (живые настройки раскладка не трогает)."""
    прежний = _renamed_mode(конф_модуль.из_текста(текст))
    if конф_модуль.из_текста(новый).get("HARNESS_MODE") != "хакатон" or прежний == "хакатон":
        return []
    писатель_режима = _соседний("harness_mode_writer", "harness-mode.py")
    ключи = harness_modes.all_keys(harness_modes.load())
    значения = писатель_режима.read_values(ключи, Path(конф_модуль.путь_harness_conf()),
                                           КОРЕНЬ / "harness" / "config")
    писатель_режима.save_snapshot(state_dir, прежний, значения)
    return [f"слепок {прежний}.json из значений до хакатона"]


def _перенести_режим() -> None:
    """Перенос на копии — под замком живых конфигов: те же файлы пишут harness-mode.py и
    доустановка. Сбой — строка в журнал обновления, поток обновления идёт дальше."""
    try:
        with harness_modes.live_config_lock():
            сделано = _перенести_режим_под_замком()
    except OSError as беда:
        сделано = None
        print(f"[обновление] перенос режима не сделан: {беда}")
    if сделано:    # журнал обновления несёт только сделанное: строка «ничего» — шум на каждом выпуске
        print(f"[обновление] перенос на один переключатель режима: {', '.join(сделано)}")


def _перенести_режим_под_замком() -> list | None:
    текст = _конфиг_сейчас()
    if текст is None:   # непрочитанный конфиг, принятый за пустой, перетёрся бы одной строкой режима
        print("[обновление] перенос режима не сделан: harness.conf не прочитан")
        return None
    новый = migrate_mode_conf(текст)
    state_dir = Path(конф_модуль.panel_state_dir())
    # Слепок — раньше переноса старых: прежний слепок того же режима отойдёт в сторону, а не затрёт свежий.
    сделано = _save_mode_before_hackathon(текст, новый, state_dir)
    if новый != текст:
        писатель.записать_атомарно(Path(конф_модуль.путь_harness_conf()), новый)
        сделано.append("harness.conf")
    return сделано + migrate_mode_snapshots(state_dir)


def _каталог_юнитов() -> Path:
    return Path(os.environ.get("HARNESS_SYSTEMD_DIR") or "/etc/systemd/system")


def _юниты_харнеса() -> list:
    """Имена harness-* в каталоге юнитов; каталог не читается — OSError."""
    return sorted(п.name for п in _каталог_юнитов().iterdir() if п.name.startswith("harness-"))


def _записать_юниты_до(архив: Path) -> None:
    """Снимок «до» для отката: юниты ставит root-часть после прямого прогона, и без него
    не отличить новые от прежних. Не прочитан — файл `юниты.до.сбой`."""
    try:
        имена = _юниты_харнеса()
    except OSError:
        _записать_снимок(архив / "юниты.до", None)
        return
    _записать_снимок(архив / "юниты.до", "".join(и + "\n" for и in имена))


def _команда_systemctl() -> list:
    return shlex.split(os.environ.get("HARNESS_SYSTEMCTL") or "sudo -n systemctl")


def _снять_юниты_новой_версии(прямой_архив) -> tuple:
    """Откат: harness-юниты «сейчас − до» выключить и убрать → (снятые, слова о не снятых).

    Прав может не быть (юниты root): тогда ничего не падает, а владельцу уходит точная
    команда. Нет снимка «до» — не снимается ничего: разность без него снесла бы прежние юниты."""
    if (прямой_архив / "юниты.до.сбой").exists():
        return [], "снимок юнитов до прямого прогона не прочитан — ничего не снято"
    try:
        до = set((прямой_архив / "юниты.до").read_text(encoding="utf-8").split())
    except OSError:
        return [], ""
    try:
        новые = [ю for ю in _юниты_харнеса() if ю not in до]
    except OSError as беда:
        return [], f"каталог юнитов не прочитан ({беда})"
    снято, беды = [], []
    for юнит in новые:
        файл = _каталог_юнитов() / юнит
        команда_root = (f"sudo systemctl disable --now {юнит} && sudo rm {файл} "
                        f"&& sudo systemctl daemon-reload")
        try:
            готово = subprocess.run([*_команда_systemctl(), "disable", "--now", юнит],
                                    capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            беды.append(f"{юнит} — запустите: {команда_root}")
            continue
        if готово.returncode != 0:
            беды.append(f"{юнит} — запустите: {команда_root}")
            continue
        try:
            файл.unlink()
        except OSError:
            беды.append(f"{юнит} выключен, файл остался — запустите: sudo rm {файл} && sudo systemctl daemon-reload")
            continue
        снято.append(юнит)
    if снято:
        try:
            subprocess.run([*_команда_systemctl(), "daemon-reload"], capture_output=True,
                           text=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            беды.append("daemon-reload не выполнен — запустите: sudo systemctl daemon-reload")
    return снято, "; ".join(беды)


def _слова_о_снятых_юнитах(архив_отката) -> str:
    слова = ""
    try:
        снято = (архив_отката / "юниты.снято").read_text(encoding="utf-8").split()
        слова = f" Снято из systemd (юниты новой версии): {'; '.join(снято)}." if снято else ""
    except OSError:
        pass
    try:
        не_снято = (архив_отката / "юниты.не-снято").read_text(encoding="utf-8").strip()
    except OSError:
        return слова
    return f"{слова} юниты не сняты: {не_снято}." if не_снято else слова


def _crontab_сейчас() -> str | None:
    """Текст crontab; «no crontab for» — пусто законно; None — снять не удалось.

    Сбой, принятый за пустой crontab, делает «после − до» равным всему crontab, и откат
    снял бы строки владельца."""
    try:
        готово = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if готово.returncode == 0:
        return готово.stdout
    return "" if "no crontab for" in готово.stderr else None


def _записать_снимок(путь: Path, текст: str | None) -> None:
    """Снимок crontab или harness.conf; не снятый — файл `<имя>.сбой`: откат отличит сбой от раскладки без расписания."""
    try:
        if текст is None:
            (путь.parent / f"{путь.name}.сбой").write_text("снимок не прочитан\n", encoding="utf-8")
        else:
            путь.write_text(текст, encoding="utf-8")
    except OSError as беда:
        print(f"[обновление] снимок {путь.name} не записан: {беда}")


def _снять_строки_новой_версии(прямой_архив) -> tuple:
    """Откат: из нынешнего crontab снять строки, которые добавила доустановка прямого
    прогона (после − до), по точному совпадению строки → (снятые строки, почему не снято).

    Доустановка только добавляет, и без снятия прежняя версия держит задания новой.
    Прочие строки, в том числе владельца с тем же именем задания, не трогаются. Нет
    снимка «до» или «после» — не снимается ничего: разность без них снесла бы чужое."""
    if any((прямой_архив / f"crontab.{снимок}.сбой").exists() for снимок in ("до", "после")):
        return [], "снимок crontab до доустановки не прочитан"
    try:
        до = (прямой_архив / "crontab.до").read_text(encoding="utf-8").splitlines()
        после = (прямой_архив / "crontab.после").read_text(encoding="utf-8").splitlines()
    except OSError:
        return [], ""
    добавлено = set(после) - set(до)
    нынешний = _crontab_сейчас()
    if нынешний is None:
        return [], "crontab не прочитан"
    строки = нынешний.splitlines()
    снято = [с for с in строки if с in добавлено]
    if not снято:
        return [], ""
    остаток = "".join(с + "\n" for с in строки if с not in добавлено)
    try:
        подмена = subprocess.run(["crontab", "-"], input=остаток, text=True,
                                 capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as беда:
        return [], str(беда)
    if подмена.returncode != 0:
        return [], подмена.stderr.strip() or f"crontab - вернул код {подмена.returncode}"
    return снято, ""


def _конфиг_сейчас() -> str | None:
    """Текст живого harness.conf; нет файла — пусто законно; None — прочитать не удалось.

    Тот же договор, что у crontab: сбой, принятый за пустой конфиг, сделал бы «после − до»
    равным всему конфигу, и откат снёс бы ключи владельца."""
    try:
        return Path(конф_модуль.путь_harness_conf()).read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeDecodeError):
        return None


def _строки_конфига_после_отката(нынешние, до, после) -> list:
    """Строки «после − до» убрать, строки «до − после» вернуть на прежнее место.

    Дописанное владельцем после укладки в обе разности не входит и остаётся. Изменённая
    доустановкой строка (метки HEARTBEAT_PERIODS) — это пара: новая уходит, прежняя
    встаёт на место новой, а не в конец файла."""
    добавлено, было_после = set(после) - set(до), set(после)
    прежние = iter([с for с in до if с not in было_после])
    итог = []
    for строка in нынешние:
        if строка not in добавлено:
            итог.append(строка)
        elif (вернуть := next(прежние, None)) is not None:
            итог.append(вернуть)
    return итог + list(прежние)


def _снять_строки_конфига_новой_версии(прямой_архив) -> tuple:
    """Откат: вернуть harness.conf к состоянию до доустановки прямого прогона →
    (снятые строки, почему не снято).

    Доустановка дописывает метки и ключи новой версии, и без возврата сторож пульса
    объявляет демоны новой версии мёртвыми (копия сети 20.11). Нет снимка
    «до» или «после» — не снимается ничего. Ничего не изменилось — файл не пишется."""
    if any((прямой_архив / f"harness.conf.{снимок}.сбой").exists() for снимок in ("до", "после")):
        return [], "снимок harness.conf до доустановки не прочитан"
    try:
        до = (прямой_архив / "harness.conf.до").read_text(encoding="utf-8").splitlines()
        после = (прямой_архив / "harness.conf.после").read_text(encoding="utf-8").splitlines()
    except OSError:
        return [], ""
    нынешний = _конфиг_сейчас()
    if нынешний is None:
        return [], "harness.conf не прочитан"
    строки = нынешний.splitlines()
    добавлено = set(после) - set(до)
    снято = [с for с in строки if с in добавлено]
    новые = _строки_конфига_после_отката(строки, до, после)
    if новые == строки:
        return [], ""
    файл = Path(конф_модуль.путь_harness_conf())
    try:
        # Копия до записи (И-1) — снимок «перед-откатом» в архиве отката, его пишет вызывающий:
        # копия панели легла бы в живой LOG_DIR и из пробы.
        писатель.записать_атомарно(файл, "".join(с + "\n" for с in новые))
    except OSError as беда:
        return [], str(беда)
    return снято, ""


def _слова_о_снятом_конфиге(архив_отката) -> str:
    """Слова канала называют только КЛЮЧИ: значение строки конфига бывает паролем
    (учётка Postgres стенда), а сообщение уходит в Telegram (И-3)."""
    слова = ""
    try:
        снято = (архив_отката / "harness.conf.снято").read_text(encoding="utf-8").splitlines()
        ключи = sorted({с.split("=", 1)[0].strip() for с in снято})
        слова = f" Возвращено в harness.conf (ключи новой версии): {', '.join(ключи)}." if ключи else ""
    except OSError:
        pass
    try:
        не_снято = (архив_отката / "harness.conf.не-снято").read_text(encoding="utf-8").strip()
    except OSError:
        return слова
    return f"{слова} не возвращено в harness.conf: {не_снято}." if не_снято else слова


def _слова_о_снятом_crontab(архив_отката) -> str:
    слова = ""
    try:
        снято = (архив_отката / "crontab.снято").read_text(encoding="utf-8").splitlines()
        слова = f" Снято из расписания (строки новой версии): {'; '.join(снято)}." if снято else ""
    except OSError:
        pass
    try:
        не_снято = (архив_отката / "crontab.не-снято").read_text(encoding="utf-8").strip()
    except OSError:
        return слова
    return f"{слова} не снято из расписания: {не_снято}." if не_снято else слова


def _записать_шаги_после_двери(archive) -> None:
    """Карточки, производные и доустановка пишут в проект после раскладчика: их записи —
    в тот же журнал отката (снимок «до» раскладчик положил в архив)."""
    записано = subprocess.run(
        [sys.executable, "-B", str(КОРЕНЬ / "scripts" / "lib" / "layout_after.py"), "record",
         str(КОРЕНЬ), str(archive)],
        capture_output=True, text=True, timeout=300)
    строка = (записано.stdout or записано.stderr).strip().splitlines()
    print(f"[обновление] {строка[-1] if строка else 'журнал шагов после двери: без ответа'}")


def _rollback_finished(launched, archive, rollback_of) -> bool:
    """Откат дошёл до «итог», но дверь вернула 1 (занятый путь): файлы уже разложены, и проект
    без пересборки производных остался бы с производными новой версии."""
    if launched is not False and not isinstance(launched, LayoutFailed) or rollback_of is None or archive is None:
        return False
    journal = layout_journal.read_journal(archive)[0]
    return journal is not None and journal.mode == "откат" and journal.has_total


def _new_files_count(forward) -> int | None:
    """Сколько файлов новой версии положил прямой прогон; None — журнал не прочитан."""
    journal, reason = layout_journal.read_journal(forward)
    if journal is None:
        return 0 if reason is None else None
    return layout_journal.count_new_version_files(journal)


def _in_parens(count: int | None) -> str:
    return "" if count is None else f" ({count})"


def _rollback_report(forward, rollback, result) -> tuple[str, dict | None]:
    """Слова владельцу об откатной раскладке и её итог по журналу отката (или None).

    «Убраны: 0» без журнала отката была бы ложью: раскладчик без Ф-г игнорирует
    довод --откат и раскладывает прежнюю версию как обычно."""
    count = _new_files_count(forward)
    journal, reason = layout_journal.read_journal(rollback)
    outcome = layout_journal.rollback_outcome(journal) if journal is not None else None
    finished = outcome is not None and outcome["по журналу"]
    if isinstance(result, LayoutTimedOut):
        if finished and not journal.has_total:
            return (f" Откат оборван по времени: возвращено {outcome['снято'] + outcome['возвращено']}, "
                    f"осталось {outcome['строк без готово']}."), None
        return (f" Откат оборван по времени: файлы новой версии могут остаться"
                f"{_in_parens(count)}."), None
    if isinstance(result, LayoutNotStarted):
        return f" Файлы новой версии не убраны{_in_parens(count)}: {result.reason.rstrip('.')}.", None
    if not result and finished and journal.has_total:
        return _occupied_words(outcome), outcome
    if not result:
        return (" Внимание: раскладка прежней версии не удалась — проект может "
                "нести устаревшие производные."), None
    if reason:
        return (f" Файлы новой версии не убраны{_in_parens(count)}: "
                f"журнал отката не прочитан: {reason}."), None
    if not finished:
        return (" Файлы новой версии не убраны: прежняя версия раскладчика "
                "откатывать по журналу не умеет."), None
    return _rollback_words(outcome), outcome


def _rollback_words(outcome: dict) -> str:
    words = (f" Файлы новой версии убраны: {outcome['снято']}. "
             f"Свои файлы возвращены: {outcome['возвращено']}.")
    kept = Counter(why for why, _ in outcome["оставлено"])
    edited = kept.pop("правлен после обновления", 0)
    if edited:
        words += f" Оставлено на месте (правлены после обновления): {edited}."
    other = sum(kept.values())
    if other:
        words += f" Оставлено на месте по другим причинам: {other}."
    return words


def _occupied_words(outcome: dict) -> str:
    busy = [path for why, path in outcome["оставлено"] if why == "занято"]
    if not busy:
        return _rollback_words(outcome)
    return (f"{_rollback_words(outcome)} Есть занятые пути, не возвращены ({len(busy)}): "
            f"{', '.join(busy[:5])}. Производные пересобраны.")


def _orphan_report(archives) -> tuple[str, list]:
    """Прошлые раскладки без итога, которые разобрала эта постановка (прямой или откатный
    прогон назвал свой архив в строке «разобран»). Числа берутся из журналов, а не из
    вывода двери: вывод могли не прочесть."""
    project = конф_модуль.конфиг().get("PROJECT_NAME", "")
    found = layout_journal.resolved_by_archive(
        str(_layout_root()), project, {str(archive) for archive in archives})
    names = [[Path(str(archive)).name, k] for archive, k in found]
    words = "".join(
        f" Прошлая раскладка оборвалась на середине: {k} {_plural_ru(k, 'файл', 'файла', 'файлов')} без итога."
        for _, k in names)
    return words, names


def _archive_line(result: dict) -> str | None:
    """Строка журнала обновления: где архив раскладки и что в нём; архива нет — нет строки."""
    archive = result.get("архив раскладки")
    journal = layout_journal.read_journal(archive)[0] if archive else None
    if journal is None:
        return None
    kinds = Counter(action.kind for action in journal.actions)
    return (f"[обновление] архив раскладки: {archive}; перекрыто {kinds['перекрыт']}, "
            f"новых {kinds['положен-новый']}, снято {kinds['снят']}")


CGROUP_FILE = Path("/proc/self/cgroup")
_own_units: list = []   # службы, чей перезапуск убьёт этот процесс: ждут его конца


def _inside_unit(unit: str) -> bool:
    """Процесс живёт в cgroup этой службы? `setsid` и `nohup` из неё не выводят."""
    try:
        return any(unit in line.strip().split("/") for line in CGROUP_FILE.read_text(encoding="utf-8").splitlines())
    except OSError:
        return False


RESTART_TIMEOUT_SEC = 120


def _cgroup_hidden() -> bool:
    """В cgroup процесса нет ни одного имени (`0::/`): свою службу по ней не узнать."""
    try:
        lines = CGROUP_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return True
    return not any(line.split(":", 2)[-1].strip("/") for line in lines)


def _restart_unit(unit: str) -> bool:
    try:
        done = subprocess.run(["sudo", "-n", "systemctl", "restart", unit],
                              capture_output=True, timeout=RESTART_TIMEOUT_SEC).returncode == 0
        trouble = "" if done else "не перезапущена и работает на прежнем коде"
    # PermissionError — тот же предел: sudo — процесс root, и снять его по пределу ядро не даёт.
    except (subprocess.TimeoutExpired, PermissionError):
        done, trouble = False, (f"не подтвердила перезапуск за {RESTART_TIMEOUT_SEC} с и может работать "
                                f"на прежнем коде")
    if trouble:
        print(f"[обновление] {unit} {trouble}. Перезапустить: sudo systemctl restart {unit}", file=sys.stderr)
    # Отказ в чужой службе — нехватка прав, её везёт строителю отчёт установки (root-часть).
    if trouble and (unit in _own_units or "не подтвердила" in trouble):
        _сказать_владельцу(f"Служба {unit} {trouble}.")
    return done


def _перезапустить_службы() -> bool:
    """Носители обновлённого кода — RESTARTED_UNITS, диспетчер последним.

    Службу, из которой запущен сам обновлятор, systemd гасит вместе с ним (KillMode=control-group,
    находка копии сети 23.12.2026): её перезапуск откладывается до конца процесса. Выйти из cgroup
    самому нельзя: у агента копии нет ни root на systemd-run, ни своей шины systemd --user."""
    _own_units[:] = [unit for unit in RESTARTED_UNITS if _inside_unit(unit)]
    return all([_restart_unit(unit) for unit in RESTARTED_UNITS if unit not in _own_units])


def _restart_own_units() -> None:
    """Последнее действие процесса: на удавшемся перезапуске он здесь и кончается."""
    for unit in _own_units:
        print(f"[обновление] последним шагом перезапускаю {unit}: обновлятор запущен из неё")
        _restart_unit(unit)


# Постановку ведёт обновлятор НОВОЙ версии. Находка копии сети
# 14.11.2026: 0.12.1 не вставал — ворота «до» звал update.py, который уже стоял
# у копии (предел 1800 с, вывод в память), и починки 0.12.1 до этого места не
# доходили. Договор между версиями обновлятора — довод «--корень <проект>» и
# метка в окружении (коммит, чьим обновлятором идёт процесс); прежние и будущие
# версии держат его одинаково.
МЕТКА_ПЕРЕЗАПУСКА = "HARNESS_UPDATE_RELAUNCHED"
# Что судится «тот же обновлятор» — его код; config едет с ним, потому что
# process_library ищет реестр процессов рядом с собой.
ПУТИ_ОБНОВЛЯТОРА = ("harness/scripts/update.py", "harness/scripts/lib")
ПУТИ_ИЗВЛЕЧЕНИЯ = (*ПУТИ_ОБНОВЛЯТОРА, "harness/config")
ПРЕФИКС_ИЗВЛЕЧЕНИЯ = "harness-update-new-"
# Мост для копии, чей update.py перезапускаться ещё не умеет: та же постановка
# обновлятором из публичной сборки, без правки файлов копии руками. Пакет копия
# находит своим же update.py, публичный коммит — его же сверкой (FETCH_HEAD).
КОМАНДА_ПЕРЕХОДА = (
    "cd {проект} && python3 scripts/update.py --сверить; "
    "P=$(python3 -c 'import runpy; print(runpy.run_path(\"scripts/update.py\")[\"пакет\"]())') && "
    "D=$(mktemp -d -t harness-update-new-XXXXXX) && "
    "git -C \"$P\" archive FETCH_HEAD harness/scripts/update.py harness/scripts/lib harness/config"
    " | tar -x -C \"$D\" && "
    "{{ grep -q HARNESS_UPDATE_RELAUNCHED \"$D/harness/scripts/update.py\" || "
    "{{ echo '[переход] в публичной сборке ещё нет обновлятора с перезапуском' >&2; false; }}; }} && "
    "python3 \"$D/harness/scripts/update.py\" --корень \"$PWD\" --поставить")


def _blob(файл: Path) -> str | None:
    """Хэш файла так, как его считает git (blob); None — файла нет."""
    try:
        данные = файл.read_bytes()
    except OSError:
        return None
    return hashlib.sha1(b"blob %d\0" % len(данные) + данные).hexdigest()


def _обновлятор_отличается(каталог: Path, коммит: str) -> bool:
    """Код обновлятора в коммите не тот, что исполняется сейчас? Сверяются файлы
    коммита: лишний файл в lib проекта своим обновлятор не делает."""
    дерево = _гит("ls-tree", "-r", коммит, "--", *ПУТИ_ОБНОВЛЯТОРА, где=каталог)
    свои = Path(__file__).resolve().parent
    for строка in дерево.stdout.splitlines():
        сведения, путь = строка.split("\t", 1)
        if _blob(свои / Path(путь).relative_to("harness/scripts")) != сведения.split()[2]:
            return True
    return False


def _извлечь_обновлятор(каталог: Path, коммит: str) -> Path | None:
    """Обновлятор коммита во временный каталог → путь его update.py; None — не извлёкся."""
    куда = Path(tempfile.mkdtemp(prefix=ПРЕФИКС_ИЗВЛЕЧЕНИЯ))
    архив = subprocess.run(["git", "archive", "--format=tar", коммит, "--", *ПУТИ_ИЗВЛЕЧЕНИЯ],
                           cwd=str(каталог), capture_output=True, timeout=120)
    новый = куда / ПУТИ_ОБНОВЛЯТОРА[0]
    if архив.returncode == 0:
        with tarfile.open(fileobj=io.BytesIO(архив.stdout)) as tar:
            tar.extractall(куда, filter="data")
    if новый.is_file():
        return новый
    shutil.rmtree(куда, ignore_errors=True)
    return None


def _перезапуститься_новой_версией(argv: list) -> None:
    """После fetch, до ворот: пришёл другой обновлятор — постановку ведёт он (exec).
    Возвращается, только если перезапуск не нужен или не удался: тогда ведёт этот."""
    if os.environ.get(МЕТКА_ПЕРЕЗАПУСКА):
        return
    ответ = спросить_обновления()
    if ответ.get("беда") or not ответ["есть новое"]:
        return
    if _release_refusal(пакет(), ответ):
        return
    каталог, коммит = пакет(), ответ["коммит"]
    if not _обновлятор_отличается(каталог, коммит):
        return
    новый = _извлечь_обновлятор(каталог, коммит)
    if новый is None:
        print(f"[обновление] обновлятор {коммит[:7]} не извлечён — постановку ведёт прежний",
              file=sys.stderr)
        return
    print(f"[обновление] постановку ведёт обновлятор новой версии {коммит[:7]}")
    sys.stdout.flush()
    sys.stderr.flush()
    os.execve(sys.executable, [sys.executable, str(новый), "--корень", str(КОРЕНЬ), *argv],
              {**os.environ, МЕТКА_ПЕРЕЗАПУСКА: коммит})


def _взять_корень(argv: list) -> list:
    """«--корень <проект>»: обновлятор исполняется из извлечения, а судит и ставит
    проект. Своё извлечение он убирает на выходе. → доводы без этой пары."""
    global КОРЕНЬ
    if "--корень" not in argv:
        return argv
    место = argv.index("--корень")
    КОРЕНЬ = Path(argv[место + 1]).resolve()
    извлечение = Path(__file__).resolve().parents[2]
    if извлечение.name.startswith(ПРЕФИКС_ИЗВЛЕЧЕНИЯ):
        atexit.register(shutil.rmtree, извлечение, True)
    return argv[:место] + argv[место + 2:]


# Договор сверки с update-watch — КОД возврата, а не фраза вывода: текст
# остаётся для человека и меняется свободно.
КОД_ЕСТЬ_НОВОЕ = 3
UNFINISHED_CODE = 4   # постановка оборвана: сторож зовёт --откатить-оборванную
RUNNING_CODE = 5      # постановка идёт: её замок занят
UNREADABLE_CODE = 6   # оборвана, а запись не читается: тот же зов отложит её и скажет владельцу


def _unfinished_code() -> int:
    """Код незаконченной постановки со словами в вывод; 0 — такой нет. Жив ли обновлятор, судит
    замок: ядро снимает его со смертью процесса, а pid в записи мог бы достаться чужому."""
    запись = _последняя_постановка()[1]
    if not запись.get(UNFINISHED):
        return 0
    with _замок_постановки() as свободен:
        слово = "оборвана на середине" if свободен else "идёт сейчас"
        коммит = запись.get("коммит")
        print(f"[обновление] постановка {str(коммит)[:7] if коммит else '(запись не читается)'} не закончена: {слово}")
        if not свободен:
            return RUNNING_CODE
        return UNFINISHED_CODE if коммит else UNREADABLE_CODE


def _seed_command(ask: bool) -> int:
    """Итог последней раскладки: ничего не раскладывает и не пишет в проект. Спрашивает
    только по `--затравка-спросить`, и то по найденному последним прогоном."""
    view = layout_history.last_seed_view(конф_модуль.log_dir())
    if view is None:
        print("[обновление] затравки нет: прогона ещё не было")
        return 0
    if isinstance(view, layout_history.Unreadable):
        print(f"[обновление] затравка не прочитана: {view.reason}", file=sys.stderr)
        return 1
    stamp = f"прогон {view.ts:%Y-%m-%d %H:%M}"
    if not view.paths:
        print(f"[обновление] снимать по истории нечего ({stamp})")
        return 0
    print(f"[обновление] {view.line} ({stamp})")
    if ask:
        _ask_about_seed(view.paths, _спросить_владельца)
    return 0


def _напечатать_причины(слово: str, причины) -> None:
    # В stdout: копия ведёт вывод в журнал одним «>», stderr до неё не доходил (копии сети 15.11).
    for имя, строки in (причины or {}).items():
        print(f"[обновление] {слово} {имя}: {' | '.join(строки) or 'вывода нет'}")


def _дописать_номер_бота() -> None:
    """Номер бота (TG_BOT_ID) нужен панели для входа живой карты. Установщик его не пишет, а
    полная доустановка идёт лишь после выкаченного выпуска: копия без нового выпуска стояла
    без номера, и карта просила вход. Дверь идемпотентна; её отказ обновление не роняет."""
    try:
        готово = subprocess.run([sys.executable, str(КОРЕНЬ / "scripts" / "install-new.py"), "--номер-бота"],
                                capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as беда:
        print(f"[обновление] номер бота не сверен: {беда}", file=sys.stderr)
        return
    if готово.stdout.strip():
        print(готово.stdout.strip())
    if готово.returncode != 0:
        print(f"[обновление] номер бота не дописан: {готово.stderr.strip()[-300:]}", file=sys.stderr)


def main(argv: list) -> int:
    # Фоном с выводом в файл лог стоял пустым 1 ч 49 мин (копия сети, 14.11.2026):
    # ход постановки обязан быть виден снаружи, пока она идёт. Перехваченный пробой
    # поток (StringIO) буфера файла не имеет.
    for поток in (sys.stdout, sys.stderr):
        if isinstance(поток, io.TextIOWrapper):
            поток.reconfigure(line_buffering=True)
    # До _взять_корень: atexit идёт с конца, и извлечение убирается раньше последнего перезапуска.
    atexit.register(_restart_own_units)
    argv = _взять_корень(argv)
    _дописать_номер_бота()
    if "--pin-release-key" in argv:
        слово = _with_key_gap(_pin_release_key() or "ключа в выпуске нет")
        print(f"[обновление] ключ выпуска: {слово}")
        return 0 if слово.startswith("закреплён") else 1
    if "--поставить" in argv:
        if release_key_delivery.is_unusable():   # иначе суд подписи откажет, и чинить будет некому
            print(f"[обновление] ключ выпуска: {_pin_release_key()}")
        _перезапуститься_новой_версией(argv)
        before, said, started = версия_установки().get("коммит", ""), [], time.monotonic()

        def say(text: str) -> None:
            said.append(text)
            _сказать_владельцу(text)
        итог = поставить(сказать=say,
                         reset_own="--сбросить-свои" in argv,
                         despite_reds="--несмотря-на-красные" in argv)
        if итог.get("поставлено"):   # новые ключи образца — забота обновления, не человека (слово владельца 10.12)
            итог["ключи настроек"] = config_backfill.after_install(КОРЕНЬ, итог.get("архив раскладки"),
                                                                   _позвать_писателя_тревог)
            итог["ключ выпуска"] = _with_key_gap(_pin_release_key())
        report = _report_install(итог, before, said, math.ceil((time.monotonic() - started) / 60))
        print(f"[обновление] отчёт установки хозяину: {report or 'отправлен'}")
        archive_line = _archive_line(итог)
        if archive_line:
            print(archive_line)
        if итог.get("поставлено"):
            print(f"[обновление] поставлено: {итог['коммит'][:7]}; "
                  f"проверки: {итог['проверки']}")
            if итог.get("довезти"):
                print(f"[обновление] root-часть установки не доехала — запустите: {итог['довезти']}")
            if итог.get("несмотря на красные"):
                print(f"[обновление] поставлено по слову владельца, несмотря на красные; "
                      f"вернуть: «{СЛОВА_ОТКАТА}»")
                _напечатать_причины("новая красная", итог.get("причины новых красных"))
            _напечатать_причины("прочая новая красная", итог.get("прочие новые красные"))
            return 0
        print(f"[обновление] не поставлено: {итог.get('беда')}", file=sys.stderr)
        _напечатать_причины("новая красная", итог.get("причины новых красных"))
        _напечатать_причины("прочая новая красная", итог.get("прочие новые красные"))
        return 1
    if "--откатить" in argv or "--откатить-оборванную" in argv:
        итог = (откатить_последнюю(сказать=_сказать_владельцу) if "--откатить" in argv
                else roll_back_interrupted(_сказать_владельцу))
        if итог is None:
            return 0
        if not итог.get("откат удался"):
            print(f"[обновление] не откачено: {итог.get('беда')}", file=sys.stderr)
            return 1
        print(f"[обновление] откат на {итог['откат'][:7]}")
        return 0
    if "--пересобрать-производные" in argv:
        # Дверь для раскладчика: одна и та же пересборка, что зовёт обновление.
        не_собрано = пересобрать_производные()
        for файл, хвост in не_собрано:
            print(f"{файл} — {хвост or 'без текста'}", file=sys.stderr)
        return 1 if не_собрано else 0
    if "--затравка" in argv or "--затравка-спросить" in argv:
        return _seed_command("--затравка-спросить" in argv)
    if "--оборвана" in argv:   # только состояние записи, без сети: спрашивает старт диспетчера
        return _unfinished_code()
    if "--версия" in argv:
        версия = версия_установки()
        print(json.dumps(версия or {"нет данных": "версия ещё не записана"},
                         ensure_ascii=False))
        return 0
    код = _unfinished_code()
    if код:
        return код
    ответ = спросить_обновления()
    if ответ.get("беда"):
        print(f"[обновление] спросить не удалось: {ответ['беда']}", file=sys.stderr)
        return 2
    if ответ["есть новое"]:
        print(f"[обновление] есть новая версия: {ответ['коммит'][:7]} "
              f"от {ответ['дата']}")
        return КОД_ЕСТЬ_НОВОЕ
    print(f"[обновление] стоит последняя версия: {ответ['коммит'][:7]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
