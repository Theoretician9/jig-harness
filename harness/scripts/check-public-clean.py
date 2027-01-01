#!/usr/bin/env python3
"""Гейт: в публичной сборке нет следов ЭТОЙ установки.

Судит собранное дерево и его историю — то есть РЕЗУЛЬТАТ, а не источник.
Образцы берутся независимо от списка сборщика: сборщик, проверяющий сам
себя, зелен по построению («что заменил — того и нет»), и след, которого в
его данных нет, уехал бы наружу молча.

Источники образцов:
  * значения ключей паспорта установки (имя и путь проекта, номер чата
    владельца, имя продукта и его прозвища, домашний каталог агента);
  * адреса хранилищ, на которые смотрит пакет (git remote);
  * почты авторов коммитов проекта;
  * имя сервера.

Чего здесь нарочно НЕТ: имени пользователя самого по себе, режима работы,
каталога журналов. Замер дна 12.09.2026: «agent» встречается в дереве 199
раз, «semi» 68, /var/log/harness 93 — гейт с такими образцами был бы красным
всегда, а краснеющий без причины гейт отключают. Домашний путь /home/<имя>
ловится целиком — он и есть след.

В выводе — ИМЯ ключа, а не значение: вывод уезжает в журнал публикации и в
канал, и печатать там номер чата владельца незачем.

Запуск:
  python3 scripts/check-public-clean.py <каталог сборки>
  python3 scripts/check-public-clean.py <каталог> --без-имён-копий
  python3 scripts/check-public-clean.py --обезличить < текст
  python3 scripts/check-public-clean.py --selftest

Флаг --свежесть-не-судить пропускает ТОЛЬКО проверку «метка называет не тот
пакет, что сейчас». Он нужен двери переписи истории: дерево её копии равно
уже опубликованному дереву сборки, метка называет пакет, из которого оно
собрано, и пересобрать его нельзя, не изменив дерево. НЕ отключает: метка по-
прежнему обязательна (нет метки — код 2), образцы, паспорт, дерево и история
судятся как обычно. Без флага поведение гейта прежнее.

Довод --память <файл>: повторный суд того же хода. Чистый суд кладёт туда хэши судимых файлов, коммиты
истории и их следы; следующий судит узорами только файлы с иным содержимым, а историю — только при новых коммитах.
Дерево судимо целиком: каждый файл прочитан и либо сверен с судимым байт в байт, либо судится. Другие
образцы, карточки или код судьи — память не годна. Файл живёт один ход publish.sh.

Режим --обезличить: текст со stdin → stdout, каждый образец и id карточки заменён его ИМЕНЕМ в
угловых скобках. Им чистит свой отчёт обновлятор: второй список образцов у него отстал бы от этого.
Имена копий сети остаются — письма сети адресованы по ним.

Флаг --без-истории не ищет в УЖЕ ОПУБЛИКОВАННОЙ истории: её следы — только предупреждение (код
не меняют), а поиск по всем коммитам занимает минуты. Он нужен чек-листу выпуска (publish.sh --чек-лист),
которому нужен быстрый суд дерева; боевой замок 6 зовёт гейт без флага.

Флаг --без-имён-копий снимает ТОЛЬКО образцы «имя копии сети». Он нужен суду
правок якоря (evolution-net.py): письма сети адресованы копиям по именам —
это устройство сети, а не след установки. Прочие образцы судятся как обычно;
публичная сборка судится без флага.
"""
import contextlib
import functools
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
from roots import project_root  # noqa: E402

КОРЕНЬ = project_root(Path(__file__).resolve().parent.parent)
from config import из_файла, путь_harness_conf, путь_install_conf  # noqa: E402

ПАСПОРТ = путь_install_conf()
КОНФИГ = путь_harness_conf()
ОБРАЗЦЫ_ПАСПОРТА = ("PROJECT_NAME", "PROJECT_DIR", "TG_CHAT_ID", "PRODUCT_DIR")
# Метку ставит сборщик последним движением (build-public.py). Её отсутствие
# значит «сборки здесь нет»: 17.10.2026 сборщик отказал на полпути, а гейт
# на том каталоге ответил «следов установки нет» — зелень без предмета.
МЕТКА_СБОРКИ = ".публичная-сборка"
ДВОИЧНЫЕ = {".png", ".jpg", ".jpeg", ".gif", ".pdf", ".zip", ".gz", ".woff", ".woff2"}


def довод(имя: str, умолчание: str | None = None) -> str | None:
    if имя in sys.argv:
        место = sys.argv.index(имя) + 1
        if место < len(sys.argv):
            return sys.argv[место]
    return умолчание


# Имя копии сети (серверы/<имя>.md каталога EVOLUTION_DIR) в публичной сборке — тот же
# след, что имя проекта: «харнес чист» КОПИИ краснеет на своём имени, а замок
# источника без этих образцов пропускал сборку (находка копии сети 20.11.2026).
# Имена короткие и живут внутри чужих слов, поэтому судятся по границам слова.
ОБРАЗЕЦ_КОПИИ = "имя копии сети"
_БУКВА = r"[^\W_]"
# «\n» двумя знаками в printf и в строке кода: «n» здесь — конец последовательности, не
# буква слова. Без этого «\nимя-copy» замок и сборщик читали как одно слово и пропускали.
_НАЧАЛО_СЛОВА = rf"(?:(?<!{_БУКВА})|(?<=\\[abefnrtv0]))"


@functools.cache
def слова_путей_пакета(пакет: str) -> frozenset:
    """Слова путей, закоммиченных в пакете: части имён между «/», «.», «_», «-»."""
    вывод = _git_or_no_repo(Path(пакет), "-c", "core.quotepath=false", "ls-files", "-z", предел=60)
    return frozenset(с.lower() for путь in вывод.split("\0")
                     for с in re.split(r"[/._-]+", путь) if с)


def имена_копий_сети(паспорт: dict, пакет: Path | None = None) -> list:
    """Имена копий сети из `серверы/*.md`; каталога сети нет — образцов нет.

    Имя, совпавшее со словом путей самого пакета, — словарь харнеса, а не след:
    21.12.2026 копия назвалась словом из путей пакета, сборщик подменил его в
    тексте ворот, имена файлов остались прежними, и поезд встал на замке 4.
    Подменять такое слово нечем — оно стоит в именах каталогов, — а выдать
    оно ничего не может.
    """
    каталог = (паспорт.get("EVOLUTION_DIR") or "").strip()
    if not каталог:
        return []
    серверы = Path(os.path.expanduser(каталог)) / "серверы"
    пакет = пакет or (паспорт.get("STARTER_DIR") or "").strip()
    словарь = слова_путей_пакета(str(пакет)) if пакет else frozenset()
    return sorted({ф.stem for ф in серверы.glob("*.md")
                   if ф.is_file() and ф.stem.strip() and ф.stem.lower() not in словарь})


def совпадение(значение: str, имя: str):
    """Регулярка поиска образца без оглядки на регистр: слово целиком для имени копии."""
    узор = re.escape(значение)
    if имя.startswith(ОБРАЗЕЦ_КОПИИ):
        узор = rf"{_НАЧАЛО_СЛОВА}{узор}(?!{_БУКВА})"
    return re.compile(узор, re.I)


