#!/usr/bin/env python3
"""Типовая копия: самая старая версия у копий → update.py --поставить нового → без новых красных.

Зачем. Копия сети 14.11.2026 ставила 0.12.1 (38c4ff1 → cbcfd82): у нас ворота зелёные,
у неё самопроверка нашла две новые красные — «библиотека процессов» и «изоляция tmux» —
и обновление откатилось. Чистое обновление пакета зелёное; красные встают от того, что
у любой живой копии своё: свой процесс в библиотеке и в кроне, свой .sh продукта. Наша
машина этого не видит: у неё HARNESS_DEV_GATES=1, свой tmux, свой пользователь.
Владелец 17.11.2026, после пятого отката у копии сети: выпуск ставится ТЕМ ЖЕ процессом, что у
копии (`update.py --поставить`), с САМОЙ СТАРОЙ версии, что стоит у копий, — тогда выпуск,
который у копии откатится, не уйдёт.

Старое дерево. Версии копий — поле «версия_харнеса» страниц серверы/<копия>.md сети
эволюции (`--копии`, умолчание EVOLUTION_DIR/серверы из harness.conf). Из текста берутся
номер выпуска (`0.9.1` → метка v0.9.1), хэш публичного коммита или хэш пакета из
заголовка сборки («версия от …, пакет <хэш>») — и только то, что нашлось в истории
сборки (`--новое` — git publish.sh с публичной веткой и метками). Старейший по времени
коммита — старое дерево. Не узнанная версия названа строкой; не узнано ни одной — старое
дерево `--старое` (прошлый выпуск): путь стенда тот же, стенд один.

Стенд: публичный репозиторий стенда (выпуски — его коммиты), пакет копии — его клон,
проект копии — свой git, чужие PROJECT_NAME и AGENT_USER, подставной crontab, окружение
с нуля (`env` без нашего TMUX и HARNESS_DEV_GATES), слой установки и корень harness — в
стенде. PROJECT_DIR — только в паспорте стенда, не в окружении: у живой копии его там нет
(update.py зовут диспетчер и демон без него), а с ним самотест раскладчика 0.13.0
раскладывал стенд в проект копии — красная, которой у копии не бывает (15.11.2026).
Прежний выпуск ставится раскладкой и доустановкой; копия заводит свой процесс по слову
судьи и коммитит своё в проект. Новый выпуск уходит коммитом в публичный стенда, и ставит
его `update.py --поставить` проекта копии — прежнего выпуска, как диспетчер копии: тот
передаёт постановку обновлятору нового, а он гонит ворота до, раскладку, ворота после и
откат. Обновлятор копии старше договора перезапуска (нескольких копий сети на 38c4ff1) передать не
умеет и сам откатывает на любой новой красной: такой копии агент харнеса шлёт команду
перехода, и стенд ставит ею (КОМАНДА_ПЕРЕХОДА нового выпуска), назвав это строкой. Наружу стенд не ходит: `sudo` стенда — заглушка с записью (перезапуск служб
update.py звал бы НАШИ службы), канал владельца не отправляет: зов tg_send.sh стенда только пишет время и начало текста.

Данные проекта — как у живой копии (копии сети 15.11.2026 откатила 0.13.0 на «секретах» и
«указаниях», которых чистый стенд не видел): свой код продукта с паролем в адресе базы,
разбитым на два литерала, своя ORDERS.md и очередь сообщений владельца, а за часы
обновления владелец пишет новое указание.

Проверки — выборка, которую `bash` стенда подставляет в зов gates.sh от update.py: полный
набор харнеса на стенде шёл бы часами. В выборке — проверки, чей предмет у копии свой
(harness/config/copy-subject-checks.yaml нового выпуска), главные проверки отката
(harness/config/update-rollback.yaml нового выпуска, если он есть) и те, что у нас под
карантином ворот: карантин прятал красную от публикации, а у копии его нет (0.13.0 ушёл
с красными «признаки» под карантином хозяина). Отказ — update.py не поставил (с его
причиной и красными) ИЛИ в воротах после есть новая красная харнеса против ворот до.
Новая красная проверки с предметом «данные» обновление не откатывает — она названа
строкой, а не отказом. Свой код копии (коммит проекта, строка crontab, свои .sh) после
постановки обязан быть цел.

Сходимость (список «сходимость» copy-subject-checks.yaml нового выпуска): быстрые проверки самого харнеса,
которые копии называли красными после укладки. Они идут только в воротах стенда после постановки, одним
зовом с выборкой, и красная отказывает и тогда, когда она красна до постановки: «новая против до» выпуска,
красного сам с собой, не видит, а копия видит его ночью.

Глубина (ключ TYPICAL_COPY_DEPTH harness.conf): «короткий» (умолчание) — в выборке только проверки
предмета копии, зовы ворот обновлятора с `--только X` сужаются до X ∩ выборка: прочее этот же коммит
прошёл в воротах поезда. Установка, постановка, раскладка, откат, свой код и игрушка — как в
«полный». Срок TYPICAL_COPY_TIMEOUT_SEC стенд не обрывает: под вердиктом — строка на каждый шаг с
секундами и, за сроком, строка «превышение срока»; обрыв — только зависание (нет вывода и роста
журналов TYPICAL_COPY_HANG_MIN минут) с причиной «завис на шаге X».

    python3 scripts/check-typical-copy.py --старое <дерево выпуска> --новое <сборка> [--карантин <yaml>] [--копии <каталог>]
    python3 scripts/check-typical-copy.py --повтор-красных --новое <сборка>   # только красные прошлого отказа, с нуля
    python3 scripts/check-typical-copy.py --классы --новое <сборка>   # план классов последнего вердикта, JSON
Классы красных. Отказ кончается планом починки: красные с общим файлом сборки (файл проверки, её
самотест, путь из причины) — один класс, без общих — разные, их чинят исполнители параллельно; красные
без узнанных файлов — один класс «файлы не узнаны». Повтор стенда ждёт закрытия всех: замок 6г
сперва гонит красные прошлого отказа (`--повтор-красных`).
Самопроверка раскладчика новой сборки (`razlozhit-harnes.sh --selftest`) идёт рядом со стендом: её
зелёной требует установщик на шаге 7-а, иначе чистая установка встаёт (0.23.4–0.23.11, 22.12.2026).
Ворота её по правке двери укладки не выбирают: зов — `bash -c` без файла проверки. Входы самопроверки
(раскладчик, что он зовёт, их модули — разбором) те же, что у прошлой зелёной, — не гонится.
Вторая типовая копия — с продуктом-игрушкой (эталонный выкат §6.1): Dockerfile на alpine:3.20,
файл проверок с одним набором `image: артефакт`, ручка здоровья командой. Её deploy.sh идёт на
новом выпуске: `--план` — выход 0 и названная цепочка; `--проверка` — если docker и образ базы
есть (база — TYPICAL_COPY_TOY_IMAGE, умолчание alpine:3.20), иначе «пропущено: нет docker/образа».
Провал — красная «выкат продукта-игрушки». Контейнеры, образы и сети стенда убираются.
Две машины. На втором сервере docker нет: там идёт стенд обновления (`--игрушка нет`), здесь рядом —
игрушка (`--игрушка только`). Кэш вердиктов держит эта машина: `--из-кэша` отвечает зелёным вердиктом
пары или кодом 3, `--запомнить КОД` кладёт общий вывод двух половин (stdin) под тот же ключ.
Дерево — корень сборки (в нём каталог harness/). Карантин — умолчанием наш
harness/config/gates-quarantine.yaml. Коды: 0 — новых красных харнеса нет,
1 — есть или update.py не поставил (названы), 2 — стенд не собрался.
"""
import argparse
import concurrent.futures
import contextlib
import datetime
import hashlib
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "lib"))
import config  # noqa: E402
from patterns import ЗАГОЛОВОК_РЕЛИЗА  # noqa: E402

STEP_TIMEOUT = 900  # потолок вопросов к истории сборки: мгновенные команды, а не шаги стенда
# Срок стенда (ключ TYPICAL_COPY_TIMEOUT_SEC) — сигнал, а не обрыв (слово владельца 15.12 21:5x:
# «если время больше ограниченного, надо понять почему, а потом принять решение»): шаги идут до
# конца, судья пишет секунды каждого шага и строку превышения, поезд шлёт тревогу.
DEFAULT_UPDATE_TIMEOUT = 3600
# Обрыв — только зависание: шаг молчит и журналы стенда не растут столько минут (ключ
# TYPICAL_COPY_HANG_MIN). Сорок — запас над самой долгой проверкой без вывода (самотест раскладчика ~30 мин).
DEFAULT_HANG_MIN = 40
POLL_SEC = 10
# Глубина 6г (ключ TYPICAL_COPY_DEPTH). «короткий» — ворота стенда гоняют только проверки предмета
# копии: прочую выборку этот же коммит прошёл в воротах поезда (15.12: 2304 с из 2583 с стены).
# «полный» — выборка с главными проверками отката и карантином хозяина, зовы обновлятора как есть.
DEPTHS = ("короткий", "полный")
OVERRUN_LINE = "типовая копия: превышение срока: "
STEP_LINE = "типовая копия: шаг «"
# Пульс шага: стенд идёт и его журналы растут — строка не чаще PULSE_SEC. Поезд судит зависание
# publish.sh по росту вывода, а вывод судьи иначе молчал бы весь шаг постановки (~40 мин).
PULSE_LINE = "типовая копия: идёт шаг «"
PULSE_SEC = 300


def conf_keys() -> dict:
    return config.конфиг(config.путь_harness_conf())


def update_timeout() -> int:
    raw = conf_keys().get("TYPICAL_COPY_TIMEOUT_SEC", "")
    return int(raw) if str(raw).strip().isdigit() and int(raw) > 0 else DEFAULT_UPDATE_TIMEOUT


def hang_seconds() -> float:
    raw = conf_keys().get("TYPICAL_COPY_HANG_MIN", "")
    return 60 * (int(raw) if str(raw).strip().isdigit() and int(raw) > 0 else DEFAULT_HANG_MIN)


def depth_of(keys: dict) -> str:
    value = str(keys.get("TYPICAL_COPY_DEPTH", "")).strip()
    return value if value in DEPTHS else DEPTHS[0]


