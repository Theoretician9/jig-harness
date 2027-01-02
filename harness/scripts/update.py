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

# Пока дверь укладки кладёт выпуск пофайлово, модули прежней сборки лежат запасом под хэшем своей
# точки входа (layout_shelter.keep_updater): из lib прежний обновлятор взял бы часть новых.
_SCRIPTS = Path(__file__).resolve().parent
_OWN = Path(__file__).read_bytes()
_KEY = hashlib.sha1(b"blob %d\0" % len(_OWN) + _OWN).hexdigest()
_SHELTER = _SCRIPTS / f".updater-{_KEY}"
_LIB = _SHELTER if _SHELTER.is_dir() else _SCRIPTS / "lib"
sys.path[:0] = [str(_LIB), str(_SCRIPTS / "lib")]
import patterns as формы                          # noqa: E402
import config as конф_модуль                              # noqa: E402
import events                                             # noqa: E402
import layout_journal                                     # noqa: E402
import schedule_guard                                     # noqa: E402
import layout_manifest                                    # noqa: E402
import harness_modes                                      # noqa: E402
import layout_history                                     # noqa: E402
import release_links                                      # noqa: E402
import release_notes                                      # noqa: E402
import process_library                                    # noqa: E402
import release_key_delivery                               # noqa: E402
import release_signature                                  # noqa: E402
import panel_writer as писатель                           # noqa: E402
import copy_seal                                         # noqa: E402
import copy_layer                                        # noqa: E402
import config_backfill                                   # noqa: E402
import copy_edit_patch                                   # noqa: E402
from roots import project_root                           # noqa: E402

КОРЕНЬ = project_root(Path(__file__).resolve().parent.parent)


# Договоры, которые другие читают ТЕКСТОМ этого файла, стоят в точке входа: установщик и его
# пробы — RESTARTED_UNITS, ROOT_DOORS, ROOT_ACT_SIGNERS; сторож отправителей — вид вопроса владельцу;
# типовая копия — определение главных проверок. Пакет судится одним текстом и до раскладки частей,
# и после.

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