def шаблон_слов(пары: list):
    """Одна регулярка по парам «значение → имя образца»; пусто — None.

    Границы слова ставит `совпадение()` — у имён копий сети они нужны, у прочих
    образцов нет; своя копия границ в сборщике разошлась бы с судьёй. Длинные
    первыми: находка по пути важнее находки по имени внутри него.
    """
    if not пары:
        return None
    return re.compile("|".join(совпадение(з, и).pattern
                               for з, и in sorted(пары, key=lambda п: len(п[0]), reverse=True)),
                      re.I)


НЕЙТРАЛЬНАЯ_КОПИЯ = "sample-copy"


def обезличить_имена_копий(текст: str, паспорт: dict, пакет: Path | None = None) -> str:
    """Имена копий сети целым словом → нейтральное слово. Строки остаются."""
    шаблон = шаблон_слов([(и, f"{ОБРАЗЕЦ_КОПИИ} {и}") for и in имена_копий_сети(паспорт, пакет)])
    return шаблон.sub(НЕЙТРАЛЬНАЯ_КОПИЯ, текст) if шаблон else текст


def depersonalize(текст: str, пары: list, карточки: set) -> str:
    """Каждый образец → «<имя образца>», id карточки → «<карточка>»: теми же узорами, что ищет судья.
    Карточки первыми: имя проекта внутри id сделало бы его неузнаваемым."""
    present = cards_in_text(карточки, wordless_cards(карточки), текст)
    текст = образец_карточек(present).sub("<карточка>", текст) if present else текст
    шаблон = шаблон_слов(пары)
    имена = {значение.lower(): имя for значение, имя in пары}
    return шаблон.sub(lambda м: f"<{имена.get(м[0].lower(), 'след установки')}>", текст) if шаблон else текст


def author_emails(project: Path) -> set:
    """Почты авторов проекта; вне репозитория и без коммитов их законно нет."""
    count = _git_or_no_repo(project, "rev-list", "--all", "--count", предел=60).strip()
    if count == "0" or not count and not _in_repo(project):
        return set()
    emails = _git(project, "log", "--format=%ae", предел=60)
    if not emails:
        raise ОтказGit("git log: пусто при непустой истории")
    return set(emails.split())


def образцы(паспорт: dict, пакет: Path, проект: Path) -> list:
    """Пары «значение → имя образца». Пустые значения пропускаются.

    Пустое значение — не «совпало со всем», а «ключ не заполнен»: PRODUCT_DIR
    на свежей установке пуст, и поиск пустой строки нашёл бы каждый файл.
    git не ответил — ОтказGit: список без части образцов судил бы «чисто».
    """
    пары = []
    for ключ in ОБРАЗЦЫ_ПАСПОРТА:
        значение = (паспорт.get(ключ) or "").strip()
        if значение:
            пары.append((значение, ключ))
    for прозвище in (паспорт.get("PRODUCT_ALIASES") or "").split():
        if прозвище.strip():
            пары.append((прозвище.strip(), "PRODUCT_ALIASES"))
    пользователь = (паспорт.get("AGENT_USER") or "").strip()
    if пользователь:
        пары.append((f"/home/{пользователь}", "домашний каталог агента"))

    for каталог, имя in ((пакет, "адрес хранилища пакета"), (проект, "адрес хранилища проекта")):
        for строка in _git_or_no_repo(каталог, "remote", "-v", предел=30).splitlines():
            части = строка.split()
            if len(части) >= 2 and части[1]:
                пары.append((части[1], имя))

    for почта in sorted(author_emails(проект)):
        # noreply-адреса не след установки: они одинаковы у всех и стоят в
        # публичной истории любого проекта.
        if почта and "noreply" not in почта:
            пары.append((почта, "почта автора коммитов"))

    # Список запретных слов живёт в harness.conf ЭТОЙ установки и в публичную
    # сборку не едет: вписать его в данные пакета значило бы опубликовать ровно
    # то, что он прячет.
    for слово in (паспорт.get("PUBLIC_FORBIDDEN_WORDS") or "").split():
        if слово.strip():
            пары.append((слово.strip(), "запретное слово"))

    хост = socket.gethostname().strip()
    if хост and хост not in ("localhost",):
        пары.append((хост, "имя сервера"))

    # Своё имя копии уже стоит образцом паспорта (PROJECT_NAME): второй образец
    # того же значения подменил бы в сборке «project» номерным словом.
    известные = {значение.lower() for значение, _ in пары}
    for имя in имена_копий_сети(паспорт, пакет):
        if имя.lower() not in известные:
            пары.append((имя, f"{ОБРАЗЕЦ_КОПИИ} {имя}"))

    # Длинные образцы первыми: находка по пути важнее находки по имени внутри
    # него, и в отчёте должен стоять точный образец.
    пары.sort(key=lambda п: len(п[0]), reverse=True)
    return пары


def паспорт_прочитан(паспорт: dict) -> bool:
    """Хоть один опорный ключ заполнен?

    Пустой паспорт означает не «следов нет», а «судить нечем»: без значений
    гейт не имеет ни одного образца и отвечает «чисто» на любое дерево. Отказ
    чтения бывает живой — install.conf принадлежит root, а гейт зовут и демоны,
    и панель под своими пользователями (ревью кода 12.09.2026).
    """
    return any((паспорт.get(к) or "").strip()
               for к in ("PROJECT_NAME", "PROJECT_DIR", "AGENT_USER"))


def judged_paths(build: Path, files: list | None = None) -> list:
    return [path for path in (sorted(build.rglob("*")) if files is None else [build / f for f in sorted(files)])
            if path.is_file() and ".git" not in path.parts and path.suffix.lower() not in ДВОИЧНЫЕ]


def tree_texts(build: Path, files: list | None = None):
    """Пары «путь от корня, текст» судимых файлов. `files` — судить только этот список."""
    for path in judged_paths(build, files):
        try:
            yield path.relative_to(build), path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue


def odd_case_chars(values: str) -> list:
    """Знаки, которые re.I равняет с буквой значений, а `lower()` — нет («ſ» и «s», «ı» и «i»).

    Список даёт сам re перебором Юникода: переписанная сюда таблица разошлась бы с ним.
    «Σ» здесь всегда: её `lower()` зависит от соседних букв.
    """
    letters = set(values)
    if not letters:
        return []
    any_letter = "[" + "".join(map(re.escape, letters)) + "]"
    alike = "".join(re.findall(any_letter, "".join(map(chr, range(sys.maxunicode + 1))), re.I))
    return sorted({char for letter in letters for char in re.findall(re.escape(letter), alike, re.I)
                   if char.lower() != letter.lower() or char == "Σ"})


def найти_в_дереве(сборка: Path, пары: list, файлы: list | None = None) -> list:
    """Строки дерева с образцом; у строки называется первый по порядку пар.

    Образец ищется БЕЗ оглядки на регистр: имя проекта, написанное в комментарии
    строчными, — то же имя, что и в паспорте с заглавной (находка владельца
    17.10.2026). Построчно судятся только узоры, найденные в тексте файла целиком:
    все узоры по каждой строке — почти минута процессора на чистой сборке.
    """
    узоры = [(совпадение(значение, имя), имя, значение.lower()) for значение, имя in пары]
    odd_chars = odd_case_chars("".join(значение for значение, _ in пары))
    находки = []
    for путь, текст in tree_texts(сборка, файлы):
        lowered = текст.lower()
        # Знак особого регистра в файле — подстрока не судья, решает сам узор.
        odd = any(char in текст for char in odd_chars)
        present = [(узор, имя) for узор, имя, needle in узоры
                   if (odd or needle in lowered) and узор.search(текст)]
        if not present:
            continue
        for номер, строка in enumerate(текст.splitlines(), 1):
            for узор, имя in present:
                if узор.search(строка):
                    находки.append(f"{путь}:{номер}: образец={имя}")
                    break
    return находки