UPDATE_LINE = "[обновление]"
RELAYED_LINES = 30
SENT_TEXT = "Харнес обновлён"  # начало сообщения update.py об успешной постановке
TAIL_UNJUDGED = "хвост-без-основы"  # метка в каталоге стенда: основы нет, хвост после сообщения не гонять
VERDICTS_DIR = "typical-copy-verdicts"  # кэш вердиктов под LOG_DIR: ключ входа → код и вывод
UNREAD_LINE = "типовая копия: итог самопроверки не прочитан — "
UNRUN_REASON = "выбрано, не прогнано:"
WALL_LIMIT = 900  # цель обновления: стена постановки не дольше 15 минут
VERSION_FIELD = "версия_харнеса"
RELEASE_NUMBER = re.compile(r"\b(\d+\.\d+\.\d+)\b")
HEX = re.compile(r"\b([0-9a-f]{7,40})\b")
FOREIGN_TEXT_CAP = 120  # текст страницы копии — чужой: в вывод замка не длиннее строки
# bash стенда. Зов gates.sh без доводов (так зовёт update.py полную проверку) идёт выборкой стенда:
# полный набор харнеса на стенде шёл бы часами. Зов с доводами (`--только S`) — как есть: стенд
# мерит обновлятор, а не подменяет его выбор. Каждый зов — в ворота-N.log и строкой в зовы.tsv
# (номер, фаза, начало, конец, доводы). Фаза — «до», пока раскладки пакета не было, и «после».
# Первая раскладка постановки (ровно один довод — путь; зов с --откат и раскладки самотестов
# из чужих пакетов не в счёт) сперва зовёт крюк «между-воротами», затем идёт как есть.
# Сообщение владельцу update.py шлёт зовом `bash <проект>/scripts/tg_send.sh <текст>`: стенд его не
# отправляет, а записывает время и начало текста в сообщения.tsv (код 1: «не отправлено», как раньше
# при пустом HARNESS_TG_SEND). Момент «Харнес обновлён» — граница «до сообщения» меры времени.
# Зов gates.sh изнутри ворот — не зов постановки: gates.sh входит в пул тяжёлых прогонов,
# зовя себя заново через `bash` из PATH, и сам гоняет `gates.sh --selftest`; без метки
# TYPICAL_GATES_CALL у потомков каждый прогон считался бы дважды (замер 30.11: 6 зовов вместо 2).
# Маска — только tg_send.sh самой копии: стенды проб (test_tg_send_door_codes.sh и др.) зовут
# tg_send.sh СВОЕГО стенда, и под широкую маску `*scripts/tg_send.sh` они получали бы код 1.
# Зов ворот проекта копии после «Харнес обновлён» без основы стенд не гоняет (метка TAIL_UNJUDGED):
# без основы update.py хвост не судит («судит ночной прогон»), постановку он не меняет, а «после»
# замка — своя выборка стенда. Замер 03.12: хвост 358 проверок — 5260 с из 5823 с замка 6г.
# Ворота чужих стендов (пробы в выборке) идут как есть: маска — gates.sh самой копии.
# Короткий режим (метка «короткий» в каталоге стенда): зов ворот копии с `--только X` идёт как
# X ∩ выборка — набор S обновлятора повторял бы ворота поезда; пусто — зов не гоняется, итог пуст.
GATES_SHIM = """#!/bin/bash
if [ "$1" = "@PROJECT@/scripts/tg_send.sh" ]; then
    printf '%s\\t%s\\n' "$(date +%s.%N)" "${2:0:80}" >> "@BASE@/сообщения.tsv"
    exit 1
fi
if [[ "$1" == *scripts/gates.sh ]] && [ -z "${TYPICAL_GATES_CALL:-}" ]; then
    export TYPICAL_GATES_CALL=1
    n=$(( $(ls "@BASE@"/ворота-*.log 2>/dev/null | wc -l) + 1 ))
    phase=до; [ -e "@BASE@/раскладка-была" ] && phase=после
    started=$(date +%s.%N)
    if [ "$1" = "@PROJECT@/scripts/gates.sh" ] && [ -e "@BASE@/@TAIL_UNJUDGED@" ] \\
        && cut -f2 "@BASE@/сообщения.tsv" 2>/dev/null | grep -q "^@SENT@"; then
        echo "типовая копия: хвост после сообщения без основы не гоняется — update.py его не судит" \\
            | tee "@BASE@/ворота-$n.log"
        rc=1
    elif [[ "$1" == "@PROJECT@/scripts/gates.sh" && "${2:-}" == --только && -e "@BASE@/короткий" ]]; then
        keep=$(tr '|' '\\n' <<< "$3" | grep -Fxf <(tr '|' '\\n' < "@BASE@/выборка") | paste -sd'|' -)
        if [ -z "$keep" ]; then
            printf '%s\\n' "типовая копия: короткий режим — в зове нет проверок предмета копии, не гоняется" \\
                "=== итог: 0 зелёных, 0 красных ===" | tee "@BASE@/ворота-$n.log"
            rc=0
        else
            /bin/bash "$1" --только "$keep" "${@:4}" 2>&1 | tee "@BASE@/ворота-$n.log"
            rc=${PIPESTATUS[0]}
        fi
    elif [ "$#" = 1 ]; then
        /bin/bash "$1" --только "$(cat "@BASE@/выборка")" 2>&1 | tee "@BASE@/ворота-$n.log"
        rc=${PIPESTATUS[0]}
    else
        /bin/bash "$@" 2>&1 | tee "@BASE@/ворота-$n.log"
        rc=${PIPESTATUS[0]}
    fi
    printf '%s\t%s\t%s\t%s\t%s\n' "$n" "$phase" "$started" "$(date +%s.%N)" "${*:2}" >> "@BASE@/зовы.tsv"
    exit "$rc"
fi
if [ "$#" = 1 ] && [ "$1" = "@PACKAGE@/harness/razlozhit-harnes.sh" ] && [ ! -e "@BASE@/раскладка-была" ]; then
    [ -x "@BASE@/между-воротами" ] && "@BASE@/между-воротами"
    touch "@BASE@/раскладка-была"
fi
exec /bin/bash "$@"
"""
# sudo стенда: update.py перезапускает службы через `sudo -n systemctl` — у нас это НАШИ службы.
# Перезапуск записан и «удался», прочее — отказ, как у копии без прав.
SUDO_SHIM = """#!/bin/sh
echo "$*" >> "@BASE@/sudo.log"
[ "$1" = -n ] && [ "$2" = systemctl ] && exit 0
exit 1
"""
TOY_NAME = "typical-toy"  # латиница: имя образа и контейнеров стенда, docker кириллицу не принимает
TOY_BASE = "alpine:3.20"
TOY_RED = "выкат продукта-игрушки"
TOY_LINE = "типовая копия с продуктом-игрушкой: "
TOY_CHECKS = ("suites:\n  - name: na-artefakte\n    image: артефакт\n    base: alpine:3.20\n"
              "    install: 'true'\n    manifests: []\n    timeout_s: 60\n    steps:\n      - cmd: 'true'\n")
# Ворота выката машины судят согласие по /etc/harness и просили бы кнопку у владельца: стенд зовёт двойник.
PYTHON_SHIM = """#!/bin/bash
if [ "$1" = -I ] && [ "$2" = "@PROJECT@/scripts/deploy_guard.py" ]; then
    echo "ворота стенда: двойник" | tee -a "@BASE@/журналы/ворота-стенда.log"
    exit 0
fi
exec @PYTHON@ "$@"
"""
TOY_COMPOSE = 'services:\n  {name}:\n    image: {name}:${{IMAGE_TAG:-latest}}\n    labels:\n      harness.stand: typical-toy\n    ports:\n      - "{port}:8080"\n'
OWN_SCRIPT = "scripts/typical-backup.sh"
OWN_TMUX = "scripts/typical-preview.sh"
# Свой код продукта копии: пароль в адресе базы, разбитый на два литерала (находка копии сети 10.11.2026).
OWN_PRODUCT = "app/settings.py"
OWN_PRODUCT_TEXT = 'DATABASE_URL = ("postgresql://typical:Typical2026pass"\n                "@db:5432/typical")\n'  # не-секрет: пароль стенда, судья обязан найти его в коде копии
# Сообщения владельца копии: занесённое указание, не указание и — за часы обновления — новое.
OWNER_MESSAGES = (("1794000000.1", "я тебе говорил искать по карте", 1794000000),
                  ("1794000100.2", "ок, спасибо", 1794000100))
OWNER_LATE = ("1794700000.3", "больше не перезапускай панель днём", 1794700000)
OWN_ORDER = "\n- искать дома по карте <!-- inbox:1794000000.1 -->\n"
OWN_CRON = "run-background.sh typical-backup -- "
# Договор перезапуска обновлятора (update.py МЕТКА_ПЕРЕЗАПУСКА, 14.11.2026). Обновлятор копии
# старше него сам ведёт постановку новой версии, и откатывает любая новая красная, — этого
# выпуск не исправит. Такой копии агент харнеса шлёт команду перехода (КОМАНДА_ПЕРЕХОДА
# нового выпуска); стенд ставит ею же, иначе каждый выпуск отказывал бы на данных копии.
# Канал копии после обновления — без сети (копия sample-35 16.12: укладка не закоммитилась, дверь секретов
# отказала каждому tg_send.sh, канал молчал ~10 ч). Ключи канала стенд получает только к суду: с ними
# доустановка и ворота стенда шли бы иначе, чем шли до сих пор.
CHANNEL_LINE = "типовая копия: канал копии после обновления: "
CHANNEL_CALL = "bash scripts/tg_send.sh проба"  # так канал зовёт сессия копии; дверь секретов судит эту команду
# Старт tg-dispatcher.sh копии: её загрузчик конфига, затем те же два отказа, что у диспетчера.
DISPATCHER_START = ('source "$1/scripts/lib/config.sh" && konf_zagruzit || exit 1\n'
                    '[ -n "${TG_CHAT_ID:-}" ] || { echo "в install.conf пуст TG_CHAT_ID"; exit 1; }\n'
                    '[ -n "${TG_TOKEN_FILE:-}" ] && [ -s "$TG_TOKEN_FILE" ] '
                    '|| { echo "TG_TOKEN_FILE пуст или файла нет"; exit 1; }\n')
SECRET_DOOR = ("import sys; sys.path.insert(0, sys.argv[1] + '/scripts/lib'); import secret_read; "
               "print(secret_read.bash_denial(sys.argv[2], [], sys.argv[3], sys.argv[1], sys.argv[1]) or '', end='')")
RELAUNCH_MARK = "HARNESS_UPDATE_RELAUNCHED"
BRIDGE_LINE = "типовая копия: обновлятор копии без перезапуска — ставит команда перехода нового выпуска"


class Hung(subprocess.SubprocessError):
    """Шаг стенда завис: нет вывода и роста журналов дольше TYPICAL_COPY_HANG_MIN."""


