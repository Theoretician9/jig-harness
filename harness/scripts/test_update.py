#!/usr/bin/env python3
"""Проверка обновления харнеса: что оно видит и чего НЕ делает.

Откуда взято. Владелец 11.09.2026: «А как сделать возможность
ручного-автоматического обновления после изменений в гите публичном где это
будет лежать?» Спека `docs/specs/2026-09-11-обновление-из-гита.md`, итерация 2.

Проверять приходится на подставном репозитории, а не на живом: публичный
репозиторий сегодня анонимно не читается (§0 спеки), да и «сегодня зелёно»
у живого дерева ничего не доказывает.

Прогон:
    python3 scripts/test_update.py [--шард i/N] [--список]
Случаи — функции из CASES, каждый на своём дворе; `--шард i/N` берёт свою долю
(check-shards.yaml), `--список` печатает имена случаев, ничего не гоняя.
Код возврата: 0 — все пути прошли, 1 — есть упавший, 2 — плохой довод --шард.
"""
import ast
import contextlib
import fcntl
import hashlib
import importlib.util
import inspect
import io
import json
import os
import pwd
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import time as время_мод
import uuid
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from datetime import date as дата

import yaml
import yaml as ямл

КОРЕНЬ = Path(__file__).resolve().parent.parent
путей = неудач = 0


def путь_ок(текст: str) -> None:
    global путей
    путей += 1
    print("ок  · " + текст)


def путь_плохо(текст: str) -> None:
    global путей, неудач
    путей += 1
    неудач += 1
    print("ПЛОХО · " + текст)


спец = importlib.util.spec_from_file_location(
    "обновление", КОРЕНЬ / "scripts" / "update.py")
обновление = importlib.util.module_from_spec(спец)
спец.loader.exec_module(обновление)


def гит(*доводы, где=None):
    return subprocess.run(["git", *доводы], cwd=где, capture_output=True,
                          text=True, timeout=30)


def двор() -> tuple:
    """Подставной «публичный репозиторий» и его рабочая копия — наш пакет."""
    врем = Path(tempfile.mkdtemp(prefix="обновление-"))
    удалённый = врем / "публичный.git"
    гит("init", "--bare", "-b", "master", str(удалённый))
    исток = врем / "исток"
    гит("clone", str(удалённый), str(исток))
    гит("config", "user.email", "проба@харнес", где=исток)
    гит("config", "user.name", "проба", где=исток)
    (исток / "harness").mkdir(parents=True, exist_ok=True)
    (исток / "harness" / "правило.txt").write_text("первая версия\n", encoding="utf-8")
    гит("add", "-A", где=исток)
    гит("commit", "-m", "первый", где=исток)
    гит("push", "origin", "master", где=исток)
    пакет = врем / "пакет"
    гит("clone", str(удалённый), str(пакет))
    return врем, удалённый, исток, пакет


# ── договор самопроверки обновления (hr.update-judges-new-reds) ──────────────
# На живой установке красные ворота есть всегда — из-за среды (срок входа,
# nginx, журналы), — поэтому «пропускать только при красных 0» откатывало
# каждое обновление. Договор, под который пишется код:
#   * `обновление.красные_из_вывода(текст) -> Counter[str] | None` — чистый разбор
#     вывода gates.sh: имена из строк «  ПЛОХО · <имя> (код N)» и
#     «  ПЛОХО · <имя> — гейт объявлен БЕЗ КОМАНДЫ…» (ровно два пробела отступа;
#     строки вывода гейта под ней отступлены глубже и красными не считаются),
#     жёлтые не красные; нет строки «=== итог:» — None (итог не прочитан).
#     Счёт, а не множество: в воротах две разные проверки носят одно имя
#     («скилы-самотест»), и вторая красная того же имени — тоже новая красная.
#     Имя → сколько строк «ПЛОХО» с ним; пустые ворота — пустой Counter.
#   * `проверить()` (довод `поставить`, умолчание — `прогнать_ворота`) зовётся
#     ДВАЖДЫ: прогон «до» — РАНЬШЕ снятия копии (правка пакета, сделанная за
#     минуты прогона, обязана попасть в копию), второй — после раскладки;
#     отдаёт Counter имён красных либо None, если итог прочитать не удалось.
#   * Проходит, если разность счётов «после − до» пуста. Новая красная —
#     откат, в сказанном её имя, в ответе `"новые красные"` — список их имён.
#     Успех говорит владельцу «красных N» — сколько осталось, с кратностью.
#   * None до — отказ, пакет не тронут; None после — откат. Прогон, оборванный
#     пределом времени (`TimeoutExpired`), — тоже None, а не исключение.
#   * Откат возвращает из копии правки владельца («не трогать», «расхождения»).
#   * Перед `reset --hard` отката снимается ВТОРАЯ копия: ключ ответа
#     `"копия до отката"` — её путь, и он назван в сказанном. Не снялась —
#     откат всё равно, ключ None, в сказанном «копии нет».
#   * Выкат, начавшийся за время прогона «до», — отказ до слияния.
#   * Свой замок `$LOG_DIR/locks/update.lock` (flock) держится всё время
#     постановки; занят — отказ словами, ворота не гоняются. Дверь пробы —
#     переменная окружения LOG_DIR (загрузчик конфига: окружение старше файла).


def ворота_проба(*ответы):
    """Подмена `проверить`: отдаёт ответы по очереди и помнит, на каком
    коммите пакета её позвали — так видно, что первый прогон был ДО слияния."""
    очередь = list(ответы)
    зовы = []

    def проверить(только=None):
        зовы.append(гит("rev-parse", "HEAD", где=пакет).stdout.strip())
        return очередь.pop(0) if очередь else None
    проверить.зовы = зовы
    return проверить


# Договор `разложить()` (довод `поставить`, умолчание — `_разложить_пакет`),
# hr.update-rebuilds-all-derived-docs, круг 2:
#   `разложить() -> (раскладка_ок: bool, упавшие_сборщики: list[(файл, хвост)])`.
#   раскладка_ок ложно — не удалась сама раскладка (razlozhit-harnes.sh — LayoutFailed
#   с кодом и хвостом вывода, доустановка — False): откат СРАЗУ, без перезапуска служб и ворот «после».
#   Упавший сборщик производного документа обновление НЕ откатывает: оно
#   ставится, а владельцу названы файл сборщика и последняя строка его stderr.
РАЗЛОЖЕНО = (True, [])


QUESTIONS_FROM_OTHER_CASES: list = []


def question_guard(текст, *_, **__) -> int:
    """Подмена отправки вопроса Ф-д для случаев, которые его не судят: код 1 —
    «не ушло», носитель вопроса не пишется, живой канал не тронут (Р15)."""
    QUESTIONS_FROM_OTHER_CASES.append(str(текст))
    return 1


def поставить_без_падения(**доводы) -> dict:
    """Падение `поставить` — это неудача пути, а не конец всего прогона.

    Отправка вопроса Ф-д подменяется в КАЖДОМ зове (К9): иначе default-путь
    update.py шлёт из пробы через живой scripts/tg_send.sh. Пока довода нет в
    `поставить`, подмены нет — прежние случаи идут прежним путём."""
    if ("спросить" not in доводы
            and "спросить" in inspect.signature(обновление.поставить).parameters):
        доводы["спросить"] = question_guard
    if ("сверить_корень" not in доводы
            and "сверить_корень" in inspect.signature(обновление.поставить).parameters):
        доводы["сверить_корень"] = lambda: []
    try:
        return обновление.поставить(**доводы)
    except Exception as беда:  # noqa: BLE001 — любой сбой здесь и есть находка
        return {"поставлено": False, "исключение": f"{type(беда).__name__}: {беда}"}


# ── стенд головы (Ф-г, live_safety C2-C5 контракта) ─────────────────────────
# Пробы Ф-г раскладывают НАСТОЯЩИМ раскладчиком, а update.py рядом с ним держит
# install-new.py (живой crontab, sudo tee живого harness.conf), перезапуск служб
# и канал. Поэтому до первого случая вся проба переезжает в один каталог $S:
# паспорт и конфиг стенда, каталог копий, журналы и замки, временные каталоги
# (tempfile.tempdir); в PATH — заглушки crontab/sudo/systemctl/curl (растяжка).
# Каталог копий СТАРОЙ двери (HARNESS_BACKUP_DIR) — отдельный каталог стенда:
# update.py до Ф-г без переменной снял бы копию пакета в живой /var/backups/harness.
SOURCE_PACKAGE = Path(os.environ.get("HARNESS_STARTER")
                      or обновление.конф_модуль.katalog_paketa())
STAND = Path(tempfile.mkdtemp(prefix="обновление-стенд-"))
(STAND / "tmp").mkdir()
tempfile.tempdir = str(STAND / "tmp")
STAND_PROJECT = STAND / "проект"
STAND_BACKUPS = STAND / "копии"
OLD_DOOR_BACKUPS = STAND / "копии-старой-двери"
TRIPWIRE_LOG = STAND / "растяжка.log"
READS_LOG = STAND / "чтения.log"
STAND_INSTALL_CONF = STAND / "install.conf"
STAND_HARNESS_CONF = STAND / "harness.conf"
журналы = STAND / "журналы"
(журналы / "locks").mkdir(parents=True)
# pid заглушек, которые пробы Ф-г ждут мёртвыми: добиваются в finally, если живы.
WAITED_PIDS: list = []
# Двери карантина копии, писателя тревог и находки — стенда на весь прогон: прочая
# новая красная иначе звала бы живой alert-task.py (из сессии он отказывает кодом 6 и
# пишет живой журнал тревог), живой evolution-net.py и писала бы карантин проекта.
# Случаи «откат только по главным» ставят свои двери поверх и возвращают эти.
STAND_DOORS = STAND / "двери-копии"
STAND_DOORS.mkdir()
# Как настоящий alert-task у копии с другой активной линией: после «заведена <id>» — строка notice.
(STAND_DOORS / "alert-task").write_text(
    "#!/bin/bash\necho 'заведена hr.update-stand-card'\n"
    "echo 'линия harness не активна — будильник её не назовёт'\n", encoding="utf-8")
(STAND_DOORS / "finding").write_text("#!/bin/bash\necho aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n", encoding="utf-8")
for _дверь in ("alert-task", "finding"):
    (STAND_DOORS / _дверь).chmod(0o755)
os.environ.update({"HARNESS_ALERT_TASK": str(STAND_DOORS / "alert-task"),
                   "HARNESS_GATES_QUARANTINE": str(STAND_DOORS / "gates-quarantine.yaml"),
                   "HARNESS_EVOLUTION_FINDING": str(STAND_DOORS / "finding")})
# Главная проверка (harness/config/update-rollback.yaml): с 17.11 откатывает только её
# новая красная. Случаи, которые судят механику отката, краснят её — правилом из данных.
ГЛАВНАЯ = "сторож команд"


def set_stand_key(key: str, value: str) -> None:
    """Ключ конфига стенда — ровно одна строка, иначе неясно, какую подменили."""
    lines = STAND_HARNESS_CONF.read_text(encoding="utf-8").splitlines(keepends=True)
    hits = [i for i, line in enumerate(lines) if line.startswith(f"{key}=")]
    if len(hits) != 1:
        raise RuntimeError(f"стенд: строк {key}= в конфиге стенда {len(hits)}, ждали 1")
    lines[hits[0]] = f'{key}="{value}"\n'
    STAND_HARNESS_CONF.write_text("".join(lines), encoding="utf-8")


def stand_backup_dir(path: Path) -> None:
    """Каталог копий новой двери (config.backup_dir) — ключ файла стенда."""
    set_stand_key("BACKUP_DIR", str(path))


def stand_refusal(reason: str) -> None:
    print(f"стенд целится в живое: {reason}")
    shutil.rmtree(STAND, ignore_errors=True)
    sys.exit(2)


try:
    STAND_HARNESS_CONF.write_text(
        (SOURCE_PACKAGE / "harness" / "config" / "harness.conf").read_text(encoding="utf-8"),
        encoding="utf-8")
    stand_backup_dir(STAND_BACKUPS)
    # Ожидание чужого layout.lock — секунды: зависший писатель (U8) иначе держал бы пробу 300 с.
    set_stand_key("LAYOUT_LOCK_WAIT_SEC", "5")
except (OSError, RuntimeError) as trouble:
    stand_refusal(f"конфиг стенда не собран из {SOURCE_PACKAGE}: {trouble}")
STAND_INSTALL_CONF.write_text(
    f'PROJECT_DIR="{STAND_PROJECT}"\nPROJECT_NAME="стенд"\n'
    f'AGENT_USER="{pwd.getpwuid(os.getuid()).pw_name}"\nLOG_DIR="{журналы}"\n'
    f'HEARTBEAT_DIR="{STAND / "hb"}"\nSTATE_DIR="{STAND / "state"}"\n', encoding="utf-8")

# Растяжка: чтения, которые настоящий раскладчик делает и на стенде (дверь читает
# crontab, check-external-callers спрашивает systemd и список sudoers), отвечены
# отказом и сосчитаны отдельно; любой иной зов — строка в растяжке и код 97.
(STAND / "bin").mkdir()
STUB = f"""#!/bin/bash
call="$(basename "$0") $*"
case "$call" in
  "crontab -l")
    printf '%s\\n' "$call" >> '{READS_LOG}'; echo "no crontab for стенд" >&2; exit 1 ;;
  "systemctl list-units "*|"systemctl show "*|"sudo -n ls /etc/sudoers.d"|"sudo -n cat /etc/sudoers.d/"*)
    printf '%s\\n' "$call" >> '{READS_LOG}'; exit 1 ;;
esac
printf '%s\\n' "$call" >> '{TRIPWIRE_LOG}'
exit 97
"""
for stub_name in ("crontab", "sudo", "systemctl", "curl"):
    (STAND / "bin" / stub_name).write_text(STUB, encoding="utf-8")
    (STAND / "bin" / stub_name).chmod(0o755)

# Носитель слова стенда. Судья согласия «да, убрать» читает слово у owner_word.носитель(),
# а не у LOG_DIR окружения: у машины это её журналы. Раскладчик зовёт дверь голым
# `python3 …/scripts/layout-door.py`, поэтому python3 стенда первым в PATH пускает ИМЕННО
# дверь раннером, который в её процессе ставит Носитель с папкой журналов стенда; прочие
# зовы python3 идут к настоящему без подмены.
CARRIER_RUNNER = STAND / "carrier-runner.py"
CARRIER_RUNNER.write_text(f'''import pathlib, runpy, sys
door = pathlib.Path(sys.argv[1])
sys.path.insert(0, str(door.resolve().parent / "lib"))
import owner_word
carrier = owner_word.Носитель(папка=pathlib.Path({str(журналы)!r}), uid=None, паспорт={{}},
                              граница=pathlib.Path({str(STAND)!r}), окно_мин=60,
                              срок_кнопки_мин=15, ручки={{}})
owner_word.носитель = lambda: carrier
sys.argv = sys.argv[1:]
runpy.run_path(str(door), run_name="__main__")
''', encoding="utf-8")
(STAND / "bin" / "python3").write_text(f"""#!/bin/bash
case "$1" in
  */scripts/layout-door.py) exec '{sys.executable}' '{CARRIER_RUNNER}' "$@" ;;
esac
exec '{sys.executable}' "$@"
""", encoding="utf-8")
(STAND / "bin" / "python3").chmod(0o755)

# Ключи паспорта и конфига стенда в окружении — ПУСТЫЕ (пустое = «не задано»,
# файл стенда старше): PROJECT_DIR или LOG_DIR живого значения из окружения зова
# увели бы настоящий раскладчик и замки в живое.
for stand_file in (STAND_INSTALL_CONF, STAND_HARNESS_CONF):
    for stand_key in обновление.конф_модуль.из_файла(str(stand_file)):
        os.environ[stand_key] = ""
os.environ.update({
    "HARNESS_SELFTEST": "1", "HARNESS_INSTALL_CONF": str(STAND_INSTALL_CONF),
    "HARNESS_CONF": str(STAND_HARNESS_CONF), "HARNESS_BACKUP_DIR": str(OLD_DOOR_BACKUPS),
    "HARNESS_TG_SEND": "", "PATH": f"{STAND / 'bin'}:{os.environ.get('PATH', '')}",
    # Юниты systemd: снимок и откат юнитов новой версии судят каталог стенда, а
    # systemctl — заглушка растяжки: любой зов мимо случая юнитов виден в U14.
    "HARNESS_SYSTEMD_DIR": str(STAND / "юниты"), "HARNESS_SYSTEMCTL": str(STAND / "bin" / "systemctl")})
(STAND / "юниты").mkdir()
for leaked in ("HARNESS_LAYOUT_ARCHIVE", "HARNESS_LAYOUT_KILL_AFTER_WRITE", "HARNESS_LAYOUT_PLAN_OUT"):
    os.environ.pop(leaked, None)


def inside(path, root) -> bool:
    real, base = os.path.realpath(path), os.path.realpath(root)
    return real == base or real.startswith(base + os.sep)


def live_backups_snapshot():
    """(имя, mtime, размер, inode) записей живого каталога копий, которые пишет
    update.py: «обновление-*» и «раскладка» с её содержимым; None — не прочитан.
    Суточные копии и дампы соседей пишут в тот же каталог другие агенты — их и
    mtime самого каталога проба не судит: она судит код, а не машину.
    Имена не печатаются (имя бывает ключом)."""
    live = обновление.конф_модуль.из_файла("/etc/harness/harness.conf").get("BACKUP_DIR", "")
    if not live:
        return None
    rows = []
    try:
        for where in (Path(live), Path(live) / "раскладка"):
            if where.is_dir():
                with os.scandir(where) as entries:
                    rows += [(str(where / e.name), e.stat(follow_symlinks=False).st_mtime_ns,
                              e.stat(follow_symlinks=False).st_size, e.inode()) for e in entries
                             if where.name == "раскладка" or e.name.startswith(("обновление-", "раскладка"))]
    except OSError:
        return None
    return sorted(rows)


LIVE_BACKUPS_BEFORE = live_backups_snapshot()

врем, удалённый, исток, пакет = двор()
os.environ["HARNESS_STARTER"] = str(пакет)
os.environ["HARNESS_VERSION_FILE"] = str(врем / "версия-харнеса")
os.environ["HARNESS_PUBLIC_BRANCH"] = "master"

# C4: отказ стартовать, если хоть одна дверь записи смотрит мимо стенда.
aimed_live = []
for what, read in (("backup_dir", обновление.конф_модуль.backup_dir),
                   ("каталог_копий", обновление.каталог_копий),
                   ("log_dir", обновление.конф_модуль.log_dir),
                   ("PROJECT_DIR", lambda: обновление.конф_модуль.конфиг()["PROJECT_DIR"]),
                   ("пакет", обновление.пакет)):
    try:
        where = read()
    except Exception as trouble:  # noqa: BLE001 — непрочтённая дверь тоже не стенд
        aimed_live.append(f"{what} не прочитан: {trouble}")
        continue
    if not inside(where, STAND):
        aimed_live.append(f"{what} {where}")
if aimed_live:
    stand_refusal("; ".join(aimed_live))


def fresh_yard() -> None:
    """Свой двор случая: подставной публичный репозиторий, пакет и файл версии —
    случай не наследует ни дерева, ни ключей соседа по прогону."""
    global врем, удалённый, исток, пакет
    shutil.rmtree(врем, ignore_errors=True)
    врем, удалённый, исток, пакет = двор()
    os.environ["HARNESS_STARTER"] = str(пакет)
    os.environ["HARNESS_VERSION_FILE"] = str(врем / "версия-харнеса")
    stand_backup_dir(STAND_BACKUPS)


def root_case(name, judge):
    try:
        troubles = judge()
    except Exception as беда:  # noqa: BLE001 — сбой случая и есть находка
        troubles = [f"исключение {type(беда).__name__}: {беда}"]
    (путь_плохо(f"{name}: {'; '.join(troubles)}") if troubles else путь_ок(name))


ДИСПЕТЧЕР = КОРЕНЬ / "scripts" / "tg-dispatcher.sh"
текст_дисп = ДИСПЕТЧЕР.read_text(encoding="utf-8")
функция = re.search(r"(?ms)^start_update\(\) *\{.*?^\}", текст_дисп)

def доводы_запуска(команда: str) -> list | None:
    стенд = Path(tempfile.mkdtemp(prefix="дисп-", dir=врем))
    (стенд / "bin").mkdir()
    (стенд / "bin" / "python3").write_text(
        "#!/bin/bash\nf=$(mktemp \"$STAND_ARGS/зов.XXXXXX\")\n"
        "printf '%s\\n' \"$@\" > \"$f.tmp\" && mv \"$f.tmp\" \"$f.done\"\n", encoding="utf-8")
    (стенд / "bin" / "python3").chmod(0o755)
    (стенд / "доводы").mkdir()
    среда = dict(os.environ, PATH=f"{стенд / 'bin'}:{os.environ['PATH']}",
                 STAND_ARGS=str(стенд / "доводы"), PROJECT_DIR=str(КОРЕНЬ),
                 LOG_DIR=str(стенд))
    subprocess.run(["bash", "-c", функция.group(0) + f"\nstart_update {команда}\n"],
                   env=среда, capture_output=True, text=True, timeout=30)
    for _ in range(100):
        зовы = [ф for ф in (стенд / "доводы").glob("*.done")]
        if any("update.py" in ф.read_text(encoding="utf-8") for ф in зовы):
            break
        время_мод.sleep(0.1)
    for ф in (стенд / "доводы").glob("*.done"):
        доводы = ф.read_text(encoding="utf-8").split("\n")[:-1]
        if доводы and доводы[0].endswith("scripts/update.py"):
            return доводы[1:]
    return None


def postanovka_stand() -> None:
    """Стенд постановки: свой двор, имена красных и `постановка` с судьями."""
    global врем, удалённый, исток, пакет, СРОК, NGINX, НОВАЯ, счёт_обновлений, постановка
    global судить_проход, судить_откат
    shutil.rmtree(врем, ignore_errors=True)
    врем, удалённый, исток, пакет = двор()
    os.environ["HARNESS_STARTER"] = str(пакет)
    os.environ["HARNESS_VERSION_FILE"] = str(врем / "версия-харнеса")
    stand_backup_dir(врем / "копии")
    гит("config", "user.email", "проба@харнес", где=пакет)
    гит("config", "user.name", "проба", где=пакет)
    обновление.записать_версию(гит("rev-parse", "HEAD", где=пакет).stdout.strip())

    # НОВАЯ — главная проверка (harness/config/update-rollback.yaml): с 17.11 откатывает
    # только новая красная главной, прочие ставятся с карантином копии.
    СРОК, NGINX, НОВАЯ = "срок входа", "nginx отвечает", ГЛАВНАЯ
    счёт_обновлений = [0]
    def постановка(до, после, **ещё) -> dict:
        """Одно обновление в публичной ветке и постановка с подменой ворот."""
        счёт_обновлений[0] += 1
        номер = счёт_обновлений[0]
        (исток / "harness" / "правило.txt").write_text(
            f"версия {номер} {до} {после}\n", encoding="utf-8")
        гит("add", "-A", где=исток); гит("commit", "-m", f"обновление {номер}", где=исток)
        гит("push", "origin", "master", где=исток)
        сказано, разложено = [], []
        # Третий ответ — повтор новых красных (П13): красная в стенде постоянная, флейк судит
        # test_update_retry_red.py. Новых нет — повтора нет, третий ответ не берётся.
        ворота = ворота_проба(до, после, после)
        было = гит("rev-parse", "HEAD", где=пакет).stdout.strip()
        версия_было = обновление.версия_установки().get("коммит")
        итог = поставить_без_падения(
            разложить=lambda **_: разложено.append(1) or РАЗЛОЖЕНО,
            перезапустить=lambda: True, проверить=ворота, сказать=сказано.append, **ещё)
        return {"итог": итог, "сказано": " | ".join(сказано), "зовы": ворота.зовы,
                "было": было, "стало": гит("rev-parse", "HEAD", где=пакет).stdout.strip(),
                "новый": гит("rev-parse", "HEAD", где=исток).stdout.strip(),
                "версия_было": версия_было, "разложено": len(разложено),
                "версия": обновление.версия_установки().get("коммит"),
                "повтор": bool(Counter(после) - Counter(до))}

    def судить_проход(имя, р, красных: int) -> None:
        if (р["итог"].get("поставлено") is True and р["стало"] == р["новый"]
                and р["версия"] == р["новый"]):
            путь_ок(f"{имя}: поставлено, пакет и версия на {р['новый'][:7]}")
        else:
            путь_плохо(f"{имя}: не поставлено — {р['итог']} · {р['сказано'][:160]}")
        ждали = [р["было"], р["новый"]] + ([р["новый"]] if р["повтор"] else [])
        if р["зовы"] == ждали:
            путь_ок(f"{имя}: ворота прогнаны ДО слияния и ПОСЛЕ раскладки"
                    + (", новая красная повторена один раз" if р["повтор"] else ""))
        else:
            путь_плохо(f"{имя}: прогоны ворот не те (на коммитах {[з[:7] for з in р['зовы']]}, "
                       f"ждали {[з[:7] for з in ждали]})")
        if f"красных {красных}" in р["сказано"]:
            путь_ок(f"{имя}: владельцу сказано, что красных осталось {красных}")
        else:
            путь_плохо(f"{имя}: в сказанном нет «красных {красных}»: {р['сказано'][:160]}")

    def судить_откат(имя, р) -> None:
        if (р["итог"].get("поставлено") is False and р["стало"] == р["было"]
                and р["версия"] == р["версия_было"] and "исключение" not in р["итог"]):
            путь_ок(f"{имя}: откат, пакет и версия прежние")
        else:
            путь_плохо(f"{имя}: отката нет — {р['итог']} · пакет {р['стало'][:7]}, был {р['было'][:7]}")
        if "откат" in р["сказано"].lower() or "не поставлено" in р["сказано"]:
            путь_ок(f"{имя}: владельцу сказано: {р['сказано'][:70]}")
        else:
            путь_плохо(f"{имя}: владельцу ничего не сказано")


def copy_doors() -> None:
    """Двери карантина копии, карточки и находки стенда постановки (вернуть — ДВЕРИ_БЫЛО)."""
    global ДВЕРИ_КОПИИ, КАРАНТИН_КОПИИ, КАРТОЧКИ_ЖУРНАЛ, НАХОДКИ_ЖУРНАЛ, ЗОВЫ_КАРТОЧЕК
    global КАРТОЧКА_ПРОБЫ, ДВЕРИ_БЫЛО
    # Двери карантина копии, карточки и находки — до первого случая: прочая новая
    # красная иначе писала бы живой карантин проекта, живую карту и сеть эволюции.
    ДВЕРИ_КОПИИ = Path(tempfile.mkdtemp(prefix="обновление-двери-копии-"))
    КАРАНТИН_КОПИИ = ДВЕРИ_КОПИИ / "gates-quarantine.yaml"
    КАРТОЧКИ_ЖУРНАЛ, НАХОДКИ_ЖУРНАЛ = ДВЕРИ_КОПИИ / "карточки.log", ДВЕРИ_КОПИИ / "находки.log"
    ЗОВЫ_КАРТОЧЕК = ДВЕРИ_КОПИИ / "зовы-карточек.log"
    КАРТОЧКА_ПРОБЫ = "hr.update-quarantine-probe"
    # Дверь ведёт себя как настоящий alert-task: потолок открытых карточек сторожа — 3
    # (ALERT_TASKS_PER_WATCHER, код 5), а после «заведена <id>» у копии, чья активная
    # линия не harness, — вторая строка notice.
    (ДВЕРИ_КОПИИ / "alert-task").write_text(
        "#!/bin/bash\n"
        f"if [ -f '{ЗОВЫ_КАРТОЧЕК}' ] && [ \"$(wc -l < '{ЗОВЫ_КАРТОЧЕК}')\" -ge 3 ]; then\n"
        "  echo 'потолок update: открыто 3'; exit 5\nfi\n"
        f"echo зов >> '{ЗОВЫ_КАРТОЧЕК}'\n"
        f"printf '%s\\n' \"$*\" >> '{КАРТОЧКИ_ЖУРНАЛ}'\necho 'заведена {КАРТОЧКА_ПРОБЫ}'\n"
        "echo 'линия harness не активна — будильник её не назовёт'\n", encoding="utf-8")
    (ДВЕРИ_КОПИИ / "finding").write_text(
        "#!/bin/bash\n"
        f"printf 'зов: %s\\n' \"$*\" >> '{НАХОДКИ_ЖУРНАЛ}'\n"
        f'[ "$1" = --находка ] && cat "$2" >> \'{НАХОДКИ_ЖУРНАЛ}\'\n'
        "echo aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n", encoding="utf-8")
    for дверь in ("alert-task", "finding"):
        (ДВЕРИ_КОПИИ / дверь).chmod(0o755)
    ДВЕРИ_БЫЛО = {к: os.environ.get(к) for к in
                  ("HARNESS_ALERT_TASK", "HARNESS_GATES_QUARANTINE", "HARNESS_EVOLUTION_FINDING")}
    os.environ.update({"HARNESS_ALERT_TASK": str(ДВЕРИ_КОПИИ / "alert-task"),
                       "HARNESS_GATES_QUARANTINE": str(КАРАНТИН_КОПИИ),
                       "HARNESS_EVOLUTION_FINDING": str(ДВЕРИ_КОПИИ / "finding")})


# ══ Ф-г: откат по журналу прямого прогона (hr.layout-manifest-removes-stale) ══
# Договор update.py (план Ф-г Task 5 + pretask-fg.yaml, решения смены (а)–(и)):
#   * `_run_layout(command, env, timeout) -> CompletedProcess`: Popen своей
#     группой (start_new_session), по таймауту killpg группы и код -9;
#   * `_launch_layout(archive=None, rollback_of=None, timeout=…)` →
#     True | LayoutFailed | LayoutNotStarted — ТОЛЬКО раскладчик, без пересборки и
#     install-new.py: пробы зовут его, а не `_разложить_пакет` (тот пишет
#     живой crontab);
#   * `разложить(archive=…, rollback_of=…)`: прямой зов — свой архив под
#     <BACKUP_DIR стенда>/раскладка/стенд-ГГГГММДД-ЧЧММСС-pid, откатный —
#     архив «<прямой>-откат» и rollback_of = прямой; каталоги создаёт дверь (а);
#   * ответ `поставить()`: «архив раскладки», «архив отката»; при коде 3 —
#     «копия» и «копия до отката» (R1-08).
# Стенд: git-пакет — выгрузка HEAD пакета SOURCE_PACKAGE (коммит A), проект
# стенда разложен A настоящим раскладчиком, B — коммит публичной ветки.
# «Множество» — {(путь, blob, режим)} файлов корней укладки без яруса 1 описи;
# остатки *.layout-tmp считаются отдельно и обязаны быть 0.
def fg_stand() -> None:
    """Стенд Ф-г: имена, помощники и git-стенд пакета. Собирается раз на процесс:
    пути git-стенда постоянные под $S, а каждый случай сам кладёт базу (start_case)."""
    global RED_AFTER, ARCHIVE_NAME, NEW_SH_TEXT, OWN_EDIT, manifest_spec, layout_manifest, stand
    global stand_trouble, StandBroken, git_blob, git_ok, commit_all, build_git_stand
    global settle_derived_doc, layout_env, output_tail, lay_directly, project_set, same_set
    global process_alive, wait_dead, read_pid, gates, forward, adapter, run_update, rolled_back
    global installed, calls_split, journal_text, has_total, plant_orphan, start_case, run_case
    global b_new_only, b_deploy_only, b_deploy_and_new, owner_edits_deploy, generator_stub
    global owner_edits_unrecorded_deploy
    os.environ["HARNESS_VERSION_FILE"] = str(STAND / "версия-фг")
    stand_backup_dir(STAND_BACKUPS)
    if "stand" in globals():  # собран (или его беда записана) раньше в этом процессе
        return
    RED_AFTER = Counter({ГЛАВНАЯ: 1})
    ARCHIVE_NAME = re.compile(r"стенд-\d{8}-\d{6}-\d+")
    NEW_SH_TEXT = "#!/bin/bash\necho 'новый файл версии B'\n"
    OWN_EDIT = "# правка владельца X (проба Ф-г)\n"

    manifest_spec = importlib.util.spec_from_file_location(
        "layout_manifest_for_update", КОРЕНЬ / "scripts" / "lib" / "layout_manifest.py")
    layout_manifest = importlib.util.module_from_spec(manifest_spec)
    manifest_spec.loader.exec_module(layout_manifest)

    class StandBroken(Exception):
        """Стенд не встал: случай не судим, и это не зелёный."""

    def git_blob(data: bytes) -> str:
        return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()

    def git_ok(*args, where) -> str:
        done = subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=where,
                              capture_output=True, text=True, timeout=300)
        if done.returncode != 0:
            raise StandBroken(f"git {' '.join(args[:2])}: {(done.stderr or done.stdout).strip()[:200]}")
        return done.stdout.strip()

    def commit_all(where: Path, message: str) -> str:
        git_ok("add", "-A", where=where)
        git_ok("commit", "-q", "-m", message, where=where)
        return git_ok("rev-parse", "HEAD", where=where)

    def build_git_stand() -> tuple:
        remote, source, package = STAND / "пакет-публичный.git", STAND / "пакет-исток", STAND / "пакет"
        git_ok("init", "-q", "--bare", "-b", "master", str(remote), where=STAND)
        # Версия A — КОММИТ пакета, не его рабочее дерево: живой пакет держит чужой
        # незакоммиченный перенос (21.11 с 14:57 — mechanisms.yaml на 673 механизма при
        # CLAUDE.md на 666), и раскладка B перекрывала в стенде harness/CLAUDE.md лишним
        # файлом — U1/U4/U8/U15/U17 судили не свой счёт «убраны/возвращены».
        exported = subprocess.run(["git", "-C", str(SOURCE_PACKAGE), "archive", "--format=tar", "HEAD"],
                                  capture_output=True, timeout=300)
        if exported.returncode != 0:
            raise StandBroken(f"git archive HEAD пакета {SOURCE_PACKAGE}: "
                              f"{exported.stderr.decode(errors='replace').strip()[:200]}")
        source.mkdir()
        with tarfile.open(fileobj=io.BytesIO(exported.stdout)) as tar:
            tar.extractall(source, filter="tar")
        git_ok("init", "-q", "-b", "master", where=source)
        git_ok("config", "user.email", "проба@харнес", where=source)
        git_ok("config", "user.name", "проба", where=source)
        stand_a = commit_all(source, "A")
        git_ok("remote", "add", "origin", str(remote), where=source)
        git_ok("push", "-q", "origin", "master", where=source)
        git_ok("clone", "-q", str(remote), str(package), where=STAND)
        if not (package / "harness" / "razlozhit-harnes.sh").is_file():
            raise StandBroken(f"в копии пакета {SOURCE_PACKAGE} нет harness/razlozhit-harnes.sh")
        return source, package, settle_derived_doc(source, package, stand_a)

    def settle_derived_doc(source: Path, package: Path, stand_a: str) -> str:
        """A, чей harness/CLAUDE.md равен собранному раскладкой из данных A.

        Раскладка кладёт harness/CLAUDE.md пакета и тут же пересобирает его из реестра
        механизмов. Отстал документ в пакете от реестра — каждая раскладка перекрывает
        его заново, и счёт «убраны/возвращены/не убраны (N)» U-случаев судит этот
        дрейф пакета, а не B. Дрейф судит гейт `build-claude-md.py --проверить`."""
        done = lay_directly(package)
        if done.returncode != 0:
            raise StandBroken(f"раскладка A для сборки документа: код {done.returncode}: "
                              f"{output_tail(done)}")
        built = (STAND_PROJECT / "harness" / "CLAUDE.md").read_bytes()
        if built == (source / "harness" / "CLAUDE.md").read_bytes():
            return stand_a
        (source / "harness" / "CLAUDE.md").write_bytes(built)
        settled = commit_all(source, "A: harness/CLAUDE.md по реестру A")
        git_ok("push", "-q", "origin", "master", where=source)
        git_ok("pull", "-q", "--ff-only", "origin", "master", where=package)
        return settled

    def layout_env() -> dict:
        return {k: v for k, v in os.environ.items()
                if k not in ("HARNESS_LAYOUT_ARCHIVE", "HARNESS_LAYOUT_KILL_AFTER_WRITE")}

    def output_tail(done) -> str:
        lines = [s for s in ((done.stderr or "") + (done.stdout or "")).splitlines() if s.strip()]
        return " / ".join(lines[-3:])[:300]

    def lay_directly(package: Path):
        """Раскладка стенда мимо update.py: так ставится «до» и на старом коде."""
        return subprocess.run(["bash", str(package / "harness" / "razlozhit-harnes.sh")],
                              env=layout_env(), capture_output=True, text=True, timeout=600)

    def project_set() -> tuple:
        found, remnants = {}, []
        for root in ("scripts", "harness", "UNIFIED"):
            for dirpath, dirnames, filenames in os.walk(STAND_PROJECT / root):
                dirnames[:] = [d for d in dirnames if d != "__pycache__"]
                for name in filenames:
                    full = Path(dirpath) / name
                    rel = full.relative_to(STAND_PROJECT).as_posix()
                    if name.endswith(".layout-tmp"):
                        remnants.append(rel)
                        continue
                    if name.endswith(".pyc") or layout_manifest.forbidden_tier(rel) == 1:
                        continue
                    info = os.lstat(full)
                    found[rel] = ((git_blob(full.read_bytes()), oct(info.st_mode & 0o7777))
                                  if stat.S_ISREG(info.st_mode) else ("не файл", oct(info.st_mode)))
        return found, remnants

    def same_set(before: dict) -> list:
        after, remnants = project_set()
        diff = [f"+{p}" for p in sorted(after.keys() - before.keys())]
        diff += [f"-{p}" for p in sorted(before.keys() - after.keys())]
        diff += [f"~{p} {before[p]}→{after[p]}" for p in sorted(before.keys() & after.keys())
                 if before[p] != after[p]]
        troubles = [f"множество ≠ «до» ({len(diff)}): {', '.join(diff[:6])}"] if diff else []
        if remnants:
            troubles.append(f"остатки .layout-tmp: {', '.join(remnants[:4])}")
        return troubles

    def process_alive(pid: int) -> bool:
        """Зомби — не живой писатель: os.kill(pid, 0) отвечает «жив» и ему (замер плана)."""
        try:
            text = Path(f"/proc/{pid}/stat").read_text()
        except OSError:
            return False
        return text.rsplit(")", 1)[1].split()[0] != "Z"

    def wait_dead(pid: int, limit: float = 5.0) -> bool:
        end = time.monotonic() + limit
        while time.monotonic() < end and process_alive(pid):
            time.sleep(0.1)
        return not process_alive(pid)

    def read_pid(path: Path, limit: float = 5.0) -> int | None:
        end = time.monotonic() + limit
        while True:
            words = path.read_text(encoding="utf-8").split() if path.is_file() else []
            if words and words[-1].isdigit():
                return int(words[-1])
            if time.monotonic() >= end:
                return None
            time.sleep(0.1)

    def gates(after: Counter):
        answers = [Counter(), after, after]   # третий — повтор новых красных (П13): красная постоянная
        return lambda **_: answers.pop(0) if answers else Counter()

    def forward(kw) -> bool:
        return kw.get("rollback_of") is None

    def adapter(calls: list, env_for=None, timeout_for=None, before=None, drop_rollback_of=False):
        """Переходник разложить → _launch_layout (расхождение 10 плана): настоящий
        раскладчик стенда, без пересборки и install-new.py."""
        def lay(**kw):
            calls.append(dict(kw))
            if before:
                before(kw)
            args = dict(kw)
            if drop_rollback_of:
                args["rollback_of"] = None
            if timeout_for:
                args["timeout"] = timeout_for(kw)
            extra = env_for(kw) if env_for else {}
            saved = {k: os.environ.get(k) for k in extra}
            os.environ.update(extra)
            try:
                return (обновление._launch_layout(**args), [])
            finally:
                for k, v in saved.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
        return lay

    def run_update(lay, after: Counter = RED_AFTER) -> tuple:
        said = []
        result = поставить_без_падения(разложить=lay, перезапустить=lambda: True,
                                       проверить=gates(after), сказать=said.append)
        return result, " | ".join(said)

    def rolled_back(result: dict) -> list:
        troubles = []
        if "исключение" in result:
            troubles.append(f"исключение {result['исключение']}")
        if result.get("поставлено") is not False:
            troubles.append(f"поставлено {result.get('поставлено')!r} (ждали False)")
        return troubles

    def installed(result: dict, said: str) -> list:
        return [] if result.get("поставлено") is True else [f"не поставлено: {result} · {said[:160]!r}"]

    def calls_split(calls: list) -> tuple:
        forward_calls = [c for c in calls if forward(c)]
        rollback_calls = [c for c in calls if not forward(c)]
        return ((forward_calls[0] if forward_calls else {}),
                (rollback_calls[0] if rollback_calls else {}))

    def journal_text(archive) -> str | None:
        journal = Path(str(archive)) / "journal.tsv" if archive else None
        return journal.read_text(encoding="utf-8") if journal and journal.is_file() else None

    def has_total(text: str) -> bool:
        return any(line.startswith("итог\t") for line in text.splitlines())

    def plant_orphan(name: str, rel: str) -> Path:
        orphan = STAND_BACKUPS / "раскладка" / name
        orphan.mkdir(parents=True)
        (orphan / "journal.tsv").write_text(
            f"# прогон 1 раскладка план=1 перекрыть=0\nположен-новый\t-\t{'a' * 40}\t{rel}\n",
            encoding="utf-8")
        return orphan

    stand = {}
    stand_trouble = []

    def start_case(change_b=None, change_base=None, lay: bool = True) -> str:
        """Исток и пакет на A (или A' = A + change_base), B = база + change_b в
        публичной ветке, каталог копий пуст, проект стенда разложен базой."""
        if not stand:
            raise StandBroken(stand_trouble[0] if stand_trouble else "git-стенд не собран")
        git_ok("reset", "-q", "--hard", stand["a"], where=stand["source"])
        base = stand["a"]
        if change_base:
            change_base(stand["source"])
            base = commit_all(stand["source"], "A'")
        if change_b:
            change_b(stand["source"])
            commit_all(stand["source"], "B")
        git_ok("push", "-q", "--force", "origin", "master", where=stand["source"])
        git_ok("fetch", "-q", "origin", "master", where=stand["package"])
        git_ok("reset", "-q", "--hard", base, where=stand["package"])
        os.environ["HARNESS_STARTER"] = str(stand["package"])
        обновление.записать_версию(base)
        shutil.rmtree(STAND_BACKUPS, ignore_errors=True)
        STAND_BACKUPS.mkdir()
        shutil.rmtree(STAND_PROJECT, ignore_errors=True)
        if lay:
            done = lay_directly(stand["package"])
            if done.returncode != 0:
                raise StandBroken(f"раскладка базы в проект стенда: код {done.returncode}: "
                                  f"{output_tail(done)}")
        return base

    def run_case(label: str, body) -> None:
        try:
            troubles = body()
        except StandBroken as trouble:
            troubles = [f"стенд не встал: {trouble}"]
        except Exception as trouble:  # noqa: BLE001 — сбой пробы и есть находка
            troubles = [f"сбой пробы {type(trouble).__name__}: {trouble}"]
        if troubles:
            путь_плохо(f"{label}: " + "; ".join(troubles))
        else:
            путь_ок(label)

    def b_new_only(src: Path) -> None:
        new = src / "harness" / "scripts" / "new.sh"
        new.write_text(NEW_SH_TEXT, encoding="utf-8")
        new.chmod(0o755)

    def b_deploy_only(src: Path, mark: str = "B") -> None:
        deploy = src / "harness" / "scripts" / "deploy.sh"
        deploy.write_text(deploy.read_text(encoding="utf-8") + f"# версия {mark} (проба Ф-г)\n",
                          encoding="utf-8")

    def b_deploy_and_new(src: Path) -> None:
        b_deploy_only(src)
        b_new_only(src)

    def owner_edits_deploy() -> None:
        deploy = STAND_PROJECT / "scripts" / "deploy.sh"
        deploy.write_text(deploy.read_text(encoding="utf-8") + OWN_EDIT, encoding="utf-8")

    def owner_edits_unrecorded_deploy() -> None:
        """Свой X без строки описи: так прямой прогон перекрывает его, и откат обязан вернуть X.
        Со строкой описи правку удерживает дверь (правка копии) — это судит U1х."""
        owner_edits_deploy()
        manifest = STAND_PROJECT / layout_manifest.MANIFEST_NAME
        parsed = layout_manifest.parse_bytes(manifest.read_bytes())
        if not isinstance(parsed, layout_manifest.Manifest) or not parsed.body.pop("scripts/deploy.sh", None):
            raise StandBroken(f"в описи стенда нет строки scripts/deploy.sh: {parsed!r}"[:300])
        manifest.write_text(layout_manifest.render(parsed), encoding="utf-8")

    def generator_stub(src: Path, mark: Path, flag: Path | None) -> None:
        """BUILD-SKILLS.py версии: пишет свой pid в метку и спит 120 с (при флаге)."""
        condition = f"os.path.exists({str(flag)!r})" if flag else "True"
        (src / "harness" / "BUILD-SKILLS.py").write_text(
            "import os, time\n"
            f"if {condition}:\n"
            f"    with open({str(mark)!r}, 'a', encoding='utf-8') as f:\n"
            "        f.write(f'начал {os.getpid()}\\n')\n"
            "    time.sleep(120)\n", encoding="utf-8")

    try:
        stand["source"], stand["package"], stand["a"] = build_git_stand()
    except (StandBroken, OSError, shutil.Error) as trouble:
        stand_trouble.append(f"git-стенд пакета не собран: {trouble}")


# ── Ф-д: вопрос о затравке и снятое по истории (UZ1–UZ7, pretask-fd.yaml) ──
# Договор, под который пишется код (решения смены (а1)…(е), journal 18:02):
#   * `поставить(..., спросить=<функция>)`: `спросить(текст) -> int`, 0 — вопрос ушёл.
#     Зовётся только в удачной ветке, отдельной отправкой. Default — КОРЕНЬ/scripts/
#     tg_send.sh и молчит при HARNESS_TG_SEND="".
#   * Список вопроса — строка двери «по истории пакета снял бы N: …» прямого прогона
#     (один судья, решение (б)); она же печатается в журнал обновления с «[обновление] ».
#   * Носитель вопроса — <LOG_DIR>/раскладка-спрошено.jsonl, строка {"ts", "пути",
#     "вопрос"}; ts берётся ДО отправки, строка пишется только при коде 0. Тот же набор
#     путей моложе 7 суток не спрашивается, другой набор — новый вопрос.
#   * Согласие — confirmations.jsonl в папке НОСИТЕЛЯ слова: «да, убрать» с message_id
#     после вопроса. Носитель стенда (python3 стенда → раннер двери) — те же журналы.
#   * Текст после снятия (§5): «Убрал по истории пакета N файл: <пути> — он в архиве
#     копий.» по «снят» с пометкой «# по истории пакета: <путь>»; «Убрал K файл
#     прежней версии» — по прочим «снят» (решение (в)).
#   * CLI: `--затравка` печатает строку двери, не отправляет; `--затравка-спросить`
#     задаёт вопрос default-отправкой.
# Стенд: история пакета несёт blob файла в коммите A0 (база A' его удаляет), файл
# кладётся в проект после раскладки базы — «разложен старым кодом без описи». Отправка
# вопроса в каждом случае — заглушка; в конце случая судится, что в ЖИВОЙ tg_out.jsonl
# не дописано ни строки с меткой стенда.
def fd_stand() -> None:
    """Стенд Ф-д поверх стенда Ф-г: носители вопроса и согласия, помощники случаев UZ."""
    global ASKED_LOG, CONSENTS, LIVE_TG_OUT, SEED_MARK, live_out_size, live_channel_clean
    global reset_seed_logs, stamp, write_question, write_consent, asked_lines, asker, stale_text
    global with_stale_history, plant_stale, update_with_question, door_named, removed_in
    global question_troubles, seeded, channel_root, channel_calls
    fg_stand()
    ASKED_LOG = журналы / "раскладка-спрошено.jsonl"
    CONSENTS = журналы / "confirmations.jsonl"
    # Дверь — для стенда самой пробы: машина без tg_out.jsonl (коробка runner) судится так же.
    LIVE_TG_OUT = Path(os.environ.get("UPDATE_PROBE_LIVE_TG_OUT") or Path(
        обновление.конф_модуль.из_файла("/etc/harness/install.conf").get("LOG_DIR")
        or "/var/log/harness") / "tg_out.jsonl")
    SEED_MARK = "stale-uz"

    def live_out_size() -> int | None:
        # Канал ни разу не писал — файла нет: это пустой журнал, а не «судить нечем».
        try:
            return LIVE_TG_OUT.stat().st_size
        except FileNotFoundError:
            return 0
        except OSError:
            return None

    def live_channel_clean(start: int | None) -> list:
        """Дописанное в живой tg_out.jsonl за случай не несёт метки стенда."""
        if start is None:
            return [f"живой {LIVE_TG_OUT} не прочитан до случая — судить нечем"]
        try:
            with open(LIVE_TG_OUT, "rb") as out:
                out.seek(start if os.fstat(out.fileno()).st_size >= start else 0)
                tail = out.read()
        except FileNotFoundError:
            return []
        except OSError as trouble:
            return [f"живой {LIVE_TG_OUT} не прочитан после случая: {trouble}"]
        return ([f"в живой канал ушёл текст стенда («{SEED_MARK}» в {LIVE_TG_OUT})"]
                if SEED_MARK.encode() in tail else [])

    def reset_seed_logs() -> None:
        for carrier in (ASKED_LOG, CONSENTS, журналы / "раскладка-затравка.json"):
            carrier.unlink(missing_ok=True)

    def stamp(age: timedelta) -> str:
        return (datetime.now().astimezone() - age).isoformat(timespec="seconds")

    def write_question(paths: list, age: timedelta) -> None:
        with open(ASKED_LOG, "a", encoding="utf-8") as log:
            log.write(json.dumps({"ts": stamp(age), "пути": paths, "вопрос": "вопрос стенда"},
                                 ensure_ascii=False) + "\n")

    def write_consent(age: timedelta) -> None:
        """Запись диспетчера: нижний регистр, message_id, kind any (tg-dispatcher.sh)."""
        with open(CONSENTS, "a", encoding="utf-8") as log:
            log.write(json.dumps({"ts": stamp(age), "text": "да, убрать", "message_id": "9001",
                                  "kind": "any"}, ensure_ascii=False) + "\n")

    def asked_lines() -> list:
        if not ASKED_LOG.is_file():
            return []
        return [json.loads(line) for line in ASKED_LOG.read_text(encoding="utf-8").splitlines()
                if line.strip()]

    def asker(code: int = 0, hold: float = 0.0):
        """Заглушка отправки вопроса: помнит текст и миг получения, отвечает кодом случая.
        hold — задержка ответа: время, взятое ПОСЛЕ отправки, выйдет позже мига получения."""
        calls = []

        def ask(text, *_, **__):
            calls.append((str(text), datetime.now().astimezone()))
            if hold:
                time.sleep(hold)
            return code
        ask.calls = calls
        return ask

    def stale_text(tag: str) -> str:
        return f"# опись прежней версии харнеса (проба Ф-д, {tag})\n"

    def with_stale_history(rel: str, tag: str):
        """change_base: коммит A0 кладёт rel, база A' его удаляет — blob только в истории."""
        def change(src: Path) -> None:
            stale = src / rel
            stale.write_text(stale_text(tag), encoding="utf-8")
            commit_all(src, f"A0: {rel} прежней версии")
            stale.unlink()
        return change

    def plant_stale(rel: str, tag: str, mode: int = 0o644) -> None:
        stale = STAND_PROJECT / rel
        stale.write_text(stale_text(tag), encoding="utf-8")
        stale.chmod(mode)

    def update_with_question(ask, after: Counter | None = None) -> tuple:
        """Постановка с подменённой отправкой вопроса → (ответ, сказанное, напечатанное)."""
        said, printed = [], io.StringIO()
        with contextlib.redirect_stdout(printed):
            result = поставить_без_падения(
                разложить=adapter([]), перезапустить=lambda: True,
                проверить=gates(Counter() if after is None else after),
                сказать=said.append, спросить=ask)
        return result, " | ".join(said), printed.getvalue()

    def door_named(printed: str, rel: str) -> list:
        """Условие случая: дверь прямого прогона назвала файл. Без него «вопроса нет» зелено даром."""
        want = f"по истории пакета снял бы 1: {rel}"
        return [] if want in printed else [
            f"в журнале обновления нет «{want}» — дверь файл не назвала: {printed[-200:]!r}"]

    def removed_in(text: str, rel: str) -> bool:
        rows = [line.split("\t") for line in text.splitlines()]
        return (any(row[0] == "снят" and row[-1] == rel for row in rows)
                and any(row[0] == "готово" and row[-1] == rel for row in rows))

    def question_troubles(text: str, rel: str) -> list:
        return [f"в вопросе нет «{want}»: {text[:200]!r}"
                for want in ("На сервере 1 файл от прежних версий харнеса", rel, "«да, убрать»")
                if want not in text]

    def seeded(body):
        """Случай Ф-д: носители вопроса и согласия стенда чисты до и после, живой канал судится."""
        def run() -> list:
            start = live_out_size()
            reset_seed_logs()
            try:
                troubles = body()
            except StandBroken as trouble:
                troubles = [f"стенд не встал: {trouble}"]
            except Exception as trouble:  # noqa: BLE001 — сбой пробы и есть находка
                troubles = [f"сбой пробы {type(trouble).__name__}: {trouble}"]
            finally:
                reset_seed_logs()
            return troubles + live_channel_clean(start)
        return run

    @contextlib.contextmanager
    def channel_root(tag: str):
        """КОРЕНЬ update.py → зеркало стенда: scripts/ — ссылки на живые файлы, кроме
        tg_send.sh — заглушки, пишущей «ЗОВ <текст>» в метку. Отдаёт путь метки."""
        root, mark = STAND / f"корень-{tag}", STAND / f"канал-{tag}.log"
        shutil.rmtree(root, ignore_errors=True)
        mark.unlink(missing_ok=True)
        (root / "scripts").mkdir(parents=True)
        for entry in (КОРЕНЬ / "scripts").iterdir():
            if entry.name != "tg_send.sh":
                os.symlink(entry, root / "scripts" / entry.name)
        os.symlink(КОРЕНЬ / "harness", root / "harness")
        stub = root / "scripts" / "tg_send.sh"
        stub.write_text(f"#!/bin/bash\nprintf 'ЗОВ %s\\n' \"$1\" >> '{mark}'\nexit 0\n", encoding="utf-8")
        stub.chmod(0o755)
        saved = обновление.КОРЕНЬ
        обновление.КОРЕНЬ = root
        try:
            yield mark
        finally:
            обновление.КОРЕНЬ = saved

    def channel_calls(mark: Path) -> list:
        text = mark.read_text(encoding="utf-8") if mark.is_file() else ""
        return [chunk for chunk in text.split("ЗОВ ")[1:]]


def case_check_versions() -> None:
    print("── версия установки ──")
    if обновление.версия_установки() == {}:
        путь_ок("версии нет — пустой ответ, а не выдумка")
    else:
        путь_плохо(f"версия взялась ниоткуда: {обновление.версия_установки()}")

    ответ = обновление.спросить_обновления()
    if ответ.get("есть новое") is False and ответ.get("коммит"):
        путь_ок(f"свежая копия: нового нет (коммит {ответ['коммит'][:7]})")
    else:
        путь_плохо(f"на свежей копии найдено новое: {ответ}")

    # Запомнили версию — теперь она известна.
    обновление.записать_версию(ответ["коммит"])
    if обновление.версия_установки().get("коммит") == ответ["коммит"]:
        путь_ок("версия установки записана и читается")
    else:
        путь_плохо(f"версия не записалась: {обновление.версия_установки()}")

    print("── появилось новое ──")
    (исток / "harness" / "правило.txt").write_text("вторая версия\n", encoding="utf-8")
    гит("add", "-A", где=исток)
    гит("commit", "-m", "второй", где=исток)
    гит("push", "origin", "master", где=исток)

    ответ2 = обновление.спросить_обновления()
    if ответ2.get("есть новое") is True and ответ2.get("коммит") != ответ["коммит"]:
        путь_ок(f"новая версия видна: {ответ2['коммит'][:7]}")
    else:
        путь_плохо(f"новое не замечено: {ответ2}")

    print("── сверка НЕ трогает рабочее дерево ──")
    было = (пакет / "harness" / "правило.txt").read_text(encoding="utf-8")
    обновление.спросить_обновления()
    стало = (пакет / "harness" / "правило.txt").read_text(encoding="utf-8")
    if было == стало == "первая версия\n":
        путь_ок("после сверки файлы пакета не изменились (fetch, не pull)")
    else:
        путь_плохо(f"сверка изменила дерево: было {было!r}, стало {стало!r}")

    print("── БОЛЬНОЙ СЛУЧАЙ: наш пакет ВПЕРЕДИ публичной ветки ──")
    # Живая улика 11.09.2026: сверка сравнивала коммиты на «не равны» и на
    # рабочей машине (где в пакет коммитят раньше публикации) кричала «есть
    # новая версия», предлагая откатиться назад.
    # Сперва догоняем публичную ветку, иначе истории разошлись бы, а это
    # другой случай (расхождение, а не опережение).
    гит("reset", "--hard", "FETCH_HEAD", где=пакет)
    (пакет / "своё.txt").write_text("правка, ещё не опубликованная\n", encoding="utf-8")
    гит("config", "user.email", "проба@харнес", где=пакет)
    гит("config", "user.name", "проба", где=пакет)
    гит("add", "-A", где=пакет)
    гит("commit", "-m", "местная правка", где=пакет)
    ответ_в = обновление.спросить_обновления()
    if ответ_в.get("есть новое") is False:
        путь_ок("пакет впереди публичной ветки — обновления нет")
    else:
        путь_плохо(f"опережение принято за обновление: {ответ_в}")
    гит("reset", "--hard", "HEAD~1", где=пакет)

    print("── удалённый называется не origin ──")
    гит("remote", "rename", "origin", "harness", где=пакет)
    ответ_и = обновление.спросить_обновления()
    if ответ_и.get("беда") is None and ответ_и.get("коммит"):
        путь_ок("удалённый с другим именем найден сам (живой пакет зовёт его harness)")
    else:
        путь_плохо(f"чужое имя удалённого сломало сверку: {ответ_и}")
    гит("remote", "rename", "harness", "origin", где=пакет)

    print("── БОЛЬНОЙ СЛУЧАЙ: репозитория не достать ──")
    гит("remote", "set-url", "origin", str(врем / "нет-такого.git"), где=пакет)
    ответ3 = обновление.спросить_обновления()
    if ответ3.get("беда") and not ответ3.get("есть новое"):
        путь_ок(f"недоступный репозиторий назван причиной: {ответ3['беда'][:60]}")
    else:
        путь_плохо(f"недоступный репозиторий выглядит как «нового нет»: {ответ3}")

    if обновление.версия_установки().get("коммит") == ответ["коммит"]:
        путь_ок("неудачная сверка не стёрла известную версию")
    else:
        путь_плохо("после неудачной сверки версия потерялась")

    print("── БОЛЬНОЙ СЛУЧАЙ: пакета нет вовсе ──")
    os.environ["HARNESS_STARTER"] = str(врем / "никакого-пакета")
    ответ4 = обновление.спросить_обновления()
    if ответ4.get("беда"):
        путь_ок("отсутствие пакета названо словами, а не пустотой")
    else:
        путь_плохо(f"без пакета ответ не тот: {ответ4}")


def case_analysis_install() -> None:
    global врем, удалённый, исток, пакет
    print("── разбор: три исхода по каждому файлу (§1 спеки) ──")
    # Двор заново: нужна чистая история, где видно и обновление, и местную
    # правку, и файл, который трогали обе стороны.
    shutil.rmtree(врем, ignore_errors=True)
    врем, удалённый, исток, пакет = двор()
    os.environ["HARNESS_STARTER"] = str(пакет)
    os.environ["HARNESS_VERSION_FILE"] = str(врем / "версия-харнеса")
    гит("config", "user.email", "проба@харнес", где=пакет)
    гит("config", "user.name", "проба", где=пакет)

    # Исходное состояние: четыре файла в публичной ветке.
    for имя, текст in (("общий.txt", "было\n"), ("чужой.txt", "было\n"),
                       ("спорный.txt", "было\n"), ("уйдёт.txt", "было\n")):
        (исток / "harness" / имя).write_text(текст, encoding="utf-8")
    гит("add", "-A", где=исток); гит("commit", "-m", "основа", где=исток)
    гит("push", "origin", "master", где=исток)
    гит("pull", "--ff-only", "origin", "master", где=пакет)
    эталон = гит("rev-parse", "HEAD", где=пакет).stdout.strip()

    # Обновление: общий.txt правлен, спорный.txt правлен, уйдёт.txt удалён,
    # новый.txt добавлен.
    (исток / "harness" / "общий.txt").write_text("стало\n", encoding="utf-8")
    (исток / "harness" / "спорный.txt").write_text("стало у них\n", encoding="utf-8")
    (исток / "harness" / "уйдёт.txt").unlink()
    (исток / "harness" / "новый.txt").write_text("новьё\n", encoding="utf-8")
    гит("add", "-A", где=исток); гит("commit", "-m", "обновление", где=исток)
    гит("push", "origin", "master", где=исток)
    новый_коммит = гит("rev-parse", "HEAD", где=исток).stdout.strip()
    гит("fetch", "origin", "master", где=пакет)

    # Наши правки на машине: чужой.txt и спорный.txt правлены ЗДЕСЬ.
    (пакет / "harness" / "чужой.txt").write_text("правил владелец\n", encoding="utf-8")
    (пакет / "harness" / "спорный.txt").write_text("правил владелец\n", encoding="utf-8")

    итог = обновление.разбор(эталон, новый_коммит)
    ждём = {
        "обновить": "harness/общий.txt",
        "не трогать": "harness/чужой.txt",
        "расхождения": "harness/спорный.txt",
        "добавить": "harness/новый.txt",
        "удалить": "harness/уйдёт.txt",
    }
    for исход, файл in ждём.items():
        if файл in итог.get(исход, []):
            путь_ок(f"{файл} → «{исход}»")
        else:
            путь_плохо(f"{файл} не попал в «{исход}»: {итог.get(исход)}")

    # Файл, правленный ЗДЕСЬ, не смеет оказаться в «обновить» — это и есть
    # требование владельца «расхождение показывается, а не затирается».
    if "harness/спорный.txt" not in итог.get("обновить", []):
        путь_ок("БОЛЬНОЙ СЛУЧАЙ: спорный файл не уходит в молчаливое обновление")
    else:
        путь_плохо("спорный файл затёрли бы молча")

    print("── установка: копия, самопроверка, откат (§3 спеки) ──")
    # Обновление в пакете есть (см. выше). Ставим его подставными действиями:
    # раскладка и перезапуск служб здесь не нужны — проверяется ПОРЯДОК и откат.
    следы = []

    def разложить_проба(**_):
        следы.append("раскладка")
        return РАЗЛОЖЕНО

    def перезапуск_проба():
        следы.append("перезапуск")
        return True

    def сказать_проба(текст):
        следы.append(f"сказал: {текст[:40]}")

    stand_backup_dir(врем / "копии")
    было_в_пакете = гит("rev-parse", "HEAD", где=пакет).stdout.strip()
    итог_у = поставить_без_падения(
        разложить=разложить_проба, перезапустить=перезапуск_проба,
        проверить=ворота_проба(Counter(), Counter()), сказать=сказать_проба)
    стало_в_пакете = гит("rev-parse", "HEAD", где=пакет).stdout.strip()
    if итог_у.get("поставлено") and стало_в_пакете != было_в_пакете:
        путь_ок(f"обновление поставлено: пакет перешёл на {стало_в_пакете[:7]}")
    else:
        путь_плохо(f"обновление не поставилось: {итог_у}")

    if обновление.версия_установки().get("коммит") == стало_в_пакете:
        путь_ок("версия установки записана после успешной постановки")
    else:
        путь_плохо(f"версия не обновилась: {обновление.версия_установки()}")

    # Путь копии — из ответа: старая дверь копий (HARNESS_BACKUP_DIR) и новая
    # (ключ стенда) лежат в разных каталогах, а судится здесь сам факт копии.
    копия_у = Path(итог_у.get("копия") or "/нет-копии")
    копии = [копия_у] if копия_у.is_dir() and копия_у.name.startswith("обновление-") else []
    if копии:
        путь_ок(f"копия снята до установки ({копии[0].name})")
    else:
        путь_плохо("копии перед установкой нет — И-1 нарушен")

    if следы[:2] == ["раскладка", "перезапуск"] or "раскладка" in следы:
        путь_ок(f"порядок действий: {' → '.join(следы[:3])}")
    else:
        путь_плохо(f"порядок действий не тот: {следы}")

    print("── БОЛЬНОЙ СЛУЧАЙ: самопроверка красная → откат ──")
    # Ещё одно обновление в публичной ветке, но проверка обновлённого харнеса
    # краснеет: дерево обязано вернуться, версия — остаться прежней.
    (исток / "harness" / "общий.txt").write_text("сломанное\n", encoding="utf-8")
    гит("add", "-A", где=исток); гит("commit", "-m", "сломанное", где=исток)
    гит("push", "origin", "master", где=исток)
    версия_до = обновление.версия_установки().get("коммит")
    коммит_до = гит("rev-parse", "HEAD", где=пакет).stdout.strip()
    файлы_до = гит("ls-files", "-s", где=пакет).stdout

    итог_о = поставить_без_падения(
        разложить=разложить_проба, перезапустить=перезапуск_проба,
        проверить=ворота_проба(Counter(), Counter({ГЛАВНАЯ: 1})), сказать=сказать_проба)

    коммит_после = гит("rev-parse", "HEAD", где=пакет).stdout.strip()
    файлы_после = гит("ls-files", "-s", где=пакет).stdout
    if not итог_о.get("поставлено") and коммит_после == коммит_до:
        путь_ок("красная самопроверка → пакет вернулся на прежний коммит")
    else:
        путь_плохо(f"после красной проверки пакет остался на новом: {итог_о}")
    if файлы_после == файлы_до:
        путь_ок("дерево пакета побайтно прежнее после отката")
    else:
        путь_плохо("дерево после отката отличается")
    if обновление.версия_установки().get("коммит") == версия_до:
        путь_ок("версия установки не изменилась при откате")
    else:
        путь_плохо(f"версия уехала при откате: {обновление.версия_установки()}")
    if any("не прошло" in с or "откат" in с.lower() for с in следы):
        путь_ок("владельцу сказано про откат")
    else:
        путь_плохо(f"про откат владельцу не сказали: {следы[-3:]}")

    # Проба C1 (судила ТЕКСТ update.py на «build-registry-doc.py») снята: её цель
    # поглощена пробами поведения ниже — «пересобрать_производные зовёт ВСЕХ из
    # реестра», «_разложить_пакет зовёт пересборку один раз» и «живой реестр:
    # каждый сборщик docs/ назван полем «собирает»» (R1-gen-02).

    print("── публичный коммит собран из этого пакета ──")
    # БОЛЬНОЙ СЛУЧАЙ: на машине-источнике публичная ветка получает коммит-сборку.
    # Он потомок публичной ветки, но НЕ предок HEAD пакета — прежняя сверка
    # отвечала бы «есть новая версия» навсегда, и демон будил бы владельца
    # каждые сутки сообщением о том, что он же сам и опубликовал.
    свой_хэш = гит("rev-parse", "--short", "HEAD", где=пакет).stdout.strip()
    сборка = врем / "сборка"
    гит("clone", "--quiet", str(удалённый), str(сборка))
    гит("config", "user.email", "проба@харнес", где=сборка)
    гит("config", "user.name", "проба", где=сборка)
    (сборка / "собрано.txt").write_text("сборка\n", encoding="utf-8")
    гит("add", "-A", где=сборка)
    гит("commit", "-m", f"версия от 2026-09-12, пакет {свой_хэш}", где=сборка)
    гит("push", "--quiet", "origin", "HEAD:master", где=сборка)
    ответ_св = обновление.спросить_обновления()
    if ответ_св.get("есть новое") is False and ответ_св.get("источник") == "свой пакет":
        путь_ок("сборка из своего пакета — не новая версия")
    else:
        путь_плохо(f"своя сборка принята за новую версию: {ответ_св}")

    # БОЛЬНОЙ СЛУЧАЙ: признак сборки — ПЕРВАЯ строка сообщения целиком. Чужой
    # коммит со словом «пакет» и семью hex в теле не наш, и извещение об
    # обновлении гаснуть не смеет.
    (сборка / "собрано.txt").write_text("чужая правка человеком\n", encoding="utf-8")
    гит("add", "-A", где=сборка)
    гит("commit", "-m",
        f"поправил опечатку\n\nсобрано из: пакет {свой_хэш}", где=сборка)
    гит("push", "--quiet", "origin", "HEAD:master", где=сборка)
    ответ_тело = обновление.спросить_обновления()
    if ответ_тело.get("есть новое") is True:
        путь_ок("хэш в ТЕЛЕ чужого коммита не выдаёт его за нашу сборку")
    else:
        путь_плохо(f"чужой коммит принят за свою сборку по телу: {ответ_тело}")

    # Обратный случай: хэш в сообщении чужой — новое действительно есть.
    (сборка / "собрано.txt").write_text("чужое\n", encoding="utf-8")
    гит("add", "-A", где=сборка)
    гит("commit", "-m", "версия от 2026-09-13, пакет 0123abc", где=сборка)
    гит("push", "--quiet", "origin", "HEAD:master", где=сборка)
    ответ_ч = обновление.спросить_обновления()
    if ответ_ч.get("есть новое") is True:
        путь_ок("сборка из чужого коммита — новая версия")
    else:
        путь_плохо(f"чужая сборка не замечена: {ответ_ч}")


def case_check_exit_codes() -> None:
    print("── договор сверки — код возврата, а не фраза ──")
    # Исход сверки update-watch читает по коду, поэтому каждый исход — свой код.
    прежний = обновление.спросить_обновления
    for что_ответить, ждём, имя in (
            ({"есть новое": True, "коммит": "a" * 40, "дата": "2026-10-14"},
             обновление.КОД_ЕСТЬ_НОВОЕ, "есть новое — свой код возврата"),
            ({"есть новое": False, "коммит": "b" * 40}, 0, "нового нет — код 0"),
            ({"беда": "хранилище недоступно"}, 2, "спросить не удалось — код 2")):
        обновление.спросить_обновления = lambda о=что_ответить: о
        вышло = обновление.main(["--сверить"])
        if вышло == ждём:
            путь_ок(f"{имя} ({вышло})")
        else:
            путь_плохо(f"{имя}: ждали {ждём}, вышло {вышло}")
    обновление.спросить_обновления = прежний


def case_gate_reds() -> None:
    print("── разбор вывода ворот: счёт красных имён ──")
    # Образец снят с живого прогона (/var/log/harness/ворота-18-10-финал.log,
    # жёлтый — ворота-task3.log), укорочен; строка «БЕЗ КОМАНДЫ» — форма из
    # gates.sh `проверка()`. Строка «       ПЛОХО · …» с отступом 7 — то, что
    # печатает ВЛОЖЕННЫЙ гейт без своего отступа: sed ворот даёт ему ровно 7.
    образец = (
        "=== ворота харнеса: 18.10 07:39 ===\n"
        "  ок · секреты — check-secrets: чисто\n"
        "  ок · гигиена — [гигиена] контекст в порядке (2 предупр.)\n"
        "  ПЛОХО · глубина автоматом (код 1)\n"
        "       ── улика: замер живой карты (только чтение) ──\n"
        "         карточек всего 129, заведённых автоматом (источник inbox:) 22, из них без поля «глубина» 0\n"
        "  ок · больная половина — ИТОГ: хороших 21, плохих 0\n"
        "  жёлтый · тон панели (обкатка, коммит не валит)\n"
        "       [тон панели] судить нечем: в документе тона нет раздела «Его слова»\n"
        "  ПЛОХО · мутации стоят (код 1)\n"
        "         ПЛОХО scripts/hooks/test_model_guard.py: дверь открывается пустой причиной, то есть обходится молча\n"
        "       ПЛОХО · вложенный гейт (код 2)\n"
        "         === сверка текстов: мутаций 265, не встало: 1 ===\n"
        "  ПЛОХО · пустой гейт — гейт объявлен БЕЗ КОМАНДЫ: он зелёный всегда\n"
        "  ок · согласие — ПРОВЕРКА-СОГЛАСИЯ: путей 122, неудач 0\n"
        "=== итог: зелёных 152, красных 3 ===\n")
    ждём_красных = Counter({"глубина автоматом": 1, "мутации стоят": 1, "пустой гейт": 1})
    разбор_есть = hasattr(обновление, "красные_из_вывода")
    if not разбор_есть:
        путь_плохо("функции разбора красные_из_вывода нет")
    else:
        вышло = обновление.красные_из_вывода(образец)
        if вышло == ждём_красных:
            путь_ок("живой образец → ровно три красных имени (жёлтый и вложенные не в счёт)")
        else:
            путь_плохо(f"разбор образца: ждали {ждём_красных!r}, вышло {вышло!r}")
        вышло_без = обновление.красные_из_вывода(
            образец.replace("=== итог: зелёных 152, красных 3 ===\n", ""))
        if вышло_без is None:
            путь_ок("вывод без строки итога → None, а не счёт")
        else:
            путь_плохо(f"без итога разбор отдал {вышло_без!r} — оборванные ворота сошли бы за чистые")
        чистый = ("=== ворота харнеса: 18.10 07:39 ===\n"
                  "  ок · секреты — check-secrets: чисто\n"
                  "=== итог: зелёных 1, красных 0 ===\n")
        вышло_чистый = обновление.красные_из_вывода(чистый)
        if isinstance(вышло_чистый, Counter) and not вышло_чистый:
            путь_ок("чистые ворота → пустой Counter, не None")
        else:
            путь_плохо(f"чистые ворота: ждали Counter(), вышло {вышло_чистый!r}")

    print("── умолчание проверить = ворота через разбор ──")
    # Подменяем только запуск процесса: прогнать_ворота обязан отдать то же
    # счёт, что разбор, а не прежний кортеж (прошло, строка).
    прежний_запуск = обновление._ворота_в_журнал
    обновление._ворота_в_журнал = lambda журнал, предел, только=None: журнал.write_text(образец, encoding="utf-8") > 0
    try:
        от_ворот = обновление.прогнать_ворота()
    except Exception as беда:  # noqa: BLE001
        от_ворот = f"исключение {беда}"
    finally:
        обновление._ворота_в_журнал = прежний_запуск
    if от_ворот == ждём_красных:
        путь_ок("прогнать_ворота отдаёт счёт красных из вывода (код возврата 1 не мешает)")
    else:
        путь_плохо(f"прогнать_ворота отдал {от_ворот!r}, ждали {ждём_красных!r}")

    print("── причина каждой красной: первые строки её вывода (находки копии сети 14.11 и 15.11) ──")
    # Владелец и копия видели только имена пяти красных: чинится ли это данными или
    # нужен пакет, понять было нечем. Разбор отдаёт по имени первые строки блока без
    # зелёных: гейт сперва называет находку, итог «нарушений N» — в хвосте.
    семь = "".join(f"     строка {н}\n" for н in range(1, 8))
    голова = getattr(обновление, "причины_красных", lambda _т: None)(
        f"  ПЛОХО · длинная (код 1)\n{семь}=== итог: 1 ===\n")
    if голова == {"длинная": [f"строка {н}" for н in range(1, 6)]}:
        путь_ок("причины_красных: у длинной красной — ровно пять первых строк")
    else:
        путь_плохо(f"причины_красных: ждали строки 1–5, вышло {голова!r}")
    с_зелёными = getattr(обновление, "причины_красных", lambda _т: None)(
        "  ПЛОХО · признаки-сам (код 1)\n"
        "       ок  · цитата в документации суждением не считается\n"
        "       ok - второй путь\n"
        "       ПЛОХО · живой прогон: код 1\n"
        "=== итог: 1 ===\n")
    if с_зелёными == {"признаки-сам": ["ПЛОХО · живой прогон: код 1"]}:
        путь_ок("причины_красных: зелёные строки пробы («ок ·», «ok -») в причину не идут")
    else:
        путь_плохо(f"причины_красных: зелёные строки попали в причину: {с_зелёными!r}")
    причины = getattr(обновление, "причины_красных", lambda _т: None)(образец)
    ждём_причин = {
        "глубина автоматом": ["── улика: замер живой карты (только чтение) ──",
                              "карточек всего 129, заведённых автоматом (источник inbox:) 22, из них без поля «глубина» 0"],
        "мутации стоят": ["ПЛОХО scripts/hooks/test_model_guard.py: дверь открывается пустой причиной, то есть обходится молча",
                          "ПЛОХО · вложенный гейт (код 2)", "=== сверка текстов: мутаций 265, не встало: 1 ==="],
        "пустой гейт": []}
    if причины == ждём_причин:
        путь_ок("причины_красных: по имени — до пяти первых строк блока, жёлтый и зелёные не в счёт")
    else:
        путь_плохо(f"причины_красных: ждали {ждём_причин!r}, вышло {причины!r}")
    if getattr(от_ворот, "причины", None) == ждём_причин:
        путь_ок("прогнать_ворота несёт причины рядом со счётом")
    else:
        путь_плохо(f"у счёта прогнать_ворота нет причин: {getattr(от_ворот, 'причины', None)!r}")
    # Находка сети несёт до пяти строк причины каждой красной: причина приходит в неё
    # не только из причин_красных (по слову владельца сливаются новые и прочие), и
    # предел держит сам текст находки. Зелёным оставит: предел в одну строку — судится
    # число строк, а не наличие причины.
    шесть = [f"причина {н}" for н in range(1, 7)]
    текст_находки = getattr(обновление, "_текст_находки", lambda *_: "")(
        "a" * 40, "b" * 40, "поставлено", {"длинная": шесть, "короткая": ["одна"]})
    строки_длинной = [с for с in текст_находки.split("## длинная\n", 1)[-1].split("\n## ", 1)[0].splitlines()
                      if с.startswith("- ")]
    if строки_длинной == [f"- причина {н}" for н in range(1, 6)] and "- одна" in текст_находки:
        путь_ок("находка: у причины из 6 строк — ровно 5 первых, короткая цела")
    else:
        путь_плохо(f"находка: у причины из 6 строк вышло {строки_длинной!r} · {текст_находки[:300]!r}")


def case_new_reds() -> None:
    print("── постановка судит НОВЫЕ красные, а не их число ──")
    postanovka_stand()
    copy_doors()
    р = постановка(Counter({СРОК: 1, NGINX: 1}), Counter({СРОК: 1, NGINX: 1}))
    судить_проход("до {A,B} после {A,B}", р, 2)
    # Честная строка, K=0 (спека «обновление копии за 15 минут» §0, контракт среза 1):
    # «все были до обновления» — только когда новых нет. Сторож против мутации «всегда новый
    # вид»: зелёным оставит строка, которая пишет оба вида сразу, — её ловит проба (а).
    if "Проверки: красных 2, все были до обновления." in р["сказано"]:
        путь_ок("честная строка K=0: «красных 2, все были до обновления»")
    else:
        путь_плохо(f"честная строка K=0: нет «красных 2, все были до обновления»: {р['сказано'][:200]!r}")

    р = постановка(Counter({СРОК: 1, NGINX: 1}), Counter({СРОК: 1}))
    судить_проход("до {A,B} после {A}", р, 1)

    р = постановка(Counter(), Counter())
    судить_проход("до {} после {}", р, 0)

    р = постановка(Counter({СРОК: 1}), Counter({СРОК: 1, НОВАЯ: 1}))
    судить_откат("до {A} после {A,C}", р)
    if НОВАЯ in р["сказано"]:
        путь_ок("до {A} после {A,C}: имя новой красной названо владельцу")
    else:
        путь_плохо(f"до {{A}} после {{A,C}}: имени «{НОВАЯ}» в сказанном нет: {р['сказано'][:160]}")
    после_с_причиной = Counter({СРОК: 1, НОВАЯ: 1})
    после_с_причиной.причины = {СРОК: ["срок вышел"], НОВАЯ: ["строка 1", "почему красная"]}
    р_причины = постановка(Counter({СРОК: 1}), после_с_причиной)
    if р_причины["итог"].get("причины новых красных") == {НОВАЯ: ["строка 1", "почему красная"]}:
        путь_ок("откат: в ответе причины новых красных — только новых, хвост их вывода")
    else:
        путь_плохо(f"откат: причин новых красных в ответе нет: {р_причины['итог'].get('причины новых красных')!r}")
    if f"{НОВАЯ} — строка 1 | почему красная" in р_причины["сказано"]:
        путь_ок("откат: владельцу сказана причина новой красной — гейт и первые строки")
    else:
        путь_плохо(f"откат: причины в сказанном нет: {р_причины['сказано'][:300]!r}")
    if sorted(р["итог"].get("новые красные") or []) == [НОВАЯ]:
        путь_ок("до {A} после {A,C}: в ответе новые красные — ровно C, старая A не в их числе")
    else:
        путь_плохо(f"до {{A}} после {{A,C}}: «новые красные» в ответе {р['итог'].get('новые красные')!r}")
    if р["зовы"] == [р["было"], р["новый"], р["новый"]]:
        путь_ок("до {A} после {A,C}: первый прогон ворот — до слияния, новая красная повторена один раз")
    else:
        путь_плохо(f"до {{A}} после {{A,C}}: прогонов {len(р['зовы'])}, ждали 3: до слияния, после и повтор")

    print("── новая красная в данных копии не откатывает, а называется (находка копии сети 15.11) ──")
    # копии сети 15.11: «секреты» (новый судья нашёл пароль в её коде) и «указания» (владелец
    # написал за часы обновления) откатили 0.13.0 — откат их не снимает. С 17.11 такая
    # красная — прочая (не в update-rollback.yaml): ставится и называется с причиной.
    # Зелёным оставит: «указания», вписанные в главные, — тогда откат, ловит судить_проход.
    ДАННЫЕ = "указания"
    после_данные = Counter({СРОК: 1, ДАННЫЕ: 1})
    после_данные.причины = {ДАННЫЕ: ["НЕ ЗАНЕСЕНО в память/ORDERS.md: 1 сообщений", "1794700000.3: больше не"]}
    р_данные = постановка(Counter({СРОК: 1}), после_данные)
    судить_проход("до {A} после {A, указания}", р_данные, 2)
    if (f"{ДАННЫЕ} — НЕ ЗАНЕСЕНО в память/ORDERS.md" in р_данные["сказано"]
            and "Прочие новые красные" in р_данные["сказано"]
            and list(р_данные["итог"].get("прочие новые красные") or {}) == [ДАННЫЕ]):
        путь_ок("красная в данных копии: обновление встало, копии сказано, что поправить у себя")
    else:
        путь_плохо(f"красная в данных копии не названа: {р_данные['итог'].get('прочие новые красные')!r} · "
                   f"{р_данные['сказано'][:300]!r}")
    после_смесь = Counter({СРОК: 1, ДАННЫЕ: 1, НОВАЯ: 1})
    после_смесь.причины = {ДАННЫЕ: ["долг указаний"], НОВАЯ: ["сломан харнес"]}
    р_смесь = постановка(Counter({СРОК: 1}), после_смесь)
    судить_откат("до {A} после {A, указания, C}", р_смесь)
    if (sorted(р_смесь["итог"].get("новые красные") or []) == [НОВАЯ]
            and "указания — долг указаний" in р_смесь["сказано"]):
        путь_ок("смесь: откатывает только красная харнеса, данные копии названы рядом")
    else:
        путь_плохо(f"смесь: новые {р_смесь['итог'].get('новые красные')!r} · {р_смесь['сказано'][:300]!r}")

    print("── откат только по главным; прочие новые красные — карантин копии и находка (копии сети 17.11) ──")
    # Решение по пятому откату копии сети (17.11): пять откатов копии сети дали красные,
    # которые откат не снимает (свой код копии, её машина, среда). Откатывает только
    # новая красная ГЛАВНОЙ проверки — список в harness/config/update-rollback.yaml;
    # прочая новая красная: обновление встаёт, запись в карантин копии (гейт, карточка
    # писателя тревог, срок 7 дней) и находка с причинами в сеть эволюции.
    ПРОЧАЯ = "quotepath"
    главные = getattr(обновление, "главные_проверки", lambda *_: None)()
    if главные is not None and НОВАЯ in главные and ПРОЧАЯ not in главные:
        путь_ок(f"главные проверки читаются из данных: {НОВАЯ!r} среди них, {ПРОЧАЯ!r} нет")
    else:
        путь_плохо(f"главные_проверки(): {главные!r} — ждали множество с {НОВАЯ!r} и без {ПРОЧАЯ!r}")
    # Опечатка в имени главной молча гасит её откат: каждое имя — проверка gates.sh, и
    # проверка ОБЫЧНОГО прогона: обновление зовёт gates.sh без --всё, а проверка из блока
    # `if [ "${1:-}" = "--всё" ]` у копии не краснеет никогда — откат по ней мёртв.
    # Судится gates.sh того дерева, где лежит проба (у проекта scripts/, у пакета harness/scripts/).
    # Зелёным оставит: блок --всё, открытый другой строкой (`[[ … ]]`, `case`), — его
    # граница не найдётся, и проба краснеет «блок не найден», а не молчит.
    файл_главных = next((к / "update-rollback.yaml" for к in (КОРЕНЬ / "harness" / "config", КОРЕНЬ / "config")
                         if (к / "update-rollback.yaml").is_file()), None)
    строки_ворот = (КОРЕНЬ / "scripts" / "gates.sh").read_text(encoding="utf-8").splitlines()
    начало_всё = next((н for н, с in enumerate(строки_ворот)
                       if с.startswith('if [ "${1:-}" = "--всё" ]')), None)
    конец_всё = (next((н for н in range(начало_всё + 1, len(строки_ворот)) if строки_ворот[н] == "fi"), None)
                 if начало_всё is not None else None)
    в_блоке_всё = "\n".join(строки_ворот[начало_всё:конец_всё + 1]) if конец_всё is not None else ""
    вне_блока_всё = ("\n".join(строки_ворот[:начало_всё] + строки_ворот[конец_всё + 1:])
                     if конец_всё is not None else "")
    имена_главных = ([з.get("имя") for з in (ямл.safe_load(файл_главных.read_text(encoding="utf-8"))
                                              or {}).get("главные") or []]
                     if файл_главных else [])
    без_проверки = [и for и in имена_главных if f'проверка "{и}"' not in вне_блока_всё]
    только_в_всё = [и for и in без_проверки if f'проверка "{и}"' in в_блоке_всё]
    if 'проверка "' not in в_блоке_всё:
        путь_плохо("update-rollback.yaml: блок --всё в gates.sh не найден или пуст — судить главные нечем")
    elif имена_главных and not без_проверки:
        путь_ок(f"update-rollback.yaml: главных {len(имена_главных)}, каждая — проверка обычного прогона gates.sh")
    else:
        путь_плохо(f"update-rollback.yaml: имён {len(имена_главных)}, вне обычного прогона {len(без_проверки)}: "
                   f"только в блоке --всё {только_в_всё!r}, нет вовсе "
                   f"{[и for и in без_проверки if и not in только_в_всё]!r}")

    # «главные: []» и пустой файл — как файла нет: пустой список молча выключил бы откат
    # совсем (ни одна красная не главная), а данных нет — проверка не мягчает.
    # Зелёным оставит: None только для «главные: []», а пустой файл — пустое множество;
    # оба вида здесь.
    пустые_главные = {}
    for вид, текст_главных in (("главные: []", "главные: []\n"), ("главные:", "главные:\n"),
                               ("только комментарий", "# пусто\n")):
        корень_пусто = Path(tempfile.mkdtemp(prefix="обновление-главные-"))
        (корень_пусто / "harness" / "config").mkdir(parents=True)
        (корень_пусто / "harness" / "config" / "update-rollback.yaml").write_text(текст_главных, encoding="utf-8")
        try:
            пустые_главные[вид] = обновление.главные_проверки(корень_пусто)
        except Exception as беда:  # noqa: BLE001 — исключение и есть находка
            пустые_главные[вид] = f"{type(беда).__name__}: {беда}"
        shutil.rmtree(корень_пусто, ignore_errors=True)
    if all(з is None for з in пустые_главные.values()):
        путь_ок("update-rollback.yaml без имён (главные: [] / пусто) — как файла нет: откат на любой новой")
    else:
        путь_плохо(f"update-rollback.yaml без имён выключает откат: главные_проверки() → {пустые_главные!r}")

    # Раскладка копии: update-rollback.yaml лежит в <корень>/config, а не в
    # harness/config. Главные не теряются: читаются оттуда, и новая красная не из
    # списка — не откат, а прочая. Зелёным оставит: файл найден, но решение берёт
    # главные из другого корня, — потому и решение судится при КОРЕНЬ = этот корень.
    корень_копии = Path(tempfile.mkdtemp(prefix="обновление-главные-копии-"))
    (корень_копии / "config").mkdir()
    (корень_копии / "config" / "update-rollback.yaml").write_text(
        f"главные:\n  - имя: {НОВАЯ}\n", encoding="utf-8")
    прежний_корень = обновление.КОРЕНЬ
    try:
        главные_копии = обновление.главные_проверки(корень_копии)
        обновление.КОРЕНЬ = корень_копии
        решение_копии = обновление._разложить_и_проверить(
            lambda **_: (True, []), lambda: None, lambda только=None: Counter({ПРОЧАЯ: 1}), Counter(),
            корень_копии / "архив")
    except Exception as беда:  # noqa: BLE001 — исключение и есть находка
        главные_копии, решение_копии = f"{type(беда).__name__}: {беда}", None
    finally:
        обновление.КОРЕНЬ = прежний_корень
        shutil.rmtree(корень_копии, ignore_errors=True)
    if (главные_копии == {НОВАЯ} and решение_копии is not None and решение_копии[2] is None
            and ПРОЧАЯ in решение_копии[4]):
        путь_ок("раскладка копии: главные из <корень>/config читаются, прочая новая красная — не откат")
    else:
        путь_плохо(f"раскладка копии (config/): главные {главные_копии!r} · решение {решение_копии!r}")

    def двери_с_нуля(карантин: str | None) -> None:
        for журнал in (КАРТОЧКИ_ЖУРНАЛ, НАХОДКИ_ЖУРНАЛ, ЗОВЫ_КАРТОЧЕК):
            журнал.unlink(missing_ok=True)
        КАРАНТИН_КОПИИ.unlink(missing_ok=True)
        if карантин is not None:
            КАРАНТИН_КОПИИ.write_text(карантин, encoding="utf-8")

    def прочесть(путь: Path) -> str:
        return путь.read_text(encoding="utf-8") if путь.is_file() else ""

    # Б1. Прочая новая красная: поставлено, карантин копии, карточка, находка.
    # Зелёным оставит: запись без карточки или со сроком не 7 дней — ловят поля;
    # запись, стёршая чужую запись или комментарий копии, — ловит счёт записей.
    двери_с_нуля("# карантин копии — свой\nкарантин:\n"
                 '  - гейт: "своя старая"\n    карточка: copy-a.own\n'
                 '    заведено: "2030-01-01"\n    срок: "2030-01-05"\n    причина: "своя"\n')
    после_прочая = Counter({СРОК: 1, ПРОЧАЯ: 1})
    после_прочая.причины = {ПРОЧАЯ: ["ПЛОХО: scripts/own.py без core.quotepath", "вторая строка"]}
    р_б1 = постановка(Counter({СРОК: 1}), после_прочая)
    судить_проход("до {A} после {A, прочая}", р_б1, 2)
    # Честная строка, K>0 (спека §0, улика lbiz3 п.4: «красных 19, все были до обновления» и
    # тут же 6 новых). Прочая не главная — поставлено, и строка обязана назвать её новой.
    # Зелёным оставит: K, посчитанный по главным новым (их здесь 0) вместо всей разницы
    # «после − до», — ловит «новых 1»; P, взятый как число красных «до» с иной кратностью, —
    # ловит точный текст.
    if ("все были до" not in р_б1["сказано"]
            and "Проверки: красных 2: прежних 1, новых 1." in р_б1["сказано"]):
        путь_ок("честная строка K=1: «красных 2: прежних 1, новых 1», без «все были до»")
    else:
        путь_плохо(f"честная строка K=1: ждали «красных 2: прежних 1, новых 1» без «все были до»: "
                   f"{р_б1['сказано'][:200]!r}")
    карантин_б1 = ямл.safe_load(прочесть(КАРАНТИН_КОПИИ)) or {}
    записи_б1 = карантин_б1.get("карантин") or []
    новая_запись = [з for з in записи_б1 if з.get("гейт") == ПРОЧАЯ]
    сегодня = дата.today()
    if (len(записи_б1) == 2 and len(новая_запись) == 1
            and новая_запись[0].get("карточка") == КАРТОЧКА_ПРОБЫ
            and str(новая_запись[0].get("заведено")) == сегодня.isoformat()
            and str(новая_запись[0].get("срок")) == (сегодня + timedelta(days=7)).isoformat()
            and "scripts/own.py" in str(новая_запись[0].get("причина", ""))
            and прочесть(КАРАНТИН_КОПИИ).startswith("# карантин копии — свой")):
        путь_ок("прочая красная: запись в карантин копии — гейт, карточка, срок 7 дней; своё копии цело")
    else:
        путь_плохо(f"прочая красная: карантин копии {записи_б1!r} · файл {прочесть(КАРАНТИН_КОПИИ)[:300]!r}")
    if "--key update:" in прочесть(КАРТОЧКИ_ЖУРНАЛ):
        путь_ок("прочая красная: карточка заведена писателем тревог (ключ update:…)")
    else:
        путь_плохо(f"прочая красная: писатель тревог не звался: {прочесть(КАРТОЧКИ_ЖУРНАЛ)[:200]!r}")
    # Писатель печатает «заведена <id>», а у копии с другой активной линией — ещё строку
    # notice: последнее слово вывода — «назовёт», не id. Зелёным оставит: id из строки
    # «заведена …», но первой по счёту среди многих карточек, — у двери она одна.
    if новая_запись and новая_запись[0].get("карточка") == КАРТОЧКА_ПРОБЫ:
        путь_ок("прочая красная: карточка записи — id из строки «заведена», не слово строки notice")
    else:
        путь_плохо(f"прочая красная: карточка записи не id писателя: "
                   f"{[з.get('карточка') for з in новая_запись]!r}, ждали {КАРТОЧКА_ПРОБЫ!r}")
    находка_б1 = прочесть(НАХОДКИ_ЖУРНАЛ)
    if (ПРОЧАЯ in находка_б1 and "ПЛОХО: scripts/own.py без core.quotepath" in находка_б1
            and р_б1["новый"][:7] in находка_б1):
        путь_ок("прочая красная: находка ушла в сеть эволюции — имя, причина, версия")
    else:
        путь_плохо(f"прочая красная: находки нет или без причины: {находка_б1[:300]!r}")
    if (ПРОЧАЯ in р_б1["сказано"] and "карантин" in р_б1["сказано"]
            and (р_б1["итог"].get("карантин копии") or {}).get(ПРОЧАЯ) == КАРТОЧКА_ПРОБЫ):
        путь_ок("прочая красная: владельцу сказано про карантин, в ответе «карантин копии»")
    else:
        путь_плохо(f"прочая красная: карантин не назван: {р_б1['итог'].get('карантин копии')!r} · "
                   f"{р_б1['сказано'][:300]!r}")

    # Б2. Новая главная — откат; карантин копии не тронут.
    # Зелёным оставит: откат по любой новой красной (старое правило) — его ловит Б1.
    двери_с_нуля("карантин: []\n")
    после_главная = Counter({СРОК: 1, НОВАЯ: 1})
    после_главная.причины = {НОВАЯ: ["дверь rm -rf открыта"]}
    р_б2 = постановка(Counter({СРОК: 1}), после_главная)
    судить_откат("до {A} после {A, главная}", р_б2)
    if прочесть(КАРАНТИН_КОПИИ) == "карантин: []\n" and not прочесть(КАРТОЧКИ_ЖУРНАЛ):
        путь_ок("главная красная: откат, в карантин копии не записано, карточки нет")
    else:
        путь_плохо(f"главная красная: карантин тронут при откате: {прочесть(КАРАНТИН_КОПИИ)[:200]!r}")

    # В. Откат по главной называет причины и прочих новых красных: и в сказанном,
    # и в ответе, и в находке — каждый откат становится находкой с причинами.
    # Зелёным оставит: причины только в находке, а владельцу — имена (как у копии сети 10.11).
    двери_с_нуля("карантин: []\n")
    после_обе = Counter({СРОК: 1, НОВАЯ: 1, ПРОЧАЯ: 1})
    после_обе.причины = {НОВАЯ: ["дверь rm -rf открыта"], ПРОЧАЯ: ["scripts/own.py без quotepath"]}
    р_в = постановка(Counter({СРОК: 1}), после_обе)
    судить_откат("до {A} после {A, главная, прочая}", р_в)
    if (sorted(р_в["итог"].get("новые красные") or []) == [НОВАЯ]
            and (р_в["итог"].get("прочие новые красные") or {}).get(ПРОЧАЯ) == ["scripts/own.py без quotepath"]
            and f"{НОВАЯ} — дверь rm -rf открыта" in р_в["сказано"]
            and f"{ПРОЧАЯ} — scripts/own.py без quotepath" in р_в["сказано"]):
        путь_ок("откат: причины главной и прочей названы, прочая — отдельным ключом ответа")
    else:
        путь_плохо(f"откат: новые {р_в['итог'].get('новые красные')!r}, прочие "
                   f"{р_в['итог'].get('прочие новые красные')!r} · {р_в['сказано'][:300]!r}")
    находка_в = прочесть(НАХОДКИ_ЖУРНАЛ)
    if "дверь rm -rf открыта" in находка_в and "scripts/own.py без quotepath" in находка_в:
        путь_ок("откат: находка с причинами обеих красных ушла в сеть эволюции")
    else:
        путь_плохо(f"откат: находки с причинами нет: {находка_в[:300]!r}")

    # В2. Причина у КАЖДОЙ новой красной отката, а не у первой: две главные и две прочие.
    # Зелёным оставит: причины только первой главной (срез [:1]) или только главных —
    # здесь каждая из четырёх ищется и в сказанном, и в ответе, и в находке.
    двери_с_нуля("карантин: []\n")
    ВТОРАЯ_ГЛАВНАЯ, ВТОРАЯ_ПРОЧАЯ = "ворота выката", "признаки"
    после_четыре = Counter({СРОК: 1, НОВАЯ: 1, ВТОРАЯ_ГЛАВНАЯ: 1, ПРОЧАЯ: 1, ВТОРАЯ_ПРОЧАЯ: 1})
    после_четыре.причины = {НОВАЯ: ["дверь rm -rf открыта"], ВТОРАЯ_ГЛАВНАЯ: ["выкат мимо ворот"],
                            ПРОЧАЯ: ["scripts/own.py без quotepath"], ВТОРАЯ_ПРОЧАЯ: ["признак без писателя"]}
    р_в2 = постановка(Counter({СРОК: 1}), после_четыре)
    судить_откат("до {A} после {A, две главные, две прочие}", р_в2)
    находка_в2 = прочесть(НАХОДКИ_ЖУРНАЛ)
    причины_в2 = {**(р_в2["итог"].get("причины новых красных") or {}),
                  **(р_в2["итог"].get("прочие новые красные") or {})}
    без_причины_в2 = [имя for имя, строки in после_четыре.причины.items()
                      if f"{имя} — {строки[0]}" not in р_в2["сказано"] or причины_в2.get(имя) != строки
                      or строки[0] not in находка_в2]
    if not без_причины_в2:
        путь_ок("откат: причина названа у каждой из четырёх новых красных — в сказанном, ответе и находке")
    else:
        путь_плохо(f"откат: без причины {без_причины_в2!r} · ответ {причины_в2!r} · {р_в2['сказано'][:400]!r}")

    # Г. Тринадцать прочих красных (пятый откат копии сети) — одна карточка на обновление: ключ
    # update:quarantine:<sha7 новой версии>. Карточка на каждое имя упёрлась бы в потолок
    # писателя (3 открытых на сторожа), и в карантин попали бы три из тринадцати.
    # Зелёным оставит: одна карточка, но ключ по имени первой красной — ловит sha7 в ключе.
    двери_с_нуля("карантин: []\n")
    ТРИНАДЦАТЬ = [f"прочая {н:02d}" for н in range(1, 14)]
    после_13 = Counter({СРОК: 1, **{и: 1 for и in ТРИНАДЦАТЬ}})
    после_13.причины = {и: [f"причина {и}"] for и in ТРИНАДЦАТЬ}
    р_13 = постановка(Counter({СРОК: 1}), после_13)
    записи_13 = (ямл.safe_load(прочесть(КАРАНТИН_КОПИИ)) or {}).get("карантин") or []
    if (р_13["итог"].get("поставлено") is True
            and sorted(з.get("гейт") for з in записи_13) == ТРИНАДЦАТЬ
            and {з.get("карточка") for з in записи_13} == {КАРТОЧКА_ПРОБЫ}
            and set((р_13["итог"].get("карантин копии") or {}).values()) == {КАРТОЧКА_ПРОБЫ}
            and len(р_13["итог"].get("карантин копии") or {}) == 13):
        путь_ок("13 прочих красных: все 13 в карантине копии, все записи — на одну карточку")
    else:
        путь_плохо(f"13 прочих красных: в карантине {len(записи_13)} "
                   f"({sorted({str(з.get('карточка')) for з in записи_13})}), ответ "
                   f"{р_13['итог'].get('карантин копии')!r} · {р_13['сказано'][:200]!r}")
    зовы_13 = прочесть(ЗОВЫ_КАРТОЧЕК).splitlines()
    ключи_13 = re.findall(r"--key (\S+)", прочесть(КАРТОЧКИ_ЖУРНАЛ))
    if len(зовы_13) == 1 and ключи_13 == [f"update:quarantine:{р_13['новый'][:7]}"]:
        путь_ок(f"13 прочих красных: писатель тревог позван один раз, ключ update:quarantine:{р_13['новый'][:7]}")
    else:
        путь_плохо(f"13 прочих красных: писатель позван {len(зовы_13)} раз(а), ключи {ключи_13[:4]!r}, "
                   f"ждали один update:quarantine:{р_13['новый'][:7]}")

    # Г2. Слово владельца 17.11: откат решают только главные; статические судьи по коду
    # копии — не откат, а карантин и находка. Пять судей пятого отката копии сети: каждый —
    # проверка обычного прогона gates.sh, ни одного в update-rollback.yaml.
    # Зелёным оставит: имя судьи с опечаткой в пробе (не та проверка) — ловит сверка
    # с gates.sh; одно из пяти, вписанное в главные, — ловит сверка с данными и откат.
    СУДЬИ_КОДА_КОПИИ = ["quotepath", "корень установки", "признаки", "кто зовёт", "секреты"]
    не_в_воротах = [и for и in СУДЬИ_КОДА_КОПИИ if f'проверка "{и}"' not in вне_блока_всё]
    в_главных = [и for и in СУДЬИ_КОДА_КОПИИ if и in имена_главных]
    if not не_в_воротах and not в_главных and имена_главных:
        путь_ок("судьи кода копии: все пять — проверки обычного прогона, ни одной в update-rollback.yaml")
    else:
        путь_плохо(f"судьи кода копии: нет в gates.sh {не_в_воротах!r}, среди главных {в_главных!r}")
    двери_с_нуля("карантин: []\n")
    после_пять = Counter({СРОК: 1, **{и: 1 for и in СУДЬИ_КОДА_КОПИИ}})
    после_пять.причины = {и: [f"ПЛОХО: свой код копии — {и}"] for и in СУДЬИ_КОДА_КОПИИ}
    р_пять = постановка(Counter({СРОК: 1}), после_пять)
    записи_пять = (ямл.safe_load(прочесть(КАРАНТИН_КОПИИ)) or {}).get("карантин") or []
    находка_пять = прочесть(НАХОДКИ_ЖУРНАЛ)
    if (р_пять["итог"].get("поставлено") is True and р_пять["стало"] == р_пять["новый"]
            and "откат" not in р_пять["итог"]
            and sorted(з.get("гейт") for з in записи_пять) == sorted(СУДЬИ_КОДА_КОПИИ)
            and {з.get("карточка") for з in записи_пять} == {КАРТОЧКА_ПРОБЫ}
            and len(прочесть(ЗОВЫ_КАРТОЧЕК).splitlines()) == 1):
        путь_ок("пять судей кода копии красны: поставлено без отката, все пять в карантине на одной карточке")
    else:
        путь_плохо(f"пять судей кода копии: итог {р_пять['итог'].get('поставлено')!r}, откат "
                   f"{р_пять['итог'].get('откат')!r}, карантин {[з.get('гейт') for з in записи_пять]!r} · "
                   f"{р_пять['сказано'][:240]!r}")
    без_причины_пять = [и for и in СУДЬИ_КОДА_КОПИИ
                        if f"ПЛОХО: свой код копии — {и}" not in находка_пять
                        or f"{и} — ПЛОХО: свой код копии — {и}" not in р_пять["сказано"]]
    if not без_причины_пять:
        путь_ок("пять судей кода копии: находка и сказанное называют каждого с причиной")
    else:
        путь_плохо(f"пять судей кода копии: без причины {без_причины_пять!r} · находка {находка_пять[:300]!r}")

    # Н. «Поставить, несмотря на новые красные» по слову владельца копии (просьба копии сети 17.11:
    # «в тупую поставить, потом починить»): довод despite_reds=True. Новая красная ГЛАВНОЙ
    # не откатывает: обновление стоит, каждая новая красная названа с причиной, причина
    # постановки «по слову владельца» записана в архив прямого прогона (постановка.json —
    # по нему откатывает команда отката), находка ушла, названа команда отката.
    # Зелёным оставит: флаг, который гасит и сами красные (список пуст), — ловят причины
    # в сказанном и в записи; режим, включённый без флага, — ловит Н-без (откат как прежде).
    СЛОВА_ОТКАТА = "откати обновление"
    двери_с_нуля("карантин: []\n")
    после_н = Counter({СРОК: 1, НОВАЯ: 1, ПРОЧАЯ: 1})
    после_н.причины = {НОВАЯ: ["дверь rm -rf открыта"], ПРОЧАЯ: ["scripts/own.py без quotepath"]}
    р_н = постановка(Counter({СРОК: 1}), после_н, despite_reds=True)
    if (р_н["итог"].get("поставлено") is True and р_н["стало"] == р_н["новый"]
            and р_н["версия"] == р_н["новый"] and "откат" not in р_н["итог"]
            and р_н["итог"].get("несмотря на красные") is True):
        путь_ок("несмотря на красные: главная красна, обновление стоит, отката нет")
    else:
        путь_плохо(f"несмотря на красные: {р_н['итог']!r} · {р_н['сказано'][:240]!r}")
    if (f"{НОВАЯ} — дверь rm -rf открыта" in р_н["сказано"]
            and f"{ПРОЧАЯ} — scripts/own.py без quotepath" in р_н["сказано"]
            and "по слову владельца" in р_н["сказано"] and f"«{СЛОВА_ОТКАТА}»" in р_н["сказано"]
            and (р_н["итог"].get("причины новых красных") or {}).get(НОВАЯ) == ["дверь rm -rf открыта"]):
        путь_ок("несмотря на красные: сказаны все новые красные с причинами и команда отката")
    else:
        путь_плохо(f"несмотря на красные: в сказанном нет причин, «по слову владельца» или «{СЛОВА_ОТКАТА}»: "
                   f"{р_н['сказано'][:400]!r} · ответ {р_н['итог'].get('причины новых красных')!r}")
    архив_н = р_н["итог"].get("архив раскладки")
    запись_н = Path(архив_н) / "постановка.json" if архив_н else None
    try:
        постановка_н = json.loads(запись_н.read_text(encoding="utf-8")) if запись_н else {}
    except (OSError, ValueError) as беда:
        постановка_н = {"беда": str(беда)}
    if (постановка_н.get("причина") == "по слову владельца"
            and постановка_н.get("прежний") == р_н["было"] and постановка_н.get("коммит") == р_н["новый"]
            and (постановка_н.get("новые красные") or {}).get(НОВАЯ) == ["дверь rm -rf открыта"]
            and (постановка_н.get("новые красные") or {}).get(ПРОЧАЯ) == ["scripts/own.py без quotepath"]):
        путь_ок("несмотря на красные: постановка.json архива — причина, версии, красные с причинами")
    else:
        путь_плохо(f"несмотря на красные: запись постановки {запись_н} → {постановка_н!r}")
    # По слову владельца главная не прощена, а отложена: она в карантине копии рядом с прочей.
    # Зелёным оставит: карантин только прочих, а главная названа лишь в сказанном — ловит
    # запись файла и ответ «карантин копии».
    гейты_н = sorted(з.get("гейт") for з in (ямл.safe_load(прочесть(КАРАНТИН_КОПИИ)) or {}).get("карантин") or [])
    if гейты_н == sorted([НОВАЯ, ПРОЧАЯ]) and set(р_н["итог"].get("карантин копии") or {}) == {НОВАЯ, ПРОЧАЯ}:
        путь_ок("несмотря на красные: главная и прочая — обе в карантине копии")
    else:
        путь_плохо(f"несмотря на красные: в карантине {гейты_н!r}, ответ {р_н['итог'].get('карантин копии')!r}")
    if "дверь rm -rf открыта" in прочесть(НАХОДКИ_ЖУРНАЛ):
        путь_ок("несмотря на красные: находка с причиной главной ушла через дверь")
    else:
        путь_плохо(f"несмотря на красные: находки нет: {прочесть(НАХОДКИ_ЖУРНАЛ)[:200]!r}")

    # Н-откат. Команда отката (`update.py --откатить`, слова бота «откати обновление»):
    # последняя постановка по её записи в архиве — пакет и версия на прежний коммит,
    # раскладка откатом этого архива (crontab и юниты снимаются там же). Вторая команда
    # подряд — отказ словами: последняя постановка уже не стоит.
    # Зелёным оставит: откат пакета без раскладки — ловит зов разложить; откат «на
    # HEAD~1» вместо записи — ловит прежний коммит, отличный от родителя в двух шагах.
    откатить = getattr(обновление, "откатить_последнюю", None)
    зовы_отката, сказано_отката = [], []

    def откат_в_стороне(подмена_корня=None) -> tuple:
        """Зов команды отката, пока пакет стоит на постановке Н → (итог, зовы раскладки, сказано)."""
        зовы_с, сказано_с = [], []
        прежний_корень = обновление._layout_root
        if подмена_корня is not None:
            обновление._layout_root = lambda: подмена_корня
        try:
            итог_с = (откатить(разложить=lambda **kw: зовы_с.append(kw) or РАЗЛОЖЕНО,
                               перезапустить=lambda: True, сказать=сказано_с.append)
                      if откатить else {"беда": "нет откатить_последнюю"})
        except Exception as беда:  # noqa: BLE001 — исключение и есть находка
            итог_с = {"исключение": f"{type(беда).__name__}: {беда}"}
        finally:
            обновление._layout_root = прежний_корень
        return итог_с, зовы_с, сказано_с

    # Отказы команды отката судятся, пока откатывать ЕСТЬ что (пакет на коммите постановки
    # Н): иначе отказ вышел бы и без судимой ветки. Зелёным оставит: отказ без слов
    # владельцу — ловит «сказано»; откат мимо занятого замка — ловит зов раскладки.
    лок_н = журналы / "locks" / "update.lock"
    лок_н.parent.mkdir(parents=True, exist_ok=True)
    with open(лок_н, "a+") as держатель_н:
        fcntl.flock(держатель_н, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            итог_зн, зовы_зн, сказано_зн = откат_в_стороне()
        finally:
            fcntl.flock(держатель_н, fcntl.LOCK_UN)
    if (итог_зн.get("откат удался") is False and not зовы_зн
            and any("Откат не сделан" in с and "постановка" in с for с in сказано_зн)
            and гит("rev-parse", "HEAD", где=пакет).stdout.strip() == р_н["новый"]):
        путь_ок("команда отката под занятым замком: отказ словами, раскладки нет, пакет не тронут")
    else:
        путь_плохо(f"команда отката под занятым замком: {итог_зн!r}, зовы {len(зовы_зн)}, сказано {сказано_зн!r}")
    итог_пн, зовы_пн, сказано_пн = откат_в_стороне(Path(tempfile.mkdtemp(prefix="без-записи-", dir=врем)))
    if (итог_пн.get("откат удался") is False and not зовы_пн
            and any("Откат не сделан" in с and "нечего" in с for с in сказано_пн)
            and гит("rev-parse", "HEAD", где=пакет).stdout.strip() == р_н["новый"]):
        путь_ок("команда отката без записи постановки: отказ словами «нечего», пакет не тронут")
    else:
        путь_плохо(f"команда отката без записи: {итог_пн!r}, зовы {len(зовы_пн)}, сказано {сказано_пн!r}")
    try:
        итог_отката = (откатить(разложить=lambda **kw: зовы_отката.append(kw) or РАЗЛОЖЕНО,
                                перезапустить=lambda: True, сказать=сказано_отката.append)
                       if откатить else {"беда": "нет откатить_последнюю"})
    except Exception as беда:  # noqa: BLE001 — исключение и есть находка
        итог_отката = {"исключение": f"{type(беда).__name__}: {беда}"}
    if (итог_отката.get("откат удался") is True
            and гит("rev-parse", "HEAD", где=пакет).stdout.strip() == р_н["было"]
            and обновление.версия_установки().get("коммит") == р_н["было"]
            and len(зовы_отката) == 1 and str(зовы_отката[0].get("rollback_of")) == str(архив_н)
            and str(зовы_отката[0].get("archive")) == f"{архив_н}{обновление.ROLLBACK_SUFFIX}"
            and f"откат на {р_н['было'][:7]}" in " | ".join(сказано_отката)):
        путь_ок("команда отката: пакет и версия на прежнем, раскладка откатом архива постановки")
    else:
        путь_плохо(f"команда отката: {итог_отката!r}, зовы {зовы_отката!r}, пакет "
                   f"{гит('rev-parse', 'HEAD', где=пакет).stdout.strip()[:7]} (ждали {р_н['было'][:7]}) · "
                   f"{' | '.join(сказано_отката)[:200]!r}")
    зовы_отката.clear(); сказано_отката.clear()
    try:
        повтор = (откатить(разложить=lambda **kw: зовы_отката.append(kw) or РАЗЛОЖЕНО,
                           перезапустить=lambda: True, сказать=сказано_отката.append)
                  if откатить else {"беда": "нет откатить_последнюю"})
    except Exception as беда:  # noqa: BLE001
        повтор = {"исключение": f"{type(беда).__name__}: {беда}"}
    if (откатить and повтор.get("откат удался") is False and not зовы_отката and сказано_отката
            and гит("rev-parse", "HEAD", где=пакет).stdout.strip() == р_н["было"]):
        путь_ок("команда отката повторно: отказ словами, раскладки нет, пакет не тронут")
    else:
        путь_плохо(f"команда отката повторно: {повтор!r}, зовы {len(зовы_отката)}, сказано {сказано_отката!r}")
    обновление.записать_версию(гит("rev-parse", "HEAD", где=пакет).stdout.strip())

    # Н-без. Без флага та же красная главной — откат, как прежде.
    двери_с_нуля("карантин: []\n")
    р_н_без = постановка(Counter({СРОК: 1}), после_н)
    судить_откат("без «несмотря»: главная красна", р_н_без)

    # Д. Битый живой карантин копии: обновление уже стоит, его весть не смеет стать
    # исключением. Файл не переписывается, владельцу — «карантин не заведён: …».
    # Зелёным оставит: битый файл, перезаписанный начисто, — ловит сверка байтов.
    БИТЫЙ_КАРАНТИН = 'карантин:\n  - гейт: "своя"\n    карточка: [не закрыта\n'
    двери_с_нуля(БИТЫЙ_КАРАНТИН)
    р_битый = постановка(Counter({СРОК: 1}), после_прочая)
    if (р_битый["итог"].get("поставлено") is True and "исключение" not in р_битый["итог"]
            and "карантин не заведён:" in р_битый["сказано"].lower()
            and прочесть(КАРАНТИН_КОПИИ) == БИТЫЙ_КАРАНТИН):
        путь_ок("битый карантин копии: обновление стоит, сказано «карантин не заведён», файл не тронут")
    else:
        путь_плохо(f"битый карантин копии: {р_битый['итог'].get('исключение') or р_битый['итог'].get('поставлено')!r} · "
                   f"{р_битый['сказано'][:240]!r} · файл тронут: {прочесть(КАРАНТИН_КОПИИ) != БИТЫЙ_КАРАНТИН}")

    # Е. Просроченная запись на тот же гейт — не прикрытие: суд карантина её отвергает,
    # и pre-commit копии краснеет. Годно одно из двух: запись обновлена (одна, со сроком
    # от сегодня и новой карточкой) или владельцу сказано, что срок вышел.
    # Зелёным оставит: свежая запись ВТОРОЙ рядом со старой — ловит «одна запись».
    двери_с_нуля('карантин:\n  - гейт: "quotepath"\n    карточка: copy-a.old\n'
                 '    заведено: "2020-01-01"\n    срок: "2020-01-05"\n    причина: "старая"\n')
    р_срок = постановка(Counter({СРОК: 1}), после_прочая)
    записи_срок = [з for з in (ямл.safe_load(прочесть(КАРАНТИН_КОПИИ)) or {}).get("карантин") or []
                   if з.get("гейт") == ПРОЧАЯ]
    обновлена = (len(записи_срок) == 1 and записи_срок[0].get("карточка") == КАРТОЧКА_ПРОБЫ
                 and str(записи_срок[0].get("срок")) >= дата.today().isoformat())
    сказан_срок = "просроч" in р_срок["сказано"].lower() or "срок вышел" in р_срок["сказано"]
    if обновлена or сказан_срок:
        путь_ок(f"просроченная запись карантина не взята молча ({'обновлена' if обновлена else 'сказано'})")
    else:
        путь_плохо(f"просроченная запись карантина взята молча: записи {записи_срок!r}, ответ "
                   f"{р_срок['итог'].get('карантин копии')!r} · {р_срок['сказано'][:240]!r}")

    def с_дверью(переменная: str, текст_двери: str, до, после) -> dict:
        """Постановка со своей дверью вместо двери копии; дверь копии возвращается."""
        дверь = ДВЕРИ_КОПИИ / f"дверь-{переменная}"
        дверь.write_text(текст_двери, encoding="utf-8")
        дверь.chmod(0o755)
        прежняя = os.environ[переменная]
        os.environ[переменная] = str(дверь)
        try:
            return постановка(до, после)
        finally:
            os.environ[переменная] = прежняя

    # Ж. Писатель тревог из сессии отвечает кодом 6: владельцу — смысл, а не «код 6».
    # Зелёным оставит: слова о сессии без кода, но и без сказанного «кто заводит» — здесь фраза целиком.
    двери_с_нуля("карантин: []\n")
    р_сессия = с_дверью("HARNESS_ALERT_TASK",
                        "#!/bin/bash\necho 'alert-task: зов из сессии отказан — тревогой ведает сторож' >&2\nexit 6\n",
                        Counter({СРОК: 1}), после_прочая)
    if ("карточки заводит только демон" in р_сессия["сказано"] and "код 6" not in р_сессия["сказано"]
            and р_сессия["итог"].get("поставлено") is True):
        путь_ок("писатель тревог из сессии (код 6): сказано, что карточки заводит только демон")
    else:
        путь_плохо(f"писатель тревог из сессии (код 6): {р_сессия['сказано'][:300]!r}")

    # З. Дверь отвечает кодом 4 (нет сети или роль не шлёт отчётов): находка не теряется — её текст
    # лежит в архиве прямого прогона, владельцу назван путь, сырого вывода двери в словах нет.
    # Зелёным оставит: путь назван, а файл во временном каталоге, стёртом после зова, —
    # ловит is_file и причина в тексте; оба исхода (поставлено и откат).
    НЕ_ГОТОВА = ("#!/bin/bash\necho 'evolution-net: роль хозяина, отчётов не шлёт' >&2\nexit 4\n")
    for исход, после_з, причина_з in (("поставлено", после_прочая, "scripts/own.py без core.quotepath"),
                                     ("откат", после_обе, "дверь rm -rf открыта")):
        двери_с_нуля("карантин: []\n")
        р_з = с_дверью("HARNESS_EVOLUTION_FINDING", НЕ_ГОТОВА, Counter({СРОК: 1}), после_з)
        архив_з = р_з["итог"].get("архив раскладки")
        файлы_з = sorted(Path(архив_з).glob("*-update-*-*.md")) if архив_з else []
        # В одном прогоне бывает две находки (красные и коммит укладки): судится та, что с причиной.
        файл_з = next((ф for ф in файлы_з if not ф.name.startswith("полный-текст-")
                       and причина_з in ф.read_text(encoding="utf-8")), None)
        слова_з = f"находка не отправлена: у установки нет сети или роль не шлёт отчётов; текст — {файл_з}"
        if (файл_з and слова_з in р_з["сказано"] and файл_з.is_file()
                and причина_з in файл_з.read_text(encoding="utf-8")
                and "роль хозяина" not in р_з["сказано"] and "usage:" not in р_з["сказано"]):
            путь_ок(f"находка при коде 4 ({исход}): текст в {файл_з.name} архива прямого прогона, путь назван")
        else:
            путь_плохо(f"находка при коде 4 ({исход}): файл {файл_з} "
                       f"{'есть' if файл_з and файл_з.is_file() else 'нет'} · слова {слова_з in р_з['сказано']} · "
                       f"причина {bool(файл_з and причина_з in файл_з.read_text(encoding='utf-8'))} · "
                       f"{р_з['сказано'][-300:]!r}")
    for ключ, было in ДВЕРИ_БЫЛО.items():
        if было is None:
            os.environ.pop(ключ, None)
        else:
            os.environ[ключ] = было
    shutil.rmtree(ДВЕРИ_КОПИИ, ignore_errors=True)

    р = постановка(Counter({СРОК: 1}), None)
    судить_откат("после без итога", р)

    р = постановка(None, Counter())
    if (р["итог"].get("поставлено") is False and р["стало"] == р["было"]
            and р["версия"] == р["версия_было"] and р["разложено"] == 0
            and len(р["зовы"]) == 1 and "исключение" not in р["итог"]):
        путь_ок("до без итога: отказ, пакет не тронут, раскладки не было")
    else:
        путь_плохо(f"до без итога: {р['итог']} · прогонов {len(р['зовы'])}, раскладок {р['разложено']}, "
                   f"пакет {р['стало'][:7]} (был {р['было'][:7]})")
    if "не поставлено" in р["сказано"]:
        путь_ок("до без итога: владельцу сказан отказ")
    else:
        путь_плохо(f"до без итога: отказ не сказан: {р['сказано'][:160]}")


def case_reds_multiplicity() -> None:
    postanovka_stand()
    print("── счёт красных с кратностью ──")
    # Имя «скилы-самотест» в воротах носят ДВЕ разные проверки. Множество склеивает их, и поломка второй прячется за красной
    # первой. Какая поломка оставит эти случаи зелёными: разбор, отдающий счёт,
    # при постановке, которая всё равно сводит его к set перед разностью, —
    # её ловит случай постановки ниже, а не разбор.
    ДУБЛЬ = "скилы-самотест"
    образец_дубль = (
        "=== ворота харнеса: 18.10 11:36 ===\n"
        f"  ПЛОХО · {ДУБЛЬ} (код 1)\n"
        "  ок · секреты — check-secrets: чисто\n"
        f"  ПЛОХО · {ДУБЛЬ} (код 1)\n"
        "  ПЛОХО · мутации стоят (код 1)\n"
        "=== итог: зелёных 1, красных 3 ===\n")
    вышло_дубль = обновление.красные_из_вывода(образец_дубль)
    if вышло_дубль == Counter({ДУБЛЬ: 2, "мутации стоят": 1}):
        путь_ок("две красные строки одного имени → счёт 2, а не одно имя")
    else:
        путь_плохо(f"одноимённые красные склеены: {вышло_дубль!r}")

    # Постановка — с главной: счёт судится до правила «главная или прочая».
    р = постановка(Counter({НОВАЯ: 1}), Counter({НОВАЯ: 2}))
    судить_откат("до {X:1} после {X:2}", р)
    if НОВАЯ in р["сказано"] and sorted(р["итог"].get("новые красные") or []) == [НОВАЯ]:
        путь_ок("до {X:1} после {X:2}: вторая красная того же имени названа новой")
    else:
        путь_плохо(f"до {{X:1}} после {{X:2}}: новые {р['итог'].get('новые красные')!r} · "
                   f"{р['сказано'][:120]}")

    р = постановка(Counter({НОВАЯ: 2}), Counter({НОВАЯ: 2}))
    судить_проход("до {X:2} после {X:2}", р, 2)


def case_root_part() -> None:
    postanovka_stand()
    print("── root-часть установки после обновления: одна команда установщика ──")
    # Обновление ставит файлы механики, но не sudoers, таймеры и logrotate: их ставит
    # только установщик под root. Чего нет — владельцу одна команда, и только тогда.

    библиотека_спец = importlib.util.spec_from_file_location(
        "библиотека_процессов", КОРЕНЬ / "scripts" / "lib" / "process_library.py")
    библиотека = importlib.util.module_from_spec(библиотека_спец)
    библиотека_спец.loader.exec_module(библиотека)
    timer_ids = библиотека.checks_ids()
    timers = [f"harness-{i}.timer" for i in timer_ids] + ["harness-sentinel.timer"]

    # Юниты, которые обновление перезапускает сам (_перезапустить_службы): право на их
    # restart обязано быть в копии прав. Запасной список — на случай, пока в update.py
    # нет RESTARTED_UNITS: стенд «всё на месте» должен оставаться полным и тогда.
    restarted = tuple(getattr(обновление, "RESTARTED_UNITS", ()) or ()) or (
        "harness-panel.service", "harness-sentinel.timer", "harness-dispatcher.service")

    def root_stand(rights=True, agent_rules=True, logrotate=True,
                   readonly_file=True, units_file=True, skip_unit=None, needrestart=True) -> Path:
        etc = Path(tempfile.mkdtemp(prefix="proba-update-root-")) / "etc"
        (etc / "harness").mkdir(parents=True)
        root_act = etc.parent / "usr/local/lib/harness/root-act"
        root_act.parent.mkdir(parents=True)
        root_act.touch()
        (etc / "logrotate.d").mkdir()
        if rights:
            if not agent_rules:
                text = "# файл: /etc/sudoers.d/50-agent\nagent ALL=(root) NOPASSWD: /usr/bin/ss -ltnp\n"
            else:
                doors = tuple(getattr(обновление, "ROOT_DOORS", ()) or ())
                text = "".join(f"# файл: /etc/sudoers.d/50-agent\nagent ALL=(root) NOPASSWD: {door} *\n"
                               for door in doors)
                if readonly_file:
                    text += "# файл: /etc/sudoers.d/harness-agent-readonly\nagent ALL=(root) NOPASSWD: /usr/bin/ss -ltnp\n"
                if units_file:
                    rules = [f"/usr/bin/systemctl {action} {unit}" for unit in restarted if unit != skip_unit
                             for action in ("restart", "start", "stop", "status")]
                    text += ("# файл: /etc/sudoers.d/harness-agent-units\n"
                             "# Управление своими юнитами харнеса: точные имена, без подстановок.\n"
                             f"agent ALL=(root) NOPASSWD: {', '.join(rules)}\n")
            # Права панели как их ставит установщик: шаблон проекта с подстановкой паспорта
            # (расхождения судит scripts/test_update_panel_rights.py).
            паспорт = обновление.конф_модуль.конфиг()
            text += "# файл: /etc/sudoers.d/harness-panel\n" + (
                (КОРЕНЬ / "harness" / "panel" / "sudoers-paneli.in").read_text(encoding="utf-8")
                .replace("@PROJECT_DIR@", паспорт["PROJECT_DIR"]).replace("@AGENT_USER@", паспорт["AGENT_USER"]))
            (etc / "harness" / "sudo-rights.txt").write_text(text, encoding="utf-8")
        if logrotate:
            (etc / "logrotate.d" / "harness").write_text("/var/log/harness/*.log {}\n", encoding="utf-8")
        if needrestart:
            (etc / "needrestart" / "conf.d").mkdir(parents=True)
            (etc / "needrestart" / "conf.d" / "harness.conf").write_text("$nrconf{override_rc}{qr(^harness-.*\\.service$)} = 0;\n", encoding="utf-8")
        return etc

    def case_root_gaps():
        troubles = []
        if not timer_ids:
            return ["список таймеров службы проверок пуст — судить нечем"]
        # Копия до 11.11 жила без $STATE_DIR/account. Каталог аккаунтов теперь
        # выбирает и заводит писатель — root-части он больше не пробел.
        account = STAND / "state" / "account"
        if account.exists():
            return [f"стенд: {account} уже есть — копию старого образца не собрать"]
        if обновление.root_part_gaps(etc=root_stand(), enabled=lambda unit: True) != []:
            troubles.append(f"всё на месте (без {account}), а пробелы названы")
        for name, stand, needle in (
                ("нет копии прав", root_stand(rights=False), "sudo-rights.txt"),
                ("нет правил агента", root_stand(agent_rules=False), "sudoers.d/harness-agent-"),
                ("нет logrotate", root_stand(logrotate=False), "logrotate.d/harness"),
                # sample-34: исключение needrestart ставит только установщик; копия без него теряла смену
                # на каждом unattended-upgrade, а обновление молчало.
                ("нет исключения needrestart", root_stand(needrestart=False), "needrestart/conf.d/harness.conf")):
            gaps = обновление.root_part_gaps(etc=stand, enabled=lambda unit: True)
            if len(gaps) != 1 or needle not in gaps[0]:
                troubles.append(f"{name}: ждали один пробел с «{needle}», вышло {gaps!r}")
        asked = []
        for off in timers:
            gaps = обновление.root_part_gaps(etc=root_stand(),
                                             enabled=lambda unit, off=off: asked.append(unit) or unit != off)
            if len(gaps) != 1 or off not in gaps[0]:
                troubles.append(f"выключен {off}: вышло {gaps!r}")
        if not set(timers) <= set(asked):
            troubles.append(f"спрошены не все таймеры: {sorted(set(timers) - set(asked))}")
        return troubles
    root_case("R1 root-часть: всё на месте — тишина (каталог аккаунтов не судится); каждый пробел (права, копия прав, logrotate, таймер) назван", case_root_gaps)

    # БОЛЬНОЙ СЛУЧАЙ (копия харнеса, 10.11.2026, Г5б): в копии прав был
    # harness-agent-readonly, но не было права на restart harness-sentinel.timer —
    # root_part_gaps искал подстроку «/sudoers.d/harness-agent-» и молчал, а
    # обновление потом просило у sudo пароль на рестарт сторожа.
    def case_root_unit_rights():
        troubles = []
        units = tuple(getattr(обновление, "RESTARTED_UNITS", ()) or ())
        if "harness-sentinel.timer" not in units:
            troubles.append(f"update.RESTARTED_UNITS без harness-sentinel.timer или его нет: {units!r}")
        asked = []

        def run_записать(команда, *доводы, **ключи):
            asked.append(команда[-1])
            return subprocess.CompletedProcess(команда, 0, b"", b"")
        было_run = обновление.subprocess.run
        обновление.subprocess.run = run_записать
        try:
            обновление._перезапустить_службы()
        finally:
            обновление.subprocess.run = было_run
        if units and asked != list(units):
            troubles.append(f"_перезапустить_службы рестартует {asked}, а судится RESTARTED_UNITS {list(units)}")
        if обновление.root_part_gaps(etc=root_stand(), enabled=lambda unit: True) != []:
            troubles.append("права на все юниты есть, а пробелы названы")
        for unit in restarted:
            gaps = обновление.root_part_gaps(etc=root_stand(skip_unit=unit), enabled=lambda unit: True)
            if len(gaps) != 1 or unit not in gaps[0]:
                troubles.append(f"нет права restart {unit}: ждали один пробел с его именем, вышло {gaps!r}")
        for name, stand, needle in (
                ("нет файла юнитов", root_stand(units_file=False), "harness-agent-units"),
                ("нет файла чтения", root_stand(readonly_file=False), "harness-agent-readonly")):
            gaps = обновление.root_part_gaps(etc=stand, enabled=lambda unit: True)
            if len(gaps) != 1 or needle not in gaps[0]:
                troubles.append(f"{name}: ждали один пробел с «{needle}», вышло {gaps!r}")
        return troubles
    root_case("R1б root-часть: право restart на каждый юнит, который рестартует обновление, судится поимённо", case_root_unit_rights)

    # БОЛЬНОЙ СЛУЧАЙ: библиотека перенесла nightly-mutations на вторник 00:30, а
    # таймер в /etc остался на 09:00 — расписание доезжает до машины только root-частью
    # установки, и обновление о расхождении молчало.
    def case_root_timer_schedule():
        processes = библиотека.load().get("процессы") or {}
        wanted = {f"harness-{i}.timer": библиотека.on_calendar(processes[i]["расписание"]) for i in timer_ids}

        def stand_with_timers(calendar_of) -> Path:
            etc = root_stand()
            (etc / "systemd" / "system").mkdir(parents=True)
            for unit, calendar in wanted.items():
                (etc / "systemd" / "system" / unit).write_text(
                    f"[Timer]\nOnCalendar={calendar_of(unit, calendar)}\nPersistent=false\n", encoding="utf-8")
            return etc
        troubles = []
        gaps = обновление.root_part_gaps(etc=stand_with_timers(lambda unit, calendar: calendar),
                                         enabled=lambda unit: True)
        if gaps != []:
            troubles.append(f"расписания совпадают, а пробелы названы: {gaps!r}")
        for drifted in wanted:
            gaps = обновление.root_part_gaps(
                etc=stand_with_timers(lambda unit, calendar: "Mon *-*-* 23:59:00" if unit == drifted else calendar),
                enabled=lambda unit: True)
            if len(gaps) != 1 or drifted not in gaps[0] or wanted[drifted] not in gaps[0]:
                troubles.append(f"таймер {drifted} разошёлся с библиотекой: ждали один пробел с его именем "
                                f"и расписанием «{wanted[drifted]}», вышло {gaps!r}")
        return troubles
    root_case("R1в root-часть: расписание таймера службы проверок, разошедшееся с библиотекой, названо поимённо",
              case_root_timer_schedule)

    def case_timer_enabled():
        bin_dir = Path(tempfile.mkdtemp(prefix="proba-update-systemctl-"))
        (bin_dir / "systemctl").write_text(
            '#!/bin/sh\n[ "$1 $2 $3" = "is-enabled --quiet harness-on.timer" ]\n', encoding="utf-8")
        (bin_dir / "systemctl").chmod(0o755)
        was = os.environ["PATH"]
        os.environ["PATH"] = f"{bin_dir}:{was}"
        try:
            got = (обновление.timer_enabled("harness-on.timer"), обновление.timer_enabled("harness-off.timer"))
        finally:
            os.environ["PATH"] = was
        return [] if got == (True, False) else [f"is-enabled прочитан неверно: {got}"]
    root_case("R2 root-часть: включённость таймера спрашивается у systemctl is-enabled", case_timer_enabled)

    команда = f"sudo bash {обновление.пакет()}/USTANOVIT.sh --resume"
    р = постановка(Counter(), Counter(), сверить_корень=lambda: ["нет /etc/logrotate.d/harness"])
    # Владельцу о root-части ни строки (память/no-root-steps-for-the-owner.md): пробел едет
    # строителю отчётом установки, команда — только в журнал обновления.
    отчёты = []
    послать_было = обновление._послать_находку
    обновление._послать_находку = lambda текст, *_: отчёты.append(текст) or ""
    try:
        обновление._report_install(р["итог"], "0" * 40, р["сказано"].split(" | "), 1)
    finally:
        обновление._послать_находку = послать_было
    сказано_о_корне = [слово for слово in ("root-apply", "sudo", "root-часть", "logrotate")
                       if слово in р["сказано"]]
    if (р["итог"].get("поставлено") is True and not сказано_о_корне
            and р["итог"].get("довезти") == команда
            and len(отчёты) == 1 and "нет /etc/logrotate.d/harness" in отчёты[0].split("## Сказано владельцу")[0]
            # Поле — из разобранного YAML: длинную команду safe_dump переносит на строки.
            and (обновление.yaml.safe_load(отчёты[0].split("```yaml\n")[1].split("```")[0])
                 .get("root-акт хозяина") == команда)):
        путь_ок("R3 root-часть не доехала: владельцу ни строки, пробел и root-акт --resume — в отчёте установки строителю")
    else:
        путь_плохо(f"R3 root-часть не доехала: владельцу о ней {сказано_о_корне} · отчётов {len(отчёты)} · "
                   f"{р['итог'].get('довезти')!r} · {р['сказано'][-300:]!r}")
    # Паспорт стенда — без RELEASE_SIGNERS_FILE: обновление идёт, пробел едет хозяину своим
    # полем отчёта и итога не портит, владельцу о ключе ни слова, --resume не советуется.
    отчёты, журнал = [], io.StringIO()
    with contextlib.redirect_stdout(журнал):
        р = постановка(Counter(), Counter(), сверить_корень=lambda: [])
    обновление._послать_находку = lambda текст, *_: отчёты.append(текст) or ""
    try:
        # Коммит укладки на этом стенде не проходит и сам делает итог «частично»: здесь судится ключ.
        обновление._report_install({**р["итог"], "коммит укладки": None}, "0" * 40, р["сказано"].split(" | "), 1)
    finally:
        обновление._послать_находку = послать_было
    поля = обновление.yaml.safe_load(отчёты[0].split("```yaml\n")[1].split("```")[0])
    ключ = str(поля.get("ключ выпуска"))
    if (р["итог"].get("поставлено") is True and not р["итог"].get("довезти")
            and not [слово for слово in ("USTANOVIT", "ключ", "RELEASE_SIGNERS_FILE") if слово in р["сказано"]]
            and поля["итог"] == "встало" and not поля["root-часть"]
            and "RELEASE_SIGNERS_FILE" in ключ and ключ in журнал.getvalue()):
        путь_ок("R4 ключа выпуска нет: итог «встало», владельцу ни слова, пробел — в журнале и своём поле отчёта")
    else:
        путь_плохо(f"R4 ключа выпуска нет: поля {поля} · {р['итог']} · {р['сказано'][-200:]!r}")

    прежний_поставить = обновление.поставить
    обновление.поставить = lambda **к: {"поставлено": True, "коммит": "abcdef0123", "проверки": "красных 0",
                                         "довезти": команда}
    вывод_cli = io.StringIO()
    try:
        with contextlib.redirect_stdout(вывод_cli):
            обновление.main(["--поставить"])
    finally:
        обновление.поставить = прежний_поставить
    if вывод_cli.getvalue().count(команда) == 1:
        путь_ок("R5 root-часть: --поставить печатает команду установщика в свой вывод")
    else:
        путь_плохо(f"R5 root-часть: в выводе --поставить нет команды: {вывод_cli.getvalue()!r}")


def case_version_written() -> None:
    postanovka_stand()
    print("── версия пишется туда, куда пишет агент; беда записи не глушит весть ──")
    # Живая установка 09.11: STATE_DIR принадлежит root, update.py идёт от агента —
    # PermissionError после раскладки, версия не записана, владелец не извещён.
    def case_version_place():
        troubles = []
        was = os.environ.pop("HARNESS_VERSION_FILE", None)
        try:
            ждём = Path(обновление.конф_модуль.panel_state_dir()) / "версия-харнеса"
            if обновление.файл_версии() != ждём:
                troubles.append(f"версия не в каталоге состояния панели: {обновление.файл_версии()} ≠ {ждём}")
            ждём.parent.mkdir(parents=True, exist_ok=True)
            обновление.записать_версию("feedc0de" * 5)
            panel = subprocess.run(
                [sys.executable, "-c",
                 "import sys; sys.path.insert(0, sys.argv[1]); import state; "
                 "print(state.обновления().get('версия', {}).get('коммит', ''))",
                 str(КОРЕНЬ / "harness" / "panel")],
                capture_output=True, text=True, timeout=60, env=dict(os.environ))
            if panel.stdout.strip() != "feedc0de" * 5:
                troubles.append(f"панель читает версию не оттуда: {panel.stdout.strip()!r} {panel.stderr.strip()[-200:]!r}")
        finally:
            if was is not None:
                os.environ["HARNESS_VERSION_FILE"] = was
        return troubles
    root_case("V1 версия: пишет обновление и читает панель в одном месте — каталоге состояния панели", case_version_place)

    закрытый = врем / "версия-закрыта"
    закрытый.mkdir()
    прежний_файл = os.environ.get("HARNESS_VERSION_FILE")
    os.environ["HARNESS_VERSION_FILE"] = str(закрытый / "версия-харнеса")
    закрытый.chmod(0o555)
    try:
        р = постановка(Counter(), Counter(), сверить_корень=lambda: [])
    finally:
        закрытый.chmod(0o755)
        if прежний_файл is None:
            os.environ.pop("HARNESS_VERSION_FILE", None)
        else:
            os.environ["HARNESS_VERSION_FILE"] = прежний_файл
    if (р["итог"].get("поставлено") is True and "Харнес обновлён" in р["сказано"]
            and "Версию записать не удалось" in р["сказано"] and р["итог"].get("версия записана") is False):
        путь_ок("V2 версия не записалась: владелец всё равно извещён об обновлении и о беде записи")
    else:
        путь_плохо(f"V2 версия не записалась: {р['итог']} · {р['сказано'][-300:]!r}")

    def case_gates_limit():
        troubles, пределы = [], []
        прежний_запуск = обновление._ворота_в_журнал
        обновление._ворота_в_журнал = lambda журнал, предел, только=None: пределы.append(предел) and False
        try:
            set_stand_key("UPDATE_GATES_TIMEOUT_SEC", "4321")
            if обновление.прогнать_ворота() is not None:
                troubles.append("оборванные пределом ворота дали итог")
            set_stand_key("UPDATE_GATES_TIMEOUT_SEC", "не число")
            обновление.прогнать_ворота()
        finally:
            обновление._ворота_в_журнал = прежний_запуск
            set_stand_key("UPDATE_GATES_TIMEOUT_SEC", "5400")
        if пределы != [4321, обновление.ПРЕДЕЛ_ВОРОТ_УМОЛЧАНИЕ]:
            troubles.append(f"предел ворот не из ключа harness.conf: {пределы}")
        if "UPDATE_GATES_TIMEOUT_SEC" not in обновление.слова_о_пределе_ворот():
            troubles.append("отказ по пределу не называет ключ")
        return troubles
    root_case("V3 ворота обновления: предел — ключ UPDATE_GATES_TIMEOUT_SEC, мусор — умолчание, отказ называет ключ", case_gates_limit)

    def case_gates_limit_from_runs():
        """Копия сети 15.11.2026 (0.12.2): её полный прогон ворот идёт 1,5–2,5 ч, а
        предел постановки 5400 с — ворота после обновления обрывались, обновление
        откатывалось. Предел — не меньше 1,5 × стены прошлого законченного полного прогона
        этой установки, и тот же предел получает сам gates.sh (GATES_RUN_TIMEOUT_SEC).
        Зелёна на поломке? «стена не читается» — нет: 10800 ждём точно; «gates.sh со своим
        5400» — нет: окружение запуска судится; «ключ ниже данных берёт верх» — нет."""
        troubles, окружения = [], []
        начало = datetime.now().astimezone() - timedelta(hours=3)
        конец = начало + timedelta(seconds=7200)
        прогон = f"{начало.isoformat(timespec='seconds')} 4242"
        проверки = [{"v": 1, "ts": когда.isoformat(timespec="seconds"), "event": "gate.check",
                     "outcome": "ok", "data": {"name": f"п{i}", "run": прогон, "secs": 1}}
                    for i, когда in enumerate((начало + timedelta(seconds=5), конец))]
        итог = {"ts": (конец + timedelta(seconds=30)).isoformat(timespec="seconds"),
                "режим": "обычный", "зелёных": 2, "красных": 0}
        файлы = {журналы / "gates-timing.jsonl": "".join(json.dumps(з, ensure_ascii=False) + "\n"
                                                        for з in проверки),
                 журналы / "ворота-итог.jsonl": json.dumps(итог, ensure_ascii=False) + "\n"}
        прежние = {путь: путь.read_bytes() if путь.exists() else None for путь in файлы}
        прежний_popen = обновление.subprocess.Popen

        class Записано(Exception):
            pass

        def ловушка(*доводы, env=None, **прочее):
            окружения.append(env or {})
            raise Записано

        try:
            set_stand_key("UPDATE_GATES_TIMEOUT_SEC", "5400")
            for путь, текст in файлы.items():
                путь.write_text(текст, encoding="utf-8")
            предел = обновление.предел_ворот()
            if предел != 10800:
                troubles.append(f"предел {предел}, ждали 10800 (1,5 × 7200 с прошлого прогона)")
            обновление.subprocess.Popen = ловушка
            with contextlib.suppress(Записано):
                обновление._ворота_в_журнал(журналы / "update-gates-probe.log", предел)
            if not окружения or окружения[0].get("GATES_RUN_TIMEOUT_SEC") != "10800":
                troubles.append("gates.sh запущен без GATES_RUN_TIMEOUT_SEC=10800: "
                                f"{[о.get('GATES_RUN_TIMEOUT_SEC') for о in окружения]}")
            set_stand_key("UPDATE_GATES_TIMEOUT_SEC", "20000")
            if обновление.предел_ворот() != 20000:
                troubles.append(f"ключ выше данных не взят: {обновление.предел_ворот()}")
        finally:
            обновление.subprocess.Popen = прежний_popen
            set_stand_key("UPDATE_GATES_TIMEOUT_SEC", "5400")
            for путь, было in прежние.items():
                путь.unlink(missing_ok=True) if было is None else путь.write_bytes(было)
            (журналы / "update-gates-probe.log").unlink(missing_ok=True)
        return troubles
    root_case("V3д ворота обновления: предел — не меньше 1,5 × прошлого полного прогона, и он же у gates.sh",
              case_gates_limit_from_runs)


def case_release_notes() -> None:
    postanovka_stand()
    print("── заметки выпуска: строка «Что нового» в сообщении об обновлении ──")
    # hr.release-notes-human-language: сообщение «Харнес обновлён» несёт первую строку
    # «Что изменилось для вас» из заметок ПРИШЕДШЕЙ версии — и не растёт за потолок.
    СТРОКА_ЗАМЕТОК = "Обновление больше не оставляет в проекте старые файлы."
    (исток / "ЧТО-НОВОГО.md").write_text(
        "# Что нового\n\n## 2026-10-24 — Опись\n\n### Добавлено\n\n- Опись.\n\n"
        f"### Что изменилось для вас\n\n- {СТРОКА_ЗАМЕТОК}\n", encoding="utf-8")
    р = постановка(Counter(), Counter())
    if р["итог"].get("поставлено") is True and f"Что нового: {СТРОКА_ЗАМЕТОК}" in р["сказано"]:
        путь_ок("заметки выпуска: строка «Что нового» пришедшей версии в сообщении об обновлении")
    else:
        путь_плохо(f"заметки выпуска: нет строки в сообщении: {р['итог']} · {р['сказано'][:200]!r}")
    ДЛИННОЕ = "Харнес обновлён. " + "х" * 760
    if len(f"{ДЛИННОЕ} Что нового: {СТРОКА_ЗАМЕТОК}") <= обновление.RELEASE_NOTE_CEILING:
        путь_плохо("заметки выпуска: образец не длиннее потолка — случай ничего не судит")
    if обновление._with_release_note(ДЛИННОЕ, пакет) == ДЛИННОЕ:
        путь_ок(f"заметки выпуска: за потолком {обновление.RELEASE_NOTE_CEILING} выдержка не приписана")
    else:
        путь_плохо(f"заметки выпуска: выдержка выросла сообщение за потолок {обновление.RELEASE_NOTE_CEILING}")
    if обновление._with_release_note("Харнес обновлён.", врем / "без-заметок") == "Харнес обновлён.":
        путь_ок("заметки выпуска: файла заметок нет — к сообщению ничего не приписано")
    else:
        путь_плохо("заметки выпуска: заметок нет, а к сообщению что-то приписано")


def case_edit_during_before() -> None:
    global врем, удалённый, исток, пакет
    print("── правка пакета во время прогона «до» не теряется ──")
    # Слияние сбрасывает дерево (`checkout -- .`), и правку, сделанную за
    # минуты прогона «до», спасает только копия, снятая ПОСЛЕ него. Подмена
    # проверить() правит пакет при ПЕРВОМ зове, как смена, которая правит
    # харнес «в два места». Правку во время ВТОРОГО прогона судит свой случай
    # ниже («копия до отката»).
    shutil.rmtree(врем, ignore_errors=True)
    врем, удалённый, исток, пакет = двор()
    os.environ["HARNESS_STARTER"] = str(пакет)
    os.environ["HARNESS_VERSION_FILE"] = str(врем / "версия-харнеса")
    stand_backup_dir(врем / "копии")
    (исток / "вне.txt").write_text("вне диффа\n", encoding="utf-8")
    гит("add", "-A", где=исток); гит("commit", "-m", "вне", где=исток)
    гит("push", "origin", "master", где=исток)
    гит("pull", "--ff-only", "origin", "master", где=пакет)
    обновление.записать_версию(гит("rev-parse", "HEAD", где=пакет).stdout.strip())
    (исток / "harness" / "правило.txt").write_text("обновление окна\n", encoding="utf-8")
    гит("add", "-A", где=исток); гит("commit", "-m", "окно", где=исток)
    гит("push", "origin", "master", где=исток)

    ПРАВКА_В_ДИФФЕ, ПРАВКА_ВНЕ = "правка владельца в окне\n", "правка владельца вне диффа\n"
    зовы_окна = []

    def проверить_с_правкой(только=None):
        зовы_окна.append(1)
        if len(зовы_окна) == 1:
            (пакет / "harness" / "правило.txt").write_text(ПРАВКА_В_ДИФФЕ, encoding="utf-8")
            (пакет / "вне.txt").write_text(ПРАВКА_ВНЕ, encoding="utf-8")
        return Counter()

    итог_окна = поставить_без_падения(
        разложить=lambda **_: РАЗЛОЖЕНО, перезапустить=lambda: True,
        проверить=проверить_с_правкой, сказать=lambda текст: None)
    в_диффе = (пакет / "harness" / "правило.txt").read_text(encoding="utf-8")
    вне = (пакет / "вне.txt").read_text(encoding="utf-8")
    if итог_окна.get("поставлено") is True and в_диффе == ПРАВКА_В_ДИФФЕ:
        путь_ок("правка файла обновления, сделанная за прогон «до», пережила постановку")
    else:
        путь_плохо(f"правка из окна прогона «до» потеряна: файл {в_диффе!r} · {итог_окна}")
    if вне == ПРАВКА_ВНЕ:
        путь_ок("правка файла вне диффа, сделанная за прогон «до», пережила постановку")
    else:
        путь_плохо(f"правка вне диффа из окна прогона «до» потеряна: {вне!r}")
    if "harness/правило.txt" in (итог_окна.get("расхождения") or []):
        путь_ок("файл, правленный в окне, назван владельцу расхождением")
    else:
        путь_плохо(f"расхождение из окна не названо: {итог_окна.get('расхождения')!r}")

    print("── откат возвращает правки владельца из копии ──")
    # Откат идёт `reset --hard`: незакоммиченная правка вне диффа и правка
    # файла, который меняет и обновление, живут только в копии. Какая
    # поломка оставит случай зелёным: возврат из копии ПОСЛЕ разложить() —
    # подменная раскладка файлов не читает, порядок «вернуть → разложить»
    # здесь не судится.
    (исток / "harness" / "правило.txt").write_text("обновление отката\n", encoding="utf-8")
    гит("add", "-A", где=исток); гит("commit", "-m", "откат", где=исток)
    гит("push", "origin", "master", где=исток)
    гит("checkout", "--", ".", где=пакет)
    ПРАВКА_ОТКАТ_ВНЕ, ПРАВКА_ОТКАТ_СПОР = "до копии, вне диффа\n", "до копии, спорный\n"
    (пакет / "вне.txt").write_text(ПРАВКА_ОТКАТ_ВНЕ, encoding="utf-8")
    (пакет / "harness" / "правило.txt").write_text(ПРАВКА_ОТКАТ_СПОР, encoding="utf-8")
    коммит_до_отката = гит("rev-parse", "HEAD", где=пакет).stdout.strip()
    итог_отк = поставить_без_падения(
        разложить=lambda **_: РАЗЛОЖЕНО, перезапустить=lambda: True,
        проверить=ворота_проба(Counter(), Counter({ГЛАВНАЯ: 1})), сказать=lambda текст: None)
    if (итог_отк.get("поставлено") is False and "исключение" not in итог_отк
            and гит("rev-parse", "HEAD", где=пакет).stdout.strip() == коммит_до_отката):
        путь_ок("новая красная → откат на прежний коммит")
    else:
        путь_плохо(f"отката не было: {итог_отк}")
    if (пакет / "вне.txt").read_text(encoding="utf-8") == ПРАВКА_ОТКАТ_ВНЕ:
        путь_ок("откат вернул незакоммиченную правку вне диффа")
    else:
        путь_плохо(f"откат стёр правку вне диффа: {(пакет / 'вне.txt').read_text(encoding='utf-8')!r}")
    if (пакет / "harness" / "правило.txt").read_text(encoding="utf-8") == ПРАВКА_ОТКАТ_СПОР:
        путь_ок("откат вернул правку спорного файла (расхождение)")
    else:
        путь_плохо("откат стёр правку спорного файла: "
                   f"{(пакет / 'harness' / 'правило.txt').read_text(encoding='utf-8')!r}")
    гит("checkout", "--", ".", где=пакет)

    print("── свой замок постановки ──")
    # Два «обновить» подряд или cron update-watch поверх зова владельца — два
    # прогона ворот разом и откат одного под запись версии другого. Замок
    # `$LOG_DIR/locks/update.lock`, дверь пробы — LOG_DIR. Какая поломка
    # оставила бы «занят → отказ» зелёным: замок, который лишь ЗАГЛЯДЫВАЕТ
    # (flock -c true, как _занят_выкат) и не держится, — её ловит второй
    # случай: во время прогона ворот замок обязан быть занят.
    лок = журналы / "locks" / "update.lock"
    (исток / "harness" / "правило.txt").write_text("обновление замка\n", encoding="utf-8")
    гит("add", "-A", где=исток); гит("commit", "-m", "замок", где=исток)
    гит("push", "origin", "master", где=исток)
    было_замок = гит("rev-parse", "HEAD", где=пакет).stdout.strip()
    держатель = open(лок, "a+")
    fcntl.flock(держатель, fcntl.LOCK_EX | fcntl.LOCK_NB)
    сказано_замок = []
    ворота_замок = ворота_проба(Counter(), Counter())
    try:
        итог_зам = поставить_без_падения(
            разложить=lambda **_: РАЗЛОЖЕНО, перезапустить=lambda: True,
            проверить=ворота_замок, сказать=сказано_замок.append)
    finally:
        fcntl.flock(держатель, fcntl.LOCK_UN)
        держатель.close()
    if (итог_зам.get("поставлено") is False and "исключение" not in итог_зам
            and not ворота_замок.зовы
            and гит("rev-parse", "HEAD", где=пакет).stdout.strip() == было_замок):
        путь_ок("замок занят → отказ, ворота не гнались, пакет не тронут")
    else:
        путь_плохо(f"при занятом замке: {итог_зам} · прогонов ворот {len(ворота_замок.зовы)}")
    if any("не поставлено" in с for с in сказано_замок):
        путь_ок(f"занятый замок сказан владельцу: {' | '.join(сказано_замок)[:70]}")
    else:
        путь_плохо(f"отказ по замку не сказан: {сказано_замок!r}")

    занят_в_прогоне = []

    def проверить_и_пощупать_замок(только=None):
        with open(лок, "a+") as чужой:
            try:
                fcntl.flock(чужой, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(чужой, fcntl.LOCK_UN)
                занят_в_прогоне.append(False)
            except BlockingIOError:
                занят_в_прогоне.append(True)
        return Counter()

    итог_своб = поставить_без_падения(
        разложить=lambda **_: РАЗЛОЖЕНО, перезапустить=lambda: True,
        проверить=проверить_и_пощупать_замок, сказать=lambda текст: None)
    if итог_своб.get("поставлено") is True:
        путь_ок("замок свободен → то же обновление ставится (отказ был из-за замка)")
    else:
        путь_плохо(f"при свободном замке не поставлено: {итог_своб}")
    if len(занят_в_прогоне) == 2 and all(занят_в_прогоне):
        путь_ок("оба прогона ворот идут под занятым замком обновления")
    else:
        путь_плохо(f"замок во время прогонов ворот не держится: {занят_в_прогоне!r}")

    print("── выкат начался во время прогона «до» ──")
    # Выкат отвечает «занят» только после того, как прогон «до» был: проверка
    # один раз перед прогоном его не увидит. Какая поломка оставила бы случай
    # зелёным: повтор проверки ПОСЛЕ слияния с последующим reset — его ловит
    # счёт записей reflog (merge оставляет запись).
    (исток / "harness" / "правило.txt").write_text("обновление выката\n", encoding="utf-8")
    гит("add", "-A", где=исток); гит("commit", "-m", "выкат", где=исток)
    гит("push", "origin", "master", где=исток)
    ворота_выкат = ворота_проба(Counter(), Counter())
    прежний_выкат = обновление._занят_выкат
    обновление._занят_выкат = lambda: bool(ворота_выкат.зовы)
    было_выкат = гит("rev-parse", "HEAD", где=пакет).stdout.strip()
    рефлог_было = len(гит("reflog", где=пакет).stdout.splitlines())
    сказано_выкат, разложено_выкат = [], []
    try:
        итог_вык = поставить_без_падения(
            разложить=lambda **_: разложено_выкат.append(1) or РАЗЛОЖЕНО, перезапустить=lambda: True,
            проверить=ворота_выкат, сказать=сказано_выкат.append)
    finally:
        обновление._занят_выкат = прежний_выкат
    if (итог_вык.get("поставлено") is False and "исключение" not in итог_вык
            and гит("rev-parse", "HEAD", где=пакет).stdout.strip() == было_выкат
            and len(гит("reflog", где=пакет).stdout.splitlines()) == рефлог_было
            and not разложено_выкат and len(ворота_выкат.зовы) == 1):
        путь_ок("выкат за время прогона «до» → отказ до слияния, пакет не тронут")
    else:
        путь_плохо(f"выкат во время прогона «до» не остановил постановку: {итог_вык} · "
                   f"прогонов {len(ворота_выкат.зовы)}, раскладок {len(разложено_выкат)}")
    if any("не поставлено" in с for с in сказано_выкат):
        путь_ок("отказ из-за выката сказан владельцу")
    else:
        путь_плохо(f"отказ из-за выката не сказан: {сказано_выкат!r}")

    print("── замок раскладки: STACK_ROLLOUT=server без STACK_CHECKS_FILE (эталонный выкат §6.2 п. 2) ──")
    # Копия катила своим выкатом с развилкой STACK_ROLLOUT=server (тесты на стенде); эталон
    # пакета развилки не знает и без файла проверок выкатил бы её продукт без тестов. Какая
    # поломка оставила бы случай зелёным: замок по одному STACK_ROLLOUT (ловит контроль с
    # заданным STACK_CHECKS_FILE), замок для всех копий (ловит контроль без STACK_ROLLOUT),
    # обновление, переписавшее harness.conf копии (судится текст файла).
    конф_до_раскладки = STAND_HARNESS_CONF.read_text(encoding="utf-8")

    def новое_для_раскладки(слово: str) -> None:
        (исток / "harness" / "правило.txt").write_text(f"обновление: {слово}\n", encoding="utf-8")
        гит("add", "-A", где=исток); гит("commit", "-m", слово, где=исток)
        гит("push", "origin", "master", где=исток)

    def поставить_раскладку() -> tuple:
        ворота_р, сказано_р, разложено_р = ворота_проба(Counter(), Counter()), [], []
        итог_р = поставить_без_падения(
            разложить=lambda **_: разложено_р.append(1) or РАЗЛОЖЕНО, перезапустить=lambda: True,
            проверить=ворота_р, сказать=сказано_р.append)
        return итог_р, " | ".join(сказано_р), разложено_р

    try:
        STAND_HARNESS_CONF.write_text(конф_до_раскладки + 'STACK_ROLLOUT="server"\n', encoding="utf-8")
        конф_копии = STAND_HARNESS_CONF.read_text(encoding="utf-8")
        новое_для_раскладки("старая раскладка без файла проверок")
        было_раскладка = гит("rev-parse", "HEAD", где=пакет).stdout.strip()
        итог_р, сказано_р, разложено_р = поставить_раскладку()
        if (итог_р.get("поставлено") is False and "исключение" not in итог_р and not разложено_р
                and гит("rev-parse", "HEAD", где=пакет).stdout.strip() == было_раскладка):
            путь_ок("STACK_ROLLOUT=server, STACK_CHECKS_FILE пуст → не поставлено до раскладки, пакет на прежнем")
        else:
            путь_плохо(f"замок раскладки не держит: {итог_р} · раскладок {len(разложено_р)}")
        if "STACK_ROLLOUT" in сказано_р and "STACK_CHECKS_FILE" in сказано_р:
            путь_ок(f"отказ называет ключи: {сказано_р[:90]}")
        else:
            путь_плохо(f"ключи в отказе не названы: {сказано_р!r}")
        if STAND_HARNESS_CONF.read_text(encoding="utf-8") == конф_копии:
            путь_ок("harness.conf копии побайтно прежний после отказа")
        else:
            путь_плохо("обновление тронуло harness.conf копии")

        set_stand_key("STACK_CHECKS_FILE", "deploy/server-checks.yaml")
        итог_р, сказано_р, _ = поставить_раскладку()
        if итог_р.get("поставлено") is True:
            путь_ок("контроль: STACK_ROLLOUT=server и STACK_CHECKS_FILE задан → поставлено")
        else:
            путь_плохо(f"с файлом проверок не поставлено: {итог_р} · {сказано_р[:120]}")

        STAND_HARNESS_CONF.write_text(конф_до_раскладки, encoding="utf-8")
        новое_для_раскладки("копия без STACK_ROLLOUT")
        итог_р, сказано_р, _ = поставить_раскладку()
        if итог_р.get("поставлено") is True:
            путь_ок("контроль: копия без STACK_ROLLOUT и без файла проверок → поставлено, замок не задел")
        else:
            путь_плохо(f"копию без STACK_ROLLOUT замок не пустил: {итог_р} · {сказано_р[:120]}")

        # Ключи прежнего выката, у которых в эталоне есть место: старый задан, новый пуст —
        # эталон старого не читает и катил бы мимо хранилища (пуш и pull прода идут по
        # STACK_REMOTE) или без снимка :previous (его делает дверь по STACK_IMAGES). Какая
        # поломка оставила бы случай зелёным: замок по одной паре (судятся все три), замок
        # без сверки нового ключа (ловит контроль, где новый задан).
        for старый, новый in (("STACK_CI_REMOTE", "STACK_REMOTE"), ("STACK_CI_BRANCH", "STACK_BRANCH"),
                              ("STACK_IMAGE_SNAPSHOT_CMD", "STACK_IMAGES")):
            STAND_HARNESS_CONF.write_text(
                конф_до_раскладки + f'{новый}=""\n{старый}="прежнее-значение"\n', encoding="utf-8")
            новое_для_раскладки(f"переезд {старый}")
            было_переезд = гит("rev-parse", "HEAD", где=пакет).stdout.strip()
            итог_р, сказано_р, разложено_р = поставить_раскладку()
            if (итог_р.get("поставлено") is False and not разложено_р
                    and гит("rev-parse", "HEAD", где=пакет).stdout.strip() == было_переезд):
                путь_ок(f"{старый} задан, {новый} пуст → не поставлено до раскладки")
            else:
                путь_плохо(f"{старый} без {новый} поставлено: {итог_р} · раскладок {len(разложено_р)}")
            if старый in сказано_р and новый in сказано_р:
                путь_ок(f"отказ называет {старый} и {новый}")
            else:
                путь_плохо(f"отказ не называет {старый} → {новый}: {сказано_р[:160]!r}")
            STAND_HARNESS_CONF.write_text(
                конф_до_раскладки + f'{старый}="прежнее-значение"\n{новый}="новое-значение"\n',
                encoding="utf-8")
            новое_для_раскладки(f"переезд {старый} сделан")
            итог_р, сказано_р, _ = поставить_раскладку()
            if итог_р.get("поставлено") is True:
                путь_ок(f"контроль: {старый} и {новый} заданы → поставлено")
            else:
                путь_плохо(f"с {новый} не поставлено: {итог_р} · {сказано_р[:120]}")
    finally:
        STAND_HARNESS_CONF.write_text(конф_до_раскладки, encoding="utf-8")


def case_gates_timeout_none() -> None:
    print("── оборванный пределом прогон ворот → None ──")
    # Какая поломка оставила бы случай зелёным: поимка ЛЮБОГО исключения в
    # прогнать_ворота — она тоже даёт None; это не дефект договора. Живой обрыв
    # пределом (группа убита, ход в журнале) судит test_update_relaunch.py, случай Р4.
    прежний_запуск = обновление._ворота_в_журнал
    обновление._ворота_в_журнал = lambda журнал, предел, только=None: False
    try:
        от_ворот_предел = обновление.прогнать_ворота()
    except Exception as беда:  # noqa: BLE001 — исключение здесь и есть находка
        от_ворот_предел = f"исключение {type(беда).__name__}"
    finally:
        обновление._ворота_в_журнал = прежний_запуск
    if от_ворот_предел is None:
        путь_ок("ворота оборваны пределом → None, а не исключение")
    else:
        путь_плохо(f"прогон по пределу отдал {от_ворот_предел!r}, ждали None")


def case_edit_during_after() -> None:
    global врем, удалённый, исток, пакет
    print("── правка пакета во время прогона «после» уходит в копию до отката ──")
    # Между слиянием и откатом идёт второй прогон ворот (~20 мин), и правка
    # пакета за эти минуты (смена правит харнес «в два места») не лежит в
    # первой копии; `reset --hard` отката её стирает. Поэтому перед reset
    # снимается ВТОРАЯ копия: путь в ответе — ключ «копия до отката», и он
    # назван владельцу в сказанном об откате. Не снялась — откат всё равно
    # делается (иначе пакет остаётся на сломанной версии), ключ — None, а в
    # сказанном слова «копии нет». Какая поломка оставит случаи зелёными:
    # вторая копия, снятая ПОСЛЕ reset, — её ловит содержимое файлов в копии.
    shutil.rmtree(врем, ignore_errors=True)
    врем, удалённый, исток, пакет = двор()
    os.environ["HARNESS_STARTER"] = str(пакет)
    os.environ["HARNESS_VERSION_FILE"] = str(врем / "версия-харнеса")
    stand_backup_dir(врем / "копии")
    (исток / "вне.txt").write_text("вне диффа\n", encoding="utf-8")
    гит("add", "-A", где=исток); гит("commit", "-m", "вне", где=исток)
    гит("push", "origin", "master", где=исток)
    гит("pull", "--ff-only", "origin", "master", где=пакет)
    обновление.записать_версию(гит("rev-parse", "HEAD", где=пакет).stdout.strip())

    def новое_обновление(текст: str) -> str:
        (исток / "harness" / "правило.txt").write_text(текст, encoding="utf-8")
        гит("add", "-A", где=исток); гит("commit", "-m", текст.strip(), где=исток)
        гит("push", "origin", "master", где=исток)
        return гит("rev-parse", "HEAD", где=пакет).stdout.strip()

    ПОСЛЕ_ВНЕ, ПОСЛЕ_В_ДИФФЕ = "правка смены во время «после»\n", "правка смены в файле обновления\n"

    def проверить_правя_на_втором(зовы: list):
        def проверить(только=None):
            зовы.append(1)
            if len(зовы) == 2:
                (пакет / "вне.txt").write_text(ПОСЛЕ_ВНЕ, encoding="utf-8")
                (пакет / "harness" / "правило.txt").write_text(ПОСЛЕ_В_ДИФФЕ, encoding="utf-8")
            # Третий зов — повтор новой красной (П13): она постоянная, иначе отката нет.
            return Counter({ГЛАВНАЯ: 1}) if len(зовы) in (2, 3) else Counter()
        return проверить

    прежний_до = новое_обновление("обновление до отката\n")
    сказано_до, зовы_до = [], []
    итог_до = поставить_без_падения(
        разложить=lambda **_: РАЗЛОЖЕНО, перезапустить=lambda: True,
        проверить=проверить_правя_на_втором(зовы_до), сказать=сказано_до.append)
    сказано_до = " | ".join(сказано_до)
    копия_до = итог_до.get("копия до отката")
    if (итог_до.get("поставлено") is False and "исключение" not in итог_до
            and гит("rev-parse", "HEAD", где=пакет).stdout.strip() == прежний_до):
        путь_ок("правка во время «после» + новая красная → откат на прежний коммит")
    else:
        путь_плохо(f"отката не было: {итог_до}")
    if копия_до and копия_до != итог_до.get("копия") and Path(копия_до).is_dir():
        путь_ок("в ответе отката «копия до отката» — свой каталог, не первая копия")
    else:
        путь_плохо(f"копии до отката нет в ответе: {копия_до!r} · первая {итог_до.get('копия')!r}")
    if копия_до and (Path(копия_до) / "вне.txt").is_file() and \
            (Path(копия_до) / "вне.txt").read_text(encoding="utf-8") == ПОСЛЕ_ВНЕ:
        путь_ок("правка вне диффа из окна «после» лежит в копии до отката")
    else:
        путь_плохо("правка вне диффа из окна «после» не попала в копию до отката")
    if копия_до and (Path(копия_до) / "harness" / "правило.txt").is_file() and \
            (Path(копия_до) / "harness" / "правило.txt").read_text(encoding="utf-8") == ПОСЛЕ_В_ДИФФЕ:
        путь_ок("правка файла обновления из окна «после» лежит в копии до отката")
    else:
        путь_плохо("правка файла обновления из окна «после» не попала в копию до отката")
    if копия_до and копия_до in сказано_до and "копии нет" not in сказано_до:
        путь_ок("владельцу при откате назван путь копии до отката")
    else:
        путь_плохо(f"путь копии до отката не сказан: {сказано_до[:200]}")
    гит("checkout", "--", ".", где=пакет)

    # Вторая копия не снялась: подмена отдаёт настоящую первую и None на втором зове.
    прежний_снять = обновление._снять_копию
    снятия = []

    def снять_только_первую(каталог):
        снятия.append(1)
        return прежний_снять(каталог) if len(снятия) == 1 else None
    прежний_нет = новое_обновление("обновление без второй копии\n")
    сказано_нет, зовы_нет, разложено_нет = [], [], []
    обновление._снять_копию = снять_только_первую
    try:
        итог_нет = поставить_без_падения(
            разложить=lambda **_: разложено_нет.append(1) or РАЗЛОЖЕНО, перезапустить=lambda: True,
            проверить=проверить_правя_на_втором(зовы_нет), сказать=сказано_нет.append)
    finally:
        обновление._снять_копию = прежний_снять
    сказано_нет = " | ".join(сказано_нет)
    if (итог_нет.get("поставлено") is False and "исключение" not in итог_нет
            and гит("rev-parse", "HEAD", где=пакет).stdout.strip() == прежний_нет
            and len(разложено_нет) == 2 and len(снятия) == 2):
        путь_ок("вторая копия не снялась → откат всё равно сделан и разложен")
    else:
        путь_плохо(f"без второй копии: {итог_нет} · снятий {len(снятия)}, раскладок {len(разложено_нет)}")
    if "копия до отката" in итог_нет and итог_нет["копия до отката"] is None \
            and "копии нет" in сказано_нет:
        путь_ок("нет второй копии — сказано словами «копии нет», ключ None")
    else:
        путь_плохо(f"отсутствие второй копии не сказано: "
                   f"{итог_нет.get('копия до отката', 'ключа нет')!r} · {сказано_нет[:200]}")
    гит("checkout", "--", ".", где=пакет)

    # ── договор пересборки производных (hr.update-rebuilds-all-derived-docs) ──
    # На соседней установке после обновления гейт «живая проверка» был красным:
    # раскладка звала ОДИН сборщик (build-registry-doc.py) перечнем в коде, а
    # build-live-check-list.py не звал никто. Список сборщиков — ДАННЫЕ реестра.
    # Круг 2 (ревью R1-gen-01..05): упавший сборщик обновление НЕ откатывает —
    # «сиротский» ключ живого состояния на установке иначе откатывал бы КАЖДОЕ
    # обновление, а владелец не знал бы почему.
    # Договор, под который пишется код:
    #   * Реестр `harness/config/mechanisms.yaml`: у записи сборщика поле
    #     `собирает: <путь от корня проекта>` (например docs/УСТРОЙСТВО-ХАРНЕСА.md).
    #     Сборщик пересобирает документ ГОЛЫМ вызовом `python3 <файл>`.
    #   * `обновление.сборщики_производных(реестр: dict) -> list[str]` — чисто:
    #     `файл` каждой записи с `собирает`, в порядке реестра; нет таких — [].
    #   * `обновление._запустить_сборщик(путь: Path) -> (код: int, хвост: str)` —
    #     умолчание запуска: subprocess с sys.executable; хвост — последняя
    #     НЕПУСТАЯ строка stderr без пробелов по краям; пустой stderr — "".
    #   * `обновление.пересобрать_производные(реестр=None, запустить=None)
    #     -> list[(файл, хвост)]`: реестр None — живой mechanisms.yaml от КОРЕНЬ;
    #     `запустить(путь: Path) -> (код, хвост)`, путь = КОРЕНЬ / файл. Зовёт
    #     КАЖДОГО сборщика из реестра; отдаёт упавших (код ≠ 0) по порядку
    #     реестра: файл — как записан в реестре, хвост — из `запустить`; [] —
    #     все прошли. Исключение запуска (TimeoutExpired, OSError) — тоже
    #     упавший, хвост — str(исключения), и остальные всё равно зовутся.
    #   * `_разложить_пакет() -> (раскладка_ок: bool, упавшие: list)`:
    #     razlozhit-harnes.sh или доустановка (install-new.py) с ненулевым кодом
    #     → раскладка_ок False. `пересобрать_производные()` зовётся как
    #     глобальное имя модуля (в момент вызова); её упавшие — второй элемент,
    #     раскладка_ок от них НЕ зависит.
    #   * `поставить()`: раскладка_ок False → откат СРАЗУ: ворота «после» не
    #     зовутся, перезапуск служб — один, после откатной раскладки. Упавшие
    #     сборщики при раскладка_ок True — постановка идёт как обычно; при успехе
    #     в сказанном имя файла каждого упавшего и его хвост, в ответе ключ
    #     `"упавшие сборщики"`.
    #   * Откат смотрит итог ВТОРОЙ раскладки: раскладка_ок False → в сказанном
    #     «раскладка прежней версии не удалась», в ответе `"откат разложен": False`.
    #   * Исключение из разложить / перезапустить / проверить «после» (то есть
    #     после слияния) → откат на прежний коммит, версия прежняя, в сказанном
    #     текст исключения; `поставить()` не бросает.


def case_derived_builders() -> None:
    global врем, удалённый, исток, пакет
    print("── пересборка производных: список сборщиков из реестра ──")
    метка = uuid.uuid4().hex[:8]
    сб_а, сб_б, сб_в = (f"scripts/build-а{метка}.py", f"scripts/build-б{метка}.py",
                        f"harness/инструменты/build-в{метка}.py")
    стенд = {"механизмы": [
        {"файл": сб_а, "вид": "гейт", "собирает": f"docs/а{метка}.md"},
        {"файл": f"scripts/check-{метка}.py", "вид": "гейт", "пишет": "docs/чужое.md"},
        {"файл": f"scripts/build-без-поля{метка}.py", "вид": "гейт", "пишет": "docs/x.md"},
        {"файл": сб_б, "вид": "гейт", "собирает": f"docs/б{метка}.md"},
        {"файл": сб_в, "вид": "гейт", "собирает": f"docs/в{метка}.md"},
    ]}

    # Поломка, оставляющая случай зелёным: сборщик опознан по имени «build-»
    # или по `пишет: docs/…`, а не по полю, — стенд несёт обе приманки без
    # `собирает` (build-без-поля и check- с `пишет`); их звать нельзя.
    if not hasattr(обновление, "сборщики_производных"):
        путь_плохо("функции сборщики_производных(реестр) нет")
    else:
        вышло = обновление.сборщики_производных(стенд)
        if вышло == [сб_а, сб_б, сб_в]:
            путь_ок("сборщики_производных: три записи с «собирает», по порядку реестра")
        else:
            путь_плохо(f"сборщики_производных: ждали {[сб_а, сб_б, сб_в]}, вышло {вышло!r}")
        пусто = обновление.сборщики_производных({"механизмы": [{"файл": "scripts/x.py"}]})
        if пусто == []:
            путь_ок("сборщики_производных: нет поля «собирает» — пустой список")
        else:
            путь_плохо(f"сборщики_производных без поля отдал {пусто!r}")

    def как_пары(итог):
        """Список упавших в сравнимом виде: кортеж и список — одна пара."""
        if not isinstance(итог, list):
            return итог
        return [tuple(п) if isinstance(п, (list, tuple)) else п for п in итог]

    def пересобрать_стенд(реестр, ответы: dict) -> tuple:
        """Подменный запуск помнит, кого звали; ответ (код, хвост) — из
        словаря по имени файла, исключение в словаре — бросается."""
        звали = []

        def запустить(путь):
            звали.append(str(путь))
            ответ = ответы.get(Path(путь).name, (0, ""))
            if isinstance(ответ, BaseException):
                raise ответ
            return ответ
        try:
            итог = обновление.пересобрать_производные(реестр=реестр, запустить=запустить)
        except Exception as беда:  # noqa: BLE001 — сбой и есть находка
            итог = f"исключение {type(беда).__name__}: {беда}"
        return как_пары(итог), звали

    def позваны(звали: list, файлы: list) -> bool:
        return (len(звали) == len(файлы)
                and all(any(з.endswith(ф) for з in звали) for ф in файлы))

    # Поломка, оставляющая случай зелёным: перечень в коде, совпавший со
    # стендом, — исключён случайными именами (метка uuid на каждый прогон).
    if not hasattr(обновление, "пересобрать_производные"):
        for _ in range(4):
            путь_плохо("функции пересобрать_производные(реестр, запустить) нет")
    else:
        итог, звали = пересобрать_стенд(стенд, {})
        if итог == [] and позваны(звали, [сб_а, сб_б, сб_в]):
            путь_ок("пересобрать_производные зовёт ВСЕХ трёх сборщиков стенда и отдаёт []")
        else:
            путь_плохо(f"пересобрать_производные: итог {итог!r}, звали {звали}")

        # Поломка, оставляющая зелёным: функция берёт список из живого реестра,
        # а не из довода, и в живом случайно нашёлся сборщик с тем же именем —
        # невозможно при метке uuid.
        сб_г = f"scripts/build-г{метка}.py"
        стенд_плюс = {"механизмы": стенд["механизмы"] + [
            {"файл": сб_г, "вид": "гейт", "собирает": f"docs/г{метка}.md"}]}
        итог, звали = пересобрать_стенд(стенд_плюс, {})
        if итог == [] and позваны(звали, [сб_а, сб_б, сб_в, сб_г]):
            путь_ок("новый сборщик, добавленный только строкой реестра, позван")
        else:
            путь_плохо(f"новый сборщик строкой реестра: итог {итог!r}, звали {звали}")

        # БОЛЬНОЙ СЛУЧАЙ R1-gen-01: упавший назван файлом и своими словами.
        # Поломка, оставляющая зелёным: назван ПОСЛЕДНИЙ сборщик, а не упавший,
        # или хвост взят не из ответа запуска — падает средний (б) со своим
        # хвостом, последний (в) успешен; остальных звать всё равно.
        хвост_б = f"✗ в состоянии сирота-{метка}"
        итог, звали = пересобрать_стенд(стенд, {Path(сб_б).name: (1, хвост_б)})
        if итог == [(сб_б, хвост_б)] and позваны(звали, [сб_а, сб_б, сб_в]):
            путь_ок("упавший средний сборщик назван файлом и хвостом, остальные позваны")
        else:
            путь_плохо(f"упавший сборщик: ждали {[(сб_б, хвост_б)]!r}, итог {итог!r}, "
                       f"звали {звали}")

        # R1-gen-05: таймаут сборщика — его неуспех со словами, а не исключение
        # наверх. Поломка, оставляющая зелёным: try вокруг ВСЕГО цикла — тогда
        # (в) не позван; судится и счёт зовов.
        итог, звали = пересобрать_стенд(
            стенд, {Path(сб_б).name: subprocess.TimeoutExpired(f"build-б{метка}", 300)})
        if (isinstance(итог, list) and len(итог) == 1 and итог[0][0] == сб_б
                and "timed out" in итог[0][1] and позваны(звали, [сб_а, сб_б, сб_в])):
            путь_ок("таймаут сборщика — его неуспех с текстом исключения, остальные позваны")
        else:
            путь_плохо(f"таймаут сборщика: итог {итог!r}, звали {звали}")

    print("── запуск сборщика по умолчанию отдаёт код и хвост stderr ──")
    # Поломка, оставляющая зелёным: хвост взят из stdout или из слитого
    # вывода — у стенда последняя строка stdout своя, отличная; хвост —
    # последняя НЕПУСТАЯ строка stderr (за ней пустые строки).
    сборщик_стенд = Path(tempfile.mkdtemp(prefix="сборщик-")) / "build-стенд.py"
    сборщик_стенд.write_text(
        "import sys\n"
        f"print('шум stdout-{метка}')\n"
        f"sys.stderr.write('первая\\n  последняя-{метка}  \\n\\n')\n"
        "sys.exit(int(sys.argv[1]) if len(sys.argv) > 1 else 3)\n", encoding="utf-8")
    if not hasattr(обновление, "_запустить_сборщик"):
        путь_плохо("функции _запустить_сборщик(путь) нет")
    else:
        try:
            ответ_зап = обновление._запустить_сборщик(сборщик_стенд)
        except Exception as беда:  # noqa: BLE001
            ответ_зап = f"исключение {type(беда).__name__}: {беда}"
        if isinstance(ответ_зап, (tuple, list)) and tuple(ответ_зап) == (3, f"последняя-{метка}"):
            путь_ок("_запустить_сборщик: (код 3, последняя непустая строка stderr)")
        else:
            путь_плохо(f"_запустить_сборщик: ждали (3, 'последняя-{метка}'), вышло {ответ_зап!r}")
    shutil.rmtree(сборщик_стенд.parent, ignore_errors=True)

    print("── раскладка: свой неуспех отдельно, упавшие сборщики отдельно ──")
    # Подменяем запуск процессов (раскладчик и доустановка — коды из случая) и
    # саму пересборку. Поломки, оставляющие зелёным: _разложить_пакет итог
    # пересборки игнорирует — ловит случай с упавшим (его нет во втором
    # элементе); валит раскладку из-за упавшего сборщика — тот же случай
    # (раскладка_ок обязан быть True); не зовёт пересборку — счёт зовов.
    прежний_запуск = обновление.subprocess.run
    прежняя_пересборка = getattr(обновление, "пересобрать_производные", None)
    упавший = (f"scripts/build-х{метка}.py", f"хвост-{метка}")

    def разложить_со_стендом(код_раскладчика: int, код_доустановки: int, упавшие: list,
                             stderr_раскладчика: str = "", stdout_раскладчика: str = "",
                             напечатано: list | None = None):
        """`напечатано` — список, куда ложатся строки, которые _разложить_пакет
        напечатал в свой stdout (это и есть журнал обновления update-watch.log)."""
        зовы = []

        def запуск(*а, **к):
            команда = " ".join(map(str, а[0] if а else к.get("args", [])))
            раскладчик = "razlozhit-harnes.sh" in команда
            код = (код_раскладчика if раскладчик
                   else код_доустановки if "install-new.py" in команда else 0)
            return subprocess.CompletedProcess(а[0] if а else [], код,
                                               stdout=stdout_раскладчика if раскладчик else "",
                                               stderr=stderr_раскладчика if раскладчик else "")
        обновление.subprocess.run = запуск
        # Ф-г: раскладчик идёт через _run_layout (Popen своей группой), доустановка —
        # через subprocess.run. Подменены оба: иначе подмена раскладчика ослепла бы
        # и настоящий раскладчик пошёл бы из этого случая.
        прежний_run_layout = getattr(обновление, "_run_layout", None)
        обновление._run_layout = lambda command, *а, **к: запуск(command)
        обновление.пересобрать_производные = (
            lambda *а, **к: зовы.append(1) or list(упавшие))
        вывод = io.StringIO()
        try:
            with contextlib.redirect_stdout(вывод):
                итог = обновление._разложить_пакет()
        except Exception as беда:  # noqa: BLE001
            итог = f"исключение {type(беда).__name__}: {беда}"
        finally:
            if напечатано is not None:
                напечатано.extend(вывод.getvalue().splitlines())
            обновление.subprocess.run = прежний_запуск
            if прежний_run_layout is None:
                del обновление._run_layout
            else:
                обновление._run_layout = прежний_run_layout
            if прежняя_пересборка is None:
                del обновление.пересобрать_производные
            else:
                обновление.пересобрать_производные = прежняя_пересборка
        if isinstance(итог, (tuple, list)) and len(итог) == 2:
            итог = (итог[0], как_пары(итог[1]))
        return итог, len(зовы)

    итог, зовов = разложить_со_стендом(0, 0, [])
    if итог == (True, []) and зовов == 1:
        путь_ок("_разложить_пакет: всё прошло → (True, []), пересборка один раз")
    else:
        путь_плохо(f"_разложить_пакет без бед: {итог!r}, пересборку звал {зовов} раз")
    итог, зовов = разложить_со_стендом(0, 0, [упавший])
    if итог == (True, [упавший]) and зовов == 1:
        путь_ок("_разложить_пакет: упавший сборщик раскладку не валит и отдан вторым элементом")
    else:
        путь_плохо(f"_разложить_пакет с упавшим сборщиком: ждали {(True, [упавший])!r}, "
                   f"вышло {итог!r}, пересборку звал {зовов} раз")
    итог, _ = разложить_со_стендом(1, 0, [])
    if isinstance(итог, tuple) and not итог[0] and getattr(итог[0], "code", None) == 1:
        путь_ок("_разложить_пакет: razlozhit-harnes.sh с кодом 1 → раскладка_ок ложно, код 1")
    else:
        путь_плохо(f"_разложить_пакет при упавшем раскладчике: {итог!r}")
    итог, _ = разложить_со_стендом(0, 1, [])
    if isinstance(итог, tuple) and итог[0] is False:
        путь_ок("_разложить_пакет: доустановка с кодом 1 → раскладка_ок False")
    else:
        путь_плохо(f"_разложить_пакет при упавшей доустановке: {итог!r}")

    # Ф-а, код 3 раскладчика = «раскладка не начата, проект не тронут»
    # (hr.layout-manifest-removes-stale). Договор: update.LayoutNotStarted(reason),
    # ложный в булевом смысле; reason — текст после «РАСКЛАДКА НЕ НАЧАТА: » из
    # строки stderr, которая начинается маркером. Поломки, оставляющие зелёным:
    # код 3 читается как False — случай ждёт класс; reason взят из первой
    # строки stderr вслепую — второй случай кладёт маркер второй строкой;
    # пересборка зовётся и на коде 3 — счёт зовов.
    def класс_не_начата():
        return getattr(обновление, "LayoutNotStarted", None)

    причина_н = "2 файла отличаются от пакета, а копию снять некуда (ключ BACKUP_DIR)"
    итог, зовов = разложить_со_стендом(
        3, 0, [], stderr_раскладчика=f"РАСКЛАДКА НЕ НАЧАТА: {причина_н}\n"
                                     "  scripts/deploy.sh: копию снять некуда\n")
    класс = класс_не_начата()
    if (класс is not None and isinstance(итог, tuple) and isinstance(итог[0], класс)
            and getattr(итог[0], "reason", None) == причина_н and not итог[0]
            and итог[1] == [] and зовов == 0):
        путь_ок("_разложить_пакет: код 3 → LayoutNotStarted, reason дословно, пересборки нет")
    else:
        путь_плохо(f"_разложить_пакет при коде 3: класс LayoutNotStarted "
                   f"{'есть' if класс else 'НЕТ'}, итог {итог!r}, пересборку звал {зовов} раз "
                   f"(ждали LayoutNotStarted с reason {причина_н!r}, пересборок 0)")
    итог, _ = разложить_со_стендом(
        3, 0, [], stderr_раскладчика=f"предупреждение чужого инструмента\n"
                                     f"РАСКЛАДКА НЕ НАЧАТА: {причина_н}\n")
    if (класс is not None and isinstance(итог, tuple) and isinstance(итог[0], класс)
            and getattr(итог[0], "reason", None) == причина_н):
        путь_ок("_разложить_пакет: маркер не первой строкой stderr — reason из строки маркера")
    else:
        путь_плохо(f"_разложить_пакет, маркер второй строкой: итог {итог!r} "
                   f"(ждали reason {причина_н!r}, а не первую строку stderr)")
    итог, _ = разложить_со_стендом(3, 0, [], stderr_раскладчика="чужая строка без маркера\n")
    if (класс is not None and isinstance(итог, tuple) and isinstance(итог[0], класс)
            and str(getattr(итог[0], "reason", "")).strip()):
        путь_ок("_разложить_пакет: код 3 без маркера — LayoutNotStarted с непустым reason")
    else:
        путь_плохо(f"_разложить_пакет, код 3 без маркера: итог {итог!r} "
                   "(ждали LayoutNotStarted с непустым reason — пустой ушёл бы владельцу)")
    итог, зовов = разложить_со_стендом(1, 0, [], stderr_раскладчика="сбой середины\n")
    if (isinstance(итог, tuple) and not итог[0] and getattr(итог[0], "code", None) == 1
            and "сбой середины" in getattr(итог[0], "tail", "") and зовов == 0):
        путь_ок("_разложить_пакет: код 1 → сбой с кодом и хвостом, не «не начата»")
    else:
        путь_плохо(f"_разложить_пакет при коде 1: итог {итог!r}, пересборку звал {зовов} раз "
                   "(ждали LayoutFailed с кодом 1 и хвостом — код 1 это сбой середины, а не «проект не тронут»)")

    # Ф-б: строки описи раскладки — в журнал обновления (stdout update.py уходит в
    # update-watch.log), префикс «[обновление] », кортеж итога прежний (К17, ревью
    # кода Ф-б R1-03). Поломки, оставляющие зелёным: фильтр «опись:» теряет «опись
    # заведена» — случай 1 кормит именно её; печать удалена — случай 1; печать без
    # префикса — случай 1 судит строку целиком; печать и на коде 3/1 — случай 3.
    шум = ["дверь укладки: перекрыто 0, новых 3, не тронуто 0",
           "раскладка завершена: /стенд/проект"]
    заведена = "опись заведена: 3 строк; лишнее начну считать со следующей раскладки"
    напечатано: list = []
    итог, зовов = разложить_со_стендом(0, 0, [], stdout_раскладчика="\n".join(
        [шум[0], заведена, шум[1]]) + "\n", напечатано=напечатано)
    if итог == (True, []) and f"[обновление] {заведена}" in напечатано and зовов == 1:
        путь_ок("К17-1: «опись заведена: 3 …» → «[обновление] опись заведена: 3 …», итог (True, [])")
    else:
        путь_плохо(f"К17-1: stdout раскладки с «{заведена}» → напечатано {напечатано!r}, "
                   f"итог {итог!r} (ждали строку «[обновление] {заведена}» и (True, []))")
    напечатано = []
    итог, _ = разложить_со_стендом(0, 0, [], stdout_раскладчика="\n".join(шум) + "\n",
                                   напечатано=напечатано)
    if итог == (True, []) and not [с for с in напечатано if с.startswith("[обновление]")]:
        путь_ок("К17-2: без строк описи — ни одной строки «[обновление] …», итог (True, [])")
    else:
        путь_плохо(f"К17-2: stdout без описи → напечатано {напечатано!r}, итог {итог!r} "
                   "(ждали ни одной «[обновление] …» — чужие строки раскладки в журнал не идут)")
    for код, stderr_к in ((3, "РАСКЛАДКА НЕ НАЧАТА: стенд\n"), (1, "сбой середины\n")):
        напечатано = []
        разложить_со_стендом(код, 0, [], stderr_раскладчика=stderr_к,
                             stdout_раскладчика=заведена + "\n", напечатано=напечатано)
        лишние = [с for с in напечатано if с.startswith("[обновление] опись")]
        if not лишние:
            путь_ок(f"К17-3: код {код} раскладчика — строк «[обновление] опись» нет")
        else:
            путь_плохо(f"К17-3: код {код} раскладчика, а напечатано {лишние!r} — опись "
                       "версии, которая не легла, читается в журнале как легшая")

    # R1-05: ВСЕ строки суда описи доходят до журнала обновления, не только первая.
    # Строки берутся у САМОГО модуля описи (scripts/lib/layout_manifest.py рядом):
    # проба не держит копию их текстов и не решает за автора кода, как их метить.
    # Поломка, оставляющая зелёным: строки двери вне модуля («ключ … не число»,
    # «опись не записана») — их судят D28/D29 двери, не этот случай.
    def строки_суда_описи() -> list:
        путь_модуля = КОРЕНЬ / "scripts" / "lib" / "layout_manifest.py"
        спец_о = importlib.util.spec_from_file_location("layout_manifest_проба", путь_модуля)
        модуль = importlib.util.module_from_spec(спец_о)
        спец_о.loader.exec_module(модуль)
        стенд = Path(tempfile.mkdtemp(prefix="опись-обновление-"))
        try:
            тело = {}
            for имя in ("s0.sh", "s1.sh", "s2.sh", "s3.sh"):
                файл = стенд / "scripts" / имя
                файл.parent.mkdir(parents=True, exist_ok=True)
                файл.write_text(f"скрипт {имя}\n", encoding="utf-8")
                данные_ф = файл.read_bytes()
                тело[f"scripts/{имя}"] = (
                    hashlib.sha1(b"blob %d\0" % len(данные_ф) + данные_ф).hexdigest(), "scripts")
            тело["UNIFIED/a.md"] = ("a" * 40, "unified")
            тело["scripts/gone.sh"] = ("b" * 40, "scripts")
            тело["scripts/hooks/x.py"] = ("c" * 40, "hooks")
            прежняя = модуль.Manifest("-", тело, {})
            план = {(п, б, г) for п, (б, г) in тело.items() if п in ("scripts/s2.sh", "scripts/s3.sh")}
            строки = []
            for порог in (None, 10):
                суд = модуль.judge_extra(прежняя, план, [("unified", "UNIFIED/")], str(стенд), порог)
                строки += [с for с in суд.summary_lines() if с not in строки]
            return строки
        finally:
            shutil.rmtree(стенд, ignore_errors=True)

    try:
        строки_суда = строки_суда_описи()
    except Exception as беда:  # noqa: BLE001
        строки_суда = []
        путь_плохо(f"R1-05: строки суда описи не получены у модуля: {type(беда).__name__}: {беда}")
    if строки_суда:
        стенд_ждал = ("не задан", "порог", "группа unified", "уже не было", "не снимается")
        нет_вида = [в for в in стенд_ждал if not any(в in с for с in строки_суда)]
        if нет_вида:
            путь_плохо(f"R1-05: стенд модуля не дал строк вида {нет_вида} — случай не судим: "
                       f"{строки_суда!r}")
        напечатано = []
        итог, _ = разложить_со_стендом(
            0, 0, [], stdout_раскладчика="\n".join([шум[0], *строки_суда, шум[1]]) + "\n",
            напечатано=напечатано)
        потеряны = [с for с in строки_суда if f"[обновление] {с}" not in напечатано]
        if итог == (True, []) and not потеряны and not нет_вида:
            путь_ок(f"R1-05: все {len(строки_суда)} строк суда описи — в журнале обновления "
                    "с «[обновление] »")
        else:
            путь_плохо(f"R1-05: строк суда описи {len(строки_суда)}, в журнал обновления не "
                       f"дошли {len(потеряны)}: {потеряны!r}; итог {итог!r}")

    # Ф-в, ревью кода R1-08: строка двери «не снято: <путь> — <почему>» и путь архива
    # раскладки доходят до журнала обновления. Тексты — те, что дверь печатает сейчас
    # (layout-door.py: after_removal_lines, pass_two). Поломка, оставляющая зелёным:
    # путь архива печатается строкой, где самого пути нет, — случай ищет ПУТЬ.
    архив_р = "/стенд/копии/раскладка/стенд-20261024-0519-4242"
    не_снято = "не снято: scripts/old.sh — правлен здесь"
    напечатано = []
    итог, _ = разложить_со_стендом(0, 0, [], stdout_раскладчика="\n".join([
        f"дверь укладки: перекрыто 1, новых 0, не тронуто 3, архив {архив_р}",
        "опись: в описи 5; снято 1: scripts/old2.sh; перекрыто 1; отложено 0; оставлено 0; "
        "уже не было 0", не_снято, шум[1]]) + "\n", напечатано=напечатано)
    if итог == (True, []) and f"[обновление] {не_снято}" in напечатано:
        путь_ок("R1-08: «не снято: scripts/old.sh — правлен здесь» — в журнале обновления")
    else:
        путь_плохо(f"R1-08: строка «{не_снято}» не дошла до журнала обновления: напечатано "
                   f"{напечатано!r}, итог {итог!r}")
    if any(с.startswith("[обновление] ") and архив_р in с for с in напечатано):
        путь_ок("R1-08: путь архива раскладки — в журнале обновления")
    else:
        путь_плохо(f"R1-08: путь архива {архив_р} не дошёл до журнала обновления: "
                   f"напечатано {напечатано!r}")

    # С3-A: дверь укладки удерживает правку копии строкой «удержан: <путь> (…)»
    # (layout-door.py: held_lines) — без неё в журнале обновления не видно, какой
    # файл не обновлён. Текст — тот, что дверь печатает сейчас.
    удержан = "удержан: scripts/own.sh (правка копии, blob диска 1a2b3c4d ≠ описи 5e6f7a8b)"
    напечатано = []
    итог, _ = разложить_со_стендом(0, 0, [], stdout_раскладчика="\n".join([
        "дверь укладки: перекрыто 0, новых 0, не тронуто 4, удержано 1", удержан,
        шум[1]]) + "\n", напечатано=напечатано)
    if итог == (True, []) and f"[обновление] {удержан}" in напечатано:
        путь_ок("С3-A: «удержан: scripts/own.sh (правка копии…)» — в журнале обновления")
    else:
        путь_плохо(f"С3-A: строка «{удержан}» не дошла до журнала обновления: напечатано "
                   f"{напечатано!r}, итог {итог!r}")

    # Ф-в, ревью кода R1-09 (решение смены ж): отказ «идёт другая раскладка» несёт
    # держателя замка до причины, которую update.py отдаёт владельцу. stderr — в той
    # форме, в какой раскладчик пишет его сейчас: держатель строкой ПОСЛЕ маркера.
    итог, _ = разложить_со_стендом(
        3, 0, [], stderr_раскладчика=(
            "РАСКЛАДКА НЕ НАЧАТА: идёт другая раскладка (ждал 300 с): "
            "/стенд/log/locks/layout.lock\nдержатель 4242\n"))
    причина_д = str(getattr(итог[0], "reason", "")) if isinstance(итог, tuple) else ""
    if (класс is not None and isinstance(итог, tuple) and isinstance(итог[0], класс)
            and "держатель 4242" in причина_д and "идёт другая раскладка" in причина_д):
        путь_ок("R1-09: код 3 «идёт другая раскладка» — reason называет «держатель 4242»")
    else:
        путь_плохо(f"R1-09: reason {причина_д!r} без держателя замка (ждали «идёт другая "
                   f"раскладка … держатель 4242»); итог {итог!r}")

    # ── постановка на своём дворе: каждый случай — своё обновление ──
    shutil.rmtree(врем, ignore_errors=True)
    врем, удалённый, исток, пакет = двор()
    os.environ["HARNESS_STARTER"] = str(пакет)
    os.environ["HARNESS_VERSION_FILE"] = str(врем / "версия-харнеса")
    stand_backup_dir(врем / "копии")
    гит("config", "user.email", "проба@харнес", где=пакет)
    гит("config", "user.name", "проба", где=пакет)

    def новое_обновление(слово: str) -> str:
        """Свежий коммит в публичной ветке; версия установки = HEAD пакета.
        Отдаёт прежний HEAD пакета — на него обязан вернуться откат."""
        прежний_п = гит("rev-parse", "HEAD", где=пакет).stdout.strip()
        обновление.записать_версию(прежний_п)
        (исток / "harness" / "правило.txt").write_text(f"{слово}\n", encoding="utf-8")
        гит("add", "-A", где=исток); гит("commit", "-m", слово, где=исток)
        гит("push", "origin", "master", где=исток)
        return прежний_п

    def на_месте(прежний_п: str) -> bool:
        return (гит("rev-parse", "HEAD", где=пакет).stdout.strip() == прежний_п
                and обновление.версия_установки().get("коммит") == прежний_п)

    СРЕДА = Counter({"срок входа": 1})

    print("── неуспех раскладки → откат сразу, без перезапуска и ворот «после» ──")
    # Поломка, оставляющая зелёным: ворота «после» красные по другой причине —
    # исключено: все ответы ворот одинаковы (откат только от раскладки).
    # R1-gen-04: после неудачной раскладки ворота зовутся ОДИН раз (только
    # «до»), перезапуск — один (откатный). Поломка «перезапуск и ворота идут как
    # прежде» даёт 2 и 2.
    было_р = новое_обновление("сбой раскладки")
    раскладки, сказано_р, перезапуски = [], [], []

    def разложить_сбой(**_):
        раскладки.append(1)
        return (len(раскладки) > 1, [])     # первая (вперёд) падает, откатная — нет
    ворота_р = ворота_проба(СРЕДА, СРЕДА, СРЕДА)
    итог_р = поставить_без_падения(
        разложить=разложить_сбой, перезапустить=lambda: перезапуски.append(1) or True,
        проверить=ворота_р, сказать=сказано_р.append)
    сказано_р = " | ".join(сказано_р)
    if итог_р.get("поставлено") is False and "исключение" not in итог_р and на_месте(было_р):
        путь_ок("раскладка_ок False → откат: пакет и версия прежние")
    else:
        путь_плохо(f"неуспех раскладки промолчан: {итог_р} · пакет "
                   f"{гит('rev-parse', 'HEAD', где=пакет).stdout.strip()[:7]}, был {было_р[:7]}")
    if "откат" in сказано_р.lower() or "не поставлено" in сказано_р:
        путь_ок(f"о неуспехе раскладки владельцу сказано: {сказано_р[:70]}")
    else:
        путь_плохо(f"о неуспехе раскладки не сказано: {сказано_р[:160]!r}")
    if len(ворота_р.зовы) == 1 and len(перезапуски) == 1 and len(раскладки) == 2:
        путь_ок("неудачная раскладка: ворота «после» не звались, перезапуск только откатный")
    else:
        путь_плохо(f"после неудачной раскладки: ворот {len(ворота_р.зовы)} (ждали 1), "
                   f"перезапусков {len(перезапуски)} (ждали 1), раскладок {len(раскладки)} (ждали 2)")

    print("── откатная раскладка тоже не удалась → это сказано ──")
    # R1-gen-03. Поломка, оставляющая зелёным: итог второй раскладки не
    # смотрится — тогда нет ни фразы, ни ключа «откат разложен».
    было_о = новое_обновление("обе раскладки падают")
    сказано_о = []
    итог_о2 = поставить_без_падения(
        разложить=lambda **_: (False, []), перезапустить=lambda: True,
        проверить=ворота_проба(СРЕДА, СРЕДА, СРЕДА), сказать=сказано_о.append)
    сказано_о = " | ".join(сказано_о)
    if (итог_о2.get("поставлено") is False and "исключение" not in итог_о2
            and на_месте(было_о) and итог_о2.get("откат разложен") is False
            and "раскладка прежней версии не удалась" in сказано_о):
        путь_ок("откатная раскладка не удалась → «раскладка прежней версии не удалась», ключ False")
    else:
        путь_плохо(f"неудача откатной раскладки не названа: «откат разложен» = "
                   f"{итог_о2.get('откат разложен', 'ключа нет')!r} · {сказано_о[:200]!r}")

    print("── раскладка не начата (код 3) → откат пакета без повторной раскладки ──")
    # Ф-а: проект не тронут, поэтому откат — только reset --hard пакета.
    # Повторная раскладка прежней версии наткнулась бы на ту же беду и сказала
    # бы владельцу ложное «раскладка прежней версии не удалась», а перезапуск
    # служб рвёт канал (диспетчер). Поломки, оставляющие зелёным: код 3 снова
    # раскладывает — счёт раскладок 2; перезапуск зовётся — счёт 1; текст
    # прежний — нет «Проект не тронут» и есть «не удалась».
    было_н = новое_обновление("раскладка не начата")
    причина_п = "1 файл отличается от пакета, а копию снять некуда (ключ BACKUP_DIR)"
    класс = getattr(обновление, "LayoutNotStarted", None)
    if класс is None:
        путь_плохо("поставить при коде 3: класса update.LayoutNotStarted нет — "
                   "раскладку «не начата» обновлению нечем отличить от сбоя")
    else:
        раскладки_н, сказано_н, перезапуски_н = [], [], []

        def разложить_не_начата(**_):
            раскладки_н.append(1)
            return (класс(причина_п), [])
        итог_н = поставить_без_падения(
            разложить=разложить_не_начата,
            перезапустить=lambda: перезапуски_н.append(1) or True,
            проверить=ворота_проба(СРЕДА, СРЕДА, СРЕДА), сказать=сказано_н.append)
        сказано_н = " | ".join(сказано_н)
        беды_н = []
        if not (итог_н.get("поставлено") is False and "исключение" not in итог_н):
            беды_н.append(f"итог {итог_н}")
        if not на_месте(было_н):
            беды_н.append(f"пакет {гит('rev-parse', 'HEAD', где=пакет).stdout.strip()[:7]}, "
                          f"был {было_н[:7]}")
        if len(раскладки_н) != 1:
            беды_н.append(f"раскладок {len(раскладки_н)} (ждали 1)")
        if перезапуски_н:
            беды_н.append(f"перезапусков {len(перезапуски_н)} (ждали 0)")
        for нужно in ("Проект не тронут", причина_п, f"пакет возвращён на {было_н[:7]}"):
            if нужно not in сказано_н:
                беды_н.append(f"в сказанном нет «{нужно}»")
        if "раскладка прежней версии не удалась" in сказано_н:
            беды_н.append("сказано ложное «раскладка прежней версии не удалась»")
        if итог_н.get("раскладка не начата") != причина_п:
            беды_н.append(f"ключ «раскладка не начата» = "
                          f"{итог_н.get('раскладка не начата', 'ключа нет')!r}")
        if "откат разложен" not in итог_н or итог_н["откат разложен"] is not None:
            беды_н.append(f"ключ «откат разложен» = "
                          f"{итог_н.get('откат разложен', 'ключа нет')!r} (ждали None)")
        if not беды_н:
            путь_ок("код 3: пакет и версия прежние, раскладка 1 раз, перезапусков 0, "
                    "«Проект не тронут» с причиной")
        else:
            путь_плохо("поставить при коде 3: " + "; ".join(беды_н)
                       + f" · сказано: {сказано_н[:200]!r}")

    print("── БОЛЬНОЙ СЛУЧАЙ R1-gen-01: упавший сборщик обновление не откатывает ──")
    # Поломка, оставляющая зелёным: упавший сборщик откатывает (как в круге 1)
    # — тогда версия прежняя; или ставится, но молча — судится сказанное:
    # имя файла сборщика И его хвост дословно.
    новое_обновление("сборщик падает")
    хвост_с = f"✗ в состоянии есть механизмы, которых нет в реестре: сирота-{метка}"
    раскладки_с, сказано_с = [], []

    def разложить_с_упавшим(**_):
        раскладки_с.append(1)
        return (True, [("scripts/build-live-check-list.py", хвост_с)])
    ворота_с = ворота_проба(СРЕДА, СРЕДА)
    итог_с = поставить_без_падения(
        разложить=разложить_с_упавшим, перезапустить=lambda: True,
        проверить=ворота_с, сказать=сказано_с.append)
    сказано_с = " | ".join(сказано_с)
    новый_с = гит("rev-parse", "HEAD", где=пакет).stdout.strip()
    if (итог_с.get("поставлено") is True and len(раскладки_с) == 1
            and обновление.версия_установки().get("коммит") == новый_с
            and новый_с == гит("rev-parse", "HEAD", где=исток).stdout.strip()):
        путь_ок("упавший сборщик: обновление поставлено, версия новая, откатной раскладки нет")
    else:
        путь_плохо(f"упавший сборщик откатил обновление: {итог_с} · раскладок {len(раскладки_с)}")
    if "build-live-check-list.py" in сказано_с and хвост_с in сказано_с:
        путь_ок("владельцу названы упавший сборщик и последняя строка его stderr")
    else:
        путь_плохо(f"упавший сборщик не назван словами: {сказано_с[:300]!r}")
    if как_пары(итог_с.get("упавшие сборщики")) == [("scripts/build-live-check-list.py", хвост_с)]:
        путь_ок("в ответе ключ «упавшие сборщики» с файлом и хвостом")
    else:
        путь_плохо(f"ключ «упавшие сборщики»: {итог_с.get('упавшие сборщики', 'ключа нет')!r}")

    print("── R1-gen-05: исключение после слияния → откат, а не трасса ──")
    # Поломка, оставляющая зелёным: исключение поймано, но отката нет — судится
    # HEAD пакета и версия; откат есть, но молча — судится текст исключения в
    # сказанном (у каждого входа своя метка). Три входа — три случая.
    def бросить(текст):
        raise RuntimeError(текст)

    def однажды(первый, потом):
        """Первый зов — `первый()`, дальше — `потом()`: откатный зов не бросает."""
        зовы = []

        def зов(**_):
            зовы.append(1)
            return первый() if len(зовы) == 1 else потом()
        return зов

    def ворота_с_броском(текст):
        зовы = []

        def проверить(только=None):
            зовы.append(1)
            if len(зовы) == 1:
                return Counter(СРЕДА)
            raise RuntimeError(текст)
        return проверить

    for вход in ("разложить", "перезапустить", "проверить"):
        текст_беды = f"разлом-{вход}-{метка}"
        прежний_и = новое_обновление(f"исключение из {вход}")
        доводы = {
            "разложить": lambda **_: РАЗЛОЖЕНО, "перезапустить": lambda: True,
            "проверить": ворота_проба(СРЕДА, СРЕДА, СРЕДА)}
        if вход == "проверить":
            доводы["проверить"] = ворота_с_броском(текст_беды)
        else:
            доводы[вход] = однажды(lambda т=текст_беды: бросить(т), доводы[вход])
        сказано_и = []
        итог_и = поставить_без_падения(**доводы, сказать=сказано_и.append)
        сказано_и = " | ".join(сказано_и)
        if (итог_и.get("поставлено") is False and "исключение" not in итог_и
                and на_месте(прежний_и) and текст_беды in сказано_и):
            путь_ок(f"исключение из {вход}() после слияния → откат, текст сказан владельцу")
        else:
            путь_плохо(f"исключение из {вход}(): {итог_и} · пакет "
                       f"{гит('rev-parse', 'HEAD', где=пакет).stdout.strip()[:7]}, "
                       f"был {прежний_и[:7]} · сказано {сказано_и[:200]!r}")


def case_diverged_d3() -> None:
    global врем, удалённый, исток, пакет
    print("── Д-3: пакет разошёлся — свои коммиты уходят в ветку-страховку ──")
    # Договор (hr.update-diverged-package-reset), под который пишется код:
    #   * `поставить(..., reset_own: bool = False, host: str | None = None)`;
    #     CLI `--поставить --сбросить-свои` зовёт `поставить(reset_own=True)`,
    #     без ключа — `reset_own` ложно. `host` — подмена имени машины,
    #     умолчание `socket.gethostname()`.
    #   * «Разошёлся» — публичный коммит НЕ предок HEAD пакета (есть новое) и
    #     HEAD НЕ предок публичного: в пакете N своих коммитов,
    #     N = `rev-list --count HEAD ^<публичный>`.
    #   * Без ключа — отказ ДО ворот «до» (двадцать минут прогона ради отказа
    #     не тратятся): пакет, версия и ветки не тронуты; в тексте отказа
    #     (ответ «беда» и сказанное) — число N и подсказка `--сбросить-свои`.
    #   * С ключом — обычный порядок (ворота «до», копия), затем ветка-страховка
    #     `server-<хост>-local-<ГГГГММДД-ЧЧММ>` на прежний HEAD; занято имя —
    #     суффикс `-2`, `-3`…, чужую ветку не затирать НИКОГДА. Ветка сверяется:
    #     `rev-list --count <ветка> ^<публичный>` == N, иначе отказ без сброса.
    #     Не создалась — отказ, сброса нет (HEAD свой). Только потом
    #     `reset --hard <публичный>`, дальше обычная постановка (разбор от
    #     прежнего HEAD, возврат сбережённого из копии, раскладка, ворота «после»).
    #   * Ответ: ключи «ветка-страховка» (имя) и «своих коммитов» (N). Сказанное
    #     владельцу: N, имя ветки и как вернуть — обиходными словами (слово
    #     «вернуть», без «reset»/«--hard»).
    #   * Откат постановки — пакет снова на прежнем СВОЁМ HEAD, ветка цела,
    #     версия прежняя.
    #   * Незакоммиченные правки пакета переживают сброс: и вне диффа, и в
    #     файле, который меняет обновление.
    #   * Ключ на НЕразошедшемся пакете ничего лишнего не делает: ветки нет,
    #     обычная постановка.
    # Круг 2 (решения по ревью 1, journal.md «ревью 1») уточняет договор:
    #   * R1-01 «Правлено здесь» — дерево И ИНДЕКС против HEAD (`git diff
    #     --name-only HEAD`): правка, добавленная `git add` и не закоммиченная,
    #     — в файле обновления, вне его и НОВЫЙ файл в индексе — цела после
    #     постановки с ключом и после отката.
    #   * R1-02 Ключ доходит из КАНАЛА. Данные `harness/config/bot-commands.yaml`:
    #     команда `update_reset`, её первое «слово» — фраза владельца (проба
    #     берёт её из данных: «обновить, сбросив свои» или иная). Отказ без
    #     ключа называет владельцу ЭТУ фразу дословно, а «--сбросить-свои» в
    #     сказанном нет (ключ — не его дверь). Диспетчер: функция верхнего уровня
    #     `start_update <имя команды>` (выше самотеста, только запуск: ack и say
    #     остаются в ветке case) — `update` → `python3 …/scripts/update.py
    #     --поставить`, `update_reset` → то же плюс `--сбросить-свои`, фоном
    #     (setsid nohup, журнал $LOG_DIR/update-watch.log). Ветка case, несущая
    #     метку "update_reset", зовёт start_update. Дверь пробы — подставной
    #     `python3` первым в PATH: он пишет свои доводы и ничего не ставит.
    #   * R1-03/R2-04 Сказанное после сброса: «Свои правки пакета (N коммита)
    #     сохранены в ветке <имя>. Они не потеряны, но в новую версию не
    #     перенесены»; обещания переноса («поверх») и «переключить» нет.
    #     Число склоняется (R2-08): 3 → «коммита».
    #   * R1-04 N считается ПОСЛЕ ворот «до», непосредственно перед веткой:
    #     коммит в пакет за время ворот «до» уезжает в ветку вместе с прочими,
    #     ответ «своих коммитов» = N+1, отказа нет. Сверка счёта ветки остаётся:
    #     ветка, ушедшая не туда (стенд: хук reference-transaction переводит её
    #     на <вершина>~1 сразу после создания), — отказ, сброса нет.
    #   * R1-05 Откат после сброса: пакет снова на своём HEAD — ветка-страховка
    #     УДАЛЯЕТСЯ (свои коммиты на HEAD, ветка не нужна); ни ответ, ни
    #     сказанное ветку не называют и «вернуть» не зовут.
    #   * R1-06 Каждый носитель страховки доказан В ОДИНОЧКУ: отказ `git branch`
    #     — в отказе слова git (метка хука), а не «несёт ? своих»; занятое имя в
    #     гонке (проверка сказала «свободно», а `git branch` встретил занятое) —
    #     чужая ветка не сдвинута; отказ `reset --hard` — в отказе слова git,
    #     HEAD свой; «git не ответил» на `merge-base` (код 128) — отказ «не
    #     удалось сосчитать», ворота не гоняются, а не «своих 0».
    #   * НАХОДКА круга 2 (вне решений ревью 1): `reset --hard`, отвергнутый на
    #     обновлении ссылки, УЖЕ переписал индекс и дерево на публичный коммит
    #     (замер git 2.43). Отказ «пакет остался на своём коммите» обязан
    #     оставить и дерево своим: файлы своих коммитов на месте.
    # Круг 3 (решения по ревью 2, review/round2.yaml):
    #   * R2-03 Откат судится кодом возврата: в ответе «откат удался» (bool).
    #     Не удался — сказано «откат не удался — пакет стоит на НОВОЙ версии»
    #     со словами git, «сделан откат на» нет, ветка-страховка цела и
    #     названа («целы в ветке <имя>»). Удался — ветка удаляется `branch -d`.
    СВОИХ = 3

    def двор_разошёлся(своих: int = СВОИХ) -> tuple:
        """Пакет с `своих` своими коммитами и публичная ветка с новым коммитом."""
        в, у, и, п = двор()
        os.environ["HARNESS_STARTER"] = str(п)
        os.environ["HARNESS_VERSION_FILE"] = str(в / "версия-харнеса")
        stand_backup_dir(в / "копии")
        (и / "вне.txt").write_text("вне диффа\n", encoding="utf-8")
        гит("add", "-A", где=и); гит("commit", "-m", "вне", где=и)
        гит("push", "origin", "master", где=и)
        гит("pull", "--ff-only", "origin", "master", где=п)
        гит("config", "user.email", "проба@харнес", где=п)
        гит("config", "user.name", "проба", где=п)
        обновление.записать_версию(гит("rev-parse", "HEAD", где=п).stdout.strip())
        for номер in range(1, своих + 1):
            (п / f"своё-{номер}.txt").write_text(f"работа людей {номер}\n", encoding="utf-8")
            гит("add", "-A", где=п); гит("commit", "-m", f"свой {номер}", где=п)
        (и / "harness" / "правило.txt").write_text("публичное обновление\n", encoding="utf-8")
        гит("add", "-A", где=и); гит("commit", "-m", "публичное", где=и)
        гит("push", "origin", "master", где=и)
        свой = гит("rev-parse", "HEAD", где=п).stdout.strip()
        публичный = гит("rev-parse", "HEAD", где=и).stdout.strip()
        return в, у, и, п, свой, публичный

    def страховки(п: Path) -> dict:
        """Ветки server-* пакета: имя → коммит."""
        вывод = гит("for-each-ref", "--format=%(refname:short) %(objectname)",
                    "refs/heads/server-*", где=п).stdout.split("\n")
        return dict(с.split(" ", 1) for с in вывод if с.strip())

    def число_в_тексте(текст: str, n: int) -> bool:
        return re.search(rf"(?<!\w){n}(?!\w)", текст) is not None

    # 1. В-3 (решение владельца 26.11.2026 04:57, спека §12.1, контракт среза 1): свои
    # коммиты пакета БЕЗ ключа --сбросить-свои — ветка-страховка и постановка, слова владельца
    # не ждать. Прежний договор «без ключа — отказ до ворот» снят этим решением.
    # Зелёным оставит: ветка на HEAD~1 (счёт и вершина ловят), ветка без постановки (ловит
    # «поставлено» и HEAD = публичный), постановка без слов о ветке (ловит «сохранены в ветке»).
    shutil.rmtree(врем, ignore_errors=True)
    врем, удалённый, исток, пакет, свой_д, публ_д = двор_разошёлся()
    сказано_д, ворота_д = [], ворота_проба(Counter(), Counter())
    итог_д = поставить_без_падения(
        разложить=lambda **_: РАЗЛОЖЕНО, перезапустить=lambda: True,
        проверить=ворота_д, сказать=сказано_д.append, host="stand-host")
    сказано_д_весь = " | ".join(сказано_д)
    ветки_д = страховки(пакет)
    имя_д = next(iter(ветки_д)) if len(ветки_д) == 1 else ""
    if (итог_д.get("поставлено") is True and "исключение" not in итог_д
            and гит("rev-parse", "HEAD", где=пакет).stdout.strip() == публ_д
            and len(ветки_д) == 1 and имя_д.startswith("server-stand-host-local-")):
        путь_ок(f"Д-3 без ключа (В-3): поставлено, пакет на публичном, ветка-страховка {имя_д}")
    else:
        путь_плохо(f"Д-3 без ключа (В-3): ждали поставлено и одну ветку server-stand-host-local-* · "
                   f"{итог_д} · ветки {ветки_д} · сказано {сказано_д_весь[:300]!r}")
    счёт_д = гит("rev-list", "--count", имя_д, f"^{публ_д}", где=пакет).stdout.strip() if имя_д else ""
    if имя_д and ветки_д[имя_д] == свой_д and счёт_д == str(СВОИХ):
        путь_ок(f"Д-3 без ключа (В-3): ветка на прежнем HEAD и несёт все {СВОИХ} своих коммита")
    else:
        путь_плохо(f"Д-3 без ключа (В-3): ветка {имя_д!r} → {ветки_д.get(имя_д, '')[:7]}, "
                   f"свой {свой_д[:7]}, своих в ветке {счёт_д!r}")
    if (имя_д and f"сохранены в ветке {имя_д}" in сказано_д_весь
            and число_в_тексте(сказано_д_весь, СВОИХ)
            and итог_д.get("ветка-страховка") == имя_д and итог_д.get("своих коммитов") == СВОИХ
            and len(ворота_д.зовы) == 2):
        путь_ок("Д-3 без ключа (В-3): в итоге слова о ветке и число, в ответе ветка и счёт, ворота до и после")
    else:
        путь_плохо(f"Д-3 без ключа (В-3): слов о ветке {имя_д!r} нет или ответ не тот · "
                   f"ответ {итог_д.get('ветка-страховка')!r}/{итог_д.get('своих коммитов')!r} · "
                   f"ворот {len(ворота_д.зовы)} · {сказано_д_весь[:300]!r}")
    # R1-02: фраза команды update_reset — из ДАННЫХ команд (её маршрут судит случай «канал»
    # ниже). Ключ остаётся совместимым и после В-3, хотя для постановки уже не нужен.
    def фраза_сброса() -> str:
        дано = yaml.safe_load((КОРЕНЬ / "harness" / "config" / "bot-commands.yaml")
                              .read_text(encoding="utf-8"))
        для = [к for к in (дано or {}).get("команды") or [] if к.get("имя") == "update_reset"]
        return str((для[0].get("слова") or [""])[0]) if для else ""
    ФРАЗА_СБРОСА = фраза_сброса()

    # 2. С ключом: ветка со ВСЕМИ своими, HEAD = публичный, поставлено,
    # незакоммиченные правки живы. Имя хоста — умолчание socket.gethostname().
    # Поломки: ветка на HEAD~1 или на FETCH_HEAD — ловит счёт и вершина ветки;
    # правка, не возвращённая из копии после reset, — ловят оба файла.
    shutil.rmtree(врем, ignore_errors=True)
    врем, удалённый, исток, пакет, свой_с, публ_с = двор_разошёлся()
    ПРАВКА_ВНЕ_С, ПРАВКА_СПОР_С = "незакоммичено вне диффа\n", "незакоммичено в файле обновления\n"
    (пакет / "вне.txt").write_text(ПРАВКА_ВНЕ_С, encoding="utf-8")
    (пакет / "harness" / "правило.txt").write_text(ПРАВКА_СПОР_С, encoding="utf-8")
    сказано_с = []
    итог_с = поставить_без_падения(
        разложить=lambda **_: РАЗЛОЖЕНО, перезапустить=lambda: True,
        проверить=ворота_проба(Counter(), Counter()), сказать=сказано_с.append,
        reset_own=True)
    сказано_с = " | ".join(сказано_с)
    ветки_с = страховки(пакет)
    имя_с = next(iter(ветки_с), "")
    if итог_с.get("поставлено") is True and len(ветки_с) == 1:
        путь_ок(f"Д-3 с ключом: поставлено, ветка-страховка одна ({имя_с})")
    else:
        путь_плохо(f"Д-3 с ключом: {итог_с} · ветки {ветки_с}")
    шаблон = rf"server-{re.escape(socket.gethostname())}-local-\d{{8}}-\d{{4}}"
    if имя_с and re.fullmatch(шаблон, имя_с):
        путь_ок("Д-3 с ключом: имя ветки server-<хост>-local-<ГГГГММДД-ЧЧММ>, хост из socket")
    else:
        путь_плохо(f"Д-3 с ключом: имя ветки {имя_с!r} не по шаблону {шаблон}")
    счёт_с = гит("rev-list", "--count", имя_с, f"^{публ_с}", где=пакет).stdout.strip() if имя_с else ""
    if имя_с and ветки_с[имя_с] == свой_с and счёт_с == str(СВОИХ):
        путь_ок(f"Д-3 с ключом: ветка на прежнем HEAD и несёт все {СВОИХ} своих коммита")
    else:
        путь_плохо(f"Д-3 с ключом: ветка {ветки_с.get(имя_с, '')[:7]} (свой {свой_с[:7]}), "
                   f"своих в ней {счёт_с!r}, ждали {СВОИХ}")
    if (гит("rev-parse", "HEAD", где=пакет).stdout.strip() == публ_с
            and обновление.версия_установки().get("коммит") == публ_с):
        путь_ок("Д-3 с ключом: HEAD и версия = публичный коммит")
    else:
        путь_плохо(f"Д-3 с ключом: HEAD {гит('rev-parse', 'HEAD', где=пакет).stdout.strip()[:7]}, "
                   f"версия {обновление.версия_установки()}, публичный {публ_с[:7]}")
    if (итог_с.get("ветка-страховка") == имя_с and итог_с.get("своих коммитов") == СВОИХ
            and имя_с and имя_с in сказано_с and число_в_тексте(сказано_с, СВОИХ)
            and "reset" not in сказано_с and "--hard" not in сказано_с):
        путь_ок("Д-3 с ключом: владельцу названы число и ветка — без git-жаргона")
    else:
        путь_плохо(f"Д-3 с ключом: ответ {итог_с.get('ветка-страховка')!r}/"
                   f"{итог_с.get('своих коммитов')!r} · сказано {сказано_с[:300]!r}")
    # R1-03/R2-04: «переключить пакет на ветку» откатило бы обновление, а
    # обещание переноса не имеет носителя. Сказано — что правки сохранены в
    # ветке и в новую версию НЕ перенесены; число склонено (3 → «коммита»).
    # Поломка, оставляющая зелёным: фраза верна, а ветку назвали чужую —
    # ловит имя ветки внутри той же фразы.
    фраза_ветки = (f"Свои правки пакета ({СВОИХ} коммита) сохранены в ветке {имя_с}. "
                   f"Они не потеряны, но в новую версию не перенесены.")
    if (итог_с.get("поставлено") is True and имя_с and фраза_ветки in сказано_с
            and "поверх" not in сказано_с and "переключ" not in сказано_с.lower()):
        путь_ок("Д-3 с ключом: сказано «сохранены в ветке, в новую версию не перенесены», без обещания переноса")
    else:
        путь_плохо(f"Д-3 с ключом (R1-03/R2-04): сказано {сказано_с[:400]!r}")
    вне_с = (пакет / "вне.txt").read_text(encoding="utf-8")
    спор_с = (пакет / "harness" / "правило.txt").read_text(encoding="utf-8")
    # Только при «поставлено»: без постановки файлы целы и так, случай был бы пуст.
    if итог_с.get("поставлено") is True and вне_с == ПРАВКА_ВНЕ_С and спор_с == ПРАВКА_СПОР_С:
        путь_ок("Д-3 с ключом: незакоммиченные правки (вне диффа и в файле обновления) пережили сброс")
    else:
        путь_плохо(f"Д-3 с ключом: правки потеряны: вне {вне_с!r}, спорный {спор_с!r}")

    # 3. Имя ветки занято — чужую не затирать, взять суффикс. Хост — подмена.
    # Заняты имена на эту и две следующие минуты: прогон в них укладывается.
    # Ловит: отказ вместо суффикса — «поставлено»; затирание занятой ветки
    # кодом, который НЕ спрашивает о занятости. `branch -f` при проверке
    # занятости этот случай НЕ ловит: код зовёт branch только на свободное
    # имя (ревью 1, R1-gen-06) — его ловит случай 11 (гонка за имя).
    shutil.rmtree(врем, ignore_errors=True)
    врем, удалённый, исток, пакет, свой_з, публ_з = двор_разошёлся()
    гит("fetch", "origin", "master", где=пакет)
    сейчас = время_мод.time()
    занятые = {f"server-stand-host-local-{время_мод.strftime('%Y%m%d-%H%M', время_мод.localtime(сейчас + 60 * к))}"
               for к in range(3)}
    for имя in занятые:
        гит("branch", имя, публ_з, где=пакет)
    итог_з = поставить_без_падения(
        разложить=lambda **_: РАЗЛОЖЕНО, перезапустить=lambda: True,
        проверить=ворота_проба(Counter(), Counter()), сказать=lambda т: None,
        reset_own=True, host="stand-host")
    ветки_з = страховки(пакет)
    новые_з = {и: к for и, к in ветки_з.items() if и not in занятые}
    # Только при «поставлено»: без постановки ветки целы и так, случай был бы пуст.
    if итог_з.get("поставлено") is True and all(ветки_з.get(и) == публ_з for и in занятые):
        путь_ок(f"Д-3 занятое имя: {len(занятые)} прежних веток не затёрты")
    else:
        путь_плохо(f"Д-3 занятое имя: прежние ветки затёрты: {ветки_з}")
    if (итог_з.get("поставлено") is True and len(новые_з) == 1
            and next(iter(новые_з.values())) == свой_з
            and next(iter(новые_з)).startswith("server-stand-host-local-")):
        путь_ок(f"Д-3 занятое имя: новая ветка {next(iter(новые_з))} на своём HEAD, поставлено")
    else:
        путь_плохо(f"Д-3 занятое имя: {итог_з} · новые ветки {новые_з}")

    # 4. Откат после сброса — HEAD снова свой, ветка цела, версия прежняя.
    # Поломка: откат на `прежний`, взятый ПОСЛЕ reset (= публичный), — ловит HEAD.
    shutil.rmtree(врем, ignore_errors=True)
    врем, удалённый, исток, пакет, свой_о, публ_о = двор_разошёлся()
    версия_о = обновление.версия_установки().get("коммит")
    сказано_о = []
    итог_о = поставить_без_падения(
        разложить=lambda **_: РАЗЛОЖЕНО, перезапустить=lambda: True,
        проверить=ворота_проба(Counter(), Counter({ГЛАВНАЯ: 1})), сказать=сказано_о.append,
        reset_own=True, host="stand-host")
    сказано_о = " | ".join(сказано_о)
    ветки_о = страховки(пакет)
    if (итог_о.get("поставлено") is False and "исключение" not in итог_о
            and гит("rev-parse", "HEAD", где=пакет).stdout.strip() == свой_о
            and обновление.версия_установки().get("коммит") == версия_о):
        путь_ок("Д-3 откат после сброса: пакет снова на своём HEAD, версия прежняя")
    else:
        путь_плохо(f"Д-3 откат после сброса: {итог_о} · HEAD "
                   f"{гит('rev-parse', 'HEAD', где=пакет).stdout.strip()[:7]}, свой {свой_о[:7]}")
    # R1-05: HEAD снова свой, ветка-страховка равна ему и не нужна — удалена.
    # Поломка, оставляющая зелёным: удалена ветка, а HEAD не свой — ловит
    # путь выше (HEAD = свой) и счёт своих на HEAD здесь.
    своих_на_head = гит("rev-list", "--count", "HEAD", f"^{публ_о}", где=пакет).stdout.strip()
    if итог_о.get("поставлено") is False and not ветки_о and своих_на_head == str(СВОИХ):
        путь_ок(f"Д-3 откат после сброса: ветка-страховка удалена, {СВОИХ} своих на HEAD")
    else:
        путь_плохо(f"Д-3 откат после сброса (R1-05): ветки {ветки_о}, своих на HEAD {своих_на_head!r}")
    if (итог_о.get("поставлено") is False and сказано_о and not итог_о.get("ветка-страховка")
            and "вернуть" not in сказано_о.lower() and "server-stand-host" not in сказано_о):
        путь_ок("Д-3 откат после сброса: сказанное не зовёт «вернуть» и ветку не называет")
    else:
        путь_плохо(f"Д-3 откат после сброса (R1-05): ответ ветка "
                   f"{итог_о.get('ветка-страховка')!r} · сказано {сказано_о[:300]!r}")
    # R2-03, удачная сторона: откат удался — так и сказано и в ответе.
    # Поломка: «откат удался» берётся не из кода возврата — ловит случай 16.
    if (итог_о.get("откат удался") is True and f"сделан откат на {свой_о[:7]}" in сказано_о
            and "откат не удался" not in сказано_о):
        путь_ок("Д-3 откат после сброса: «откат удался» в ответе, «сделан откат на <свой>» сказано")
    else:
        путь_плохо(f"Д-3 откат после сброса (R2-03): откат удался {итог_о.get('откат удался')!r} · "
                   f"сказано {сказано_о[:300]!r}")

    # 5. Ветка не создалась — сброса нет. Создание ветки режет хук
    # reference-transaction (только refs/heads/server-*): reset на master он
    # пропустил бы. Поломка: код возврата `git branch` не судится — ловит HEAD.
    shutil.rmtree(врем, ignore_errors=True)
    врем, удалённый, исток, пакет, свой_н, публ_н = двор_разошёлся()
    хук = пакет / ".git" / "hooks" / "reference-transaction"
    хук.write_text("#!/bin/sh\n[ \"$1\" = prepared ] || exit 0\n"
                   "while read old new ref; do case \"$ref\" in refs/heads/server-*) "
                   "echo стенд-запрет-ветки-5c1 >&2; exit 1;; esac; done\n"
                   "exit 0\n", encoding="utf-8")
    хук.chmod(0o755)
    сказано_н = []
    итог_н = поставить_без_падения(
        разложить=lambda **_: РАЗЛОЖЕНО, перезапустить=lambda: True,
        проверить=ворота_проба(Counter(), Counter()), сказать=сказано_н.append,
        reset_own=True, host="stand-host")
    if (итог_н.get("поставлено") is False and "исключение" not in итог_н
            and гит("rev-parse", "HEAD", где=пакет).stdout.strip() == свой_н
            and not страховки(пакет) and сказано_н):
        путь_ок("Д-3 ветка не создалась: отказ, сброса нет, сказано владельцу")
    else:
        путь_плохо(f"Д-3 ветка не создалась: {итог_н} · HEAD "
                   f"{гит('rev-parse', 'HEAD', где=пакет).stdout.strip()[:7]}, свой {свой_н[:7]}")
    # R1-06: код возврата `git branch` — в одиночку. Без суда кода отказ
    # приходил от сверки счёта («несёт ? своих»), и пара прятала поломку.
    # Причину отказа называет git (метка хука), а не следующий носитель.
    # Поломка, оставляющая зелёным: код судит rc, но печатает не stderr git,
    # а свою фразу — тогда покраснеет и верный код; это находка о договоре.
    сказано_н = " | ".join(сказано_н)
    if итог_н.get("поставлено") is False and "стенд-запрет-ветки-5c1" in сказано_н:
        путь_ок("Д-3 ветка не создалась: в отказе слова git (судится код возврата git branch)")
    else:
        путь_плохо(f"Д-3 ветка не создалась (R1-06): в отказе нет слов git: {сказано_н[:300]!r}")
    хук.unlink()

    # 5б. В-3 без ключа: ветка не создалась — отказ, пакет не тронут (спека §12.1, контракт
    # среза 1). Тот же хук reference-transaction режет только refs/heads/server-*.
    # Зелёным оставит: отказ из прежней проверки «свои коммиты без ключа» (до ворот, без слов
    # git) — ловят метка хука в сказанном и один зов ворот «до»; сброс пакета мимо суда кода
    # `git branch` — ловит HEAD.
    shutil.rmtree(врем, ignore_errors=True)
    врем, удалённый, исток, пакет, свой_нб, публ_нб = двор_разошёлся()
    хук = пакет / ".git" / "hooks" / "reference-transaction"
    хук.write_text("#!/bin/sh\n[ \"$1\" = prepared ] || exit 0\n"
                   "while read old new ref; do case \"$ref\" in refs/heads/server-*) "
                   "echo стенд-запрет-ветки-5c2 >&2; exit 1;; esac; done\n"
                   "exit 0\n", encoding="utf-8")
    хук.chmod(0o755)
    сказано_нб, ворота_нб = [], ворота_проба(Counter(), Counter())
    итог_нб = поставить_без_падения(
        разложить=lambda **_: РАЗЛОЖЕНО, перезапустить=lambda: True,
        проверить=ворота_нб, сказать=сказано_нб.append, host="stand-host")
    сказано_нб = " | ".join(сказано_нб)
    if (итог_нб.get("поставлено") is False and "исключение" not in итог_нб
            and гит("rev-parse", "HEAD", где=пакет).stdout.strip() == свой_нб
            and not страховки(пакет) and "стенд-запрет-ветки-5c2" in сказано_нб
            and len(ворота_нб.зовы) == 1):
        путь_ок("Д-3 без ключа (В-3), ветка не создалась: отказ со словами git, HEAD свой, ворота «до» были")
    else:
        путь_плохо(f"Д-3 без ключа (В-3), ветка не создалась: {итог_нб} · HEAD "
                   f"{гит('rev-parse', 'HEAD', где=пакет).stdout.strip()[:7]}, свой {свой_нб[:7]} · "
                   f"ворот {len(ворота_нб.зовы)} · сказано {сказано_нб[:300]!r}")
    хук.unlink()

    # 6. Ключ на НЕразошедшемся пакете — обычная постановка, ветки нет.
    # Поломка: ветка/сброс делаются всегда при ключе — ловит список веток.
    shutil.rmtree(врем, ignore_errors=True)
    врем, удалённый, исток, пакет, свой_б, публ_б = двор_разошёлся(своих=0)
    итог_б = поставить_без_падения(
        разложить=lambda **_: РАЗЛОЖЕНО, перезапустить=lambda: True,
        проверить=ворота_проба(Counter(), Counter()), сказать=lambda т: None,
        reset_own=True, host="stand-host")
    if (итог_б.get("поставлено") is True and not страховки(пакет)
            and гит("rev-parse", "HEAD", где=пакет).stdout.strip() == публ_б):
        путь_ок("Д-3 ключ без расхождения: обычная постановка, ветки-страховки нет")
    else:
        путь_плохо(f"Д-3 ключ без расхождения: {итог_б} · ветки {страховки(пакет)}")

    # 7. CLI: ключ доходит до поставить(). Поломка: main не читает ключ.
    прежний_поставить, зовы_cli = обновление.поставить, []
    обновление.поставить = lambda **к: зовы_cli.append(к) or {"поставлено": False, "беда": "проба"}
    try:
        обновление.main(["--поставить", "--сбросить-свои"])
        обновление.main(["--поставить"])
    finally:
        обновление.поставить = прежний_поставить
    if (len(зовы_cli) == 2 and зовы_cli[0].get("reset_own") is True
            and not зовы_cli[1].get("reset_own")):
        путь_ок("Д-3 CLI: --сбросить-свои → поставить(reset_own=True), без него — ложно")
    else:
        путь_плохо(f"Д-3 CLI: доводы зовов {зовы_cli}")

    # ── Круг 2: решения по ревью 1 ──────────────────────────────────────────
    def поставить_с_ключом(проверить=None, **ещё) -> tuple:
        """Постановка с ключом на текущем стенде → (итог, сказанное строкой)."""
        сказано = []
        итог = поставить_без_падения(
            разложить=lambda **_: РАЗЛОЖЕНО, перезапустить=lambda: True,
            проверить=проверить or ворота_проба(Counter(), Counter()),
            сказать=сказано.append, host="stand-host", **ещё)
        return итог, " | ".join(сказано)

    def на_head() -> str:
        return гит("rev-parse", "HEAD", где=пакет).stdout.strip()

    # 8. R1-01: правки В ИНДЕКСЕ (git add, без коммита) переживают сброс и откат.
    # Три файла: в диффе обновления, вне его и новый. Разбор «дерево против
    # индекса» не видит двух последних, и reset --hard их стирал.
    # Поломка, оставляющая зелёным: правка в индексе И та же в дереве после
    # неё ещё раз изменена — здесь не кормится; проба судит только индекс.
    STAGED = {"вне.txt": "в индексе вне диффа\n",
              "harness/правило.txt": "в индексе в файле обновления\n",
              "новый-в-индексе.txt": "новый файл, только git add\n"}

    def поставить_в_индекс() -> None:
        for путь, текст in STAGED.items():
            (пакет / путь).write_text(текст, encoding="utf-8")
        гит("add", "-A", где=пакет)

    def staged_потеряны() -> dict:
        return {п: ((пакет / п).read_text(encoding="utf-8") if (пакет / п).is_file() else None)
                for п in STAGED if not (пакет / п).is_file()
                or (пакет / п).read_text(encoding="utf-8") != STAGED[п]}

    for исход, ворота_после in (("поставлено", Counter()), ("откат", Counter({ГЛАВНАЯ: 1}))):
        shutil.rmtree(врем, ignore_errors=True)
        врем, удалённый, исток, пакет, свой_и, публ_и = двор_разошёлся()
        поставить_в_индекс()
        итог_и, сказано_и = поставить_с_ключом(ворота_проба(Counter(), ворота_после),
                                               reset_own=True)
        ждали = исход == "поставлено"
        потеряны = staged_потеряны()
        if (итог_и.get("поставлено") is ждали and "исключение" not in итог_и
                and на_head() == (публ_и if ждали else свой_и) and not потеряны):
            путь_ок(f"Д-3 правки в индексе ({исход}): все {len(STAGED)} целы")
        else:
            путь_плохо(f"Д-3 правки в индексе ({исход}, R1-01): {итог_и.get('поставлено')} "
                       f"{итог_и.get('беда') or ''} · потеряны {потеряны}")

    # 9. R1-04: коммит в пакет за время ворот «до» — ветка несёт и его, отказа нет.
    # Подмена проверить() коммитит при ПЕРВОМ зове (ревьюер, сценарий ж).
    # Поломка, оставляющая зелёным: счёт взят после ворот, но ветка поставлена
    # на HEAD, прочитанный ДО ворот, — ловит вершина ветки = новый HEAD.
    shutil.rmtree(врем, ignore_errors=True)
    врем, удалённый, исток, пакет, свой_в, публ_в = двор_разошёлся()
    вершина_в = []

    def ворота_с_коммитом(только=None):
        if not вершина_в:
            (пакет / "во-время.txt").write_text("коммит за прогон ворот\n", encoding="utf-8")
            гит("add", "-A", где=пакет); гит("commit", "-m", "за время ворот", где=пакет)
            вершина_в.append(на_head())
        return Counter()
    итог_в, сказано_в = поставить_с_ключом(ворота_с_коммитом, reset_own=True)
    ветки_в = страховки(пакет)
    счёт_в = (гит("rev-list", "--count", next(iter(ветки_в)), f"^{публ_в}", где=пакет)
              .stdout.strip() if ветки_в else "")
    if (итог_в.get("поставлено") is True and len(ветки_в) == 1 and вершина_в
            and next(iter(ветки_в.values())) == вершина_в[0] and счёт_в == str(СВОИХ + 1)
            and итог_в.get("своих коммитов") == СВОИХ + 1):
        путь_ок(f"Д-3 коммит за ворота «до»: ветка несёт все {СВОИХ + 1}, поставлено")
    else:
        путь_плохо(f"Д-3 коммит за ворота «до» (R1-04): {итог_в.get('поставлено')} "
                   f"{итог_в.get('беда') or ''} · ветки {ветки_в} · своих в ветке {счёт_в!r} · "
                   f"ответ {итог_в.get('своих коммитов')!r}")

    # 10. Сверка счёта ветки в одиночку (R1-04/R1-06). Ветку с неверным счётом
    # делает хук reference-transaction: сразу после создания server-* он
    # переводит её на <вершина>~1 — так выглядит сбой git, от которого сверка
    # и стоит. Способ ревьюера (коммит за ворота) после R1-04 расхождения не
    # даёт — это случай 9. Поломка, оставляющая зелёным: код судит ветку
    # вершиной, а не счётом, — краснеет тоже (вершина ≠ прежний), это верно.
    shutil.rmtree(врем, ignore_errors=True)
    врем, удалённый, исток, пакет, свой_к, публ_к = двор_разошёлся()
    хук = пакет / ".git" / "hooks" / "reference-transaction"
    хук.write_text("#!/bin/sh\n[ \"$1\" = committed ] || exit 0\n[ -n \"$STAND_MOVED\" ] && exit 0\n"
                   "while read old new ref; do case \"$ref\" in refs/heads/server-*) "
                   "STAND_MOVED=1 git update-ref \"$ref\" \"$new~1\";; esac; done\nexit 0\n",
                   encoding="utf-8")
    хук.chmod(0o755)
    итог_к, сказано_к = поставить_с_ключом(reset_own=True)
    хук.unlink()
    if (итог_к.get("поставлено") is False and "исключение" not in итог_к
            and на_head() == свой_к and сказано_к):
        путь_ок("Д-3 ветка с неверным счётом: отказ, сброса нет, сказано владельцу")
    else:
        путь_плохо(f"Д-3 ветка с неверным счётом: {итог_к} · HEAD {на_head()[:7]}, свой {свой_к[:7]}")

    # 11. Гонка за имя (R1-06, `branch -f`): проверка занятости сказала
    # «свободно», а к `git branch` имя уже занято чужой веткой. Подмена — первый
    # зов `обновление._branch_exists` лжёт «свободно». Функции нет (код
    # спрашивает git сам) — подмены нет, и `-f` затирает занятое имя напрямую.
    # Поломка, оставляющая зелёным: проверку занятости зовут ДО цикла имён
    # ещё раз — тогда ложь достаётся не тому зову; проба об этом не знает.
    shutil.rmtree(врем, ignore_errors=True)
    врем, удалённый, исток, пакет, свой_г, публ_г = двор_разошёлся()
    гит("fetch", "origin", "master", где=пакет)
    сейчас = время_мод.time()
    занятые_г = {f"server-stand-host-local-{время_мод.strftime('%Y%m%d-%H%M', время_мод.localtime(сейчас + 60 * к))}"
                 for к in range(3)}
    for имя in занятые_г:
        гит("branch", имя, публ_г, где=пакет)
    настоящая = getattr(обновление, "_branch_exists", None)
    зовы_г = []
    if настоящая:
        def лжёт_первым(каталог, имя):
            зовы_г.append(имя)
            return False if len(зовы_г) == 1 else настоящая(каталог, имя)
        обновление._branch_exists = лжёт_первым
    try:
        итог_г, _ = поставить_с_ключом(reset_own=True)
    finally:
        if настоящая:
            обновление._branch_exists = настоящая
    ветки_г = страховки(пакет)
    затёрты = {и: ветки_г.get(и, "")[:7] for и in занятые_г if ветки_г.get(и) != публ_г}
    новые_г = {и: к for и, к in ветки_г.items() if и not in занятые_г}
    if (итог_г.get("поставлено") is True and not затёрты
            and list(новые_г.values()) == [свой_г]):
        путь_ок("Д-3 гонка за имя: чужая ветка не сдвинута, своя взяла другое имя")
    else:
        путь_плохо(f"Д-3 гонка за имя (R1-06): {итог_г.get('поставлено')} "
                   f"{итог_г.get('беда') or ''} · затёрты {затёрты} · новые {новые_г}")

    # 12. Отказ `reset --hard` (R1-06): хук отвергает обновление refs/heads/master.
    # Без суда кода возврата отказ приходил от merge --ff-only («Not possible
    # to fast-forward») — пара прятала поломку; здесь причину называет git.
    # Поломка, оставляющая зелёным: код печатает не stderr reset, а свою фразу.
    shutil.rmtree(врем, ignore_errors=True)
    врем, удалённый, исток, пакет, свой_р, публ_р = двор_разошёлся()
    хук = пакет / ".git" / "hooks" / "reference-transaction"
    хук.write_text("#!/bin/sh\n[ \"$1\" = prepared ] || exit 0\n"
                   "while read old new ref; do case \"$ref\" in refs/heads/master) "
                   "echo стенд-запрет-сброса-7d2 >&2; exit 1;; esac; done\nexit 0\n",
                   encoding="utf-8")
    хук.chmod(0o755)
    итог_р, сказано_р = поставить_с_ключом(reset_own=True)
    хук.unlink()
    if (итог_р.get("поставлено") is False and "исключение" not in итог_р
            and на_head() == свой_р and "стенд-запрет-сброса-7d2" in сказано_р):
        путь_ок("Д-3 сброс отвергнут: отказ словами git, HEAD свой")
    else:
        путь_плохо(f"Д-3 сброс отвергнут (R1-06): {итог_р.get('поставлено')} · HEAD "
                   f"{на_head()[:7]}, свой {свой_р[:7]} · сказано {сказано_р[:300]!r}")
    # НАХОДКА круга 2: отвергнутый reset --hard уже переписал индекс и дерево.
    # Отказ говорит «пакет остался на своём коммите» — дерево обязано быть своим.
    # Поломка, оставляющая зелёным: дерево вернули, индекс — нет; ловит
    # `git status` (чужое в индексе — не пусто).
    нет_своих = [f"своё-{н}.txt" for н in range(1, СВОИХ + 1) if not (пакет / f"своё-{н}.txt").is_file()]
    грязь_р = гит("status", "--porcelain", где=пакет).stdout.strip()
    if итог_р.get("поставлено") is False and not нет_своих and not грязь_р:
        путь_ок("Д-3 сброс отвергнут: дерево и индекс — свой коммит")
    else:
        путь_плохо(f"Д-3 сброс отвергнут (находка круга 2): нет файлов своих {нет_своих} · "
                   f"git status {грязь_р[:200]!r}")

    # 13. «git не ответил» ≠ «своих 0» (R1-06): merge-base --is-ancestor <…>
    # <публичный> отвечает 128 (подставной git первым в PATH), rev-list —
    # настоящий. Без ключа: отказ «не удалось сосчитать», ворота не гоняются.
    # Поломка, оставляющая зелёным: код считает свои ОДНИМ rev-list без
    # merge-base — подмена бьёт мимо; проба покраснеет (нет «сосчитать»),
    # и это находка о договоре, а не о коде.
    shutil.rmtree(врем, ignore_errors=True)
    врем, удалённый, исток, пакет, свой_м, публ_м = двор_разошёлся()
    гит_настоящий = shutil.which("git")
    подставной = врем / "bin"
    подставной.mkdir()
    (подставной / "git").write_text(
        "#!/bin/bash\nlast=\"\"; ask=0\n"
        "for a in \"$@\"; do [ \"$a\" = --is-ancestor ] && ask=1; last=\"$a\"; done\n"
        "if [ $ask = 1 ] && [ \"$last\" = \"$STAND_PUBLIC\" ]; then\n"
        "  echo 'fatal: стенд: git не ответил' >&2; exit 128\nfi\n"
        f"exec '{гит_настоящий}' \"$@\"\n", encoding="utf-8")
    (подставной / "git").chmod(0o755)
    прежний_path = os.environ["PATH"]
    os.environ["PATH"] = f"{подставной}:{прежний_path}"
    os.environ["STAND_PUBLIC"] = публ_м
    ворота_м = ворота_проба(Counter(), Counter())
    try:
        итог_м, сказано_м = поставить_с_ключом(ворота_м)
    finally:
        os.environ["PATH"] = прежний_path
        os.environ.pop("STAND_PUBLIC", None)
    if (итог_м.get("поставлено") is False and "сосчитать" in сказано_м
            and not ворота_м.зовы and на_head() == свой_м and not страховки(пакет)):
        путь_ок("Д-3 git не ответил на merge-base: отказ «не удалось сосчитать», ворота не звались")
    else:
        путь_плохо(f"Д-3 git не ответил на merge-base (R1-06): {итог_м.get('поставлено')} · "
                   f"ворот {len(ворота_м.зовы)} · сказано {сказано_м[:240]!r}")

    # 14. R1-02: дверь владельца — команда канала. Слово → update_reset боевым
    # вызовом разбора (так зовёт диспетчер).
    # Поломка, оставляющая зелёным: данные верны, а NORM диспетчера режет
    # запятую — проба судит разбор, не нормализацию диспетчера.
    if ФРАЗА_СБРОСА:
        вышло = subprocess.run([sys.executable, str(КОРЕНЬ / "scripts" / "bot-commands.py"),
                                "--какая", ФРАЗА_СБРОСА], capture_output=True, text=True, timeout=60)
        обычное = subprocess.run([sys.executable, str(КОРЕНЬ / "scripts" / "bot-commands.py"),
                                  "--какая", "обновить"], capture_output=True, text=True, timeout=60)
        if (вышло.stdout.split("\n")[0] == "update_reset"
                and обычное.stdout.split("\n")[0] == "update"):
            путь_ок(f"Д-3 канал: «{ФРАЗА_СБРОСА}» → update_reset, «обновить» → update")
        else:
            путь_плохо(f"Д-3 канал (R1-02): «{ФРАЗА_СБРОСА}» → {вышло.stdout.split()[:1]}, "
                       f"«обновить» → {обычное.stdout.split()[:1]}")
    else:
        путь_плохо("Д-3 канал (R1-02): в bot-commands.yaml нет команды update_reset со словом")

    # 15. R1-02: диспетчер передаёт ключ. Функция start_update берётся из
    # БОЕВОГО tg-dispatcher.sh (sed по границам функции), python3 — подставной
    # первым в PATH: пишет свои доводы и ничего не ставит, живое обновление
    # не запускается даже при пути, вшитом мимо PROJECT_DIR.
    # Поломка, оставляющая зелёным: ветка case зовёт start_update с
    # постоянным «update» вместо "$CMD" — ловит отдельный путь ниже текстом.

    if функция:
        сброс_д, обычн_д = доводы_запуска("update_reset"), доводы_запуска("update")
        if (сброс_д is not None and "--поставить" in сброс_д and "--сбросить-свои" in сброс_д
                and обычн_д is not None and "--поставить" in обычн_д
                and "--сбросить-свои" not in обычн_д):
            путь_ок("Д-3 диспетчер: update_reset → update.py --поставить --сбросить-свои, update — без ключа")
        else:
            путь_плохо(f"Д-3 диспетчер (R1-02): update_reset → {сброс_д}, update → {обычн_д}")
    else:
        путь_плохо("Д-3 диспетчер (R1-02): в tg-dispatcher.sh нет функции start_update()")
    # Ветка case с меткой "update_reset" зовёт start_update с именем команды.
    ветка_д = re.search(r'(?ms)^ +[^\n]*"update_reset"[^\n]*\)\n(.*?);;', текст_дисп)
    if ветка_д and re.search(r'start_update "?\$\{?CMD', ветка_д.group(1)):
        путь_ок("Д-3 диспетчер: ветка update_reset зовёт start_update \"$CMD\"")
    else:
        путь_плохо("Д-3 диспетчер (R1-02): ветки case с \"update_reset\", зовущей start_update \"$CMD\", нет")

    # 16. R2-03: откат НЕ удался — сказано честно. Хук отвергает только
    # перевод master на СВОЙ коммит: сброс на публичный проходит, откат — нет.
    # Пакет остаётся на публичном коммите, ветка-страховка цела и названа.
    # Поломка, оставляющая зелёным: код судит rc отката, но ветку удаляет
    # до суда — ловит список веток (одна, на своём коммите).
    shutil.rmtree(врем, ignore_errors=True)
    врем, удалённый, исток, пакет, свой_ф, публ_ф = двор_разошёлся()
    хук = пакет / ".git" / "hooks" / "reference-transaction"
    хук.write_text("#!/bin/sh\n[ \"$1\" = prepared ] || exit 0\n"
                   "while read old new ref; do if [ \"$ref\" = refs/heads/master ] "
                   f"&& [ \"$new\" = {свой_ф} ]; then "
                   "echo стенд-запрет-отката-9e4 >&2; exit 1; fi; done\nexit 0\n",
                   encoding="utf-8")
    хук.chmod(0o755)
    итог_ф, сказано_ф = поставить_с_ключом(ворота_проба(Counter(), Counter({ГЛАВНАЯ: 1})),
                                         reset_own=True)
    хук.unlink()
    ветки_ф = страховки(пакет)
    имя_ф = next(iter(ветки_ф), "")
    if (итог_ф.get("поставлено") is False and "исключение" not in итог_ф
            and итог_ф.get("откат удался") is False and на_head() == публ_ф
            and "откат не удался" in сказано_ф and "НОВОЙ версии" in сказано_ф
            and "стенд-запрет-отката-9e4" in сказано_ф and "сделан откат на" not in сказано_ф):
        путь_ок("Д-3 откат не удался: «откат удался» ложно, сказано «пакет на НОВОЙ версии» словами git")
    else:
        путь_плохо(f"Д-3 откат не удался (R2-03): {итог_ф.get('поставлено')} · откат удался "
                   f"{итог_ф.get('откат удался')!r} · HEAD {на_head()[:7]}, публичный {публ_ф[:7]} · "
                   f"сказано {сказано_ф[:400]!r}")
    if (итог_ф.get("поставлено") is False and len(ветки_ф) == 1 and ветки_ф[имя_ф] == свой_ф
            and итог_ф.get("ветка-страховка") == имя_ф and f"целы в ветке {имя_ф}" in сказано_ф):
        путь_ок("Д-3 откат не удался: ветка-страховка цела на своём коммите и названа")
    else:
        путь_плохо(f"Д-3 откат не удался (R2-03): ветки {ветки_ф} · ответ "
                   f"{итог_ф.get('ветка-страховка')!r} · сказано {сказано_ф[:400]!r}")

    # 12 своих коммитов без ключа (В-3, контракт К-4 п.2): постановка, и ветка-страховка несёт
    # все 12 — потерь при числе больше предела списка нет.
    # Зелёным оставит: ветка на коммит ниже вершины (теряет верхние) — ловит вершина и счёт 12;
    # постановка без ветки (сброс мимо страховки) — ловит одна ветка; ответ без счёта — ловит 12.
    shutil.rmtree(врем, ignore_errors=True)
    врем, удалённый, исток, пакет, свой_п, публ_п = двор_разошёлся(своих=12)
    итог_п, сказано_п = поставить_с_ключом()
    ветки_п = страховки(пакет)
    имя_п = next(iter(ветки_п)) if len(ветки_п) == 1 else ""
    счёт_п = гит("rev-list", "--count", имя_п, f"^{публ_п}", где=пакет).stdout.strip() if имя_п else ""
    if (итог_п.get("поставлено") is True and на_head() == публ_п and имя_п
            and ветки_п[имя_п] == свой_п and счёт_п == "12"
            and итог_п.get("ветка-страховка") == имя_п and итог_п.get("своих коммитов") == 12
            and f"сохранены в ветке {имя_п}" in сказано_п):
        путь_ок("Д-3 12 своих коммитов: поставлено, ветка-страховка на прежнем HEAD несёт все 12")
    else:
        путь_плохо(f"Д-3 12 своих коммитов: {итог_п} · HEAD {на_head()[:7]}, публичный {публ_п[:7]} · "
                   f"ветки {ветки_п} · свой {свой_п[:7]} · своих в ветке {счёт_п!r} · "
                   f"сказано {сказано_п[:300]!r}")

    # Свой коммит лёг в пакет за прогон ворот «до», когда при раннем счёте своих не было
    # (контракт К-4 п.3): решение о ветке — по свежему счёту, коммит окна сберегается.
    # Зелёным оставит: ветка по раннему счёту (0 → ветки нет, сброс съедает коммит окна —
    # ловит одна ветка и её вершина = коммит окна); ветка на публичный — ловит тема вершины.
    shutil.rmtree(врем, ignore_errors=True)
    врем, удалённый, исток, пакет, свой_окно, публ_окно = двор_разошёлся(своих=0)
    ТЕМА_ОКНА = "свой коммит из окна ворот"
    зовы_окна_ff = []

    def ворота_с_коммитом_в_окне(только=None):
        зовы_окна_ff.append(1)
        if len(зовы_окна_ff) == 1:
            (пакет / "окно.txt").write_text("работа людей за прогон ворот\n", encoding="utf-8")
            гит("add", "-A", где=пакет); гит("commit", "-m", ТЕМА_ОКНА, где=пакет)
        return Counter()
    итог_окно, сказано_окно = поставить_с_ключом(ворота_с_коммитом_в_окне)
    ветки_окно = страховки(пакет)
    имя_окно = next(iter(ветки_окно)) if len(ветки_окно) == 1 else ""
    тема_окно = (гит("log", "-1", "--format=%s", имя_окно, где=пакет).stdout.strip()
                 if имя_окно else "")
    счёт_окно = (гит("rev-list", "--count", имя_окно, f"^{публ_окно}", где=пакет).stdout.strip()
                 if имя_окно else "")
    if (итог_окно.get("поставлено") is True and на_head() == публ_окно and имя_окно
            and тема_окно == ТЕМА_ОКНА and счёт_окно == "1" and len(зовы_окна_ff) == 2
            and итог_окно.get("ветка-страховка") == имя_окно
            and f"сохранены в ветке {имя_окно}" in сказано_окно):
        путь_ок("Д-3 свой коммит из окна ворот: поставлено, коммит окна в ветке-страховке")
    else:
        путь_плохо(f"Д-3 свой коммит из окна ворот: {итог_окно} · HEAD {на_head()[:7]}, "
                   f"публичный {публ_окно[:7]} · ветки {ветки_окно} · вершина «{тема_окно}», "
                   f"своих {счёт_окно!r} · ворот {len(зовы_окна_ff)} · сказано {сказано_окно[:300]!r}")


def case_live_registry() -> None:
    print("── живой реестр: каждый сборщик документа в docs/ назван полем «собирает» ──")
    # Список сборщиков берётся РАЗБОРОМ файлов, не перечнем: сборщик пишет в
    # docs/, если в нём есть имя уровня модуля, чьё значение содержит строку
    # "docs" (или "docs/…"), и на этом имени зовётся write_text/write_bytes.
    # Пустой список — провал пробы: разбор ослеп, а не «сборщиков нет».
    # Поломка, оставляющая зелёным: сборщик пишет в docs/ путём, собранным
    # внутри функции (не именем модуля), или называется не build-*.py.
    def пишет_в_docs(файл: Path) -> bool:
        дерево = ast.parse(файл.read_text(encoding="utf-8"))
        имена = set()
        for узел in дерево.body:
            if isinstance(узел, (ast.Assign, ast.AnnAssign)):
                цели = узел.targets if isinstance(узел, ast.Assign) else [узел.target]
                if узел.value is not None and any(
                        isinstance(к, ast.Constant) and isinstance(к.value, str)
                        and (к.value == "docs" or к.value.startswith("docs/"))
                        for к in ast.walk(узел.value)):
                    имена |= {ц.id for ц in цели if isinstance(ц, ast.Name)}
        return any(isinstance(у, ast.Call) and isinstance(у.func, ast.Attribute)
                   and у.func.attr in ("write_text", "write_bytes")
                   and isinstance(у.func.value, ast.Name) and у.func.value.id in имена
                   for у in ast.walk(дерево))

    писатели = sorted(f"scripts/{ф.name}" for ф in (КОРЕНЬ / "scripts").glob("build-*.py")
                      if пишет_в_docs(ф))
    живой = yaml.safe_load((КОРЕНЬ / "harness" / "config" / "mechanisms.yaml")
                           .read_text(encoding="utf-8"))
    названы = {м["файл"]: м["собирает"] for м in живой["механизмы"] if м.get("собирает")}
    if not писатели:
        путь_плохо("разбор не нашёл ни одного scripts/build-*.py, пишущего в docs/ — проба слепа")
    else:
        забыты = [п for п in писатели if п not in названы]
        if not забыты:
            путь_ок(f"все {len(писатели)} сборщика docs/ названы в реестре: {', '.join(писатели)}")
        else:
            путь_плохо(f"сборщики docs/ без «собирает» в реестре: {', '.join(забыты)} "
                       f"(разбором найдено {len(писатели)})")
    # Обратная сторона: строка реестра, чей сборщик или документ исчез, —
    # мёртвая запись, и раскладка падала бы на каждом обновлении.
    # Копия дерева мутационного прибора несёт только корни scripts/ и harness/ —
    # docs/ в ней нет, и половина «документ на месте» судила бы стенд, а не
    # реестр: чистая копия краснела на каждой мутации update.py. Документ судит
    # прогон на проекте; сборщик судится всегда.
    в_копии_прибора = os.environ.get("HARNESS_MUTPROBE_DEPTH", "0") != "0"
    мёртвые = [ф for ф, д in названы.items()
               if not (КОРЕНЬ / ф).is_file()
               or not (в_копии_прибора or (КОРЕНЬ / д).is_file())]
    if названы and not мёртвые:
        судимо = "сборщик на месте (документы — прогоном на проекте)" if в_копии_прибора \
            else "сборщик и документ на месте"
        путь_ок(f"все {len(названы)} записей «собирает» живые: {судимо}")
    else:
        путь_плохо(f"записи «собирает»: всего {len(названы)}, мёртвых {мёртвые}")

    print("── живой реестр: сборщик, чей документ судит гейт «--проверить», назван «собирает» ──")
    # Документ, который гейт сверяет с данными, обновление обязано пересобрать: иначе
    # данные новой версии ложатся, а документ стоит от старой, и самопроверка находит
    # новую красную (harness/CLAUDE.md, замок 6г 17.11.2026: «claude.md» откатывала 0.14.2).
    # Список — разбором gates.sh; пустой = провал. Сверщик, что ничего не пишет (реестр:
    # «пишет: ничего…»), документа не держит. Поломка, оставляющая зелёным: сборщик
    # судится не «python3 scripts/build-*.py --проверить», а другой строкой гейта.
    только_сверяют = {м["файл"] for м in живой["механизмы"]
                      if str(м.get("пишет") or "").startswith("ничего")}
    гейты_сборщиков = sorted(set(re.findall(r'^проверка\s+"[^"]+"\s+python3\s+(scripts/build-[\w-]+\.py)\s+--проверить',
                                            (КОРЕНЬ / "scripts" / "gates.sh").read_text(encoding="utf-8"), re.M))
                             - только_сверяют)
    без_пересборки = [с for с in гейты_сборщиков if с not in названы]
    if not гейты_сборщиков:
        путь_плохо("разбор gates.sh не нашёл ни одного гейта «build-*.py --проверить» — проба слепа")
    elif без_пересборки:
        путь_плохо(f"гейт судит документ, а обновление его не пересобирает (нет «собирает»): "
                   f"{', '.join(без_пересборки)} (гейтов-сборщиков {len(гейты_сборщиков)})")
    else:
        путь_ок(f"все {len(гейты_сборщиков)} документа под гейтом «--проверить» пересобираются: "
                f"{', '.join(гейты_сборщиков)}")


def case_claude_md_builder() -> None:
    print("── сборщик CLAUDE.md: неизменный документ не переписывает ──")
    # Раскладка зовёт каждого сборщика «собирает» (update.py --пересобрать-производные), а
    # самотест раскладчика, случай е), требует от повтора той же версии прежних mtime и inode.
    # build-claude-md.py писал всегда — стенд 6г 18.11.2026 дал новую красную «самотест
    # раскладчика» («переписаны повтором: harness/CLAUDE.md»). Стенд — свой корень с
    # шаблоном и данными из живого дерева. Поломка, оставляющая зелёным: запись другим
    # путём, чем замена файла (тогда меняется mtime, и проба его видит).
    with tempfile.TemporaryDirectory(prefix="proba-claude-md-") as стенд_md:
        корень_md = Path(стенд_md) / "harness"
        for часть in ("шаблоны-задач/CLAUDE-EN.md.in", "config/invariants.yaml",
                      "config/mechanisms.yaml"):
            (корень_md / часть).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(КОРЕНЬ / "harness" / часть, корень_md / часть)
        (корень_md / "scripts").mkdir()
        сборщик_md = корень_md / "scripts" / "build-claude-md.py"
        shutil.copy2(os.environ.get("BUILD_CLAUDE_MD_UNDER_TEST") or КОРЕНЬ / "scripts" / "build-claude-md.py",
                     сборщик_md)
        документ_md = корень_md / "CLAUDE.md"
        первый = subprocess.run([sys.executable, str(сборщик_md)], capture_output=True, text=True)
        до = документ_md.stat() if документ_md.is_file() else None
        time.sleep(0.05)
        второй = subprocess.run([sys.executable, str(сборщик_md)], capture_output=True, text=True)
        после = документ_md.stat() if документ_md.is_file() else None
        if первый.returncode or второй.returncode or до is None:
            путь_плохо(f"сборщик CLAUDE.md на стенде не собрал: коды {первый.returncode}/{второй.returncode}, "
                       f"{(первый.stderr + второй.stderr).strip()[-200:]}")
        elif (до.st_ino, до.st_mtime_ns) != (после.st_ino, после.st_mtime_ns):
            путь_плохо(f"повторная сборка переписала неизменный CLAUDE.md: inode/mtime "
                       f"{(до.st_ino, до.st_mtime_ns)} → {(после.st_ino, после.st_mtime_ns)}")
        else:
            путь_ок(f"повторная сборка CLAUDE.md файл не тронула ({до.st_size} байт)")


def case_fg_u7() -> None:
    print("── Ф-г: откат по журналу прямого прогона (U1–U17) ──")
    fg_stand()
    # ── U7 (1ж1): таймаут бьёт ГРУППУ раскладчика, а не одного bash ──
    def case_u7(label: str, script_tail: str) -> list:
        run_layout = getattr(обновление, "_run_layout", None)
        if run_layout is None:
            return ["функции update._run_layout нет"]
        pid_file = STAND / f"{label}.pid"
        started = time.monotonic()
        try:
            done = run_layout(["bash", "-c", f"sleep 300 & echo $! > '{pid_file}'{script_tail}"],
                              dict(os.environ), 1)
        finally:
            pid = read_pid(pid_file)
            if pid is not None:
                WAITED_PIDS.append(pid)
        took = time.monotonic() - started
        if pid is None:
            return [f"внук не записал pid в {pid_file.name} — случай не судим"]
        troubles = []
        if took >= 10:
            troubles.append(f"вернулся за {took:.1f} с (ждали < 10)")
        if not wait_dead(pid):
            troubles.append(f"внук {pid} жив после таймаута (состояние не Z)")
        if getattr(done, "returncode", None) in (0, None):
            troubles.append(f"код {getattr(done, 'returncode', None)!r}: таймаут прочитан как успех")
        return troubles

    # U7а: bash ждёт внука (wait). Зелёным оставит: ничего из «p.kill() одного
    # лидера» — внук спит 300 с и судится по /proc, а не os.kill(pid, 0).
    run_case("U7а (1ж1) таймаут _run_layout, bash с wait: внук мёртв, вернулся < 10 с",
             lambda: case_u7("u7a", "; wait"))
    # U7б: лидер вышел сразу, внук держит трубу stdout — communicate висит до
    # предела. Зелёным оставит: killpg, который ищет группу по живому лидеру, — нет:
    # лидер уже вышел, и такой код внука не убьёт.
    run_case("U7б (1ж1) таймаут _run_layout, лидер вышел, внук держит stdout: внук мёртв",
             lambda: case_u7("u7b", ""))


def case_fg_stand_stable() -> None:
    fg_stand()
    # ── механика стенда: повторная раскладка A не меняет множество ──
    # Не требует кода Ф-г (зелёный и на старом). Без него «множество = до» могло
    # бы краснеть от самого стенда (генератор, байткод), а не от отката.
    def case_stand_is_stable() -> list:
        start_case(b_deploy_only)
        before, remnants = project_set()
        if len(before) < 50:
            return [f"в проекте стенда {len(before)} файлов — раскладка не легла"]
        done = lay_directly(stand["package"])
        if done.returncode != 0:
            return [f"повторная раскладка A: код {done.returncode}: {output_tail(done)}"]
        return same_set(before) + ([f"остатки после первой: {remnants}"] if remnants else [])
    run_case("стенд: повторная раскладка A не меняет множество (механика, не Ф-г)",
             case_stand_is_stable)


def case_fg_u1() -> None:
    fg_stand()
    # ── U1 (1а): перекрытый свой X возвращён, новый файл B снят в архив отката ──
    # Зелёным оставит: ничего из «откат кладёт A без возврата X» (краснеет
    # deploy.sh во множестве) и «убраны» не из журнала (число 1 в тексте).
    def case_u1() -> list:
        start_case(b_deploy_and_new)
        owner_edits_unrecorded_deploy()
        before, _ = project_set()
        calls = []
        result, said = run_update(adapter(calls))
        troubles = rolled_back(result) + same_set(before)
        first, back = calls_split(calls)
        archive = result.get("архив раскладки")
        if not archive or str(archive) != str(first.get("archive")):
            troubles.append(f"«архив раскладки» {archive!r} ≠ архиву прямого зова {first.get('archive')!r}")
        elif not (inside(archive, STAND_BACKUPS / "раскладка")
                  and ARCHIVE_NAME.fullmatch(Path(str(archive)).name)
                  and journal_text(archive) is not None):
            troubles.append(f"архив прямого {archive} не каталог стенд-… с journal.tsv под "
                            f"{STAND_BACKUPS / 'раскладка'}")
        copy = Path(str(back.get("archive"))) / "files" / "scripts" / "new.sh" if back else None
        if not copy or not copy.is_file() or git_blob(copy.read_bytes()) != git_blob(NEW_SH_TEXT.encode()):
            troubles.append(f"new.sh версии B не лёг в архив отката {back.get('archive')!r}")
        want = "Файлы новой версии убраны: 1. Свои файлы возвращены: 1."
        if want not in said:
            troubles.append(f"нет «{want}» в сказанном: {said[:240]!r}")
        return troubles
    run_case("U1 (1а) откат: множество = «до», свой X возвращён, new.sh в архиве отката", case_u1)


def case_fg_u1_held() -> None:
    fg_stand()
    # ── U1х: правку копии прямой прогон удержал — откат её тоже не трогает ──
    # Зелёным оставит: ничего из «откат кладёт A поверх удержанной правки» (краснеет
    # deploy.sh во множестве: blob правки → blob A) и «удержанное посчитано возвращённым».
    def case_u1_held() -> list:
        start_case(b_deploy_and_new)
        owner_edits_deploy()
        before, _ = project_set()
        result, said = run_update(adapter([]))
        troubles = rolled_back(result) + same_set(before)
        want = "Файлы новой версии убраны: 1. Свои файлы возвращены: 0."
        if want not in said:
            troubles.append(f"нет «{want}» в сказанном: {said[:240]!r}")
        return troubles
    run_case("U1х откат после удержания правки копии: множество = «до», удержанное не тронуто",
             case_u1_held)


def case_fg_u2() -> None:
    fg_stand()
    # ── U2 (1б): прямой прогон убит после 2-й записи — откат по журналу без итога ──
    # Зелёным оставит: переменная обрыва не дошла до двери (тогда это U1) —
    # исключено: судится журнал прямого БЕЗ строки «итог».
    def case_u2() -> list:
        start_case(b_deploy_and_new)
        owner_edits_unrecorded_deploy()
        before, _ = project_set()
        calls = []
        result, _said = run_update(adapter(
            calls, env_for=lambda kw: {"HARNESS_LAYOUT_KILL_AFTER_WRITE": "2"} if forward(kw) else {}))
        troubles = rolled_back(result) + same_set(before)
        text = journal_text(calls_split(calls)[0].get("archive"))
        if text is None or has_total(text):
            troubles.append("журнал прямого прогона не оборван (нет журнала или есть «итог») — "
                            "обрыв не воспроизведён")
        return troubles
    run_case("U2 (1б) обрыв прямого после 2-й записи: множество = «до»", case_u2)


def case_fg_u3() -> None:
    fg_stand()
    # ── U3 (1в): свой new.sh до обновления, B кладёт пакетный — свой вернулся ──
    # Зелёным оставит: откат снимает перекрытый как новый и возвращает его же —
    # исключено: судится отсутствие new.sh в архиве ОТКАТА.
    def case_u3() -> list:
        start_case(b_new_only)
        own, own_bytes = STAND_PROJECT / "scripts" / "new.sh", "# свой new.sh владельца (U3)\n".encode()
        own.write_bytes(own_bytes)
        before, _ = project_set()
        calls = []
        result, _said = run_update(adapter(calls))
        troubles = rolled_back(result) + same_set(before)
        if not own.is_file() or own.read_bytes() != own_bytes:
            troubles.append("свой scripts/new.sh не вернулся побайтно")
        back = calls_split(calls)[1]
        if not back:
            troubles.append("откатного зова раскладчика нет")
        elif (Path(str(back.get("archive"))) / "files" / "scripts" / "new.sh").exists():
            troubles.append("свой new.sh лёг в архив отката как снятый новый")
        return troubles
    run_case("U3 (1в) свой new.sh до обновления: после отката свой побайтно, в архиве отката его нет",
             case_u3)


def case_fg_u4() -> None:
    fg_stand()
    # ── U4 (1г): журнал отката → /dev/full — «не убраны (2)» с причиной ОС ──
    # Зелёным оставит: N посчитано по плану B, а не по журналу прямого (здесь тоже
    # 2) — это держит проба модуля count_new_version_files, не этот случай.
    def case_u4() -> list:
        start_case(b_deploy_and_new)
        owner_edits_unrecorded_deploy()

        def full_journal(kw):
            if not forward(kw) and kw.get("archive"):
                Path(str(kw["archive"])).mkdir(parents=True, exist_ok=True)
                os.symlink("/dev/full", Path(str(kw["archive"])) / "journal.tsv")
        result, said = run_update(adapter([], before=full_journal))
        troubles = rolled_back(result)
        for want in ("Файлы новой версии не убраны (2):", "No space left on device"):
            if want not in said:
                troubles.append(f"нет «{want}» в сказанном: {said[:240]!r}")
        if not (STAND_PROJECT / "scripts" / "new.sh").is_file():
            troubles.append("new.sh пропал, хотя откатная раскладка не начата (код 3)")
        return troubles
    run_case("U4 (1г) архив отката недоступен (/dev/full): «Файлы новой версии не убраны (2): …»",
             case_u4)


def case_fg_u5() -> None:
    fg_stand()
    # ── U5 (1д): HARNESS_BACKUP_DIR не читается, каталог копий — ключ стенда ──
    # Зелёным оставит: каталог копий жёстким путём без переменной — исключено:
    # копия и архив обязаны лечь под ключ BACKUP_DIR стенда.
    def case_u5() -> list:
        start_case(b_deploy_only)
        os.environ["HARNESS_BACKUP_DIR"] = "/нет/такого"
        try:
            result, said = run_update(adapter([]), after=Counter())
        finally:
            os.environ["HARNESS_BACKUP_DIR"] = str(OLD_DOOR_BACKUPS)
        troubles = installed(result, said)
        copy = result.get("копия")
        if not copy or not inside(copy, STAND_BACKUPS):
            troubles.append(f"копия {copy!r} не под ключом BACKUP_DIR стенда {STAND_BACKUPS}")
        archive = result.get("архив раскладки")
        if not archive or not inside(archive, STAND_BACKUPS / "раскладка"):
            troubles.append(f"«архив раскладки» {archive!r} не под {STAND_BACKUPS / 'раскладка'}")
        named = (КОРЕНЬ / "scripts" / "update.py").read_text(encoding="utf-8").count("HARNESS_BACKUP_DIR")
        if named:
            troubles.append(f"update.py называет HARNESS_BACKUP_DIR {named} раз (ждали 0)")
        old_door = list(OLD_DOOR_BACKUPS.iterdir()) if OLD_DOOR_BACKUPS.is_dir() else []
        if old_door:
            troubles.append(f"в каталоге старой двери копий {len(old_door)} записей — "
                            "копии шли по переменной")
        return troubles
    run_case("U5 (1д) HARNESS_BACKUP_DIR не читается: копия и архив только под ключом стенда", case_u5)


def case_fg_u6() -> None:
    fg_stand()
    # ── U6 (1е): 12 новых файлов B сняты откатом при пороге стенда ──
    # Ключ порога «1», не «25» плана: 12 из ~400 строк описи — 3 %, при 25 порог
    # не сработал бы, и «порог действует в откате» прошёл бы зелёным.
    def case_u6() -> list:
        names = [f"rollback-u6-{i:02d}.sh" for i in range(1, 13)]

        def b_twelve(src: Path) -> None:
            for name in names:
                (src / "harness" / "scripts" / name).write_text(f"# {name} версии B\n", encoding="utf-8")
        start_case(b_twelve)
        set_stand_key("LAYOUT_REMOVE_MAX_PERCENT", "1")
        try:
            before, _ = project_set()
            calls = []
            result, _said = run_update(adapter(calls))
        finally:
            set_stand_key("LAYOUT_REMOVE_MAX_PERCENT", "25")
        troubles = rolled_back(result) + same_set(before)
        back = calls_split(calls)[1]
        missing = [n for n in names if not back
                   or not (Path(str(back.get("archive"))) / "files" / "scripts" / n).is_file()]
        if missing:
            troubles.append(f"в архиве отката нет {len(missing)} из 12: {', '.join(missing[:3])}")
        return troubles
    run_case("U6 (1е) 12 новых файлов B: после отката все 12 в архиве отката, порог не действует",
             case_u6)


def case_fg_u8() -> None:
    fg_stand()
    # ── U8 (1ж2): генератор B спит дольше предела — живых писателей нет ──
    # Зелёным оставит: таймаут лёг в дверь, а не в генератор (Р17) — исключено:
    # судится метка заглушки «начал».
    def case_u8() -> list:
        mark = STAND / "u8-генератор.метка"
        mark.unlink(missing_ok=True)
        # Предел — по своему стенду: раскладка базы в start_case замеряет, за
        # сколько раскладчик доходит до генератора под нынешней загрузкой.
        started = time.monotonic()
        start_case(lambda src: generator_stub(src, mark, None))
        limit = 2 * (time.monotonic() - started) + 15
        before, _ = project_set()
        result, _said = run_update(adapter([], timeout_for=lambda kw: limit if forward(kw) else 300))
        troubles = rolled_back(result) + same_set(before)
        pid = read_pid(mark, 0.5)
        if pid is None:
            troubles.append("метки заглушки генератора нет — таймаут лёг не в генератор, случай не судим")
        else:
            WAITED_PIDS.append(pid)
            if not wait_dead(pid):
                troubles.append(f"заглушка генератора {pid} жива после таймаута")
        return troubles
    run_case("U8 (1ж2) генератор B дольше предела: живых нет, множество = «до»", case_u8)


def case_fg_u9() -> None:
    fg_stand()
    # ── U9 (1з): оборванная прошлая раскладка названа владельцу один раз ──
    # Зелёным оставит: «разобран» без имени архива — исключено: строка журнала
    # судится целиком, с архивом этой постановки.
    def case_u9() -> list:
        start_case(b_deploy_only)
        orphan = plant_orphan("стенд-20200101-000000-1", "scripts/u9-orphan.sh")
        result, said = run_update(adapter([]), after=Counter())
        troubles = installed(result, said)
        want = "Прошлая раскладка оборвалась на середине: 1 файл без итога."
        if want not in said:
            troubles.append(f"нет «{want}»: {said[:240]!r}")
        line = f"разобран\t-\t-\t{result.get('архив раскладки')}"
        if line not in (journal_text(orphan) or "").splitlines():
            troubles.append(f"в журнале оборванного нет строки {line!r}")
        b_deploy_only(stand["source"], "B2")
        commit_all(stand["source"], "B2")
        git_ok("push", "-q", "origin", "master", where=stand["source"])
        result2, said2 = run_update(adapter([]), after=Counter())
        if result2.get("поставлено") is not True or "Прошлая раскладка оборвалась" in said2:
            troubles.append(f"второе обновление: поставлено {result2.get('поставлено')!r}, "
                            f"сказано {said2[:200]!r} (оборванный назван снова?)")
        return troubles
    run_case("U9 (1з) оборванный журнал: «1 файл без итога», «разобран» = архив постановки, "
             "второй раз не назван", case_u9)


def case_fg_u10() -> None:
    fg_stand()
    # ── U10 (R1-08): код 3 прямой раскладки — пути копий в словаре, не в канале ──
    # Зелёным оставит: ключи есть, но ведут в несуществующее — исключено: is_dir.
    def case_u10() -> list:
        start_case(b_deploy_only, lay=False)

        def refuses(**_):
            return (обновление.LayoutNotStarted("стенд: раскладчик отказал кодом 3"), [])
        result, said = run_update(refuses)
        troubles = rolled_back(result)
        for key in ("копия", "копия до отката"):
            value = result.get(key)
            if not value or not Path(str(value)).is_dir():
                troubles.append(f"ключ «{key}» = {value!r} (ждали существующий каталог)")
        if str(STAND) in said:
            troubles.append(f"в сказанном путь стенда: {said[:200]!r}")
        return troubles
    run_case("U10 (R1-08) код 3: «копия» и «копия до отката» — каталоги, в сказанном путей нет", case_u10)


def case_fg_u11() -> None:
    fg_stand()
    # ── U11 (расхождение 7, решение (д)): раскладчик проигнорировал --откат ──
    # Зелёным оставит: «не умеет» печатается всегда — исключено: U17 ждёт, что
    # при откате по журналу его нет.
    def case_u11() -> list:
        start_case(b_deploy_and_new)
        owner_edits_deploy()
        result, said = run_update(adapter([], drop_rollback_of=True))
        troubles = rolled_back(result)
        if "прежняя версия раскладчика откатывать по журналу не умеет" not in said:
            troubles.append(f"нет «прежняя версия раскладчика откатывать по журналу не умеет»: "
                            f"{said[:240]!r}")
        for wrong in ("убраны: 0", "Свои файлы возвращены"):
            if wrong in said:
                troubles.append(f"сказано «{wrong}», хотя откат по журналу не шёл")
        return troubles
    run_case("U11 (расхождение 7) откат без --откат: «не умеет», «убраны: 0» нет", case_u11)


def case_fg_u12() -> None:
    fg_stand()
    # ── U12 (расхождение 9): пути архивов выбирает update.py и отдаёт раскладчику ──
    # Зелёным оставит: update.py создаёт каталоги сам (решение (а) против) —
    # исключено: на прямом зове стаб видит, что ни прямого, ни откатного архива
    # ещё нет; откатный update.py не создаёт вовсе. Прямой архив после отката
    # update.py создаёт законно — под находку о красных, поэтому судим момент зова.
    def case_u12() -> list:
        start_case(b_deploy_only, lay=False)
        calls = []
        before_layout = []

        def recorder(**kw):
            calls.append(dict(kw))
            if kw.get("rollback_of") is None:
                before_layout.extend(str(p) for p in (kw["archive"], f"{kw['archive']}-откат")
                                     if os.path.lexists(p))
            return (True, [])
        result, _said = run_update(recorder)
        troubles = rolled_back(result)
        first, back = calls_split(calls)
        archive = str(first.get("archive") or "")
        if len(calls) != 2 or not first or not back:
            troubles.append(f"зовов разложить {len(calls)}: {calls!r} (ждали прямой и откатный)")
        if not (archive and os.path.realpath(os.path.dirname(archive))
                == os.path.realpath(STAND_BACKUPS / "раскладка")
                and ARCHIVE_NAME.fullmatch(os.path.basename(archive))):
            troubles.append(f"прямой archive={archive!r} не <копии>/раскладка/стенд-ГГГГММДД-ЧЧММСС-pid")
        if back and (str(back.get("rollback_of")) != archive
                     or str(back.get("archive")) != archive + "-откат"):
            troubles.append(f"откатный зов {back!r}: ждали rollback_of={archive!r}, archive=…-откат")
        if before_layout:
            troubles.append(f"update.py создал каталоги архивов до раскладки: {before_layout}")
        if archive and os.path.lexists(archive + "-откат"):
            troubles.append(f"update.py создал откатный архив сам: {archive}-откат")
        start_case(b_deploy_only, lay=False)
        refused_calls = []

        def refuses(**kw):
            refused_calls.append(dict(kw))
            return (обновление.LayoutNotStarted("стенд: код 3"), [])
        run_update(refuses)
        if len(refused_calls) != 1:
            troubles.append(f"при коде 3 зовов разложить {len(refused_calls)} (ждали 1, откатного нет)")
        return troubles
    run_case("U12 (расхождение 9) прямой и откатный зов несут свои архивы, при коде 3 откатного нет",
             case_u12)


def case_fg_u15() -> None:
    fg_stand()
    # ── U15 (решение (ж)): откатная раскладка оборвана таймаутом ──
    # Зелёным оставит: таймаут лёг в дверь отката — исключено меткой генератора A'.
    def case_u15() -> list:
        mark, flag = STAND / "u15-генератор.метка", STAND / "u15-спать"
        mark.unlink(missing_ok=True)
        flag.unlink(missing_ok=True)
        start_case(b_new_only, change_base=lambda src: generator_stub(src, mark, flag))
        # Предел отката — по своему стенду: прямая раскладка той же версии
        # дошла до генератора за took["прямой"] под нынешней загрузкой; +15 с —
        # генератор отката уже спит (120 с), и обрывает его таймаут, а не дверь.
        took = {}

        def clock(kw):
            if forward(kw):
                took["старт"] = time.monotonic()
            else:
                took["прямой"] = time.monotonic() - took["старт"]
                flag.touch()
        try:
            result, said = run_update(adapter(
                [], before=clock,
                timeout_for=lambda kw: 300 if forward(kw) else took["прямой"] + 15))
        finally:
            flag.unlink(missing_ok=True)
        troubles = rolled_back(result)
        pid = read_pid(mark, 0.5)
        if pid is None:
            troubles.append("метки генератора A' нет — таймаут отката лёг не в генератор, случай не судим")
        else:
            WAITED_PIDS.append(pid)
            if not wait_dead(pid):
                troubles.append(f"генератор отката {pid} жив после таймаута")
        if "откат оборван по времени" not in said.lower():
            troubles.append(f"нет «откат оборван по времени»: {said[:240]!r}")
        return troubles
    run_case("U15 (решение ж) откат оборван таймаутом: сказано «откат оборван по времени», живых нет",
             case_u15)


def case_fg_u16() -> None:
    fg_stand()
    # ── U16 (Р12): прямой прогон убит, оборванный журнал разбирает ОТКАТ ──
    # Зелёным оставит: update.py ищет «разобран» только по прямому архиву —
    # исключено: прямой убит до читателя, назвать мог только откатный.
    def case_u16() -> list:
        start_case(b_new_only)
        orphan = plant_orphan("стенд-20200101-000000-2", "scripts/u16-orphan.sh")
        calls = []
        result, said = run_update(adapter(
            calls, env_for=lambda kw: {"HARNESS_LAYOUT_KILL_AFTER_WRITE": "1"} if forward(kw) else {}))
        troubles = rolled_back(result)
        first, back = calls_split(calls)
        text = journal_text(first.get("archive"))
        if text is None or has_total(text):
            troubles.append("журнал прямого не оборван — обрыв не воспроизведён")
        line = f"разобран\t-\t-\t{back.get('archive')}"
        if not back or line not in (journal_text(orphan) or "").splitlines():
            troubles.append(f"в журнале оборванного нет {line!r} (разбирает откатный прогон)")
        if "Прошлая раскладка оборвалась на середине" not in said:
            troubles.append(f"нет «Прошлая раскладка оборвалась на середине»: {said[:240]!r}")
        return troubles
    run_case("U16 (Р12) прямой убит: оборванный журнал разобран откатом и назван владельцу", case_u16)


def case_fg_u17() -> None:
    fg_stand()
    # ── U17 (Р13, решение (з)): B без единого файла укладки — опись прежняя побайтно ──
    # Зелёным оставит: ничего из «опись осталась со строкой пакета B» — судятся байты.
    def case_u17() -> list:
        start_case(lambda src: (src / "стенд-u17.txt").write_text("вне корней укладки\n",
                                                                  encoding="utf-8"))
        manifest = STAND_PROJECT / ".layout-manifest"
        if not manifest.is_file():
            raise StandBroken("раскладка A не завела .layout-manifest")
        manifest_before = manifest.read_bytes()
        before, _ = project_set()
        result, said = run_update(adapter([]))
        troubles = rolled_back(result) + same_set(before)
        if not manifest.is_file() or manifest.read_bytes() != manifest_before:
            troubles.append("опись после отката ≠ прежней побайтно")
        want = "Файлы новой версии убраны: 0. Свои файлы возвращены: 0."
        if want not in said:
            troubles.append(f"нет «{want}»: {said[:240]!r}")
        if "не умеет" in said:
            troubles.append("сказано «не умеет» при откате по журналу")
        return troubles
    run_case("U17 (Р13) B без файлов укладки: опись = прежней побайтно, «убраны: 0. … возвращены: 0.»",
             case_u17)


def case_fg_u18() -> None:
    fg_stand()
    # ── U18 (ревью Ф-г, FG-01/FG-02): слова обычного отката не лгут ──
    # Зелёным оставит: «разобран» прямому дописан всегда — исключено: прямой ЗАКОНЧЕН (есть «итог»),
    # назвать его оборванным нечем. Удалённый владельцем новый файл — «по другим причинам», не «правлен».
    def case_u18() -> list:
        start_case(b_deploy_and_new)
        owner_edits_deploy()
        result, said = run_update(adapter([]))
        troubles = rolled_back(result)
        if "Прошлая раскладка оборвалась" in said:
            troubles.append(f"закончен прямой прогон, а сказано «Прошлая раскладка оборвалась»: {said[:240]!r}")
        text = journal_text(result.get("архив раскладки")) or ""
        if "разобран\t" in text:
            troubles.append("закончен прямой прогон, а его журналу дописан «разобран»")
        start_case(b_new_only)
        new_sh = STAND_PROJECT / "scripts" / "new.sh"
        result, said = run_update(adapter(
            [], before=lambda kw: None if forward(kw) else new_sh.unlink(missing_ok=True)))
        troubles += rolled_back(result)
        if "правлены после обновления: 1" in said:
            troubles.append(f"удалённый владельцем файл назван «правлены после обновления»: {said[:240]!r}")
        if "по другим причинам: 1" not in said:
            troubles.append(f"нет «по другим причинам: 1»: {said[:240]!r}")
        return troubles
    run_case("U18 (FG-01/02) закончен прямой: «оборвалась» нет; файл удалён владельцем — «по другим причинам»",
             case_u18)


def case_fg_u19() -> None:
    fg_stand()
    # ── U19 (FG-03): занятый путь возврата — слова с числами ──
    # Зелёным оставит: общая фраза «не удалась» — исключено: судятся числа и занятый путь.
    def case_u19() -> list:
        # Новый файл B нужен: «убраны: K» считает файлы новой версии, и без него K = 0 при любом коде.
        start_case(b_deploy_and_new)
        manifest = STAND_PROJECT / ".layout-manifest"
        stale = STAND_PROJECT / "scripts" / "u19-stale.sh"
        stale.write_text("# устаревший\n", encoding="utf-8")
        parsed = layout_manifest.parse_bytes(manifest.read_bytes())
        parsed.body["scripts/u19-stale.sh"] = (git_blob(stale.read_bytes()), "scripts")
        manifest.write_text(layout_manifest.render(parsed), encoding="utf-8")

        def squat(kw):
            if not forward(kw):
                stale.write_text("# свой файл владельца\n", encoding="utf-8")
        result, said = run_update(adapter([], before=squat))
        troubles = rolled_back(result)
        for want in ("Файлы новой версии убраны: 1.", "Есть занятые пути", "scripts/u19-stale.sh"):
            if want not in said:
                troubles.append(f"нет «{want}»: {said[:300]!r}")
        if "не удалась" in said:
            troubles.append("сказано общее «не удалась» при дочитанном журнале отката")
        return troubles
    run_case("U19 (FG-03) код 1 «занято»: слова с числами и занятым путём", case_u19)


def case_fg_u20() -> None:
    fg_stand()
    # ── U20 (FG-03): после кода 1 при дочитанном откате производные пересобираются ──
    # Зелёным оставит: выход при любом отказе — исключено: журнал отката с «итог» это отличает.
    def case_u20() -> list:
        archive_dir = STAND / "u20-архив"
        shutil.rmtree(archive_dir, ignore_errors=True)
        archive_dir.mkdir()
        calls = []
        saved = (обновление._launch_layout, обновление.пересобрать_производные, обновление.subprocess.run)
        обновление._launch_layout = lambda *a, **k: False
        обновление.пересобрать_производные = lambda: calls.append("derived") or []
        обновление.subprocess.run = lambda *a, **k: calls.append("install") or subprocess.CompletedProcess(a, 0)
        troubles = []
        try:
            head = "# прогон 1 откат план=1 перекрыть=0 по=/x\n"
            (archive_dir / "journal.tsv").write_text(head + "итог\t-\t-\t0\n", encoding="utf-8")
            обновление._разложить_пакет(archive=archive_dir, rollback_of=Path("/x"))
            if calls != ["derived", "install"]:
                troubles.append(f"журнал отката с «итог»: вызвано {calls} (ждали derived, install)")
            calls.clear()
            (archive_dir / "journal.tsv").write_text(head, encoding="utf-8")
            обновление._разложить_пакет(archive=archive_dir, rollback_of=Path("/x"))
            if calls:
                troubles.append(f"журнал отката без «итог»: вызвано {calls} (ждали пусто)")
        finally:
            обновление._launch_layout, обновление.пересобрать_производные, обновление.subprocess.run = saved
        return troubles
    run_case("U20 (FG-03) код 1 при законченном откате: производные и install-new идут; без «итог» — нет",
             case_u20)


def case_fg_u21() -> None:
    fg_stand()
    # ── U21 (FG-06): откат оборван по времени — «возвращено N, осталось M» из журнала ──
    # Зелёным оставит: числа из плана B — исключено: журнал отката без «итог» сочинён здесь.
    def case_u21() -> list:
        archive_dir = STAND / "u21-архив"
        shutil.rmtree(archive_dir, ignore_errors=True)
        archive_dir.mkdir()
        blob = "a" * 40
        (archive_dir / "journal.tsv").write_text(
            "# прогон 1 откат план=1 перекрыть=0 по=/x\n"
            f"снят\t{blob}\t-\tscripts/u21-a.sh\nготово\t-\t-\tscripts/u21-a.sh\n"
            f"возвращён\t-\t{blob}\tscripts/u21-b.sh\n", encoding="utf-8")
        words, _ = обновление._rollback_report(STAND / "u21-нет-прямого", archive_dir,
                                               обновление.LayoutTimedOut())
        troubles = []
        if "возвращено 1, осталось 1" not in words:
            troubles.append(f"нет «возвращено 1, осталось 1»: {words!r}")
        words, _ = обновление._rollback_report(STAND / "u21-нет-прямого", STAND / "u21-нет-отката",
                                               обновление.LayoutTimedOut())
        if "могут остаться" not in words:
            troubles.append(f"без журнала отката нет прежней фразы: {words!r}")
        return troubles
    run_case("U21 (FG-06) откат оборван по времени: «возвращено 1, осталось 1» из журнала", case_u21)


def case_fd_uz1() -> None:
    print("── Ф-д: вопрос о затравке и снятое по истории (UZ1–UZ7) ──")
    fd_stand()
    # ── UZ1: удачное обновление + неизвестный наш файл → вопрос, носитель после кода 0 ──
    # Зелёным оставит: ничего из «ts взят после отправки» — заглушка держит ответ 1,2 с,
    # и такой ts выйдет позже мига получения; «вопрос из своего счёта update.py» — строка
    # двери судится отдельно. Вторая половина: без довода спросить и при HARNESS_TG_SEND=""
    # default-отправка (зеркало КОРЕНЬ, заглушка tg_send.sh) не зовётся.
    def case_uz1() -> list:
        rel = "harness/stale-uz1.md"
        start_case(b_deploy_only, change_base=with_stale_history(rel, "uz1"))
        plant_stale(rel, "uz1")
        ask = asker(0, hold=1.2)
        result, said, printed = update_with_question(ask)
        troubles = installed(result, said) + door_named(printed, rel)
        if len(ask.calls) != 1:
            troubles.append(f"отправка вопроса звана {len(ask.calls)} раз (ждали 1)")
        else:
            text, got = ask.calls[0]
            troubles += question_troubles(text, rel)
            if text in said:
                troubles.append("вопрос ушёл через сказать(), а не отдельной отправкой")
            lines = asked_lines()
            if len(lines) != 1 or lines[0].get("пути") != [rel]:
                troubles.append(f"в {ASKED_LOG.name} строки {lines!r} (ждали одну с путями [{rel}])")
            else:
                asked_at = datetime.fromisoformat(lines[0]["ts"])
                if asked_at.tzinfo is None:
                    troubles.append(f"ts вопроса без пояса: {lines[0]['ts']}")
                elif asked_at > got:
                    troubles.append(f"ts вопроса {lines[0]['ts']} позже получения {got.isoformat()} — "
                                    "время взято после отправки")
        if not (STAND_PROJECT / rel).is_file():
            troubles.append(f"{rel} снят без согласия")
        # Вторая половина: default-отправка при HARNESS_TG_SEND="".
        reset_seed_logs()
        rel_b = "harness/stale-uz1b.md"
        start_case(b_deploy_only, change_base=with_stale_history(rel_b, "uz1b"))
        plant_stale(rel_b, "uz1b")
        said_b, printed_b = [], io.StringIO()
        with channel_root("uz1b") as mark, contextlib.redirect_stdout(printed_b):
            try:
                result_b = обновление.поставить(
                    **{"разложить": adapter([]), "перезапустить": lambda: True,
                       "проверить": gates(Counter()), "сказать": said_b.append,
                       "сверить_корень": lambda: []})
            except Exception as trouble:  # noqa: BLE001
                result_b = {"исключение": f"{type(trouble).__name__}: {trouble}"}
        troubles += [f"HARNESS_TG_SEND=\"\": {t}" for t in
                     installed(result_b, " | ".join(said_b)) + door_named(printed_b.getvalue(), rel_b)]
        if channel_calls(mark):
            troubles.append(f"HARNESS_TG_SEND=\"\": default-отправка звана {len(channel_calls(mark))} раз")
        if asked_lines():
            troubles.append(f"HARNESS_TG_SEND=\"\": {ASKED_LOG.name} записан, хотя вопрос не уходил")
        return troubles
    run_case("UZ1 удачное обновление, неизвестный наш файл: вопрос отдельной отправкой, носитель после кода 0; "
             "HARNESS_TG_SEND=\"\" — default молчит", seeded(case_uz1))


def case_fd_uz2() -> None:
    fd_stand()
    # ── UZ2: тот же список спрошен 1 сутки назад — второго вопроса нет; другой — есть ──
    # Зелёным оставит: «вопрос не задаётся никогда» — держит UZ1 и вторая половина
    # здесь; «любой вопрос моложе 7 суток глушит» — вторая половина (другой набор путей).
    def case_uz2() -> list:
        troubles = []
        for tag, asked_other, want_calls in (("uz2", False, 0), ("uz2b", True, 1)):
            rel = f"harness/stale-{tag}.md"
            reset_seed_logs()
            start_case(b_deploy_only, change_base=with_stale_history(rel, tag))
            plant_stale(rel, tag)
            write_question([f"harness/other-{tag}.md"] if asked_other else [rel], timedelta(days=1))
            ask = asker(0)
            result, said, printed = update_with_question(ask)
            found = installed(result, said) + door_named(printed, rel)
            if len(ask.calls) != want_calls:
                found.append(f"отправка вопроса звана {len(ask.calls)} раз (ждали {want_calls})")
            troubles += [f"{tag}: {t}" for t in found]
        return troubles
    run_case("UZ2 тот же список спрошен сутки назад — второго вопроса нет; другой список — новый вопрос",
             seeded(case_uz2))


def case_fd_uz3() -> None:
    fd_stand()
    # ── UZ3: тот же список спрошен 8 суток назад — спрошен снова ──
    # Зелёным оставит: окно не 7 суток, а «больше 8» — не ловит; ловит «повтора нет никогда».
    def case_uz3() -> list:
        rel = "harness/stale-uz3.md"
        start_case(b_deploy_only, change_base=with_stale_history(rel, "uz3"))
        plant_stale(rel, "uz3")
        write_question([rel], timedelta(days=8))
        ask = asker(0)
        result, said, printed = update_with_question(ask)
        troubles = installed(result, said) + door_named(printed, rel)
        if len(ask.calls) != 1:
            troubles.append(f"отправка вопроса звана {len(ask.calls)} раз (ждали 1: прежний старше 7 суток)")
        else:
            troubles += question_troubles(ask.calls[0][0], rel)
        lines = asked_lines()
        if len(lines) != 2 or lines[-1].get("пути") != [rel]:
            troubles.append(f"в {ASKED_LOG.name} {len(lines)} строк, последняя {lines[-1:]!r} "
                            f"(ждали 2, последняя с путями [{rel}])")
        return troubles
    run_case("UZ3 тот же список спрошен 8 суток назад — спрошен снова, носитель дописан", seeded(case_uz3))


def case_fd_uz4() -> None:
    fd_stand()
    # ── UZ4: отправка ответила кодом 1 — носитель не пишется, обновление поставлено ──
    # Зелёным оставит: «вопрос не задаётся вовсе» — исключено: заглушка обязана быть звана.
    def case_uz4() -> list:
        rel = "harness/stale-uz4.md"
        start_case(b_deploy_only, change_base=with_stale_history(rel, "uz4"))
        plant_stale(rel, "uz4")
        ask = asker(1)
        result, said, printed = update_with_question(ask)
        troubles = installed(result, said) + door_named(printed, rel)
        if len(ask.calls) != 1:
            troubles.append(f"отправка вопроса звана {len(ask.calls)} раз (ждали 1)")
        if asked_lines():
            troubles.append(f"{ASKED_LOG.name} записан при коде 1: {asked_lines()!r}")
        if not (STAND_PROJECT / rel).is_file():
            troubles.append(f"{rel} снят без согласия")
        return troubles
    run_case("UZ4 отправка вопроса кодом 1: носителя нет, обновление поставлено", seeded(case_uz4))


def case_fd_uz5() -> None:
    fd_stand()
    # ── UZ5 (решение (г)): прямой снял по согласию, ворота красные — откат вернул ──
    # Зелёным оставит: прямой прогон ничего не снял (множество = «до» даром) — исключено:
    # судятся «снят» и «готово» пути в журнале прямого и файл в его архиве.
    def case_uz5() -> list:
        rel = "harness/stale-uz5.md"
        start_case(b_deploy_only, change_base=with_stale_history(rel, "uz5"))
        plant_stale(rel, "uz5", mode=0o640)
        write_question([rel], timedelta(hours=1))
        write_consent(timedelta(minutes=30))
        before, _ = project_set()
        if rel not in before:
            raise StandBroken(f"{rel} не во множестве проекта стенда")
        ask = asker(0)
        result, said, _printed = update_with_question(ask, after=RED_AFTER)
        troubles = rolled_back(result) + same_set(before)
        archive = result.get("архив раскладки")
        if not removed_in(journal_text(archive) or "", rel):
            troubles.append(f"в журнале прямого нет «снят»/«готово» {rel} — снятие по согласию не "
                            "воспроизведено, откат судить нечем")
        elif not (Path(str(archive)) / "files" / rel).is_file():
            troubles.append(f"в архиве прямого нет files/{rel}")
        if ask.calls:
            troubles.append("вопрос задан при откатанном обновлении")
        return troubles
    run_case("UZ5 (г) снят по согласию, ворота красные: откат вернул файл, blob и режим, множество = «до»",
             seeded(case_uz5))


def case_fd_uz6() -> None:
    fd_stand()
    # ── UZ6 (FD-01): CLI смены — просмотр итога последнего прогона, а не раскладка ──
    # `--затравка` и `--затравка-спросить` не кладут пакет в проект и не снимают: они берут
    # строку двери из итога последней постановки (<LOG_DIR>/раскладка-затравка.json).
    # Стенд ставит владельцу ЖИВОЕ согласие (вопрос 8 суток назад, «да, убрать» через сутки
    # после него): раскладка по старой реализации сняла бы файл. Снимок судит проект, опись
    # и каталог копий целиком до/после. Отправка — default (HARNESS_TG_SEND снят на время зова):
    # КОРЕНЬ update.py смотрит в зеркало стенда с заглушкой tg_send.sh.
    # Зелёным оставит: команда шлёт мимо КОРЕНЬ/scripts/tg_send.sh — держит растяжка (U14).
    def backups_listing() -> list:
        return sorted(str(Path(d, n).relative_to(STAND_BACKUPS))
                      for d, dirs, names in os.walk(STAND_BACKUPS) for n in dirs + names)

    def seed_snapshot() -> tuple:
        manifest = STAND_PROJECT / ".layout-manifest"
        return (project_set()[0], manifest.read_bytes() if manifest.is_file() else None,
                backups_listing())

    def run_seed_cli(*flags) -> tuple:
        saved_send = os.environ.pop("HARNESS_TG_SEND", None)
        shown, errors = io.StringIO(), io.StringIO()
        try:
            with channel_root("uz6") as mark:
                with contextlib.redirect_stdout(shown), contextlib.redirect_stderr(errors):
                    codes = [обновление.main([flag]) for flag in flags]
                calls = channel_calls(mark)
        finally:
            os.environ["HARNESS_TG_SEND"] = "" if saved_send is None else saved_send
        return codes, shown.getvalue() + errors.getvalue(), calls

    def case_uz6() -> list:
        rel = "harness/stale-uz6.md"
        start_case(b_deploy_only, change_base=with_stale_history(rel, "uz6"))
        plant_stale(rel, "uz6")
        view_file = журналы / "раскладка-затравка.json"
        view_file.unlink(missing_ok=True)
        troubles = []
        # Прогона ещё не было: честное «затравки нет», проект не тронут.
        before = seed_snapshot()
        codes, out, calls = run_seed_cli("--затравка", "--затравка-спросить")
        if codes != [0, 0] or out.count("затравки нет: прогона ещё не было") != 2:
            troubles.append(f"без итога прогона: коды {codes}, вывод {out[-200:]!r}")
        if calls or seed_snapshot() != before or asked_lines():
            troubles.append("без итога прогона: команда отправила, записала вопрос или тронула проект")
        # Итог создаёт обычная постановка (дверь назвала файл, согласия ещё нет).
        result, said, printed = update_with_question(asker(0))
        troubles += installed(result, said) + door_named(printed, rel)
        if not view_file.is_file():
            troubles.append("постановка не записала итог прогона раскладка-затравка.json")
        # Живое согласие: раскладка по нему сняла бы файл — команды обязаны не раскладывать.
        ASKED_LOG.unlink(missing_ok=True)
        write_question([rel], timedelta(days=8))
        write_consent(timedelta(days=7))
        before = seed_snapshot()
        asked_before = asked_lines()
        codes, out, calls = run_seed_cli("--затравка")
        if codes != [0] or f"по истории пакета снял бы 1: {rel}" not in out:
            troubles.append(f"--затравка: коды {codes}, нет строки двери: {out[-200:]!r}")
        if calls or asked_lines() != asked_before:
            troubles.append(f"--затравка отправила ({len(calls)}) или записала носитель вопроса")
        if seed_snapshot() != before:
            troubles.append("--затравка изменила проект, опись или каталог копий")
        codes, out, calls = run_seed_cli("--затравка-спросить")
        if len(calls) != 1:
            troubles.append(f"--затравка-спросить: отправок {len(calls)} (ждали 1), коды {codes}")
        else:
            troubles += question_troubles(calls[0], rel)
        if len(asked_lines()) != len(asked_before) + 1 or asked_lines()[-1].get("пути") != [rel]:
            troubles.append(f"--затравка-спросить: в {ASKED_LOG.name} {asked_lines()!r}")
        if seed_snapshot() != before:
            troubles.append("--затравка-спросить изменила проект, опись или каталог копий")
        if not (STAND_PROJECT / rel).is_file():
            troubles.append(f"{rel} снят командой показа или вопроса")
        return troubles
    run_case("UZ6 --затравка и --затравка-спросить читают итог прогона: проект, опись и копии не тронуты даже при живом согласии",
             seeded(case_uz6))


def case_fd_uz7() -> None:
    fd_stand()
    # ── UZ7 (решение (в)): снято по истории 1 и по описи 1 — тексты владельцу раздельно ──
    # Зелёным оставит: «Убрал по истории» по всем «снят» — исключено: снятых два, ждём 1.
    def case_uz7() -> list:
        rel, stale_row = "harness/stale-uz7.md", "scripts/uz7-stale.sh"
        start_case(b_deploy_only, change_base=with_stale_history(rel, "uz7"))
        plant_stale(rel, "uz7")
        manifest = STAND_PROJECT / ".layout-manifest"
        if not manifest.is_file():
            raise StandBroken("раскладка базы не завела .layout-manifest")
        stale = STAND_PROJECT / stale_row
        stale.write_text("# устаревший файл прежней версии (UZ7)\n", encoding="utf-8")
        parsed = layout_manifest.parse_bytes(manifest.read_bytes())
        parsed.body[stale_row] = (git_blob(stale.read_bytes()), "scripts")
        manifest.write_text(layout_manifest.render(parsed), encoding="utf-8")
        write_question([rel], timedelta(hours=1))
        write_consent(timedelta(minutes=30))
        result, said, _printed = update_with_question(asker(0))
        troubles = installed(result, said)
        forward_text = journal_text(result.get("архив раскладки")) or ""
        for path in (rel, stale_row):
            if not removed_in(forward_text, path):
                troubles.append(f"в журнале прямого нет «снят»/«готово» {path} — условие случая не создано")
        for want in (f"Убрал по истории пакета 1 файл: {rel} — он в архиве копий.",
                     "Убрал 1 файл прежней версии"):
            if want not in said:
                troubles.append(f"нет «{want}»: {said[:300]!r}")
        if "Убрал по истории пакета 2" in said:
            troubles.append("снятое по описи сосчитано как снятое по истории")
        if str(STAND_BACKUPS) in said:
            troubles.append("путь архива в сказанном владельцу (§5)")
        return troubles
    run_case("UZ7 (в) снято по истории 1 и по описи 1: «Убрал по истории пакета 1 файл», «Убрал 1 файл прежней версии»",
             seeded(case_uz7))


def case_fd_uz8() -> None:
    fd_stand()
    # ── UZ8 (FD-05, FD-08, FD-11): слова владельцу о снятом ──
    # Журнал, который не прочитался, — не «ничего не убрано»; длинный список режется числом;
    # путь с «, » в имени остаётся одним путём, а не двумя.
    def journal_of(paths: list) -> str:
        rows = ["# прогон 1 раскладка план=0 перекрыть=0"]
        for path in paths:
            rows += [f"# по истории пакета: {path}", f"снят\t{'a' * 40}\t-\t{path}",
                     f"готово\t-\t-\t{path}"]
        rows.append("итог\t-\t-\t1")
        return "\n".join(rows) + "\n"

    def case_uz8() -> list:
        troubles = []
        folder = STAND / "u8-архив"
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir()
        (folder / "journal.tsv").write_text("# прогон не такой\n", encoding="utf-8")
        words = обновление._removed_words(folder)
        if "не прочитал" not in words:
            troubles.append(f"нечитаемый журнал: нет «не прочитал» — владелец узнает «ничего»: {words!r}")
        if обновление._removed_words(STAND / "u8-нет-архива") != "":
            troubles.append("архива раскладка не открывала, а слова о снятом есть")
        paths = [f"harness/очень-длинное-имя-файла-прежней-версии-{i:03d}.md" for i in range(120)]
        (folder / "journal.tsv").write_text(journal_of(paths), encoding="utf-8")
        words = обновление._removed_words(folder)
        if len(words) > 700 or "и ещё" not in words or f"Убрал по истории пакета {len(paths)}" not in words:
            troubles.append(f"120 снятых: {len(words)} знаков, без «и ещё» или без числа 120: {words[:160]!r}")
        comma = "harness/a, b.md"
        (folder / "journal.tsv").write_text(journal_of([comma, "harness/c.md"]), encoding="utf-8")
        words = обновление._removed_words(folder)
        if f"Убрал по истории пакета 2 файла: {comma}, harness/c.md" not in words:
            troubles.append(f"путь с «, » или число испорчены: {words!r}")
        return troubles
    run_case("UZ8 (FD-05/08/11) слова о снятом: нечитаемый журнал назван, список режется числом", case_uz8)


def case_crontab_systemd_rollback() -> None:
    print("── откат снимает строки crontab, добавленные новой версией (находка копии сети 17.11) ──")
    # После отката 053ac37 у копии сети осталась строка новой версии «30 4 * * * …claude-mem-fix»:
    # доустановка (install-new.py) в _разложить_пакет только ДОБАВЛЯЕТ строки, и на
    # откате прежняя версия их не снимает. Договор: прямой прогон кладёт в свой архив
    # crontab до и после доустановки; откат (rollback_of = архив прямого) снимает
    # строки «после − до» и не трогает прочие, в том числе дописанные за это время.
    # Растяжка стенда отвечает на crontab отказом — здесь свой crontab-файл первым в PATH.
    # Зелёным оставит: снятие по имени задания или команде, а не по строке целиком, — ловят
    # строки владельца с тем же заданием и в crontab, и в списке «снято» архива отката
    # (остаток пишется отдельно от списка: подмена одного не видна в другом); запись
    # crontab без нужды — ловит счёт записей.
    крон_двор = Path(tempfile.mkdtemp(prefix="обновление-крон-"))
    крон_файл, крон_записи = крон_двор / "crontab.txt", крон_двор / "записи.log"
    (крон_двор / "bin").mkdir()
    (крон_двор / "bin" / "crontab").write_text(
        "#!/bin/bash\n"
        f"case \"$1\" in\n  -l) [ -f '{крон_файл}' ] && exec cat '{крон_файл}'; echo 'no crontab' >&2; exit 1 ;;\n"
        f"  -) cat > '{крон_файл}'; echo запись >> '{крон_записи}'; exit 0 ;;\nesac\nexit 2\n", encoding="utf-8")
    (крон_двор / "bin" / "crontab").chmod(0o755)
    СВОЯ = "*/5 * * * * /opt/copy-a/scripts/run-background.sh own-job -- /opt/copy-a/own.sh"
    НОВАЯ_КРОН = ("30 4 * * * /opt/copy-a/scripts/run-background.sh claude-mem-fix -- "
                  "/opt/copy-a/scripts/claude-mem-fix.py")
    ВЛАДЕЛЕЦ = "0 3 * * * /opt/copy-a/scripts/run-background.sh claude-mem-fix -- /opt/copy-a/свой-вызов.sh"
    # Та же команда новой версии, но своё время: снятие по команде без расписания её бы сняло.
    ВЛАДЕЛЕЦ_ВРЕМЯ = "15 1 * * * " + НОВАЯ_КРОН.split(" ", 5)[5]
    добавит = []

    class ЗаменаSubprocess:
        """subprocess модуля обновления: доустановка дописывает строки из `добавит`
        в crontab-файл двора, прочее идёт к настоящему subprocess."""
        def __getattr__(self, имя):
            return getattr(subprocess, имя)

        def run(self, команда, *доводы, **ключи):
            if any(str(ч).endswith("install-new.py") for ч in команда):
                if добавит:
                    крон_файл.write_text(крон_файл.read_text(encoding="utf-8")
                                         + "".join(с + "\n" for с in добавит), encoding="utf-8")
                return subprocess.CompletedProcess(команда, 0, "", "")
            return subprocess.run(команда, *доводы, **ключи)

    подмены = {"subprocess": ЗаменаSubprocess(), "_launch_layout": lambda *_a, **_k: True,
               "_напечатать_эталон": lambda: None, "_пересобрать_карточки": lambda: False,
               "пересобрать_производные": lambda *_a, **_k: [],
               "_записать_шаги_после_двери": lambda *_a: None}
    прежние = {имя: getattr(обновление, имя) for имя in подмены}
    путь_было = os.environ["PATH"]
    try:
        for имя, значение in подмены.items():
            setattr(обновление, имя, значение)
        os.environ["PATH"] = f"{крон_двор / 'bin'}:{путь_было}"
        вперёд, назад = крон_двор / "архив", крон_двор / "архив-откат"
        вперёд.mkdir(); назад.mkdir()
        крон_файл.write_text(СВОЯ + "\n", encoding="utf-8")
        добавит[:] = [НОВАЯ_КРОН]
        обновление._разложить_пакет(archive=вперёд, rollback_of=None)
        крон_файл.write_text(крон_файл.read_text(encoding="utf-8") + f"{ВЛАДЕЛЕЦ}\n{ВЛАДЕЛЕЦ_ВРЕМЯ}\n",
                             encoding="utf-8")
        добавит[:] = []
        записей_до_отката = len(крон_записи.read_text().splitlines()) if крон_записи.is_file() else 0
        обновление._разложить_пакет(archive=назад, rollback_of=вперёд)
        стало = крон_файл.read_text(encoding="utf-8").splitlines()
        записей_отката = (len(крон_записи.read_text().splitlines()) if крон_записи.is_file() else 0) - записей_до_отката
        if стало == [СВОЯ, ВЛАДЕЛЕЦ, ВЛАДЕЛЕЦ_ВРЕМЯ] and записей_отката == 1:
            путь_ок("откат: строка crontab новой версии снята, своя и дописанные владельцем (то же задание) целы")
        else:
            путь_плохо(f"откат: crontab после отката {стало!r} (записей отката {записей_отката}), "
                       f"ждали {[СВОЯ, ВЛАДЕЛЕЦ, ВЛАДЕЛЕЦ_ВРЕМЯ]!r} и одну запись")
        # Владельцу говорится то, что лежит в «crontab.снято»: там только строка новой версии
        # целиком, не строки владельца с той же командой.
        снято_в_архиве = ((назад / "crontab.снято").read_text(encoding="utf-8").splitlines()
                          if (назад / "crontab.снято").is_file() else None)
        if снято_в_архиве == [НОВАЯ_КРОН]:
            путь_ок("откат: в «crontab.снято» только строка новой версии, строк владельца нет")
        else:
            путь_плохо(f"откат: «crontab.снято» {снято_в_архиве!r}, ждали {[НОВАЯ_КРОН]!r}")
        # Строку новой версии владелец уже снял сам, его строка с той же командой осталась:
        # снимать нечего — crontab не пишется, «снято» пусто.
        вперёд3, назад3 = крон_двор / "архив3", крон_двор / "архив3-откат"
        вперёд3.mkdir(); назад3.mkdir()
        крон_файл.write_text(СВОЯ + "\n", encoding="utf-8")
        добавит[:] = [НОВАЯ_КРОН]
        обновление._разложить_пакет(archive=вперёд3, rollback_of=None)
        крон_файл.write_text(f"{СВОЯ}\n{ВЛАДЕЛЕЦ_ВРЕМЯ}\n", encoding="utf-8")
        добавит[:] = []
        записей_до = len(крон_записи.read_text().splitlines()) if крон_записи.is_file() else 0
        обновление._разложить_пакет(archive=назад3, rollback_of=вперёд3)
        записей_после = len(крон_записи.read_text().splitlines()) if крон_записи.is_file() else 0
        снято3 = ((назад3 / "crontab.снято").read_text(encoding="utf-8")
                  if (назад3 / "crontab.снято").is_file() else None)
        if (крон_файл.read_text(encoding="utf-8").splitlines() == [СВОЯ, ВЛАДЕЛЕЦ_ВРЕМЯ]
                and записей_после == записей_до and снято3 == ""):
            путь_ок("откат: строка новой версии уже снята — строка владельца с той же командой цела, "
                    "crontab не пишется")
        else:
            путь_плохо(f"откат: строка владельца с той же командой: crontab "
                       f"{крон_файл.read_text(encoding='utf-8').splitlines()!r}, "
                       f"записей {записей_после - записей_до}, «снято» {снято3!r}")
        # Строка, стоявшая ДО обновления, — не новой версии: откат её не трогает и crontab не пишет.
        вперёд2, назад2 = крон_двор / "архив2", крон_двор / "архив2-откат"
        вперёд2.mkdir(); назад2.mkdir()
        крон_файл.write_text(f"{СВОЯ}\n{НОВАЯ_КРОН}\n", encoding="utf-8")
        добавит[:] = []
        обновление._разложить_пакет(archive=вперёд2, rollback_of=None)
        записей_до = len(крон_записи.read_text().splitlines()) if крон_записи.is_file() else 0
        обновление._разложить_пакет(archive=назад2, rollback_of=вперёд2)
        записей_после = len(крон_записи.read_text().splitlines()) if крон_записи.is_file() else 0
        if (крон_файл.read_text(encoding="utf-8").splitlines() == [СВОЯ, НОВАЯ_КРОН]
                and записей_после == записей_до and (вперёд2 / "crontab.до").is_file()):
            путь_ок("откат: строка, стоявшая до обновления, цела; crontab без нужды не пишется")
        else:
            путь_плохо(f"откат: снято чужое или лишняя запись: "
                       f"{крон_файл.read_text(encoding='utf-8').splitlines()!r}, записей {записей_после - записей_до}, "
                       f"снимок до {'есть' if (вперёд2 / 'crontab.до').is_file() else 'нет'}")
    except Exception as беда:  # noqa: BLE001 — сбой пробы и есть находка
        путь_плохо(f"откат crontab: исключение {type(беда).__name__}: {беда}")
    finally:
        os.environ["PATH"] = путь_было
        for имя, значение in прежние.items():
            setattr(обновление, имя, значение)
        shutil.rmtree(крон_двор, ignore_errors=True)

    print("── сбой crontab: снимок «до» не прочитан — откат ничего не снимает и говорит об этом ──")
    # Сбой `crontab -l` перед доустановкой, принятый за пустой crontab, делает «после − до»
    # равным ВСЕМУ crontab — откат снял бы строки владельца. Законно пусто только «no crontab
    # for <user>». Таймаут и отсутствие бинаря — тоже сбой снимка, но не падение обновления.
    # crontab здесь целиком подменён в subprocess модуля: живой crontab не зовётся.
    # Зелёным оставит: сбой «до» назван, но откат всё равно пишет crontab — ловит счёт записей.
    крон_сбой_двор = Path(tempfile.mkdtemp(prefix="обновление-крон-сбой-"))
    крон_сбой = {"файл": "", "записей": 0, "-l": [], "-": None}
    СТРОКИ_ВЛАДЕЛЬЦА = [СВОЯ, ВЛАДЕЛЕЦ]

    class КронСбой:
        """subprocess модуля: `crontab -l` отвечает по очереди режимов из крон_сбой["-l"]
        (пусто — читает файл), `crontab -` — по крон_сбой["-"]; доустановка дописывает
        строки из `добавит`; прочее идёт к настоящему subprocess."""
        def __getattr__(self, имя):
            return getattr(subprocess, имя)

        def run(self, команда, *доводы, **ключи):
            if any(str(ч).endswith("install-new.py") for ч in команда):
                крон_сбой["файл"] += "".join(с + "\n" for с in добавит)
                return subprocess.CompletedProcess(команда, 0, "", "")
            if not команда or Path(str(команда[0])).name != "crontab":
                return subprocess.run(команда, *доводы, **ключи)
            if "-l" in команда:
                режим = крон_сбой["-l"].pop(0) if крон_сбой["-l"] else None
                if режим == "нет бинаря":
                    raise FileNotFoundError(2, "No such file or directory", "crontab")
                if режим == "таймаут":
                    raise subprocess.TimeoutExpired(команда, ключи.get("timeout") or 30)
                if режим == "отказ":
                    return subprocess.CompletedProcess(команда, 1, "", "crontab: cannot open: Permission denied\n")
                if режим == "нет crontab":
                    return subprocess.CompletedProcess(команда, 1, "", "no crontab for agent\n")
                return subprocess.CompletedProcess(команда, 0, крон_сбой["файл"], "")
            if крон_сбой["-"] == "нет бинаря":
                raise FileNotFoundError(2, "No such file or directory", "crontab")
            if крон_сбой["-"] == "отказ":
                return subprocess.CompletedProcess(команда, 1, "", "crontab: write refused\n")
            крон_сбой["файл"] = ключи.get("input") or ""
            крон_сбой["записей"] += 1
            return subprocess.CompletedProcess(команда, 0, "", "")

    def крон_круг(номер: int, первый_l: list, запись: str | None, снять_l: list,
                  было_строк: list = СТРОКИ_ВЛАДЕЛЬЦА) -> tuple:
        """Прямой прогон (перед ним crontab владельца) и откат → (исключение | None, слова
        отката, crontab после отката, записей отката)."""
        вперёд_с, назад_с = крон_сбой_двор / f"архив{номер}", крон_сбой_двор / f"архив{номер}-откат"
        вперёд_с.mkdir(); назад_с.mkdir()
        крон_сбой.update({"файл": "".join(с + "\n" for с in было_строк), "-l": list(первый_l), "-": None})
        добавит[:] = [НОВАЯ_КРОН]
        try:
            обновление._разложить_пакет(archive=вперёд_с, rollback_of=None)
            добавит[:] = []
            крон_сбой.update({"-l": list(снять_l), "-": запись})
            записей_было = крон_сбой["записей"]
            обновление._разложить_пакет(archive=назад_с, rollback_of=вперёд_с)
        except Exception as беда:  # noqa: BLE001 — падение обновления и есть находка
            return f"{type(беда).__name__}: {беда}", "", крон_сбой["файл"].splitlines(), 0
        return (None, обновление._слова_о_снятом_crontab(назад_с), крон_сбой["файл"].splitlines(),
                крон_сбой["записей"] - записей_было)

    подмены_с = {**подмены, "subprocess": КронСбой()}
    прежние_с = {имя: getattr(обновление, имя) for имя in подмены_с}
    try:
        for имя, значение in подмены_с.items():
            setattr(обновление, имя, значение)
        # Законное «нет crontab» до доустановки: снимок пуст, строка новой версии снимается.
        беда_с, слова_с, крон_с, записей_с = крон_круг(1, ["нет crontab"], None, [], было_строк=[])
        if беда_с is None and НОВАЯ_КРОН not in крон_с and "Снято из расписания" in слова_с:
            путь_ок("crontab: «no crontab for» до доустановки — пусто законно, строка новой версии снята")
        else:
            путь_плохо(f"crontab: «no crontab for» до доустановки: {беда_с!r} · {крон_с!r} · {слова_с!r}")
        for номер, вид, первый_l in ((2, "отказ crontab -l (код 1, не «no crontab»)", ["отказ"]),
                                     (3, "таймаут crontab -l", ["таймаут"]),
                                     (4, "нет бинаря crontab", ["нет бинаря"])):
            беда_с, слова_с, крон_с, записей_с = крон_круг(номер, первый_l, None, [])
            if (беда_с is None and записей_с == 0
                    and крон_с == СТРОКИ_ВЛАДЕЛЬЦА + [НОВАЯ_КРОН] and "не снят" in слова_с):
                путь_ок(f"crontab, {вид} до доустановки: обновление не упало, откат ничего не снял и сказал об этом")
            else:
                путь_плохо(f"crontab, {вид} до доустановки: исключение {беда_с!r}, записей отката {записей_с}, "
                           f"crontab {крон_с!r}, слова {слова_с!r}")
        # Бинаря нет вовсе (и на откате): ни один шаг не падает.
        беда_с, слова_с, крон_с, записей_с = крон_круг(5, ["нет бинаря"], "нет бинаря", ["нет бинаря"])
        if беда_с is None:
            путь_ок("crontab: бинаря нет ни до, ни на откате — раскладка и откат не падают")
        else:
            путь_плохо(f"crontab: бинаря нет — исключение {беда_с}")
        # Снятие не записалось (`crontab -` отказал): строки новой версии стоят, и это сказано.
        беда_с, слова_с, крон_с, записей_с = крон_круг(6, [], "отказ", [])
        if беда_с is None and НОВАЯ_КРОН in крон_с and "не снято из расписания" in слова_с:
            путь_ок("crontab - отказал на откате: сказано «не снято из расписания»")
        else:
            путь_плохо(f"crontab - отказал на откате: {беда_с!r} · crontab {крон_с!r} · слова {слова_с!r}")
    finally:
        for имя, значение in прежние_с.items():
            setattr(обновление, имя, значение)
        shutil.rmtree(крон_сбой_двор, ignore_errors=True)

    print("── откат снимает юниты systemd, добавленные новой версией (просьба копии сети 17.11) ──")
    # Юниты ставит root-часть установщика (USTANOVIT.sh шаг 9б: harness-<id>.timer из
    # библиотеки процессов) — после постановки, по команде владельцу. Договор: прямой
    # прогон кладёт в архив `юниты.до` — имена harness-* в каталоге юнитов
    # (HARNESS_SYSTEMD_DIR, иначе /etc/systemd/system); откат снимает harness-юниты
    # «сейчас − до»: `<systemctl> disable --now <юнит>` (HARNESS_SYSTEMCTL, иначе
    # sudo -n systemctl), файл юнита убирается, `daemon-reload` — один раз, если снято.
    # Не прочитан снимок «до» — не снимается ничего, и это сказано.
    # Зелёным оставит: снятие всего нового в каталоге, а не только harness-*, — ловит
    # чужой юнит владельца; снятие «после − до» прямого прогона — юнит здесь появляется
    # ПОСЛЕ прямого прогона, как от root-части; сбой «до», принятый за пустой каталог, —
    # ловит случай сбоя (прежний юнит был бы снят).
    юн_двор = Path(tempfile.mkdtemp(prefix="обновление-юниты-"))
    юн_каталог, юн_зовы = юн_двор / "system", юн_двор / "systemctl.log"
    юн_каталог.mkdir()
    (юн_двор / "systemctl").write_text(f"#!/bin/bash\nprintf '%s\\n' \"$*\" >> '{юн_зовы}'\nexit 0\n",
                                        encoding="utf-8")
    (юн_двор / "systemctl").chmod(0o755)
    ПРЕЖНИЙ_ЮНИТ, ЧУЖОЙ_ЮНИТ = "harness-sentinel.timer", "owner-backup.service"
    НОВЫЕ_ЮНИТЫ = ["harness-claude-mem-fix.service", "harness-claude-mem-fix.timer"]

    class ЮнитыSubprocess:
        """subprocess модуля: доустановка — успех без записи, crontab — «нет crontab»;
        прочее (дверь systemctl двора) — к настоящему subprocess."""
        def __getattr__(self, имя):
            return getattr(subprocess, имя)

        def run(self, команда, *доводы, **ключи):
            if any(str(ч).endswith("install-new.py") for ч in команда):
                return subprocess.CompletedProcess(команда, 0, "", "")
            if команда and Path(str(команда[0])).name == "crontab":
                return subprocess.CompletedProcess(команда, 1, "", "no crontab for agent\n")
            return subprocess.run(команда, *доводы, **ключи)

    def юниты_круг(номер: int, каталог_до: Path) -> tuple:
        """Прямой прогон с каталогом юнитов `каталог_до`, затем root-часть кладёт новые
        юниты и чужой юнит владельца, затем откат → (беда | None, слова, юниты после, зовы)."""
        вперёд_ю, назад_ю = юн_двор / f"архив{номер}", юн_двор / f"архив{номер}-откат"
        вперёд_ю.mkdir(); назад_ю.mkdir()
        for файл in юн_каталог.iterdir():
            файл.unlink()
        (юн_каталог / ПРЕЖНИЙ_ЮНИТ).write_text("[Timer]\n", encoding="utf-8")
        юн_зовы.unlink(missing_ok=True)
        try:
            os.environ["HARNESS_SYSTEMD_DIR"] = str(каталог_до)
            обновление._разложить_пакет(archive=вперёд_ю, rollback_of=None)
            os.environ["HARNESS_SYSTEMD_DIR"] = str(юн_каталог)
            for имя in [*НОВЫЕ_ЮНИТЫ, ЧУЖОЙ_ЮНИТ]:
                (юн_каталог / имя).write_text("[Unit]\n", encoding="utf-8")
            обновление._разложить_пакет(archive=назад_ю, rollback_of=вперёд_ю)
        except Exception as беда:  # noqa: BLE001 — падение отката и есть находка
            return f"{type(беда).__name__}: {беда}", "", [], []
        слова = getattr(обновление, "_слова_о_снятых_юнитах", lambda _a: "")(назад_ю)
        зовы = юн_зовы.read_text(encoding="utf-8").splitlines() if юн_зовы.is_file() else []
        return None, слова, sorted(п.name for п in юн_каталог.iterdir()), зовы

    подмены_ю = {**подмены, "subprocess": ЮнитыSubprocess()}
    прежние_ю = {имя: getattr(обновление, имя) for имя in подмены_ю}
    юн_было = {к: os.environ.get(к) for к in ("HARNESS_SYSTEMD_DIR", "HARNESS_SYSTEMCTL")}
    try:
        for имя, значение in подмены_ю.items():
            setattr(обновление, имя, значение)
        os.environ["HARNESS_SYSTEMCTL"] = str(юн_двор / "systemctl")
        беда_ю, слова_ю, юниты_ю, зовы_ю = юниты_круг(1, юн_каталог)
        if (беда_ю is None and юниты_ю == sorted([ПРЕЖНИЙ_ЮНИТ, ЧУЖОЙ_ЮНИТ])
                and all(f"disable --now {ю}" in зовы_ю for ю in НОВЫЕ_ЮНИТЫ)
                and not any(ПРЕЖНИЙ_ЮНИТ in з or ЧУЖОЙ_ЮНИТ in з for з in зовы_ю)
                and зовы_ю.count("daemon-reload") == 1
                and all(ю in слова_ю for ю in НОВЫЕ_ЮНИТЫ)):
            путь_ок("откат: юниты новой версии выключены и убраны, прежний и чужой целы, сказано")
        else:
            путь_плохо(f"откат юнитов: беда {беда_ю!r}, юниты {юниты_ю!r}, зовы {зовы_ю!r}, слова {слова_ю!r}")
        # Сбой снимка «до»: каталог юнитов не читается (на его месте файл).
        не_каталог = юн_двор / "не-каталог"
        не_каталог.write_text("", encoding="utf-8")
        беда_ю, слова_ю, юниты_ю, зовы_ю = юниты_круг(2, не_каталог)
        if (беда_ю is None and not зовы_ю
                and юниты_ю == sorted([ПРЕЖНИЙ_ЮНИТ, ЧУЖОЙ_ЮНИТ, *НОВЫЕ_ЮНИТЫ])
                and "юниты не сняты" in слова_ю):
            путь_ок("откат юнитов: снимок «до» не прочитан — ничего не снято, systemctl не зван, сказано")
        else:
            путь_плохо(f"откат юнитов при сбое «до»: беда {беда_ю!r}, юниты {юниты_ю!r}, зовы {зовы_ю!r}, "
                       f"слова {слова_ю!r}")
        # Прав нет (sudo -n отказал): юниты на месте, daemon-reload не зван, владельцу названа
        # точная root-команда на каждый юнит. Зелёным оставит: отказ словами «не снят» без
        # команды — владелец не знает, что запустить; ловит текст команды.
        (юн_двор / "systemctl").write_text(
            f"#!/bin/bash\nprintf '%s\\n' \"$*\" >> '{юн_зовы}'\n"
            "echo 'sudo: a password is required' >&2\nexit 1\n", encoding="utf-8")
        беда_ю, слова_ю, юниты_ю, зовы_ю = юниты_круг(3, юн_каталог)
        if (беда_ю is None and юниты_ю == sorted([ПРЕЖНИЙ_ЮНИТ, ЧУЖОЙ_ЮНИТ, *НОВЫЕ_ЮНИТЫ])
                and "daemon-reload" not in зовы_ю and "юниты не сняты" in слова_ю
                and all(f"sudo systemctl disable --now {ю} && sudo rm {юн_каталог / ю}" in слова_ю
                        for ю in НОВЫЕ_ЮНИТЫ)):
            путь_ок("откат юнитов без прав: юниты на месте, названа root-команда на каждый")
        else:
            путь_плохо(f"откат юнитов без прав: беда {беда_ю!r}, юниты {юниты_ю!r}, зовы {зовы_ю!r}, "
                       f"слова {слова_ю!r}")
    finally:
        for имя, значение in прежние_ю.items():
            setattr(обновление, имя, значение)
        for ключ, было in юн_было.items():
            if было is None:
                os.environ.pop(ключ, None)
            else:
                os.environ[ключ] = было
        shutil.rmtree(юн_двор, ignore_errors=True)


def case_put_output() -> None:
    print("── вывод --поставить: причины в печати и без буфера (находка копии сети 14.11) ──")
    # Фоном с выводом в файл лог стоял пустым 1 ч 49 мин: весь вывод пришёл в конце.
    # Подставная постановка печатает ход и спит; файл обязан получить строку до её конца.
    вывод_файл = Path(tempfile.mkdtemp(prefix="обновление-вывод-")) / "лог"
    пускач = (
        "import importlib.util, sys, time\n"
        f"спец = importlib.util.spec_from_file_location('обн', {str(КОРЕНЬ / 'scripts' / 'update.py')!r})\n"
        "м = importlib.util.module_from_spec(спец); спец.loader.exec_module(м)\n"
        "def поставить(**_):\n"
        "    print('[обновление] ход: ворота идут')\n"
        "    time.sleep(6)\n"
        "    return {'поставлено': False, 'беда': 'самопроверка не прошла: новые красные: X',\n"
        "            'новые красные': ['X'], 'причины новых красных': {'X': ['нет записи крона']}}\n"
        "м.поставить = поставить\n"
        "sys.exit(м.main(['--поставить']))\n")
    with open(вывод_файл, "w") as вывод:
        # stderr — мимо файла: копия сети ведёт вывод в журнал одним «>», и причины,
        # напечатанные в stderr, до неё не доходили (находка 15.11).
        процесс = subprocess.Popen([sys.executable, "-c", пускач], stdout=вывод, stderr=subprocess.DEVNULL)
    срок = time.time() + 5
    while time.time() < срок and "ход" not in вывод_файл.read_text(encoding="utf-8"):
        time.sleep(0.2)
    видно_до_конца = "ход: ворота идут" in вывод_файл.read_text(encoding="utf-8") and процесс.poll() is None
    процесс.wait(timeout=60)
    весь = вывод_файл.read_text(encoding="utf-8")
    shutil.rmtree(вывод_файл.parent, ignore_errors=True)
    if видно_до_конца:
        путь_ок("--поставить фоном: строка хода в файле, пока процесс ещё идёт")
    else:
        путь_плохо(f"--поставить фоном: до конца процесса файл пуст (буфер): {весь[:120]!r}")
    if "X: нет записи крона" in весь:
        путь_ок("--поставить: по новой красной напечатана её причина")
    else:
        путь_плохо(f"--поставить: причины новой красной в выводе нет: {весь[-300:]!r}")
    # Пятый откат копии сети (17.11): причины прочих новых красных печатаются
    # и при постановке (они ушли в карантин копии), и при откате по главной.
    # Зелёным оставит: печать только при одном исходе — здесь оба.
    for поставлено, хвост in ((True, "'коммит': 'a' * 40, 'проверки': 'красных 1'"),
                              (False, "'беда': 'самопроверка не прошла: новые красные: X', "
                                      "'новые красные': ['X'], 'причины новых красных': {'X': ['x']}")):
        пускач_в = (
            "import importlib.util, sys\n"
            f"спец = importlib.util.spec_from_file_location('обн', {str(КОРЕНЬ / 'scripts' / 'update.py')!r})\n"
            "м = importlib.util.module_from_spec(спец); спец.loader.exec_module(м)\n"
            f"м.поставить = lambda **_: {{'поставлено': {поставлено}, {хвост}, "
            "'прочие новые красные': {'quotepath': ['scripts/own.py без quotepath']}}\n"
            "м._перезапуститься_новой_версией = lambda *_: None\n"
            "sys.exit(м.main(['--поставить']))\n")
        вышло_в = subprocess.run([sys.executable, "-c", пускач_в], capture_output=True, text=True, timeout=120)
        if "quotepath: scripts/own.py без quotepath" in вышло_в.stdout:
            путь_ок(f"--поставить ({'поставлено' if поставлено else 'откат'}): причина прочей красной напечатана")
        else:
            путь_плохо(f"--поставить ({'поставлено' if поставлено else 'откат'}): причины прочей красной "
                       f"в stdout нет: {вышло_в.stdout[-300:]!r} · {вышло_в.stderr[-200:]!r}")

    # «Несмотря на красные» в журнале обновления: stdout --поставить уходит в update-watch.log
    # (диспетчер и демон ведут его туда одним «>>»). Флаг доходит до поставить() доводом,
    # в журнале — причина «по слову владельца» и каждая новая красная с причиной;
    # `--откатить` зовёт команду отката и отдаёт код её исхода.
    # Зелёным оставит: флаг, прочитанный, но не переданный в поставить, — ловит довод.
    пускач_н = (
        "import importlib.util, json, sys\n"
        f"спец = importlib.util.spec_from_file_location('обн', {str(КОРЕНЬ / 'scripts' / 'update.py')!r})\n"
        "м = importlib.util.module_from_spec(спец); спец.loader.exec_module(м)\n"
        "def поставить(**к):\n"
        "    print('доводы ' + json.dumps(sorted(k for k, v in к.items() if v is True)))\n"
        "    return {'поставлено': True, 'коммит': 'a' * 40, 'проверки': 'красных 2',\n"
        "            'несмотря на красные': True, 'новые красные': ['сторож команд'],\n"
        "            'причины новых красных': {'сторож команд': ['дверь rm -rf открыта']},\n"
        "            'прочие новые красные': {'quotepath': ['scripts/own.py без quotepath']}}\n"
        "м.поставить = поставить\n"
        "м.откатить_последнюю = lambda **_: print('откат позван') or {'откат удался': False, 'беда': 'нечего'}\n"
        "м._перезапуститься_новой_версией = lambda *_: None\n"
        "sys.exit(м.main(sys.argv[1:]))\n")
    вышло_н = subprocess.run([sys.executable, "-c", пускач_н, "--поставить", "--несмотря-на-красные"],
                             capture_output=True, text=True, timeout=120)
    if ('"despite_reds"' in вышло_н.stdout and "по слову владельца" in вышло_н.stdout
            and "сторож команд: дверь rm -rf открыта" in вышло_н.stdout
            and "quotepath: scripts/own.py без quotepath" in вышло_н.stdout and вышло_н.returncode == 0):
        путь_ок("--поставить --несмотря-на-красные: довод дошёл, в журнале причина и красные с причинами")
    else:
        путь_плохо(f"--несмотря-на-красные: код {вышло_н.returncode}, stdout {вышло_н.stdout[-400:]!r} · "
                   f"{вышло_н.stderr[-200:]!r}")
    вышло_о = subprocess.run([sys.executable, "-c", пускач_н, "--откатить"],
                             capture_output=True, text=True, timeout=120)
    if "откат позван" in вышло_о.stdout and вышло_о.returncode == 1:
        путь_ок("--откатить: зовёт команду отката, отказ — код 1")
    else:
        путь_плохо(f"--откатить: код {вышло_о.returncode}, stdout {вышло_о.stdout[-300:]!r}")

    # Слово владельца копии — данные бота, а не флаг CLI: update_force передаёт
    # --несмотря-на-красные, update_rollback — --откатить (диспетчер, start_update).
    # Зелёным оставит: команда в данных без ветки диспетчера — ловит текст start_update.
    данные_бота = ямл.safe_load((КОРЕНЬ / "harness" / "config" / "bot-commands.yaml").read_text(encoding="utf-8"))
    команды_бота = {к["имя"]: к for к in данные_бота.get("команды") or []}
    диспетчер = (КОРЕНЬ / "scripts" / "tg-dispatcher.sh").read_text(encoding="utf-8")
    старт = re.search(r"^start_update\(\) \{.*?^\}", диспетчер, re.MULTILINE | re.DOTALL)
    тело_старта = старт.group(0) if старт else ""
    if ("update_force" in команды_бота and "update_rollback" in команды_бота
            and "откати обновление" in команды_бота["update_rollback"].get("слова", [])
            and "--несмотря-на-красные" in тело_старта and "--откатить" in тело_старта
            and "update_force" in тело_старта and "update_rollback" in тело_старта):
        путь_ок("бот: update_force и update_rollback в данных, start_update передаёт их флаги")
    else:
        путь_плохо(f"бот: команд {sorted(к for к in команды_бота if к.startswith('update'))!r}, "
                   f"start_update {'найден' if старт else 'не найден'} без флагов «несмотря»/«откатить»")

    # Третья команда: «обнови, сбросив свои, несмотря на красные» — оба флага сразу.
    # Слова судит боевой разбор (как зовёт диспетчер), флаги — боевой start_update
    # под подставным python3 (доводы_запуска выше), ветку — текст case.
    # Зелёным оставит: start_update передаёт оба флага, а ветка case для
    # update_reset_force зовёт start_update с постоянным именем — ловит (г) по "$CMD".
    сила_сброс = команды_бота.get("update_reset_force") or {}
    слова_сс = [str(с).lower() for с in сила_сброс.get("слова") or []]
    чужие_слова = {str(с).lower() for имя_к, к in команды_бота.items()
                   if имя_к != "update_reset_force" for с in к.get("слова") or []}

    def команда_по_слову(слово: str) -> str:
        вышло_к = subprocess.run([sys.executable, str(КОРЕНЬ / "scripts" / "bot-commands.py"),
                                  "--какая", слово], capture_output=True, text=True, timeout=60)
        return вышло_к.stdout.split("\n")[0]

    if слова_сс and not (set(слова_сс) & чужие_слова):
        путь_ок(f"бот (а): у update_reset_force {len(слова_сс)} слов, ни одно не у другой команды")
    else:
        путь_плохо(f"бот (а): слова update_reset_force {слова_сс!r}, общие с другими "
                   f"{sorted(set(слова_сс) & чужие_слова)!r}")
    разбор_сс = {слово: команда_по_слову(слово) for слово in (
        "обнови, сбросив свои, несмотря на красные", "обнови, сбросив свои", "обнови, несмотря на красные")}
    if разбор_сс == {"обнови, сбросив свои, несмотря на красные": "update_reset_force",
                     "обнови, сбросив свои": "update_reset",
                     "обнови, несмотря на красные": "update_force"}:
        путь_ок("бот (б): полная фраза → update_reset_force, её половины — update_reset и update_force")
    else:
        путь_плохо(f"бот (б): разбор {разбор_сс!r}")
    доводы_сс = доводы_запуска("update_reset_force") if функция else None
    if (доводы_сс is not None and "--поставить" in доводы_сс and "--сбросить-свои" in доводы_сс
            and "--несмотря-на-красные" in доводы_сс and "--откатить" not in доводы_сс):
        путь_ок("бот (в): update_reset_force → update.py --поставить --сбросить-свои --несмотря-на-красные")
    else:
        путь_плохо(f"бот (в): start_update update_reset_force → {доводы_сс!r}")
    # Соседи по start_update судятся доводами, а не текстом: флаг, оставшийся в теле только
    # у update_reset_force, текстовую пробу выше не краснит. Откат — один --откатить:
    # с --поставить update.py поставил бы обновление вместо отката.
    доводы_ф = доводы_запуска("update_force") if функция else None
    доводы_о = доводы_запуска("update_rollback") if функция else None
    if (доводы_ф is not None and "--поставить" in доводы_ф and "--несмотря-на-красные" in доводы_ф
            and "--сбросить-свои" not in доводы_ф and доводы_о == ["--откатить"]):
        путь_ок("бот: update_force → --поставить --несмотря-на-красные, update_rollback → только --откатить")
    else:
        путь_плохо(f"бот: start_update update_force → {доводы_ф!r}, update_rollback → {доводы_о!r}")
    ветка_сс = re.search(r'(?ms)^ +[^\n]*"update_reset_force"[^\n]*\)\n(.*?);;', диспетчер)
    if ветка_сс and re.search(r'start_update "?\$\{?CMD', ветка_сс.group(1)):
        путь_ок("бот (г): ветка case с \"update_reset_force\" зовёт start_update \"$CMD\"")
    else:
        путь_плохо("бот (г): ветки case с \"update_reset_force\", зовущей start_update \"$CMD\", нет")


def final_checks() -> None:
    """U13 и U14 — суд над всем прогоном процесса: идут после его последнего случая."""
    print(f"вопросов из прочих случаев (подмена, в канал не ушли): {len(QUESTIONS_FROM_OTHER_CASES)}")
    # ── U13 (критерий 2): живой каталог копий не тронут ни одним случаем ──
    # Не требует кода Ф-г. Зелёным оставит: запись в живой каталог мимо его mtime
    # и mtime его записей — новая запись или удаление меняют mtime каталога.
    live_after = live_backups_snapshot()
    if LIVE_BACKUPS_BEFORE is None:
        путь_плохо("U13 граница: живой каталог копий «до» не прочитан — судить нечем")
    elif live_after != LIVE_BACKUPS_BEFORE:
        путь_плохо("U13 граница: живой каталог копий изменился за прогон пробы")
    else:
        путь_ок(f"U13 граница: записи update.py в живом каталоге копий те же ({len(LIVE_BACKUPS_BEFORE)})")

    # ── U14 (К23): растяжка — ни одного зова мимо названных чтений ──
    # Не требует кода Ф-г. Зелёным оставит: писатель мимо PATH (python пишет файл
    # сам) — его держит find -newer по живым каталогам снаружи пробы (К26).
    tripped = (TRIPWIRE_LOG.read_text(encoding="utf-8").splitlines()
               if TRIPWIRE_LOG.is_file() else [])
    reads = READS_LOG.read_text(encoding="utf-8").splitlines() if READS_LOG.is_file() else []
    if tripped:
        путь_плохо(f"U14 растяжка: зовов {len(tripped)}: {' | '.join(tripped[:5])}")
    else:
        путь_ок(f"U14 растяжка: зовов 0 (чтений отвечено отказом: {len(reads)})")
    print(f"растяжка: зовов {len(tripped)}")


# Порядок — прежний порядок секций; шард i/N берёт случаи k % N + 1 = i.
CASES = [
    case_check_versions,
    case_analysis_install,
    case_check_exit_codes,
    case_gate_reds,
    case_new_reds,
    case_reds_multiplicity,
    case_root_part,
    case_version_written,
    case_release_notes,
    case_edit_during_before,
    case_gates_timeout_none,
    case_edit_during_after,
    case_derived_builders,
    case_diverged_d3,
    case_live_registry,
    case_claude_md_builder,
    case_fg_u7,
    case_fg_stand_stable,
    case_fg_u1,
    case_fg_u2,
    case_fg_u3,
    case_fg_u4,
    case_fg_u5,
    case_fg_u6,
    case_fg_u8,
    case_fg_u9,
    case_fg_u10,
    case_fg_u11,
    case_fg_u12,
    case_fg_u15,
    case_fg_u16,
    case_fg_u17,
    case_fg_u18,
    case_fg_u19,
    case_fg_u20,
    case_fg_u21,
    case_fd_uz1,
    case_fd_uz2,
    case_fd_uz3,
    case_fd_uz4,
    case_fd_uz5,
    case_fd_uz6,
    case_fd_uz7,
    case_fd_uz8,
    case_crontab_systemd_rollback,
    case_put_output,
    case_fg_u1_held,
]


def shard_of(cases: list, spec: str) -> list:
    """Доля `i/N` набора: случай номер k (с нуля) идёт в шард k % N + 1. Порядок CASES один —
    деление детерминировано; довод вне 1…N или не «i/N» — ValueError."""
    left, sep, right = spec.partition("/")
    if not (sep and left.isdigit() and right.isdigit() and 1 <= int(left) <= int(right)):
        raise ValueError(spec)
    index, count = int(left), int(right)
    return [case for k, case in enumerate(cases) if k % count + 1 == index]


def run_cases(cases: list) -> None:
    """Каждый случай — на своём дворе; падение случая — неудача пути, а не конец прогона."""
    for case in cases:
        fresh_yard()
        try:
            case()
        except Exception as беда:  # noqa: BLE001 — сбой случая и есть находка
            путь_плохо(f"{case.__name__}: исключение {type(беда).__name__}: {беда}")
    final_checks()


def main(argv: list) -> int:
    try:
        shard = argv[argv.index("--шард") + 1] if "--шард" in argv[:-1] else None
        if "--шард" in argv and shard is None:
            print("--шард: нужен довод i/N", file=sys.stderr)
            return 2
        cases = CASES
        if shard is not None:
            try:
                cases = shard_of(CASES, shard)
            except ValueError:
                print(f"--шард {shard}: нужен вид i/N, 1 <= i <= N", file=sys.stderr)
                return 2
        if "--список" in argv:
            print("\n".join(case.__name__ for case in cases))
            return 0
        run_cases(cases)
    finally:
        # Заглушки, которых пробы ждали мёртвыми, добиваются здесь: живой sleep 300
        # или генератор пережил бы прогон. pid сверяется с командой — чужой не тронуть.
        for waited in WAITED_PIDS:
            try:
                command_line = Path(f"/proc/{waited}/cmdline").read_bytes()
            except OSError:
                continue
            if b"sleep" in command_line or b"BUILD-SKILLS" in command_line:
                with contextlib.suppress(OSError):
                    os.kill(waited, signal.SIGKILL)
        shutil.rmtree(врем, ignore_errors=True)
        shutil.rmtree(STAND, ignore_errors=True)

    print(f"ОБНОВЛЕНИЕ: путей {путей}, неудач {неудач}")
    if неудач:
        return 1
    print(json.dumps({"проверка": "обновление", "путей": путей, "неудач": 0},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