class ОтказGit(Exception):
    """git не ответил. «Не прочитали» и «ничего не нашли» — разные ответы:
    прежде любой отказ (нечитаемые объекты, чужой владелец каталога,
    повреждённый репозиторий) читался как «в истории ничего нет», и гейт
    печатал «следов установки нет» с кодом 0 (ревью 17.10, F-sec-06)."""


@functools.cache
def _локаль_utf8() -> str:
    """UTF-8-локаль, которая на машине ЕСТЬ. Имя «C.UTF-8» без проверки на машине
    без неё glibc молча меняет на C, и `git grep -i` слепнет на кириллице."""
    имена = subprocess.run(["locale", "-a"], capture_output=True, text=True).stdout.split()
    годные = [и for и in имена if и.lower().replace("-", "").endswith(".utf8")]
    if not годные:
        raise ОтказGit("на машине нет UTF-8-локали (locale -a): регистр кириллицы не судится")
    return min(годные, key=lambda и: (not и.lower().startswith("c."), и))


# Вывод git разбирается построчно, поэтому конфиг машины (цвет, номера строк
# у grep) его не трогает. Снят точечно, а не GIT_CONFIG_GLOBAL=/dev/null: из
# глобального конфига приходит safe.directory для сборки чужого владельца.
БЕЗ_КОНФИГА_МАШИНЫ = ("-c", "color.ui=never", "-c", "color.grep=never",
                      "-c", "grep.lineNumber=false", "-c", "grep.column=false")


def _git(сборка: Path, *аргументы: str, годные: tuple = (0,),
         предел: int = 120) -> str:
    """Вывод git. Локаль задаётся ЯВНО: `git grep -i` гнёт не-ASCII только под
    UTF-8, а в кроне и в пустом окружении локали нет — половина истории слепла
    молча (ревью 17.10, F-sec-05). Код возврата вне `годные` — отказ.

    Вывод читается байтами: text=True меняет одиночный возврат каретки на перевод
    строки (хвост строки со значением печатался как имя файла), а на байте не в
    UTF-8 падает. surrogateescape возвращает такой путь git теми же байтами."""
    среда = dict(os.environ, LC_ALL=_локаль_utf8())
    try:
        готово = subprocess.run(["git", "-C", str(сборка), *БЕЗ_КОНФИГА_МАШИНЫ, *аргументы],
                                capture_output=True, timeout=предел, env=среда)
    except subprocess.TimeoutExpired:
        # from None: в исключении вся команда, а в ней значения образцов — в журнал им нельзя.
        raise ОтказGit(f"git {' '.join(аргументы[:2])}: дольше {предел} с") from None
    if готово.returncode not in годные:
        # Путь проекта — сам образец, а git называет его в отказе «dubious ownership».
        беда = готово.stderr.decode("utf-8", "replace").strip().replace(str(сборка), "<каталог>")
        raise ОтказGit(f"git {' '.join(аргументы[:2])}: код {готово.returncode}, {беда[:200]}")
    return готово.stdout.decode("utf-8", "surrogateescape")


def _in_repo(directory: Path) -> bool:
    place = directory.resolve()
    return any((parent / ".git").exists() for parent in (place, *place.parents))


def _git_or_no_repo(directory: Path, *args: str, предел: int) -> str:
    """Вывод git; каталог вне репозитория — пусто. Отказ git внутри репозитория — ОтказGit."""
    try:
        return _git(directory, *args, предел=предел)
    except ОтказGit:
        if _in_repo(directory):
            raise
        return ""


def найти_в_истории(сборка: Path, пары: list) -> list:
    """История судится и по сообщениям, и по СОДЕРЖИМОМУ прошлых версий файлов.

    Убрать след из рабочего дерева мало: в истории он остаётся навсегда, и
    публичный репозиторий отдаёт его каждому, кто сделает клон. Обычный поиск
    по .git слеп — объекты сжаты, поэтому спрашиваем сам git (ревью 12.09.2026:
    прежняя редакция читала только тексты сообщений и отвечала «чисто»).
    """
    if not (сборка / ".git").exists():
        return []
    находки = []
    узоры = [(совпадение(значение, имя), имя) for значение, имя in пары]

    коммиты = _git(сборка, "rev-list", "--all").split()
    # Число называет сам git: пустой ответ и пустая история — разные факты.
    всего = _git(сборка, "rev-list", "--all", "--count").strip()
    if всего != str(len(коммиты)):
        raise ОтказGit(f"git rev-list: коммитов прочитано {len(коммиты)}, git насчитал {всего or 'пусто'}")
    if not коммиты:
        return []

    сообщения = _git(сборка, "log", "--all", "--format=%H%n%B")
    if not set(коммиты) <= set(сообщения.splitlines()):
        raise ОтказGit("git log: названы не все коммиты истории")
    коммит = "?"
    for строка in сообщения.splitlines():
        if len(строка) == 40 and all(з in "0123456789abcdef" for з in строка):
            коммит = строка[:8]
            continue
        for узор, имя in узоры:
            if узор.search(строка):
                находки.append(f"история {коммит}, сообщение: образец={имя}")
                break

    return находки + _содержимое_истории(сборка, пары, узоры, коммиты)


GREP_BATCH = 2000   # версий файла на один зов git: длину командной строки ограничивает ядро
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"   # хэш дерева без файлов, один у всех
# Имя с таким хвостом git читает как описание коммита (`v1.0-3-g1a2b3c4`), а не как «коммит:путь».
DESCRIBE_TAIL = re.compile(r"-g[0-9a-fA-F]+\Z")
# Запись `git grep -z`: в имени файла бывает перевод строки, в тексте строки — нулевой байт.
GREP_RECORD = re.compile(r"([^\0]*)\0([^\n]*)(?:\n|\Z)")


def _commit_files(build: Path, commits: list) -> list:
    """Тройки «коммит, путь, объект» в порядке git grep; ссылок и подмодулей он не читает."""
    files = []
    for commit in commits:
        listing = _git(build, "-c", "core.quotepath=false", "ls-tree", "-r", "-z", commit)
        if not listing and _git(build, "rev-parse", f"{commit}^{{tree}}").strip() != EMPTY_TREE:
            raise ОтказGit(f"git ls-tree: пусто на непустом коммите {commit[:8]}")
        for entry in listing.split("\0"):
            meta, _, path = entry.partition("\t")
            if meta.startswith("100"):
                files.append((commit, path, meta.split()[2]))
    return files