def timer_active(unit: str) -> bool:
    """Включённый, но остановленный таймер не сработает до перезагрузки."""
    try:
        return subprocess.run(["systemctl", "is-active", "--quiet", unit],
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
# auth.log и nginx (root:adm) — защита хоста слепа (sample-35 security-visibility).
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


def _rule_name(rule: str) -> str:
    """Имя скрипта правила («… /scripts/harness-mode.py *» → harness-mode.py)."""
    return Path(rule.removesuffix(" *").split()[-1]).name


def _rule_names(rules: set[str], full: set[str]) -> str:
    """Правила именами скриптов; имя из full — целиком: такое правило разошлось текстом."""
    return ", ".join(sorted(f"«{rule}»" if _rule_name(rule) in full else _rule_name(rule) for rule in rules))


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
    # Одно имя и в «нет», и в «лишних» — правило есть, но другое: имя одно, различает их только текст.
    both = {_rule_name(rule) for rule in missing} & {_rule_name(rule) for rule in extra}
    said = ([f"нет правил: {_rule_names(missing, both)}"] if missing else []) + \
           ([f"лишние правила: {_rule_names(extra, both)}"] if extra else [])
    return [f"права панели {PANEL_SUDOERS} разошлись с шаблоном {PANEL_SUDOERS_TEMPLATE}: {'; '.join(said)}"]


def root_part_gaps(etc: Path = Path("/etc"), enabled=timer_enabled) -> list[str]:
    """Чего из root-части установки нет — по пункту на пробел."""
    rights = etc / "harness" / "sudo-rights.txt"
    gaps = _rights_gaps(rights) + _panel_rights_gaps(rights)
    if not (etc / "logrotate.d" / "harness").is_file():
        gaps.append(f"нет {etc / 'logrotate.d' / 'harness'}")
    # Без исключения needrestart unattended-upgrade перезапускает harness-agent посреди смены (sample-35).
    if not (etc / "needrestart" / "conf.d" / "harness.conf").is_file():
        gaps.append(f"нет {etc / 'needrestart' / 'conf.d' / 'harness.conf'}")
    # Без добавки одна убитая по памяти проверка останавливает службу агента со всей сменой.
    oom = etc / "systemd" / "system" / "harness-.service.d" / "oom.conf"
    if not oom.is_file():
        gaps.append(f"нет {oom}")
    # Без неё следующий root-акт снова исполнит под root файлы агента.
    root_act = etc.parent / ROOT_ACT.relative_to("/")
    if not root_act.is_file():
        gaps.append(f"нет двери {root_act}")
    timers = [f"harness-{i}.timer" for i in process_library.checks_ids()] + ["harness-sentinel.timer"]
    off = [unit for unit in timers if not enabled(unit)]
    if off:
        gaps.append(f"не включены таймеры: {', '.join(off)}")
    return gaps + _schedule_gaps(etc)


def prerequisite_gaps() -> list[str]:
    """Чего новый список предпосылок хватился на этой машине: обновление ставить пакеты не вправе."""
    judge = _SCRIPTS / "lib" / "prerequisites.sh"
    try:
        done = subprocess.run(["bash", str(judge), "пакеты"], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as error:
        return [f"предпосылки не осмотрены: {error}"]
    if done.returncode != 0:
        return [f"предпосылки не осмотрены (код {done.returncode}): {done.stderr.strip()[-300:]}"]
    rows = [line.split("\t") for line in done.stdout.splitlines()]
    return [words if packages == "-" else f"{words} — пакет {packages}"
            for level, _name, words, packages in rows if level == "обязательное"]


ROOT_DEBT = "ДОЛГ root"   # так судья внешних вызовов метит службу, чей новый файл ждёт root


def root_debts() -> list[str]:
    """Долги root судья печатает и отвечает 0: служба отработала, коммит её не исправит."""
    judge = _SCRIPTS / "check-external-callers.py"
    try:
        done = subprocess.run([sys.executable, str(judge), "--службы"], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as error:
        return [f"{ROOT_DEBT}: службы не осмотрены: {error}"]
    if "[внешние вызовы]" not in done.stdout:   # итог судья печатает всегда; код 1 — беды не root
        return [f"{ROOT_DEBT}: службы не осмотрены (код {done.returncode}): {done.stderr.strip()[-300:]}"]
    return [line.strip() for line in done.stdout.splitlines() if ROOT_DEBT in line]


def root_part_left() -> list[str]:
    """Всё, что довезёт только root: её места в /etc, недостающие пакеты и службы на прежнем файле."""
    return root_part_gaps() + prerequisite_gaps() + root_debts()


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


MIXED_BUILD = (NameError, AttributeError, ImportError, SyntaxError)


def _foreign_modules() -> list:
    """Модули lib, чей файл не тот, что записала за ними опись раскладки."""
    project = _SCRIPTS.parent
    try:
        manifest = layout_manifest.parse_bytes((project / layout_manifest.MANIFEST_NAME).read_bytes())
    except OSError:
        return []
    if isinstance(manifest, layout_manifest.ManifestBroken):
        return []
    rows = {**manifest.kept, **manifest.body}
    return sorted(rel for rel, row in rows.items() if re.fullmatch(r"scripts/lib/\w+\.py", rel)
                  and _blob(project / rel) != row[0])


def _mixed_build_words(trouble: Exception) -> str:
    foreign = _foreign_modules()
    return (f"update.py: части обновлятора не одной с ним сборки ({trouble}). "
            + (f"Не из последней раскладки: {', '.join(foreign)}. " if foreign else "")
            + f"Разложи пакет заново: bash {конф_модуль.katalog_paketa()}/harness/razlozhit-harnes.sh")


def _blob(файл: Path) -> str | None:
    """Хэш файла так, как его считает git (blob); None — файла нет."""
    try:
        данные = файл.read_bytes()
    except OSError:
        return None
    return hashlib.sha1(b"blob %d\0" % len(данные) + данные).hexdigest()


# Тело обновлятора — части в lib/updater_*.py. Они исполняются здесь, в пространстве имён этого
# модуля, по порядку кортежа: подмена update.<имя> в пробе видна каждой части, как была видна, пока
# файл был один. Части нет — точку входа подняли посреди раскладки, раньше её lib.
PARTS = ("version", "copy_edits", "preflight", "reds", "report",
         "gates", "rollback", "own_commits", "install", "layout_commit",
         "after_layout", "layout", "held", "modes", "snapshots", "outcome")
for _part in PARTS:
    _path = _LIB / f"updater_{_part}.py"
    try:
        _text = _path.read_text(encoding="utf-8")
    except OSError:
        sys.exit(f"update.py: нет части {_path}: раскладка обновления не закончена, повтори позже")
    try:
        exec(compile(_text, str(_path), "exec"), globals())
    except MIXED_BUILD as _trouble:
        sys.exit(_mixed_build_words(_trouble))
del _part, _path, _text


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
    _name_killed_runs()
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
        итог = _with_outcome("постановка", lambda: поставить(
            сказать=say, reset_own="--сбросить-свои" in argv, despite_reds="--несмотря-на-красные" in argv))
        if итог.get("поставлено"):   # новые ключи образца — забота обновления, не человека (слово владельца 10.12)
            итог["ключи настроек"] = config_backfill.after_install(КОРЕНЬ, итог.get("архив раскладки"),
                                                                   _позвать_писателя_тревог)
            _signal_install_troubles(итог.get("доустановка"))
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
        итог = _with_outcome("откат", lambda: откатить_последнюю(сказать=_сказать_владельцу)
                             if "--откатить" in argv else roll_back_interrupted(_сказать_владельцу))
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
    try:
        sys.exit(main(sys.argv[1:]))
    except MIXED_BUILD as _trouble:
        if not _foreign_modules():
            raise   # сборка цела — это ошибка кода, ей нужна трасса
        sys.exit(_mixed_build_words(_trouble))