STEPS: list = []  # (шаг, секунды) текущего стенда — по порядку
CURRENT_STEP = ["подготовка"]


@contextlib.contextmanager
def step(name: str):
    """Шаг стенда: его имя называет зависание, его секунды — строка итога."""
    CURRENT_STEP[0], started = name, time.monotonic()
    try:
        yield
    finally:
        STEPS.append((name, time.monotonic() - started))


def progress(files: tuple, watch: Path | None) -> int:
    """Мера хода: байты вывода шага и журналов стенда. Не растёт — шаг молчит."""
    total = sum(os.fstat(f.fileno()).st_size for f in files)
    if watch is not None and watch.is_dir():
        total += sum(path.stat().st_size for path in watch.rglob("*") if path.is_file())
    return total


def run(command: list, env: dict, cwd=None, watch: Path | None = None) -> subprocess.CompletedProcess:
    """Команда шага до конца, как бы долго она ни шла; обрыв — только зависание (Hung)."""
    with tempfile.TemporaryFile("w+") as out, tempfile.TemporaryFile("w+") as err:
        proc = subprocess.Popen(command, env=env, cwd=cwd, stdout=out, stderr=err, text=True,
                                stdin=subprocess.DEVNULL, start_new_session=True)
        seen, still = progress((out, err), watch), time.monotonic()
        pulsed = still
        while True:
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=POLL_SEC)
            if proc.poll() is not None:
                break
            now = progress((out, err), watch)
            if now != seen:
                seen, still = now, time.monotonic()
                if still - pulsed >= PULSE_SEC:
                    print(f"{PULSE_LINE}{CURRENT_STEP[0]}», журналы растут", flush=True)
                    pulsed = still
            elif time.monotonic() - still > hang_seconds():
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
                raise Hung(f"завис на шаге «{CURRENT_STEP[0]}»: нет вывода и роста журналов "
                           f"{hang_seconds() / 60:g} мин (ключ TYPICAL_COPY_HANG_MIN) — "
                           f"{' '.join(str(part) for part in command[:3])}")
        out.seek(0)
        err.seek(0)
        return subprocess.CompletedProcess(command, proc.returncode, out.read(), err.read())


def step_lines(steps: list, total: float, limit: int) -> list:
    """Секунды каждого шага и — за сроком — строка превышения с самым долгим шагом."""
    lines = [f"{STEP_LINE}{name}» — {round(sec)} с" for name, sec in steps]
    if steps and total > limit:
        name, sec = max(steps, key=lambda item: item[1])
        lines.append(f"{OVERRUN_LINE}всего {round(total)} с при сроке {limit} с (ключ TYPICAL_COPY_TIMEOUT_SEC); "
                     f"дольше всех — шаг «{name}» {round(sec)} с")
    return lines


def git(where: Path, *args) -> str:
    return subprocess.run(["git", "-C", str(where), "-c", "user.name=typical-copy",
                           "-c", "user.email=typical-copy@stand", *args],
                          check=True, capture_output=True, text=True, timeout=STEP_TIMEOUT).stdout.strip()


def git_answer(where: Path, *args) -> str | None:
    """Ответ git или None, если git отказал: вопрос к истории сборки, а не действие."""
    done = subprocess.run(["git", "-C", str(where), *args], capture_output=True, text=True,
                          timeout=STEP_TIMEOUT, stdin=subprocess.DEVNULL)
    return done.stdout.strip() if done.returncode == 0 else None