def _history_lines(build: Path, patterns: list, commits: list) -> list:
    """Пары «коммит:путь, строка» — ответ git grep по всем коммитам, но каждая версия
    файла читается один раз: между выпусками меняется малая доля файлов.

    Версия зовётся «коммит:путь», а не хэшем объекта: по пути git находит .gitattributes.
    """
    files = _commit_files(build, commits)
    first_seen = {}
    for commit, path, blob in files:
        first_seen.setdefault((path, blob), f"{commit}:{path}")
    asked = set(first_seen.values())
    described = {name for name in asked if DESCRIBE_TAIL.search(name)}
    names = [name for name in first_seen.values() if name not in described]
    calls = [[*names[start:start + GREP_BATCH], "--"] for start in range(0, len(names), GREP_BATCH)]
    for commit, _, path in (name.partition(":") for name in sorted(described)):
        calls.append([commit, "--", f":(top,literal){path}"])
    lines = {}
    for call in calls:
        output = _git(build, "-c", "core.quotepath=false", "grep", "-I", "-i", "-z", "-F",
                      *patterns, *call, годные=(0, 1), предел=300)
        if GREP_RECORD.sub("", output):
            raise ОтказGit("git grep: ответ не разобран")
        for name, text in GREP_RECORD.findall(output):
            lines.setdefault(name, []).append(text)
    found = [(f"{commit}:{path}", text) for commit, path, blob in files
             for text in lines.get(first_seen[path, blob], ())]
    # Имя, которого у git не спрашивали, — всё равно его находка: молча не терять.
    return found + [(name, text) for name, texts in lines.items() if name not in asked for text in texts]


def _содержимое_истории(сборка: Path, пары: list, узоры: list, коммиты: list) -> list:
    """git grep по всем коммитам — ОДИН буквальный проход на все образцы.

    Проход на образец перечитывал историю столько раз, сколько образцов, а имя
    копии искалось регуляркой `-E -i` — самым медленным путём git: на 149
    коммитах 37 образцов шли 1162 с, один проход `-F` по всем — 41 с. Поэтому git
    ищет все значения буквально, а границу слова у имени копии и то, какой
    образец сработал, решает питон по найденной строке тем же узором, что судит
    дерево и сообщения; на образец — первые 5 файлов в порядке git, как давал
    `-l`. -I пропускает двоичное; -z отделяет путь от строки нулём: в пути
    бывает двоеточие. Код 1 у grep законен — «не найдено»; прочее — отказ.
    """
    шаблоны = [довод for значение, _ in пары for довод in ("-e", значение)]
    буквально = [re.compile(re.escape(значение), re.I) for значение, _ in пары]
    файлы = [[] for _ in пары]
    нераспознанные = []
    for файл, текст in _history_lines(сборка, шаблоны, коммиты):
        # git строку нашёл, а питон ни одного значения в ней не узнал (разное
        # складывание регистра): молчать нельзя — это след без имени образца.
        if not any(б.search(текст) for б in буквально) and файл not in нераспознанные:
            нераспознанные.append(файл)
        for н, (узор, _) in enumerate(узоры):
            if узор.search(текст) and файл not in файлы[н] and len(файлы[н]) < 5:
                файлы[н].append(файл)
    помеченные = [(файл, имя) for (_, имя), свои in zip(пары, файлы) for файл in свои]
    помеченные += [(файл, "(не распознан)") for файл in нераспознанные[:5]]
    return [f"история {файл.split(':')[0][:8]}, содержимое {файл.split(':', 1)[-1]}: образец={имя}"
            for файл, имя in помеченные]


def _несвежая_сборка(сборка: Path, пакет: Path) -> str | None:
    """Причина, по которой судить эту сборку нельзя, — или None.

    Метка несёт хэш пакета, из которого собрано. Если он не совпадает с HEAD
    пакета, перед нами ОСТАТКИ прошлой сборки: гейт на них отвечал «следов
    установки нет», и зелень читалась как «публиковать можно» (ревью 17.10).
    Пакет недоступен (гейт зовут и демоны) — свежесть не судится: отказ без
    возможности его закрыть учит ходить мимо гейта.
    """
    текст = (сборка / МЕТКА_СБОРКИ).read_text(encoding="utf-8", errors="replace")
    из_метки = re.search(r"^пакет:\s*(\S+)", текст, re.M)
    if not из_метки:
        return (f"метка {МЕТКА_СБОРКИ} не называет пакет, из которого собрано — "
                "пересобрать: python3 scripts/build-public.py")
    if not (пакет / ".git").exists():
        return None
    готово = subprocess.run(["git", "-C", str(пакет), "rev-parse", "--short", "HEAD"],
                            capture_output=True, text=True, timeout=60)
    if готово.returncode != 0:
        return None
    сейчас = готово.stdout.strip()
    если_из_метки = из_метки.group(1)
    if сейчас and не_совпали(сейчас, если_из_метки):
        return (f"сборка от пакета {если_из_метки}, а пакет сейчас {сейчас} — "
                "это остатки прошлой сборки, судить нечем; пересобрать: "
                "python3 scripts/build-public.py")
    return None


def не_совпали(сейчас: str, из_метки: str) -> bool:
    """Хэши сравниваются по общей длине: `rev-parse --short` отдаёт 7 знаков,
    а в метке может лежать длинный."""
    длина = min(len(сейчас), len(из_метки))
    return сейчас[:длина] != из_метки[:длина]


СОСТОЯНИЕ_ЖИВОЙ = "harness/config/live-check-state.yaml"


def записи_живой_проверки(сборка: Path) -> list:
    """Беды: сборка несёт записи живой проверки ЭТОЙ машины.

    Это след не по имени, а по СМЫСЛУ: новая машина с такими записями читает
    «проверено живьём 65» без единой проверки, то есть сборка врёт о себе
    (И-4). Файл нарочно исключён из сверки с пакетом, а значит его никто не
    сторожил: заготовку можно наполнить рукой, и наружу уехало бы молча.

    Нечитаемый файл — ОТКАЗ, а не чистота: «не прочитали» и «пусто» разные
    факты ([[unreadable-source-turns-check-green]]).
    """
    путь = сборка / СОСТОЯНИЕ_ЖИВОЙ
    if not путь.is_file():
        return []                      # файла в сборке нет — записям не бывать
    try:
        данные = yaml.safe_load(путь.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as отказ:
        return [f"{СОСТОЯНИЕ_ЖИВОЙ}: не прочитан ({отказ}) — судить нечем"]
    сколько = len((данные.get("проверено") or {}))
    if сколько:
        return [f"{СОСТОЯНИЕ_ЖИВОЙ}: в сборке {сколько} записей живой проверки — "
                f"новая машина прочтёт «проверено живьём» без единой проверки"]
    return []


class ОтказКарты(Exception):
    """Карта проекта не прочитана: id карточек неизвестны, судить нечем."""


def _id_карточек(путь: Path) -> set:
    """Все `id` с точкой из YAML карты (слои и линии без точки — не карточки)."""
    найдены = set()

    def обойти(узел) -> None:
        if isinstance(узел, dict):
            if isinstance(узел.get("id"), str) and "." in узел["id"]:
                найдены.add(узел["id"])
            вложенные = list(узел.values())
        elif isinstance(узел, list):
            вложенные = узел
        else:
            return
        for вложенный in вложенные:
            обойти(вложенный)

    # Разбор на C: типы те же безопасные, а карта в 1200 карточек читается в разы быстрее.
    обойти(yaml.load(путь.read_text(encoding="utf-8"), Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader)))
    return найдены


def карточки_проекта(сборка: Path, пакет: Path, проект: Path, пустая_карта_можно: bool = False) -> set:
    """id карточек ЭТОГО проекта: текущая карта, минус id заготовки карты.

    Архив карты не судится: он втрое больше карты и тянул бы в замок тысячи
    давно закрытых id; архив — отдельной карточкой. Заготовку карты
    (hr.accept, …) несёт сама сборка — её id у каждой копии свои собственные.
    Нет карты или она не читается — ОТКАЗ, а не пустое множество: пустое
    множество судило бы «чисто» ([[unreadable-source-turns-check-green]]).
    `пустая_карта_можно` — для суда списка файлов: читаемая карта без карточек значит «карточек,
    что могли бы стать следом, нет»; нечитаемая карта — по-прежнему отказ.
    """
    карта = проект / "dev-map.yaml"
    try:
        ид = _id_карточек(карта)
        for заготовка in (сборка / "harness" / "dev-map.yaml", пакет / "harness" / "dev-map.yaml"):
            if заготовка.is_file():
                ид -= _id_карточек(заготовка)
                break
    except (OSError, yaml.YAMLError) as отказ:
        raise ОтказКарты(f"карта проекта не прочитана ({отказ})") from отказ
    if not ид and not пустая_карта_можно:
        raise ОтказКарты(f"в {карта} нет ни одной карточки")
    return ид


def образец_карточек(карточки: set) -> re.Pattern:
    """id карточки целым словом: id длиннее карточного (которого в карте нет) — не наш."""
    return re.compile(r"(?<![\w.-])(?:" + "|".join(
        re.escape(и) for и in sorted(карточки, key=len, reverse=True)) + r")(?![\w-])")


def wordless_cards(cards: set) -> list:
    """id с иным знаком внутри: словом текста они не бывают."""
    return [card for card in cards if not re.fullmatch(r"[\w.-]+", card)]


def cards_in_text(cards: set, odd_cards: list, text: str) -> set:
    """Карточки, которые `образец_карточек` может найти в тексте, — одним проходом по словам.

    Узор требует: перед id нет знака слова, точки и дефиса, после — нет знака слова и
    дефиса. Значит, id — слово целиком или его начало до одной из точек. id с иным
    знаком внутри (`odd_cards`) словом не бывает: он ищется подстрокой.
    """
    found = {card for card in odd_cards if card in text}
    for word in set(re.findall(r"[\w.-]+", text)):
        while word:
            if word in cards:
                found.add(word)
            word = word.rpartition(".")[0]
    return found


def найти_карточки_в_дереве(сборка: Path, карточки: set, файлы: list | None = None) -> list:
    """Строки дерева с id карточки проекта; комментарий — тоже находка.
    `файлы` — пути от корня дерева: судится только этот список, а не всё дерево.

    Ссылка «спека hr.X» ведёт в .tasks/hr.X/, которого в сборке нет: у копии
    она мертва, а настоящая связь кода с задачей — трейлер Dev-Map в git log.
    """
    odd_cards = wordless_cards(карточки)
    находки = []
    for путь, текст in tree_texts(сборка, файлы):
        present = cards_in_text(карточки, odd_cards, текст)
        if not present:
            continue
        образец = образец_карточек(present)
        for номер, строка in enumerate(текст.splitlines(), 1):
            for ид in dict.fromkeys(образец.findall(строка)):
                находки.append(f"{путь}:{номер}: карточка={ид}")
    return находки