def tool(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def promote_base(logs: Path) -> None:
    """Строка итога режима «выборка» с id прогона → такая же ночная («всё»): основа update.py.
    Нет такой строки — стенд не собрался (RuntimeError)."""
    table = logs / "ворота-итог.jsonl"
    rows = [json.loads(line) for line in table.read_text(encoding="utf-8").splitlines() if line.strip()] if table.is_file() else []
    found = [row for row in rows if row.get("режим") == "выборка" and row.get("прогон")]
    if not found:
        raise RuntimeError("итог прогона основы не прочитан: нет строки режима «выборка» с прогоном")
    # Журнал стенда, не боевой: переписывается целиком, а не дописывается в чужой поток событий.
    table.write_text(table.read_text(encoding="utf-8")
                     + json.dumps({**found[-1], "режим": "всё"}, ensure_ascii=False) + "\n", encoding="utf-8")


def timing_lines(wall: float, calls: list, base_mode: str, total: float | None = None) -> list:
    """Итог меры времени: зовы gates.sh с секундами и стена до сообщения против цели «≤15 мин и без полных
    зовов». `total` — стена всего, с хвостом после сообщения; нет сообщения — wall и есть вся стена."""
    seconds = lambda value: int(value + 0.5)
    lines = [f"типовая копия: зов gates.sh {call['n']} ({'хвост после сообщения' if call.get('хвост') else call['фаза'] + ' раскладки'}): "
             f"{call['доводы'] or 'без доводов — полный'} — {seconds(call['сек'])} с" for call in calls]
    full = sum(1 for call in calls if call["полный"])
    met = seconds(wall) <= WALL_LIMIT and full == 0
    span = f"стена {seconds(wall)} с" if total is None else f"стена до сообщения {seconds(wall)} с, всего {seconds(total)} с"
    lines.append(f"типовая копия: мера (основа {base_mode}): {span}, зовов gates.sh {len(calls)}, "
                 f"полных {full} — ≤15 мин и 0 полных зовов: {'да' if met else 'нет'}")
    return lines


def select_checks():
    """Выбор проверок (select-checks.py рядом): единственный счёт «что тяжёлое» в gates.sh."""
    spec = importlib.util.spec_from_file_location("typical_copy_select", HERE / "select-checks.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module   # dataclass модуля ищет его в sys.modules
    spec.loader.exec_module(module)
    return module


def release_priority() -> dict:
    """Прогон выпуска (его pid в окружении и в живой метке) процессора не уступает и в стенде. Стенд
    получает только этот признак: по метке или pid он судил бы ещё места и очередь и мог бы метку снять."""
    if not os.environ.get("HARNESS_RELEASE_PID"):
        return {}
    done = subprocess.run(["bash", "-c", '. "$1"; [ "$(release_mark_owner)" = "$HARNESS_RELEASE_PID" ]', "_",
                           str(HERE / "lib" / "release_mark.sh")],
                          env={**os.environ, "LOG_DIR": config.log_dir()}, stderr=subprocess.DEVNULL)
    return {"HEAVY_SLOT_KEEP_CPU": "1"} if done.returncode == 0 else {}


class Stand:
    def __init__(self, base: Path, sample_conf: Path, name: str = "типовая-копия"):
        self.base, self.package, self.project = base, base / "пакет", base / "копия"
        self.public, self.crontab, self.own_commit = base / "публичный", base / "crontab", ""
        for folder in (self.public, self.package, self.project, base / "bin", base / "журналы", base / "дом",
                       base / "корень"):
            folder.mkdir(parents=True)
        self.crontab.write_text("", encoding="utf-8")
        self.wall, self.started, self.base_reds, self.own_after, self.base_text = None, None, None, None, None
        tool(base / "bin" / "crontab", '#!/bin/sh\n[ "$1" = -l ] && exec cat "$FAKE_CRON"\n'
                                       '[ "$1" = - ] && exec cat > "$FAKE_CRON"\nexit 1\n')
        tool(base / "bin" / "bash", GATES_SHIM.replace("@BASE@", str(base)).replace("@PROJECT@", str(self.project))
             .replace("@PACKAGE@", str(self.package)).replace("@TAIL_UNJUDGED@", TAIL_UNJUDGED)
             .replace("@SENT@", SENT_TEXT))
        tool(base / "bin" / "sudo", SUDO_SHIM.replace("@BASE@", str(base)))
        tool(base / "bin" / "python3", PYTHON_SHIM.replace("@BASE@", str(base))
             .replace("@PROJECT@", str(self.project)).replace("@PYTHON@", shlex.quote(sys.executable)))
        self.name = name
        (base / "install.conf").write_text(
            f'PROJECT_DIR="{self.project}"\nPROJECT_NAME="{name}"\nAGENT_USER="kopiya"\n'
            f'LOG_DIR="{base}/журналы"\nHEARTBEAT_DIR="{base}/метки"\nPANEL_STATE_DIR="{base}/панель"\n',
            encoding="utf-8")
        conf = re.sub(r'(?m)^BACKUP_DIR=.*$', f'BACKUP_DIR="{base}/копии"',
                      sample_conf.read_text(encoding="utf-8"))
        (base / "harness.conf").write_text(conf, encoding="utf-8")
        docker = shutil.which("docker")  # docker судьи (у пробы — заглушка) стоит перед системными каталогами
        docker_dir = f"{Path(docker).parent}:" if docker else ""
        self.env = {"PATH": f"{base}/bin:{docker_dir}/usr/local/bin:/usr/bin:/bin", "HOME": f"{base}/дом",
                    "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "HARNESS_SELFTEST": "1",
                    "HARNESS_HOME": f"{base}/корень", "HARNESS_INSTALL_CONF": f"{base}/install.conf",
                    "HARNESS_CONF": f"{base}/harness.conf", "HARNESS_DOOR_STAND_HOME": str(base),
                    "HARNESS_STARTER": str(self.package),
                    "HARNESS_PROCESS_LIBRARY_LOCAL": f"{base}/слой-процессов.json",
                    "FAKE_CRON": str(self.crontab), "HARNESS_TG_SEND": "стенд", **release_priority()}
        git(self.public, "init", "-q", "-b", "master")
        git(self.package, "init", "-q", "-b", "master")
        git(self.package, "remote", "add", "origin", str(self.public))
        git(self.project, "init", "-q")
        (self.project / OWN_PRODUCT).parent.mkdir(parents=True)
        (self.project / OWN_PRODUCT).write_text(OWN_PRODUCT_TEXT, encoding="utf-8")
        git(self.project, "add", OWN_PRODUCT)
        git(self.project, "commit", "-q", "-m", "копия")

    def publish(self, tree: Path, label: str) -> None:
        """Выпуск tree — коммит публичной ветки стенда; пакет копии его ещё не видел."""
        for item in self.public.iterdir():
            if item.name != ".git":
                shutil.rmtree(item) if item.is_dir() else item.unlink()
        shutil.copytree(tree, self.public, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        git(self.public, "add", "-A")
        git(self.public, "commit", "-q", "--allow-empty", "-m", label)

    def release(self, tree: Path, label: str) -> None:
        """Установка с нуля: выпуск tree — в публичный, пакет копии — на него, раскладка в проект."""
        self.publish(tree, label)
        git(self.package, "fetch", "-q", "origin", "master")
        git(self.package, "checkout", "-q", "-B", "master", "FETCH_HEAD")
        for command in (["bash", str(self.package / "harness" / "razlozhit-harnes.sh")],
                        [sys.executable, str(self.project / "scripts" / "install-new.py")]):
            done = run(command, self.env)
            if done.returncode != 0:
                tail = (done.stdout + done.stderr).strip().splitlines()[-3:]
                raise RuntimeError(f"{label}: {Path(command[1]).name} код {done.returncode}: {' | '.join(tail)}")

    def own_process(self) -> None:
        """Копия заводит свой процесс по слову судьи и свой .sh продукта."""
        for rel, text in ((OWN_SCRIPT, "#!/bin/sh\ntrue\n"),
                          (OWN_TMUX, '#!/bin/sh\ntmux new-session -d -s typical-preview "sleep 1"\n')):
            (self.project / rel).write_text(text, encoding="utf-8")
            (self.project / rel).chmod(0o755)
        config = self.project / "harness" / "config"
        library = json.loads((config / "process-library.json").read_text(encoding="utf-8"))
        library["процессы"].append({"id": "typical-backup", "название": "Копия базы продукта", "класс": "фоновый",
                                    "запуск": "крон", "статус": "работает", "файлы": [OWN_SCRIPT]})
        (config / "process-library.json").write_text(json.dumps(library, indent=2, ensure_ascii=False) + "\n",
                                                     encoding="utf-8")
        schedule = config / "process-library.yaml"
        schedule.write_text(re.sub(r"(?m)^(процессы:.*\n)",
                                   r'\1  typical-backup:\n    запуск: крон\n    расписание: "0 4 * * *"\n'
                                   f'    команда: "{OWN_SCRIPT}"\n    журнал: typical-backup.log\n',
                                   schedule.read_text(encoding="utf-8"), count=1), encoding="utf-8")
        with self.crontab.open("a", encoding="utf-8") as cron:
            cron.write(f"0 4 * * * {self.project}/scripts/run-background.sh typical-backup -- "
                       f"{self.project}/{OWN_SCRIPT} >>{self.base}/журналы/typical-backup.log 2>&1\n")
        orders = self.project / "память" / "ORDERS.md"
        orders.write_text(orders.read_text(encoding="utf-8") + OWN_ORDER, encoding="utf-8")
        for message in OWNER_MESSAGES:
            self.owner_says(*message)
        git(self.project, "add", "-A")
        # Мимо крюка коммита копии: свой код живой копии лёг раньше её ворот (пароль копии сети в коде),
        # а суд здесь — обновлению, а не коммиту копии.
        git(self.project, "commit", "-q", "--no-verify", "-m", "свой процесс копии")
        self.own_commit = git(self.project, "rev-parse", "HEAD")

    def relaunches(self) -> bool:
        """Умеет ли обновлятор копии передать постановку обновлятору нового выпуска."""
        return RELAUNCH_MARK in (self.project / "scripts" / "update.py").read_text(encoding="utf-8")

    def narrow(self) -> None:
        """Короткий режим: зовы ворот обновлятора сужаются до выборки стенда."""
        (self.base / "короткий").touch()

    def start_watch(self) -> None:
        """Постановка начинается: раскладка прежнего выпуска не в счёт, фаза зовов ворот — «до»."""
        (self.base / "раскладка-была").unlink(missing_ok=True)

    def update(self, checks: list, bridge: str | None) -> subprocess.CompletedProcess:
        """Постановка, как у копии: update.py её установки из проекта, ворота — выборкой стенда.
        Обновлятор копии без перезапуска — команда перехода нового выпуска (`bridge`).
        Стена — секунды самой постановки (self.wall)."""
        (self.base / "выборка").write_text("|".join(checks), encoding="utf-8")
        command = ([sys.executable, str(self.project / "scripts" / "update.py"), "--поставить"]
                   if bridge is None else ["bash", "-c", bridge.format(проект=shlex.quote(str(self.project)))])
        self.start_watch()
        started, self.started = time.monotonic(), time.time()
        try:
            return run(command, self.env, cwd=self.project, watch=self.base / "журналы")
        finally:
            self.wall = time.monotonic() - started

    def gate_calls(self) -> list:
        """Зовы gates.sh постановки по порядку: номер, фаза, доводы, полный ли, секунды."""
        table = self.base / "зовы.tsv"
        rows = [line.split("\t", 4) for line in table.read_text(encoding="utf-8").splitlines()] if table.is_file() else []
        sent = self.message_time()
        return [{"n": int(row[0]), "фаза": row[1], "доводы": row[4] if len(row) > 4 else "",
                 "полный": len(row) <= 4 or not row[4], "сек": float(row[3]) - float(row[2]),
                 "хвост": sent is not None and float(row[2]) > sent}
                for row in sorted((row for row in rows if len(row) >= 4), key=lambda row: int(row[0]))]

    def message_time(self) -> float | None:
        """Момент сообщения «Харнес обновлён» (эпоха, с): стенд записал зов tg_send.sh. None — сообщения не было."""
        table = self.base / "сообщения.tsv"
        rows = [line.split("\t", 1) for line in table.read_text(encoding="utf-8").splitlines()] if table.is_file() else []
        sent = [float(row[0]) for row in rows if len(row) == 2 and row[1].startswith(SENT_TEXT)]
        return sent[0] if sent else None

    def wall_to_message(self) -> float | None:
        """Секунды от старта постановки до сообщения «Харнес обновлён»: хвост Ф4 идёт после него."""
        sent = self.message_time()
        return None if sent is None or self.started is None else sent - self.started

    def gate_runs(self) -> tuple:
        """Выводы ворот постановки по порядку, разделённые фазой: (до раскладки, после)."""
        phases = {call["n"]: call["фаза"] for call in self.gate_calls()}
        runs = sorted(self.base.glob("ворота-*.log"), key=lambda path: int(path.stem.split("-")[1]))
        texts = [(phases.get(int(path.stem.split("-")[1])), path.read_text(encoding="utf-8", errors="replace"))
                 for path in runs]
        return [text for phase, text in texts if phase == "до"], [text for phase, text in texts if phase == "после"]

    def before_after(self, parse) -> tuple:
        """(красные до, красные после): до — последний прогон «до», нет его — основа; после — прогон
        самого стенда (выборка с карантином хозяина, вне стены), иначе последний прогон «после»."""
        before_runs, after_runs = self.gate_runs()
        before = parse(before_runs[-1]) if before_runs else self.base_reds
        after_text = self.own_after if self.own_after is not None else (after_runs[-1] if after_runs else None)
        self.read_texts = (before_runs[-1] if before_runs else self.base_text, after_text)
        return before, parse(after_text) if after_text is not None else None

    def run_selection(self, checks: list) -> str:
        """Выборка стенда на проекте копии мимо подмены: это не зов постановки, и его
        повторный вход в ворота через bash стенда — тоже (метка TYPICAL_GATES_CALL). Имя раздела `--всё`
        (наш карантин дал «хозяин машины») без флага не доходит до проверки, и итог не читается
        «выбрано, не прогнано» — флаг ставится по тому же счёту тяжёлых, что у очереди слияния."""
        gates = self.project / "scripts" / "gates.sh"
        heavy = set(checks) & select_checks().heavy_names(gates.read_text(encoding="utf-8"))
        done = run(["/bin/bash", str(gates), "--только", "|".join(checks), *(["--всё"] if heavy else [])],
                   {**self.env, "TYPICAL_GATES_CALL": "1"}, cwd=self.project, watch=self.base / "журналы")
        return done.stdout + done.stderr

    def settle_orders(self) -> None:
        """Гейт «указания» при первом же прогоне переносит маркеры из ORDERS.md в спутник и правит файлы
        проекта: итог прогона «чисто: false», основа не годится, update.py гонит набор S поверх. У живой
        копии перенос давно сделан ночными воротами, поэтому стенд делает его до основы и коммитит."""
        run([sys.executable, str(self.project / "scripts" / "orders.py")], self.env, cwd=self.project)
        if git(self.project, "status", "--porcelain"):
            git(self.project, "add", "-A")
            git(self.project, "commit", "-q", "--no-verify", "-m", "маркеры указаний перенесены в спутник")

    def make_base(self, checks: list) -> str:
        """Основа того же sha (состояние 1): прогон выборки пишет свой итог, стенд дописывает его
        ночной копией. Вывод прогона — красные основы."""
        self.settle_orders()
        said = self.run_selection(checks)
        promote_base(self.base / "журналы")
        self.base_text = said
        return said

    def own_code_gaps(self) -> list:
        """Что из своего кода копии пропало: коммит проекта, строка crontab, свои файлы."""
        gaps = [rel for rel in (OWN_SCRIPT, OWN_TMUX, OWN_PRODUCT) if not (self.project / rel).is_file()]
        if OWN_CRON not in self.crontab.read_text(encoding="utf-8"):
            gaps.append("строка crontab typical-backup")
        if git_answer(self.project, "merge-base", "--is-ancestor", self.own_commit, "HEAD") is None:
            gaps.append(f"коммит проекта {self.own_commit[:7]}")
        return gaps

    def give_channel(self) -> None:
        """Ключи канала в паспорт стенда, как у живой копии: каталог секретов, токен, чат."""
        conf = self.base / "install.conf"
        if "TG_TOKEN_FILE=" in conf.read_text(encoding="utf-8"):
            return
        secrets = self.base / "секреты"
        secrets.mkdir(mode=0o700, exist_ok=True)
        token = secrets / "token"
        token.write_text("0:typical-stand\n", encoding="utf-8")  # не-секрет: токен стенда, сети нет
        token.chmod(0o600)
        with conf.open("a", encoding="utf-8") as tail:
            tail.write(f'SECRETS_DIR="{secrets}"\nTG_TOKEN_FILE="{token}"\nTG_CHAT_ID="1"\n')

    def channel_gaps(self) -> list:
        """Чем канал копии после постановки мёртв: старт диспетчера не читает секрет или дверь
        секретов копии не пускает tg_send.sh (правлен и не закоммичен, как у sample-35). Код — копии."""
        self.give_channel()
        start = run(["/bin/bash", "-c", DISPATCHER_START, "_", str(self.project)], self.env, cwd=self.project)
        gaps = [] if start.returncode == 0 else [
            "старт диспетчера не читает секрет — " + ((start.stdout + start.stderr).strip()[-200:] or f"код {start.returncode}")]
        door = run([sys.executable, "-c", SECRET_DOOR, str(self.project), CHANNEL_CALL, str(self.base / "секреты")],
                   self.env, cwd=self.project)
        if door.returncode != 0 or door.stdout.strip():
            dirty = git_answer(self.project, "status", "--porcelain", "--", "scripts/tg_send.sh") or ""
            gaps.append("дверь секретов отказала tg_send.sh"
                        + (" — он правлен и не закоммичен" if dirty.strip() else "")
                        + ("" if door.returncode == 0 else f" (код {door.returncode}: {door.stderr.strip()[-200:]})"))
        return gaps

    def owner_says(self, ident: str, text: str, when: int) -> None:
        folder = self.base / "журналы" / "inbox" / "обработано"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{ident}.txt").write_text(text, encoding="utf-8")
        os.utime(folder / f"{ident}.txt", (when, when))

    def owner_says_during_update(self, ident: str, text: str, when: int) -> None:
        """Сообщение владельца приходит за часы постановки: между воротами до и после."""
        target = self.base / "журналы" / "inbox" / "обработано" / f"{ident}.txt"
        tool(self.base / "между-воротами",
             f"#!/bin/sh\nmkdir -p {shlex.quote(str(target.parent))} && printf %s {shlex.quote(text)} > "
             f"{shlex.quote(str(target))} && touch -d @{when} {shlex.quote(str(target))}\n")

    def add_toy_product(self, base_image: str) -> None:
        """Продукт-игрушка: свой git, Dockerfile, файл проверок; ключи выката — в конфиг копии."""
        product = self.base / "product"
        (product / "deploy").mkdir(parents=True)
        (product / "Dockerfile").write_text(f'FROM {base_image}\nCMD ["sleep", "300"]\n', encoding="utf-8")
        (product / "deploy" / "server-checks.yaml").write_text(TOY_CHECKS, encoding="utf-8")
        with socket.socket() as probe:  # свободный порт: ядро выдаёт его на bind(0)
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        (product / "docker-compose.yml").write_text(TOY_COMPOSE.format(name=self.name, port=port), encoding="utf-8")
        git(product, "init", "-q")
        git(product, "add", "-A")
        git(product, "commit", "-q", "-m", "игрушка")
        up = f"docker compose -p {self.name} up -d"  # свой compose project: чужие службы не трогаются
        keys = (f'PRODUCT_REPO="{product}"\nSTACK_IMAGES="{self.name}"\n'
                f"STACK_BUILD_CMD='docker build -q -t {self.name}:${{IMAGE_TAG:-latest}} .'\n"
                f"STACK_RELEASE_CMD='{up}'\nSTACK_UP_CMD='{up}'\n"
                f"STACK_HEALTH_CMD='{{ [ \"$DEPLOY_HEALTH_PHASE\" = rollback ] || test ! -e {self.base}/health-down; }} "
                f"&& out=$(docker compose -p {self.name} "
                f"port {self.name} 8080) && [ \"${{out##*:}}\" = {port} ]'\n"
                'DEPLOY_HEALTH_WAIT_SEC="4"\n'
                'STACK_CHECKS_FILE="deploy/server-checks.yaml"\nSTACK_CHECK_MIN_FREE_MB="512"\n'
                f'STACK_CHECK_UID="{os.getuid()}:{os.getgid()}"\n')
        conf = self.base / "harness.conf"
        conf.write_text(conf.read_text(encoding="utf-8") + "\n" + keys, encoding="utf-8")
        self.enable_duty()
        self.env.update({"DEPLOY_CHECK_WORK_ROOT": str(self.base / "копии-проверок"),
                         "DEPLOY_CHECK_LOG_ROOT": str(self.base / "журналы-проверок")})

    def enable_duty(self) -> None:
        """Дежурный очереди слияния включён только в стенде образца; в образце пакета ключ пуст."""
        conf = self.base / "harness.conf"
        conf.write_text(re.sub(r'(?m)^MERGE_QUEUE_DUTY_ENABLED=.*$', 'MERGE_QUEUE_DUTY_ENABLED="1"',
                               conf.read_text(encoding="utf-8")), encoding="utf-8")

    def deploy(self, *keys: str) -> subprocess.CompletedProcess:
        return run(["bash", str(self.project / "scripts" / "deploy.sh"), *keys], self.env, cwd=self.project)

    def clean_docker(self) -> None:
        """Контейнеры наборов, сети и образы игрушки не остаются: всё — по имени этого стенда."""
        remove_stand_docker(self.name, self.env, self.base / "product")

    def self_check(self, checks: list) -> str:
        done = run(["bash", str(self.project / "scripts" / "gates.sh"), "--только", "|".join(checks)],
                   self.env, cwd=self.project, watch=self.base / "журналы")
        return done.stdout + done.stderr


def checks_of(tree: Path, quarantine: Path, depth: str = "полный") -> tuple:
    """(проверки стенда, имена с предметом «данные»): предмет копии и — в полном режиме — главные
    проверки отката из нового выпуска и наш карантин."""
    subject = (yaml.safe_load((tree / "harness" / "config" / "copy-subject-checks.yaml")
                              .read_text(encoding="utf-8")) or {}).get("проверки") or []
    data_checks = {entry["имя"] for entry in subject if entry.get("предмет") == "данные"}
    if depth == "короткий":
        return list(dict.fromkeys(entry["имя"] for entry in subject)), data_checks
    rollback = tree / "harness" / "config" / "update-rollback.yaml"
    main_checks = ((yaml.safe_load(rollback.read_text(encoding="utf-8")) or {}).get("главные") or []
                   if rollback.is_file() else [])
    held = ((yaml.safe_load(quarantine.read_text(encoding="utf-8")) or {}).get("карантин") or []
            if quarantine.is_file() else [])
    names = [entry["имя"] for entry in subject + main_checks] + [entry["гейт"] for entry in held]
    return list(dict.fromkeys(names)), data_checks


def convergence_checks(tree: Path) -> list:
    """Проверки «пакет сходится сам с собой» нового выпуска. Судят всегда новую сборку, поэтому
    список обязан быть: без него выпуск, красный сам с собой, прошёл бы молча."""
    registry = tree / "harness" / "config" / "copy-subject-checks.yaml"
    listed = (yaml.safe_load(registry.read_text(encoding="utf-8")) or {}).get("сходимость")
    if not listed:
        raise ValueError(f"в новой сборке нет списка «сходимость» или он пуст ({registry.name})")
    return [entry["имя"] for entry in listed]


def default_servers() -> Path | None:
    """Страницы копий сети эволюции: EVOLUTION_DIR/серверы этой установки; ключа нет — None."""
    root = config.конфиг(config.путь_harness_conf()).get("EVOLUTION_DIR", "")
    return Path(os.path.expanduser(root)) / "серверы" if root else None


def copy_versions(servers: Path) -> list:
    """(копия, текст версии) из фронтматтера серверы/<копия>.md; страница без поля — не копия."""
    found = []
    for page in sorted(servers.glob("*.md")):
        head = re.match(r"---\n(.*?)\n---\n", page.read_text(encoding="utf-8", errors="replace"), re.S)
        try:
            fields = yaml.safe_load(head.group(1)) if head else {}
        except yaml.YAMLError:
            fields = {VERSION_FIELD: "фронтматтер не читается"}
        version = fields.get(VERSION_FIELD) if isinstance(fields, dict) else None
        if version:
            found.append((page.stem, " ".join(str(version).split())[:FOREIGN_TEXT_CAP]))
    return found


def release_commit(build: Path, text: str) -> str | None:
    """Публичный коммит, который называет текст версии копии: метка выпуска, хэш коммита или
    хэш пакета из заголовка сборки. Нет в истории сборки — None: версия не выдумывается."""
    for ref in [f"refs/tags/v{number}" for number in RELEASE_NUMBER.findall(text)] + HEX.findall(text):
        commit = git_answer(build, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
        if commit:
            return commit
    titles = git_answer(build, "log", "--all", "--format=%H %s") or ""
    for token in HEX.findall(text):
        for line in titles.splitlines():
            commit, _, subject = line.partition(" ")
            built = ЗАГОЛОВОК_РЕЛИЗА.fullmatch(subject)
            if built and (built.group(1).startswith(token) or token.startswith(built.group(1))):
                return commit
    return None


def copy_releases(build: Path, servers: Path | None) -> tuple:
    """→ (узнанные версии копий [(копия, коммит)] от самой старой, строки о неузнанных)."""
    if servers is None or not servers.is_dir():
        return [], [f"типовая копия: страниц копий нет ({servers or 'EVOLUTION_DIR пуст'})"]
    known, lines = [], []
    for copy, text in copy_versions(servers):
        commit = release_commit(build, text)
        if commit is None:
            lines.append(f"типовая копия: версия копии «{copy}» не узнана в истории выпусков: «{text}»")
        else:
            known.append((int(git_answer(build, "log", "-1", "--format=%ct", commit) or 0), copy, commit))
    return [(copy, commit) for _, copy, commit in sorted(known)], lines


def extracted(build: Path, commit: str, into: Path) -> Path:
    into.mkdir(parents=True)
    archive = subprocess.run(["git", "-C", str(build), "archive", commit], capture_output=True, check=True,
                             timeout=STEP_TIMEOUT, stdin=subprocess.DEVNULL)
    subprocess.run(["tar", "-x", "-C", str(into)], input=archive.stdout, capture_output=True, check=True,
                   timeout=STEP_TIMEOUT)
    return into


def installed_stand(previous: Path, build: Path, servers: Path | None, base: Path) -> tuple:
    """Стенд с поставленным старым выпуском → (стенд, старое дерево, откуда словами) | (None, None, None).

    Старое — самая старая версия у копий. Версию, которую стенд с нуля не ставит (раскладчик или
    доустановка того выпуска не идут в стенде), названа, и берётся следующая по старшинству;
    последним — прошлый выпуск. Так стенд один, пока самая старая ставится."""
    releases, lines = copy_releases(build, servers)
    print("\n".join(lines))
    candidates = [(f"версии копии «{copy}» {commit[:7]}", copy, commit) for copy, commit in releases]
    candidates.append(("прошлого выпуска", "", ""))
    for number, (source, copy, commit) in enumerate(candidates):
        tree = extracted(build, commit, base / f"старое-{number}") if commit else previous
        stand = Stand(base / f"стенд-{number}", tree / "harness" / "config" / "harness.conf")
        try:
            stand.release(tree, "прежний выпуск")
        except RuntimeError as trouble:
            print(f"типовая копия: с {source} стенд не ставится — {trouble}")
            continue
        if not commit:
            print(f"типовая копия: старое — прошлый выпуск "
                  f"({'версий копий не узнано' if not releases else 'версии копий стенд не ставит'})")
        elif number == 0:
            print(f"типовая копия: старое — самая старая версия у копий: {copy} {commit[:7]}")
        else:
            print(f"типовая копия: старое — самая старая из ставящихся версий у копий: {copy} {commit[:7]}")
        return stand, tree, source
    return None, None, None


def default_quarantine() -> Path:
    # Проект кладёт конфиги в harness/config, пакет (судья в harness/scripts) — в config.
    for folder in (HERE.parent / "harness" / "config", HERE.parent / "config"):
        if (folder / "gates-quarantine.yaml").is_file():
            return folder / "gates-quarantine.yaml"
    return HERE.parent / "harness" / "config" / "gates-quarantine.yaml"


def new_updater(tree: Path):
    """update.py нового выпуска: его разбор красных — тот же, что у самопроверки, и его
    команда перехода — та, что агент харнеса шлёт копии со старым обновлятором."""
    spec = importlib.util.spec_from_file_location("typical_copy_update", tree / "harness" / "scripts" / "update.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def docker_has(image: str) -> bool:
    if not shutil.which("docker"):
        return False
    return subprocess.run(["docker", "image", "inspect", image], capture_output=True, timeout=60,
                          stdin=subprocess.DEVNULL).returncode == 0


def full_deploys(stand: Stand) -> list:
    """Выкат целиком дважды: живой, затем с мёртвым health — откат на образ первого. Строки журнала выката стенда."""
    first = stand.deploy()
    said = first.stdout + first.stderr
    if first.returncode != 0 or "health 200 — выкат жив" not in said:
        return [f"типовая копия: новая красная «{TOY_RED}»: выкат код {first.returncode}: " + said.strip()[-300:]]
    (stand.base / "product" / "второй-выкат.txt").write_text("второй выкат\n", encoding="utf-8")
    git(stand.base / "product", "add", "-A")
    git(stand.base / "product", "commit", "-q", "-m", "второй выкат")
    (stand.base / "health-down").touch()
    second = stand.deploy()
    said = second.stdout + second.stderr
    if second.returncode == 0 or "откат жив" not in said or "ВЫКАТ ПРОВАЛЕН" not in said:
        return [f"типовая копия: новая красная «{TOY_RED}»: второй выкат без отката, код {second.returncode}: "
                + said.strip()[-300:]]
    journal = (stand.base / "журналы" / "deploy.log").read_text(encoding="utf-8").splitlines()
    return [f"{TOY_LINE}журнал выката: {line.strip()}" for line in journal
            if re.search(r"сборка|health|откат|тег", line)]


STAND_LABEL = "harness.stand=typical-toy"
STAND_NAME = re.compile(rf"^{TOY_NAME}-(\d+)-[a-z0-9_]+")


def remove_stand_docker(name: str, env: dict, product: Path) -> None:
    """Снять с docker всё, что принадлежит стенду name: контейнеры, сети, службы compose, образы. Только по имени."""
    for listing, remove in ((["ps", "-aq"], ["rm", "-f"]), (["network", "ls", "-q"], ["network", "rm"])):
        found = run(["docker", *listing, "--filter", f"name={name}"], env)
        ids = found.stdout.split() if found.returncode == 0 else []
        if ids:
            run(["docker", *remove, *ids], env)
    if product.is_dir():
        run(["docker", "compose", "-p", name, "down"], env, cwd=product)
    images = run(["docker", "images", "-q", name], env)
    if images.returncode == 0 and images.stdout.split():
        run(["docker", "rmi", "-f", *dict.fromkeys(images.stdout.split())], env)


def pid_dead(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def reap_dead_stands(env: dict) -> None:
    """Остатки чужих стендов, чей процесс умер (оборвали SIGKILL): по метке и по имени typical-toy-<pid>-*."""
    ps = run(["docker", "ps", "-a", "--filter", f"label={STAND_LABEL}",
              "--format", '{{.Label "com.docker.compose.project"}}'], env)
    images = run(["docker", "images", "--filter", f"reference={TOY_NAME}-*", "--format", "{{.Repository}}"], env)
    seen = (ps.stdout.split() if ps.returncode == 0 else []) + (images.stdout.split() if images.returncode == 0 else [])
    names = {m.group(0) for m in map(STAND_NAME.match, seen) if m and pid_dead(int(m.group(1)))}
    for name in sorted(names):
        remove_stand_docker(name, env, Path("/nonexistent"))


def toy_product_lines(new: Path, sample_conf: Path, base_image: str) -> list:
    """Вторая типовая копия: выкат продукта-игрушки на новом выпуске. Строки итога; провал — «новая красная»."""
    work = Path(tempfile.mkdtemp(prefix="proba-typical-copy-toy-"))
    stand = None
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # без этого finally (уборка docker) не идёт
    try:
        # Хвост mkdtemp бывает с «_» подряд или в конце — такое имя образа docker отвергает.
        stand = Stand(work, sample_conf, name=f"{TOY_NAME}-{os.getpid()}-{os.urandom(4).hex()}")
        if shutil.which("docker"):
            reap_dead_stands(stand.env)
        stand.enable_duty()
        stand.release(new, "новый выпуск")
        stand.add_toy_product(base_image)
        plan = stand.deploy("--план")
        said = plan.stdout + plan.stderr
        if plan.returncode != 0 or "сборка: docker build" not in said or "тесты (этап T)" not in said:
            return [f"типовая копия: новая красная «{TOY_RED}»: --план код {plan.returncode}: "
                    + said.strip()[-300:]]
        lines = [f"{TOY_LINE}--план код 0, цепочка названа"]
        if not docker_has(base_image):
            return lines + [f"{TOY_LINE}--проверка пропущено: нет docker/образа {base_image}"]
        check = stand.deploy("--проверка")
        said = check.stdout + check.stderr
        if check.returncode != 0 or "success" not in said:
            return lines + [f"типовая копия: новая красная «{TOY_RED}»: --проверка код {check.returncode}: "
                            + said.strip()[-300:]]
        return lines + [f"{TOY_LINE}--проверка: тесты success"] + full_deploys(stand)
    except (RuntimeError, OSError, subprocess.SubprocessError) as trouble:
        return [f"типовая копия: новая красная «{TOY_RED}»: стенд игрушки не собрался — {trouble}"]
    finally:
        if stand is not None and shutil.which("docker"):
            stand.clean_docker()
        shutil.rmtree(work, ignore_errors=True)


NOT_CACHED = 3  # код --из-кэша, когда зелёного вердикта пары нет: 0, 1 и 2 — коды суда


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--старое", type=Path)
    ap.add_argument("--новое", required=True, type=Path)
    ap.add_argument("--повтор-красных", action="store_true",
                    help="только красные прошлого отказа (последний вердикт кэша) на новом выпуске, с нуля")
    ap.add_argument("--карантин", type=Path, default=default_quarantine())
    ap.add_argument("--основа", choices=("есть", "нет"), default="нет",
                    help="есть — перед постановкой подложить ночную основу того же sha; нет — журналы без итога полного режима")
    ap.add_argument("--копии", type=Path, default=None,
                    help="каталог страниц серверы/<копия>.md; умолчание — EVOLUTION_DIR/серверы")
    ap.add_argument("--классы", action="store_true",
                    help="план классов красных последнего вердикта кэша на сборке --новое, JSON")
    ap.add_argument("--ключ", action="store_true", help="напечатать ключ вердикта пары и выйти")
    ap.add_argument("--игрушка", choices=("вместе", "нет", "только"), default="вместе",
                    help="половина суда на своей машине: нет — без продукта-игрушки, только — лишь он; кэш не читается и не пишется")
    ap.add_argument("--из-кэша", action="store_true", help=f"зелёный вердикт пары из кэша; нет его — код {NOT_CACHED}")
    ap.add_argument("--запомнить", type=int, choices=(0, 1, 2), help="вердикт двух половин в кэш: код — довод, вывод — stdin")
    args = ap.parse_args()
    if args.классы:
        print(json.dumps(red_classes(last_said(Path(config.log_dir()) / VERDICTS_DIR), args.новое.resolve()),
                         ensure_ascii=False, indent=1))
        return 0
    if args.повтор_красных:
        return recheck_reds(args.новое.resolve(), last_reds(Path(config.log_dir()) / VERDICTS_DIR))
    if args.старое is None:
        ap.error("нужно --старое")
    previous, new = args.старое.resolve(), args.новое.resolve()
    servers = args.копии if args.копии is not None else default_servers()
    depth = depth_of(conf_keys())
    key = verdict_key(previous, new, args.карантин, servers, f"{args.основа} {depth}")
    if args.ключ:
        print(key)
        return 0
    if args.игрушка != "вместе":
        with tempfile.TemporaryDirectory(prefix="proba-typical-copy-", ignore_cleanup_errors=True) as base:
            return judge_timed(previous, new, args.карантин, servers, Path(base), args.основа, depth, args.игрушка)
    store = Path(config.log_dir()) / VERDICTS_DIR / f"{key}.json"
    if args.запомнить is not None:
        remember_verdict(store, key, args.запомнить, sys.stdin.read())
        return 0
    saved = json.loads(store.read_text(encoding="utf-8")) if store.is_file() else {}
    # Красный из кэша не берётся: случайная красная держала поезд до смены ключа (17.12 18:08, 18:44).
    # Пишется он по-прежнему — из него повтор с красных и план классов.
    if saved and saved["код"] != 1:
        print(f"типовая копия: из кэша, вердикт от {saved['время']} (ключ {key}) — стенд не строился")
        print(saved["вывод"], end="")
        return saved["код"]
    if args.из_кэша:
        return NOT_CACHED
    print(f"типовая копия: ключ кэша {key}")
    said = io.StringIO()
    base = Path(tempfile.mkdtemp(prefix="proba-typical-copy-"))
    try:
        with contextlib.redirect_stdout(Tee(sys.stdout, said)):
            code = judge_timed(previous, new, args.карантин, servers, base, args.основа, depth)
            if code == 1:
                print("\n".join(class_lines(red_classes(said.getvalue(), new))))
    finally:
        shutil.rmtree(base, ignore_errors=True)
    remember_verdict(store, key, code, said.getvalue())
    return code


def remember_verdict(store: Path, key: str, code: int, said: str) -> None:
    """Вердикт в кэш, если он о входе, а не о случае машины."""
    if not reproducible(code, said):
        return
    store.parent.mkdir(parents=True, exist_ok=True)
    # Секунды шагов — свойство этого прогона, а не входа: из кэша они не повторяются тревогой.
    kept = "".join(line for line in said.splitlines(keepends=True)
                   if not line.startswith((STEP_LINE, OVERRUN_LINE, PULSE_LINE)))
    store.write_text(json.dumps({"код": code, "вывод": kept, "ключ": key,
                                 "время": datetime.datetime.now().astimezone().isoformat(timespec="seconds")},
                                ensure_ascii=False), encoding="utf-8")


NEW_RED = re.compile(r"^типовая копия: новая красная «([^»]+)»", re.M)


def last_said(verdicts: Path) -> str:
    """Вывод последнего вердикта кэша; кэша нет — пусто."""
    saved = sorted(verdicts.glob("*.json"), key=lambda path: path.stat().st_mtime)
    return json.loads(saved[-1].read_text(encoding="utf-8"))["вывод"] if saved else ""


def last_reds(verdicts: Path) -> list:
    """Красные проверки прошлого отказа — строки «новая красная» последнего вердикта кэша (у зелёного
    их нет). «Свой код копии» и игрушка — не проверки ворот: их судит только полный стенд."""
    said = last_said(verdicts)
    return [name for name in dict.fromkeys(NEW_RED.findall(said))
            if name not in ("свой код копии", TOY_RED)]


RED_REASON = re.compile(r"^типовая копия: новая красная «([^»]+)»:?(.*)$", re.M)
PATH_WORD = re.compile(r"[\w./-]+\.\w+")


def build_files(new: Path) -> list:
    """Пути файлов сборки от её корня — словарь, которым узнаются файлы красной."""
    return sorted(str(path.relative_to(new)) for path in new.rglob("*")
                  if path.is_file() and ".git" not in path.relative_to(new).parts)


def known_paths(word: str, files: list) -> set:
    """Файлы сборки, которые называет слово: точно, хвостом пути стенда (…/копия/harness/x) или
    путём проекта (scripts/x — это harness/scripts/x сборки). Голое имя без «/» не узнаётся."""
    word = word.split(":")[0]
    return {f for f in files if f == word or f.endswith("/" + word) and "/" in word or word.endswith("/" + f)}


def red_classes(said: str, new: Path) -> list:
    """Красные отказа — классы для параллельной починки (ночь 14.11: релиз 0.11.1 чинился по одной
    причине за раз при стенде ~2 ч). Файлы красной — файл её проверки в gates.sh сборки, его самотест
    и пути из причины; общий файл сливает классы: параллельные правки одного файла столкнулись бы.
    Красные без узнанных файлов — один класс последним: развести их вслепую нельзя."""
    reasons = {}
    for name, reason in RED_REASON.findall(said):
        reasons.setdefault(name, []).append(reason)
    if not reasons:
        return []
    files = build_files(new)
    gates = next((path for path in (new / "harness" / "scripts" / "gates.sh", new / "scripts" / "gates.sh")
                  if path.is_file()), None)
    picker = select_checks()
    commands = {} if gates is None else {check.name: picker.check_file(check.words)
                                         for check in picker.parse_checks(gates.read_text(encoding="utf-8"))}
    classes, blind = [], []
    for name, said_lines in reasons.items():
        own = commands.get(name)
        words = ([own, *picker.selftest_names(own)] if own else []) + PATH_WORD.findall(" ".join(said_lines))
        touched = set().union(*(known_paths(word, files) for word in words))
        if not touched:
            blind.append(name)
            continue
        joined = [c for c in classes if c[1] & touched]
        classes = [c for c in classes if not c[1] & touched]
        classes.append(([n for c in joined for n in c[0]] + [name], touched.union(*(c[1] for c in joined))))
    plan = [{"красные": names, "файлы": sorted(paths)} for names, paths in classes]
    return plan + ([{"красные": blind, "файлы": []}] if blind else [])


def class_lines(classes: list) -> list:
    """План починки строками вердикта: число классов и строка на класс."""
    if not classes:
        return []
    lines = [f"типовая копия: план починки — классов {len(classes)}: каждый чинит свой исполнитель "
             f"параллельно (файлы без пересечений); повтор стенда — после всех (`--повтор-красных`)"]
    for n, item in enumerate(classes, 1):
        reds = ", ".join(f"«{name}»" for name in item["красные"])
        lines.append(f"типовая копия: класс {n}: {reds} — "
                     + (f"файлы: {', '.join(item['файлы'])}" if item["файлы"] else "файлы не узнаны"))
    return lines


def recheck_reds(new: Path, names: list) -> int:
    """Повтор поезда с красных (слово владельца 03.12 17:08): новый выпуск ставится в стенд копии с
    нуля — свой процесс копии, без нашего карантина, — и гонятся только прошлые красные. Минуты против
    часа стенда с обновлением. Ещё красная — 1; позеленели или судить не вышло — 0: судит полный стенд."""
    if not names:
        print("типовая копия: красных прошлого отказа нет — повторять нечего")
        return 0
    base = Path(tempfile.mkdtemp(prefix="proba-typical-reds-"))
    try:
        stand = Stand(base / "стенд", new / "harness" / "config" / "harness.conf")
        stand.release(new, "новый выпуск")
        stand.own_process()
        reds = new_updater(new).красные_из_вывода(stand.run_selection(names))
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError, KeyError) as trouble:
        print(f"типовая копия: повтор красных не собрался — {trouble}; судит полный стенд")
        return 0
    finally:
        shutil.rmtree(base, ignore_errors=True)
    if reds is None:
        print("типовая копия: итог повтора красных не прочитан — судит полный стенд")
        return 0
    still = [name for name in names if reds.get(name)]
    if still:
        for name in still:
            print(f"типовая копия: ещё красная «{name}»: {' | '.join(reds.причины.get(name, [])) or 'вывода нет'}")
        print(f"типовая копия: ещё красные прошлого отказа на этой сборке: {', '.join(f'«{n}»' for n in still)}")
        return 1
    print(f"типовая копия: красные прошлого отказа позеленели ({len(names)}) — дальше полный стенд")
    return 0


class Tee(io.TextIOBase):
    """Вывод судьи — и наружу по мере хода, и в кэш вердикта."""

    def __init__(self, *streams):
        self.streams = streams

    def write(self, text: str) -> int:
        for stream in self.streams:
            stream.write(text)
        return len(text)

    def flush(self) -> None:
        for stream in self.streams:
            stream.flush()


TRAIN_WRITTEN = frozenset({"VERSION", "CHANGELOG.md", "ЧТО-НОВОГО.md"})


def tree_digest(tree: Path, skip: frozenset = frozenset()) -> str:
    """Хэш содержимого дерева выпуска: пути, бит исполнения, байты (ссылка — её цель); .git и
    __pycache__ не в счёт — стенд их не копирует; skip — файлы корня, которые не судят."""
    digest = hashlib.sha256()
    for path in sorted(tree.rglob("*")):
        rel = path.relative_to(tree)
        if {".git", "__pycache__"} & set(rel.parts) or (path.is_dir() and not path.is_symlink()):
            continue
        if str(rel) in skip:
            continue
        body = os.readlink(path).encode() if path.is_symlink() else path.read_bytes()
        digest.update(f"{rel}\0{os.access(path, os.X_OK)}\0{len(body)}\0".encode())
        digest.update(body)
    return digest.hexdigest()


def verdict_key(previous: Path, new: Path, quarantine: Path, servers: Path | None, base_mode: str) -> str:
    """Ключ вердикта — всё, от чего он зависит: дерево прошлого выпуска, дерево сборки, сам судья,
    карантин хозяина, узнанные версии копий (коммиты — из истории сборки), основа, образ игрушки.
    Тот же ключ — тот же стенд и те же красные: поезд 03.12 строил его 5 раз по полтора часа.
    В новом дереве не считаются файлы, которые пишет только поезд (update.py читает из них только текст сообщения ЧТО-НОВОГО.md, вердикт от них не зависит): иначе
    ключ демона постоянного прогона, у которого их нет, никогда не совпал бы с ключом поезда."""
    parts = [tree_digest(previous), tree_digest(new, TRAIN_WRITTEN),
             hashlib.sha256(Path(__file__).resolve().read_bytes()).hexdigest(),
             quarantine.read_text(encoding="utf-8") if quarantine.is_file() else "",
             json.dumps(copy_releases(new, servers), ensure_ascii=False), base_mode,
             os.environ.get("TYPICAL_COPY_TOY_IMAGE") or TOY_BASE]
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:16]


def reproducible(code: int, said: str) -> bool:
    """Вердикт входа, а не случай машины. 0 и 1 судят выпуск. 2 — стенд не собрался или итог не
    прочитан: обрыв по пределу под нагрузкой — случай, его гонят заново; «выбрано, не прогнано»
    с каждой непрочитанной стороны — свойство входа (проверку выключает ключ стенда)."""
    if code != 2:
        return True
    unread = [line[len(UNREAD_LINE):] for line in said.splitlines() if line.startswith(UNREAD_LINE)]
    return bool(unread) and all(UNRUN_REASON in side for side in unread[0].split("; "))


def unread_reason(text: str | None) -> str:
    """Почему красные_из_вывода не прочла итог: прогона нет, строки итога нет или выбранное не прогнано."""
    if text is None:
        return "прогона ворот нет"
    if not re.search(r"^=== итог:", text, re.M):
        return "итога нет — " + text.strip()[-300:]
    return " | ".join(line.strip() for line in text.splitlines() if "выбрано, не прогнано:" in line)


def unread_message(before, after, before_text: str | None, after_text: str | None) -> str:
    """Отказ «итог не прочитан»: каждая непрочитанная сторона (до/после) и её причина."""
    sides = (("до", before, before_text), ("после", after, after_text))
    return UNREAD_LINE + "; ".join(
        f"{side}: {unread_reason(text)}" for side, reds, text in sides if reds is None)


def update_verdict(done: subprocess.CompletedProcess) -> tuple:
    """Итог update.py --поставить → (поставлено ли, причина отказа, строки «[обновление]»)."""
    said = done.stdout + done.stderr
    lines = [line for line in said.splitlines() if line.startswith(UPDATE_LINE)]
    installed = done.returncode == 0 and f"{UPDATE_LINE} поставлено:" in said
    reason = next((line.split("не поставлено: ", 1)[1] for line in lines if "не поставлено: " in line),
                  f"код {done.returncode}: " + said.strip()[-300:])
    return installed, reason, lines[-RELAYED_LINES:]


LAYOUT_RED = "самотест раскладчика"  # имя проверки ворот: по нему повтор красных гонит её на новой сборке
LAYOUT_GREEN = "SELFTEST: зелёный"  # это же слово ждёт USTANOVIT.sh, шаг 7-а
LAYOUT_BAD = ("ПЛОХО", "SELFTEST:")


LAYOUT_GREENS = "layout-selftest-green.map"  # отпечаток входов → выпуск и время зелёной самопроверки
LAYOUT_CALL = re.compile(r"\$\{?(?:HERE|PROJECT_DIR|T/proj)\}?\"?/((?:harness/)?[\w./-]+\.\w+)")
MODULE_IMPORT = re.compile(r"^\s*(?:from|import) (\w+)", re.M)
DATA_NAME = re.compile(r"[\"']([\w-]+\.(?:yaml|json))[\"']")


def layout_inputs(root: Path) -> list:
    """Файлы пакета (от harness/), от которых зависит самопроверка: раскладчик, файлы, что он и его
    shell-модули называют путём, модули Python, что те импортируют, и таблицы модулей раскладки.
    Реестры, которые читает update.py, не входы: они меняются каждым выпуском, а укладку не решают."""
    queue, found = ["razlozhit-harnes.sh"], set()
    while queue:
        rel = queue.pop()
        if rel in found or not (root / rel).is_file():
            continue
        found.add(rel)
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
        if rel.endswith(".sh"):
            queue += [name.removeprefix("harness/") for name in LAYOUT_CALL.findall(text)]
        if rel.endswith(".py"):
            queue += [f"{folder}/{name}.py" for name in MODULE_IMPORT.findall(text)
                      for folder in ("scripts/lib", Path(rel).parent.as_posix())]
        if Path(rel).name.startswith("layout"):
            queue += [f"config/{name}" for name in DATA_NAME.findall(text)]
    return sorted(found)


def layout_digest(new: Path) -> str:
    """Отпечаток входов и состава каталогов: файлы раскладчик берёт масками, а новый каталог — нет."""
    root = new / "harness"
    total = hashlib.sha256()
    for rel in layout_inputs(root):
        total.update(f"{rel}\0{hashlib.sha256((root / rel).read_bytes()).hexdigest()}\n".encode())
    folders = sorted(path.relative_to(root).as_posix() for path in root.rglob("*")
                     if path.is_dir() and not path.is_symlink() and path.name != "__pycache__")
    total.update("\n".join(folders).encode())
    return total.hexdigest()


def layout_greens() -> tuple:
    """(файл зелёных, его содержимое); не прочитан — пусто: без сведений самопроверка гонится.
    Расширение не .json: *.json этого каталога — вердикты стенда, их берут повтор красных и классы."""
    path = Path(config.log_dir()) / VERDICTS_DIR / LAYOUT_GREENS
    try:
        known = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        known = {}
    return path, known if isinstance(known, dict) else {}


def remember_layout_green(digest: str, new: Path) -> None:
    path, known = layout_greens()
    version = new / "VERSION"
    known[digest] = {"выпуск": version.read_text(encoding="utf-8").strip() if version.is_file() else "без номера",
                     "время": datetime.datetime.now().astimezone().isoformat(timespec="seconds")}
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}")
    temp.write_text(json.dumps(known, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, path)


def layout_selftest(new: Path, base: Path) -> str:
    """Самопроверка раскладчика сборки, как её зовёт установщик, → причина красной; пусто — зелёная.
    Судится копия: самопроверка не смеет оставить следов в сборке, которую опубликуют."""
    tree, home = base / "сборка-раскладчика", base / "дом-раскладчика"
    shutil.copytree(new, tree, symlinks=True)
    home.mkdir()
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(home), "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
           "PYTHONDONTWRITEBYTECODE": "1"}
    done = run(["bash", str(tree / "harness" / "razlozhit-harnes.sh"), "--selftest"], env)
    said = (done.stdout + done.stderr).splitlines()
    if done.returncode == 0 and any(LAYOUT_GREEN in line for line in said):
        return ""
    bad = [line.strip() for line in said if line.strip().startswith(LAYOUT_BAD)]
    return f"код {done.returncode}, строк «ПЛОХО» {sum('ПЛОХО' in line for line in bad)}: " \
           + " | ".join((bad or said)[:5])


def judge(previous: Path, new: Path, quarantine: Path, servers: Path | None, base: Path,
          base_mode: str = "нет", depth: str = "полный", toy: str = "вместе") -> int:
    """Стенд обновления и рядом — самопроверка раскладчика: красная любого — отказ."""
    if toy == "только":
        return judge_toy(previous, new, servers, base)
    digest = layout_digest(new)
    green = layout_greens()[1].get(digest)
    if green:
        print(f"типовая копия: самопроверка раскладчика: входы прежние, зелёная выпуска {green['выпуск']} "
              f"от {green['время']} — не гонится")
        return judge_update(previous, new, quarantine, servers, base, base_mode, depth, toy)
    with concurrent.futures.ThreadPoolExecutor(1) as beside:
        layout = beside.submit(layout_selftest, new, base)
        code = judge_update(previous, new, quarantine, servers, base, base_mode, depth, toy)
        try:
            with step("самопроверка раскладчика (остаток после стенда)"):
                reason = layout.result()
        except (OSError, subprocess.SubprocessError, shutil.Error) as trouble:
            print(f"типовая копия: самопроверка раскладчика не дошла до итога — {trouble}")
            return code or 2
    if reason:
        print(f"типовая копия: новая красная «{LAYOUT_RED}»: {reason}")
        return 1
    remember_layout_green(digest, new)
    print("типовая копия: самопроверка раскладчика сборки зелёная")
    return code


def toy_lines(new: Path, old: Path) -> list:
    return toy_product_lines(new, old / "harness" / "config" / "harness.conf",
                             os.environ.get("TYPICAL_COPY_TOY_IMAGE") or TOY_BASE)


def judge_toy(previous: Path, new: Path, servers: Path | None, base: Path) -> int:
    """Только игрушка: старое дерево выбирает та же установка, что у стенда обновления, — образец конфига тот же."""
    try:
        with step("игрушка: выбор прошлого выпуска"):
            old = installed_stand(previous, new, servers, base)[1]
    except (RuntimeError, OSError, subprocess.SubprocessError) as trouble:
        print(f"типовая копия: стенд не собрался — {trouble}")
        return 2
    if old is None:
        print("типовая копия: стенд не собрался — ни один старый выпуск не ставится")
        return 2
    with step("продукт-игрушка"):
        lines = toy_lines(new, old)
    print("\n".join(lines))
    return int(any("новая красная" in line for line in lines))


def judge_update(previous: Path, new: Path, quarantine: Path, servers: Path | None, base: Path,
                 base_mode: str, depth: str, toy_mode: str = "вместе") -> int:
    try:
        checks, data_checks = checks_of(new, quarantine, depth)
        converge = convergence_checks(new)
        print(f"типовая копия: режим 6г: {depth}; проверок {len(checks)}: {' | '.join(checks)}")
        print(f"типовая копия: проверок сходимости {len(converge)}: {' | '.join(converge)}")
        with step("установка прошлого выпуска"):
            stand, old, source = installed_stand(previous, new, servers, base)
        if stand is None:
            print("типовая копия: стенд не собрался — ни один старый выпуск не ставится")
            return 2
        updater = new_updater(new)
        if depth == "короткий":
            stand.narrow()
        if base_mode == "нет":
            (stand.base / TAIL_UNJUDGED).touch()
        stand.own_process()
        if base_mode == "есть":
            with step("основа"):
                stand.base_reds = updater.красные_из_вывода(stand.make_base(checks))
        stand.owner_says_during_update(*OWNER_LATE)
        stand.publish(new, "новый выпуск")
        bridge = None if stand.relaunches() else getattr(updater, "КОМАНДА_ПЕРЕХОДА", None)
        if bridge is not None:
            print(BRIDGE_LINE)
        with step("постановка"):
            done = stand.update(checks, bridge)
        installed, reason, update_lines = update_verdict(done)
        if installed:  # выборка с карантином хозяина — вне стены: замок судит карантин, а не набор S обновлятора
            with step("ворота стенда после"):
                stand.own_after = stand.run_selection(list(dict.fromkeys([*checks, *converge])))
        before, after = stand.before_after(updater.красные_из_вывода)
        gaps = stand.own_code_gaps()
        with step("канал копии"):
            channel = stand.channel_gaps() if installed else []
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError, KeyError) as trouble:
        print(f"типовая копия: стенд не собрался — {trouble}")
        return 2
    print("\n".join(update_lines))
    to_message = stand.wall_to_message()
    print("\n".join(timing_lines(stand.wall if to_message is None else to_message, stand.gate_calls(), base_mode,
                                 None if to_message is None else stand.wall)))
    if not installed and reason == "нового нет":
        print("типовая копия: стенд не собрался — update.py не увидел нового выпуска")
        return 2
    if installed and (before is None or after is None):
        print(unread_message(before, after, *stand.read_texts))
        return 2
    if not installed:
        print(f"типовая копия: update.py --поставить не поставил: {reason}")
    fresh = []
    if before is not None and after is not None:
        for name in sorted(name for name in after if name in data_checks):
            print(f"типовая копия: красная в данных копии «{name}» (откат её не снимает — обновление встанет и "
                  f"назовёт): {' | '.join(after.причины.get(name, [])) or 'вывода нет'}")
        fresh = sorted({name for name in after - before if name not in data_checks} | set(after) & set(converge))
        for name in fresh:
            origin = "красна на сборке сама с собой: " if name in converge else ""
            print(f"типовая копия: новая красная «{name}»: {origin}"
                  f"{' | '.join(after.причины.get(name, [])) or 'вывода нет'}")
    for gap in channel:
        print(CHANNEL_LINE + gap)
    if gaps:
        print(f"типовая копия: новая красная «свой код копии»: после постановки нет — {', '.join(gaps)}")
    else:
        print(f"типовая копия: свой код копии цел: коммит проекта {stand.own_commit[:7]}, строка crontab "
              f"typical-backup, {OWN_SCRIPT}, {OWN_TMUX}, {OWN_PRODUCT}")
    if toy_mode == "нет":
        toy = [f"{TOY_LINE}судится отдельным зовом, на машине с docker"]
    else:
        with step("продукт-игрушка"):
            toy = toy_lines(new, old)
    print("\n".join(toy))
    if not installed or fresh or gaps or channel or any("новая красная" in line for line in toy):
        return 1
    print(f"типовая копия: update.py --поставить с {source} встал, новых красных нет (харнеса; проверок "
          f"{len(checks)}, красных до {sum(before.values())}, после {sum(after.values())})")
    return 0


def judge_timed(*args) -> int:
    """judge и под ним секунды шагов: срок — сигнал, вердикт идёт до конца при любом времени."""
    STEPS.clear()
    started = time.monotonic()
    code = judge(*args)
    print("\n".join(step_lines(STEPS, time.monotonic() - started, update_timeout())))
    return code


if __name__ == "__main__":
    sys.exit(main())