def file_hashes(build: Path) -> dict:
    """Путь → хэш байтов судимого файла; нечитаемый не назван — памяти о нём не бывает."""
    hashes = {}
    for path in judged_paths(build):
        with contextlib.suppress(OSError):
            hashes[str(path.relative_to(build))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


def read_memory(memory: Path, key: str) -> dict:
    """Память прошлого суда хода; нет её, битая или о других образцах — пусто: судится всё."""
    try:
        data = json.loads(memory.read_text(encoding="utf-8"))
        if data["ключ"] == key and isinstance(data["файлы"], dict) and isinstance(data["следы"], list):
            return data
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {"ключ": key, "файлы": {}, "коммиты": None, "следы": []}


def проверить(сборка: Path, пары: list, карточки: frozenset = frozenset(), с_историей: bool = True,
              memory: Path | None = None) -> list:
    if memory is None:
        return (_judge_tree(сборка, пары, карточки) + (найти_в_истории(сборка, пары) if с_историей else []))
    key = hashlib.sha256(repr((Path(__file__).read_bytes(), пары, sorted(карточки))).encode()).hexdigest()
    known, hashes = read_memory(memory, key), file_hashes(сборка)
    names = [str(path.relative_to(сборка)) for path in judged_paths(сборка)]
    changed = [name for name in names if name not in hashes or known["файлы"].get(name) != hashes[name]]
    found = _judge_tree(сборка, пары, карточки, changed)
    commits = _git(сборка, "rev-list", "--all") if с_историей and (сборка / ".git").exists() else None
    if с_историей:
        # Коммиты неизменны: следы тех же коммитов те же, и повторный суд называет их снова.
        if commits is None or known["коммиты"] != commits:
            known.update(коммиты=commits, следы=найти_в_истории(сборка, пары))
        found += known["следы"]
    if not any(not line.startswith("история ") for line in found):
        # Файл, изменённый во время суда, не запоминается: судили не те байты, чей хэш снят раньше.
        after = file_hashes(сборка)
        known["файлы"] = {name: digest for name, digest in hashes.items() if after.get(name) == digest}
        memory.write_text(json.dumps(known, ensure_ascii=False), encoding="utf-8")
    return found


def _judge_tree(build: Path, pairs: list, cards: frozenset, files: list | None = None) -> list:
    return (найти_в_дереве(build, pairs, files) + записи_живой_проверки(build)
            + (найти_карточки_в_дереве(build, cards, files) if cards else []))


def printable(line: str) -> str:
    """Находка одной строкой: управляющие и битые знаки из имени файла — кодом."""
    return re.sub(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff]", lambda m: ascii(m[0])[1:-1], line)


def replaced_in_build(root: Path) -> set:
    """Пути, вместо которых build-public кладёт заготовку (заменить_шаблоном): наружу они не едут.
    Данные сборки не прочитаны или ключа нет — пусто: судится всё."""
    try:
        data = yaml.safe_load((root / "harness" / "config" / "public-build.yaml").read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError):
        return set()
    replaced = data.get("заменить_шаблоном") if isinstance(data, dict) else None
    return set(replaced) if isinstance(replaced, dict) else set()


def судить_файлы() -> int:
    """Режим `--файлы <корень>`: список путей от корня — на stdin; без метки сборки и истории.

    Судит СЫРЫЕ файлы проекта, поэтому только то, что build-public не подменяет: id карточек
    проекта, и не в файлах из заменить_шаблоном. Образцы паспорта сборщик обезличивает сам — в сыром файле они законны.
    Паспорт — из путь_install_conf(), пакет — STARTER_DIR; путей этой машины нет."""
    корень = Path(довод("--файлы"))
    паспорт = из_файла(довод("--паспорт", ПАСПОРТ))
    паспорт.update(из_файла(довод("--конфиг", КОНФИГ)))
    пакет = довод("--пакет") or паспорт.get("STARTER_DIR")
    проект = довод("--проект") or паспорт.get("PROJECT_DIR")
    if not (пакет and проект and корень.is_dir()):
        print("[чистота] нет корня дерева, пакета (STARTER_DIR) или проекта (PROJECT_DIR) — судить нечем",
              file=sys.stderr)
        return 2
    try:
        карточки = карточки_проекта(корень, Path(пакет), Path(проект), пустая_карта_можно=True)
    except ОтказКарты as отказ:
        print(f"[чистота] {отказ} — судить нечем", file=sys.stderr)
        return 2
    подменяемые = replaced_in_build(корень)
    файлы = [л.strip() for л in sys.stdin.read().splitlines() if л.strip() and л.strip() not in подменяемые]
    находки = найти_карточки_в_дереве(корень, карточки, файлы) if карточки else []
    for строка in находки[:50]:
        print(f"  {printable(строка)}")
    print(f"[чистота] файлов судимо {len(файлы)}, следов установки {len(находки)}")
    return 1 if находки else 0


def depersonalize_input() -> int:
    паспорт = из_файла(довод("--паспорт", ПАСПОРТ))
    паспорт.update(из_файла(довод("--конфиг", КОНФИГ)))
    пакет = довод("--пакет") or паспорт.get("STARTER_DIR")
    проект = довод("--проект") or паспорт.get("PROJECT_DIR")
    if not (паспорт_прочитан(паспорт) and пакет and проект):
        print("[чистота] нет паспорта, пакета (STARTER_DIR) или проекта (PROJECT_DIR) — чистить нечем",
              file=sys.stderr)
        return 2
    try:
        пары = образцы(паспорт, Path(пакет), Path(проект))
        карточки = карточки_проекта(Path(пакет), Path(пакет), Path(проект), пустая_карта_можно=True)
    except ОтказGit as отказ:
        print(f"[чистота] образцы не собраны — {отказ}; чистить нечем", file=sys.stderr)
        return 2
    except ОтказКарты as отказ:
        print(f"[чистота] {отказ} — чистить нечем", file=sys.stderr)
        return 2
    sys.stdout.write(depersonalize(sys.stdin.read(), [п for п in пары if not п[1].startswith(ОБРАЗЕЦ_КОПИИ)], карточки))
    return 0


def main() -> int:
    if "--файлы" in sys.argv:
        return судить_файлы()
    if "--обезличить" in sys.argv:
        return depersonalize_input()
    свои = [д for д in sys.argv[1:] if not д.startswith("--")]
    паспорт = из_файла(довод("--паспорт", ПАСПОРТ))
    паспорт.update(из_файла(довод("--конфиг", КОНФИГ)))
    if not паспорт_прочитан(паспорт):
        print("[чистота] паспорт установки не прочитан — судить нечем, а не «чисто»",
              file=sys.stderr)
        return 2
    пакет = Path(довод("--пакет") or f"/home/{паспорт.get('AGENT_USER', 'agent')}/starter/STARTER-PACKAGE")
    сборка = Path(свои[0] if свои else паспорт.get("PUBLIC_BUILD_DIR", ""))
    if not str(сборка).strip() or not сборка.is_dir():
        print(f"[чистота] сборки нет: {сборка or '(путь не задан)'} — проверять нечего",
              file=sys.stderr)
        return 2
    if not (сборка / МЕТКА_СБОРКИ).exists():
        print(f"[чистота] в {сборка} нет метки {МЕТКА_СБОРКИ} — это не собранное "
              "дерево, судить нечем", file=sys.stderr)
        return 2
    # Дверь переписи судит уже опубликованное дерево: пакет из его метки
    # прошлый, и пересобрать нельзя, не изменив дерево.
    беда_свежести = (None if "--свежесть-не-судить" in sys.argv
                     else _несвежая_сборка(сборка, пакет))
    if беда_свежести:
        print(f"[чистота] {беда_свежести}", file=sys.stderr)
        return 2


    проект = Path(довод("--проект") or паспорт.get("PROJECT_DIR") or str(КОРЕНЬ))
    try:
        пары = образцы(паспорт, пакет, проект)
    except ОтказGit as отказ:
        print(f"[чистота] образцы не собраны — {отказ}; судить нечем", file=sys.stderr)
        return 2
    if "--без-имён-копий" in sys.argv:
        пары = [п for п in пары if not п[1].startswith(ОБРАЗЕЦ_КОПИИ)]
    try:
        карточки = карточки_проекта(сборка, пакет, проект)
    except ОтказКарты as отказ:
        print(f"[чистота] {отказ} — судить нечем", file=sys.stderr)
        return 2
    try:
        находки = проверить(сборка, пары, frozenset(карточки), "--без-истории" not in sys.argv,
                            Path(довод("--память")) if довод("--память") else None)
    except ОтказGit as отказ:
        # Молчание git не имеет права выглядеть чистотой: «судить нечем» —
        # это код 2, его же читает publish.sh как отказ публикации.
        print(f"[чистота] историю прочитать не удалось — {отказ}; судить нечем",
              file=sys.stderr)
        return 2
    # Число судимых образцов говорится ВСЛУХ: пустые данные уже делали
    # «проверять нечего» неотличимым от «следов нет» (ревью 17.10, F-gen-05).
    print(f"[чистота] судимых образцов: {len(пары)}")
    # ДЕРЕВО и ИСТОРИЯ судятся порознь. Дерево — то, что мы публикуем сейчас:
    # отказ. История — то, что УЖЕ опубликовано (14.10.2026: вторая машина
    # владельца увезла имя магазина 24 раза в своих коммитах), и убрать её можно
    # только перезаписью чужой публичной ветки, что запрещено отдельным правилом.
    # Отказ по истории делал дверь непроходимой навсегда — а дверь, которую
    # нельзя пройти, не охраняет, её обходят ([[a-guard-without-a-legal-door]]).
    в_дереве = [с for с in находки if not с.startswith("история ")]
    в_истории = [с for с in находки if с.startswith("история ")]
    if в_дереве:
        for строка in в_дереве[:50]:
            print(f"  {printable(строка)}")
        if len(в_дереве) > 50:
            print(f"  … и ещё {len(в_дереве) - 50}")
        print(f"[чистота] в публичной сборке следы установки: {len(в_дереве)}")
        return 1
    if в_истории:
        for строка in в_истории[:10]:
            print(f"  ⚠ {printable(строка)}")
        print(f"[чистота] дерево чистое, а в УЖЕ ОПУБЛИКОВАННОЙ истории следов "
              f"{len(в_истории)} — их убирает только перезапись публичной ветки, "
              f"и это решение владельца")
    print("[чистота] в публичной сборке следов установки нет")
    return 0


def _вердикт(сборка: Path, паспорт: dict, корень: Path,
             подменить_git: bool = False, доводы: tuple = ()) -> tuple[int, list[str]]:
    """Код возврата main() и его печать на подставной сборке.

    Проба судит ВЕРДИКТ, а не только список находок: разделение «дерево — отказ,
    история — предупреждение» живёт именно в main, и без этого пути поломка там
    оставалась бы зелёной.

    `подменить_git` ставит в PATH отказывающий `git` — так воспроизводится
    живая беда: нечитаемые объекты, чужой владелец каталога, повреждённый
    репозиторий. Отказ подделывается ИМЕННО сломанной командой, а не правкой
    кода гейта: иначе случай судил бы свою же выдумку.
    """
    import io

    прежний_путь = os.environ.get("PATH", "")
    if подменить_git:
        ломаный = корень / "ломаный-git"
        ломаный.mkdir(exist_ok=True)
        (ломаный / "git").write_text(
            "#!/bin/sh\necho 'fatal: detected dubious ownership' >&2\nexit 128\n",
            encoding="utf-8")
        (ломаный / "git").chmod(0o755)
        os.environ["PATH"] = f"{ломаный}:{прежний_путь}"

    файл_паспорта = корень / "паспорт-вердикта.conf"
    файл_паспорта.write_text(
        "".join(f'{к}="{з}"\n' for к, з in паспорт.items() if з), encoding="utf-8")
    поток = io.StringIO()
    было = sys.argv[:]
    sys.argv = ["check-public-clean.py", str(сборка), "--паспорт", str(файл_паспорта),
                "--конфиг", str(файл_паспорта), "--пакет", str(корень / "пакет"),
                "--проект", str(корень / "проект"), *доводы]
    try:
        # И stderr: отказы гейта («судить нечем») печатаются туда, а случай
        # обязан судить ПРИЧИНУ, а не только код — иначе он зелен от любой
        # другой беды с тем же кодом.
        with contextlib.redirect_stdout(поток), contextlib.redirect_stderr(поток):
            код = main()
    finally:
        sys.argv = было
        os.environ["PATH"] = прежний_путь
    return код, поток.getvalue().splitlines()


# ── самотест: подставная сборка, девять путей ───────────────────────────────
def _подставная_сборка(корень: Path, паспорт: dict, хэш_пакета: str = "0000000") -> Path:
    сборка = корень / "сборка"
    (сборка / "harness").mkdir(parents=True)
    (сборка / МЕТКА_СБОРКИ).write_text(
        f"стенд самотеста\nпакет: {хэш_пакета}\n"
        "собрано: 2026-10-17T02:00:00+05:00\n", encoding="utf-8")
    (сборка / "README.md").write_text("Ставится куда угодно.\n", encoding="utf-8")
    (сборка / "harness" / "код.py").write_text("ПОРОГ = 15\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(сборка), "init", "-q", "-b", "master"], check=True)
    subprocess.run(["git", "-C", str(сборка), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(сборка), "-c", "user.name=t", "-c", "user.email=t@t",
                    "commit", "-qm", "версия от 2026-09-12"], check=True)
    return сборка


def самотест() -> int:
    """Гейт обязан ловить то, чего сборщик не знает."""
    путей = неудач = 0

    def проба(ок: bool, текст: str) -> None:
        nonlocal путей, неудач
        путей += 1
        неудач += 0 if ок else 1
        print(("  ок    " if ок else "  ПЛОХО ") + текст)

    with tempfile.TemporaryDirectory(prefix="самотест-чистоты-") as врем:
        корень = Path(врем)
        пакет = корень / "пакет"
        пакет.mkdir()
        subprocess.run(["git", "-C", str(пакет), "init", "-q", "-b", "master"], check=True)
        subprocess.run(["git", "-C", str(пакет), "remote", "add", "jig",
                        "git@подставной-хост:кто-то/репо.git"], check=True)
        (пакет / "файл").write_text("пакет стенда\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(пакет), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(пакет), "-c", "user.name=t", "-c", "user.email=t@t",
                        "commit", "-qm", "пакет"], check=True)
        хэш_пакета = subprocess.run(
            ["git", "-C", str(пакет), "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, check=True).stdout.strip()
        проект = корень / "проект"
        проект.mkdir()
        subprocess.run(["git", "-C", str(проект), "init", "-q", "-b", "master"], check=True)
        (проект / "ф").write_text("x\n", encoding="utf-8")
        # Карта нужна замку карточек: без неё гейт отвечает кодом 2.
        (проект / "dev-map.yaml").write_text(
            "version: 1\nlines:\n  - id: harness\n    directions:\n"
            "      - id: hr.stend-samotesta\n        status: wip\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(проект), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(проект), "-c", "user.name=t",
                        "-c", "user.email=хозяин@подставной.рф", "commit", "-qm", "п"], check=True)

        паспорт = {"PROJECT_NAME": "Подставной", "PROJECT_DIR": "/srv/подставной",
                   "TG_CHAT_ID": "987654321", "PRODUCT_DIR": "", "AGENT_USER": "жилец",
                   "PRODUCT_ALIASES": "ПРОДУКТ продукт"}
        пары = образцы(паспорт, пакет, проект)
        сборка = _подставная_сборка(корень, паспорт, хэш_пакета)

        # БОЛЬНОЙ первым: след, которого в данных сборщика нет вовсе.
        (сборка / "harness" / "код.py").write_text(
            'CHAT = "987654321"\n', encoding="utf-8")
        находки = проверить(сборка, пары)
        проба(any("TG_CHAT_ID" in н for н in находки),
              "БОЛЬНОЙ: номер чата владельца в коде сборки — находка")
        проба(all("987654321" not in н for н in находки),
              "БОЛЬНОЙ: в выводе стоит ИМЯ образца, а не его значение")

        # Коммит с нашим путём в СООБЩЕНИИ: дерево при этом чистое. Файл меняем
        # на другое содержимое, иначе коммитить нечего и git отвечает отказом.
        (сборка / "harness" / "код.py").write_text("ПОРОГ = 16\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(сборка), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(сборка), "-c", "user.name=t", "-c", "user.email=t@t",
                        "commit", "-qm", "правка в /srv/подставной"], check=True)
        находки = проверить(сборка, пары)
        проба(any(н.startswith("история") for н in находки),
              "БОЛЬНОЙ: след только в сообщении коммита — дерево чистое, а след назван")
        # ВЕРДИКТ: след ТОЛЬКО в истории не валит публикацию (убрать его можно
        # лишь перезаписью чужой публичной ветки — это решение владельца), но
        # обязан быть СКАЗАН числом (находка соседского ревью 14.10.2026).
        код, сказано = _вердикт(сборка, паспорт, корень)
        проба(код == 0 and any("УЖЕ ОПУБЛИКОВАННОЙ истории" in с for с in сказано),
              f"след только в истории: код {код}, предупреждение сказано "
              f"({[с for с in сказано if 'истории' in с][:1]})")

        код, сказано = _вердикт(сборка, паспорт, корень, доводы=("--без-истории",))
        проба(код == 0 and not any("истории" in с for с in сказано),
              f"--без-истории: след в истории не ищется и не называется (код {код})")

        subprocess.run(["git", "-C", str(сборка), "-c", "user.name=t", "-c", "user.email=t@t",
                        "commit", "-q", "--amend", "-m", "версия от 2026-09-12"], check=True)

        (сборка / "README.md").write_text(
            "git clone git@подставной-хост:кто-то/репо.git\n", encoding="utf-8")
        проба(any("адрес хранилища" in н for н in проверить(сборка, пары)),
              "БОЛЬНОЙ: адрес нашего хранилища в документе — находка")

        (сборка / "README.md").write_text("Ставится куда угодно.\n", encoding="utf-8")
        (сборка / "harness" / "код.py").write_text(
            'ПУТЬ = "/home/жилец/starter"\nИМЯ = "жилец пользователь"\n',
            encoding="utf-8")
        находки = проверить(сборка, пары)
        проба(any("домашний каталог" in н for н in находки),
              "БОЛЬНОЙ: домашний каталог агента — находка")
        проба(len([н for н in находки if "код.py" in н]) == 1,
              "имя пользователя само по себе находкой не считается")
        код, _ = _вердикт(сборка, паспорт, корень, доводы=("--без-истории",))
        проба(код == 1, f"БОЛЬНОЙ: --без-истории судит дерево как прежде — след в файле, код {код}")

        (сборка / "harness" / "код.py").write_text(
            f'СЕРВЕР = "{socket.gethostname()}"\n', encoding="utf-8")
        проба(any("имя сервера" in н for н in проверить(сборка, пары)),
              "БОЛЬНОЙ: имя сервера в файле — находка")

        # БОЛЬНОЙ СЛУЧАЙ 17.10.2026: имя проекта строчными буквами. Гейт искал
        # образец буква в букву, и строчное написание в комментарии пропускал,
        # хотя значение PROJECT_NAME знал. Одно написание из двух — то же, что
        # ни одного: владелец нашёл это сам, спросив «что только харнес».
        (сборка / "harness" / "код.py").write_text(
            "# про подставной проект — см. корень\n", encoding="utf-8")
        проба(any("PROJECT_NAME" in н for н in проверить(сборка, пары)),
              "БОЛЬНОЙ: имя проекта В ДРУГОМ РЕГИСТРЕ — находка")

        (сборка / "harness" / "код.py").write_text("ПОРОГ = 15\n", encoding="utf-8")
        проба(проверить(сборка, пары) == [],
              "здоровый: чистое дерево и чистая история — находок нет")

        # БОЛЬНОЙ СЛУЧАЙ 17.10.2026: сборка несёт записи живой проверки ЭТОЙ
        # машины. Файл исключён из сверки с пакетом нарочно, и его не сторожил
        # никто: заготовку можно наполнить рукой, и «проверено живьём 65» без
        # единой проверки уехало бы наружу молча.
        состояние = сборка / СОСТОЯНИЕ_ЖИВОЙ
        состояние.parent.mkdir(parents=True, exist_ok=True)
        состояние.write_text(
            "версия: 1\nпроверено:\n  scripts/х.sh:\n    исход: ок\n", encoding="utf-8")
        проба(any("записей живой проверки" in н for н in проверить(сборка, пары)),
              "БОЛЬНОЙ: сборка несёт записи живой проверки — находка")
        состояние.write_text("версия: 1\nпроверено: {}\n", encoding="utf-8")
        проба(проверить(сборка, пары) == [],
              "здоровый: пустая заготовка состояния — находок нет")
        состояние.write_text("версия: 1\nпроверено: [нечитаемый\n", encoding="utf-8")
        проба(any("судить нечем" in н for н in проверить(сборка, пары)),
              "БОЛЬНОЙ: нечитаемое состояние — «судить нечем», а не чистота")
        состояние.unlink()

        # БОЛЬНОЙ СЛУЧАЙ 17.10.2026 (ревью, F-sec-07/F-gen-05): метка
        # свидетельствовала сама о себе. Каталог с ПРОШЛОЙ сборкой (метка от
        # другого хэша пакета) судился как свежая, и зелень читалась «можно
        # публиковать»: живой PUBLIC_BUILD_DIR нёс метку от 14.10 над деревом
        # от 15.10, в котором гейт находил 25 следов.
        метка = сборка / МЕТКА_СБОРКИ
        было_в_метке = метка.read_text(encoding="utf-8")
        метка.write_text("пакет: 0000000\nсобрано: 2026-01-01T00:00:00+05:00\n",
                         encoding="utf-8")
        код, сказано = _вердикт(сборка, паспорт, корень)
        проба(код == 2 and any("пакет" in с.lower() for с in сказано),
              f"БОЛЬНОЙ: метка от ЧУЖОГО хэша пакета — «судить нечем» (код {код})")
        метка.write_text(было_в_метке, encoding="utf-8")

        # БОЛЬНОЙ СЛУЧАЙ 17.10.2026: каталог ЕСТЬ, а сборки в нём нет. Сборщик
        # отказал на полпути (цитата без пары), и гейт на этом каталоге сказал
        # «следов установки нет» — то есть зелень означала «нечего смотреть».
        недособранный = корень / "недособранное"
        недособранный.mkdir()
        код, сказано = _вердикт(недособранный, паспорт, корень)
        проба(код == 2, f"БОЛЬНОЙ: каталог без метки сборки — «судить нечем», код {код}")

        # БОЛЬНОЙ СЛУЧАЙ 17.10.2026 (ревью, F-sec-05): кириллический образец,
        # оставшийся ТОЛЬКО в истории. Дерево складывает регистр питоном, а
        # историю — `git grep -i`, и он гнёт не-ASCII лишь под UTF-8 локалью:
        # под LC_ALL=C (крон, пустое окружение, свежий сервер) половина
        # истории слепла, а гейт печатал «следов установки нет».
        # Написание ТРЕТЬЕ: в образцах стоят «ПРОДУКТ» и «продукт», и
        # буквальное совпадение прошло бы без складывания регистра — случай
        # был бы зелен ни от чего (поймано на себе же).
        (сборка / "harness" / "старое.py").write_text(
            'ИМЯ = "Продукт"\n', encoding="utf-8")
        subprocess.run(["git", "-C", str(сборка), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(сборка), "-c", "user.name=t", "-c", "user.email=t@t",
                        "commit", "-qm", "правка"], check=True)
        (сборка / "harness" / "старое.py").unlink()
        subprocess.run(["git", "-C", str(сборка), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(сборка), "-c", "user.name=t", "-c", "user.email=t@t",
                        "commit", "-qm", "убрал"], check=True)
        прежняя_локаль = os.environ.get("LC_ALL")
        os.environ["LC_ALL"] = "C"
        находки = найти_в_истории(сборка, пары)
        if прежняя_локаль is None:
            os.environ.pop("LC_ALL", None)
        else:
            os.environ["LC_ALL"] = прежняя_локаль
        проба(any("содержимое" in н and "PRODUCT_ALIASES" in н for н in находки),
              "БОЛЬНОЙ: кириллический образец в ИСТОРИИ найден и под локалью C")

        # БОЛЬНОЙ СЛУЧАЙ 17.10.2026 (ревью, F-sec-06): отказ git читался как
        # «в истории ничего нет». Нечитаемые объекты, чужой владелец каталога,
        # повреждённый репозиторий — любая такая беда давала тихую зелень.
        код, сказано = _вердикт(сборка, паспорт, корень, подменить_git=True)
        проба(код == 2 and any("git" in с.lower() for с in сказано),
              f"БОЛЬНОЙ: отказ git — «судить нечем» (код {код}), а не чистота")

        # Пустой ключ не должен совпадать со всем подряд.
        проба(all(имя != "PRODUCT_DIR" for _, имя in пары),
              "пустой PRODUCT_DIR в образцы не попал")

        # Образцы из ФАЙЛА: подменённое окружение вердикта не меняет.
        образец_файла = корень / "паспорт.conf"
        образец_файла.write_text('PROJECT_DIR="/из-файла"\n', encoding="utf-8")
        os.environ["PROJECT_DIR"] = "/из-окружения"
        проба(из_файла(str(образец_файла))["PROJECT_DIR"] == "/из-файла",
              "образцы берутся из файла паспорта, а не из окружения")
        os.environ.pop("PROJECT_DIR", None)

    if неудач:
        print("САМОТЕСТ ПРОВАЛЕН")
        return 1
    print(f"САМОТЕСТ ПРОЙДЕН: {путей} путей, первым — больной случай")
    return 0


if __name__ == "__main__":
    sys.exit(самотест() if "--selftest" in sys.argv else main())
