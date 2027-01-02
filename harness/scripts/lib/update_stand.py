"""Стенд проб обновления харнеса: двор, подмены, растяжка, git-стенд Ф-г и ход случаев (--шард, --список).

Импорт поднимает стенд процесса (временный каталог, окружение, подмены в PATH), main() его убирает.
Имена, которые стенд перепривязывает (пакет, исток, stand…), пробы берут через модуль: st.пакет.
Зовут scripts/test_update.py и test_update_own_commits, _layout_rollback, _release_dir, _stale_question.
"""
import contextlib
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
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import time as время_мод
from collections import Counter
from pathlib import Path

import demon_parts

КОРЕНЬ = Path(__file__).resolve().parent.parent.parent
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
# Идёт ли ночной прогон, знают таймер и конфиг живой машины: стенд отвечает сам, иначе весть зависела
# бы от машины, а растяжка ловила systemctl. Саму функцию судят R2б и test_update_after_s_tail.py.
real_night_checks_run = обновление.night_checks_run
обновление.night_checks_run = lambda: True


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
    update.py шлёт из пробы в живой канал владельца. Пока довода нет в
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
ГЛАВНАЯ = "сторож на деле"


def set_stand_key(key: str, value: str) -> None:
    """Ключ конфига стенда — ровно одна строка, иначе неясно, какую подменили."""
    lines = STAND_HARNESS_CONF.read_text(encoding="utf-8").splitlines(keepends=True)
    hits = [i for i, line in enumerate(lines) if line.startswith(f"{key}=")]
    if len(hits) != 1:
        raise RuntimeError(f"стенд: строк {key}= в конфиге стенда {len(hits)}, ждали 1")
    lines[hits[0]] = f'{key}="{value}"\n'
    STAND_HARNESS_CONF.write_text("".join(lines), encoding="utf-8")


GUARD = "scripts/hooks/guard_bash.py"


def owner_keeps_whole_guard() -> None:
    """Сторож копии — цельный и со своей правкой: такой удерживается, разрезанный ложится целиком."""
    (STAND_PROJECT / GUARD).write_text(demon_parts.text_at(КОРЕНЬ / GUARD) + OWN_EDIT, encoding="utf-8")


def put_stand_key(key: str, value: str) -> None:
    """Ключ конфига стенда, которого образец пакета может ещё не нести."""
    rows = [row for row in STAND_HARNESS_CONF.read_text(encoding="utf-8").splitlines()
            if not row.startswith(f"{key}=")]
    STAND_HARNESS_CONF.write_text("\n".join([*rows, f'{key}="{value}"']) + "\n", encoding="utf-8")


def whole_tree(root: Path) -> dict:
    """Всё дерево, кроме git: байты, режимы и ссылки — «побайтно прежний» судится по нему."""
    found = {}
    for folder, folders, names in os.walk(root):
        folders[:] = [name for name in folders if name not in (".git", "__pycache__")]
        for name in folders + names:
            path = Path(folder) / name
            info = path.lstat()
            found[path.relative_to(root).as_posix()] = (
                oct(info.st_mode), git_blob(path.read_bytes()) if path.is_file() and not path.is_symlink() else "")
    return found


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
    # Корень машины, а не корень(): HARNESS_HOME стенда увёл бы снимок с живой машины.
    live_conf = Path(обновление.конф_модуль.корень_машины()) / "harness.conf"
    live = обновление.конф_модуль.из_файла(str(live_conf)).get("BACKUP_DIR", "")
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


текст_дисп = demon_parts.inline(КОРЕНЬ, "scripts/tg-dispatcher.sh")   # точка входа вместе с частями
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
        # Стенд живёт один прогон: сброс каждого объекта git на диск ему не нужен.
        done = subprocess.run(["git", "-c", "core.quotepath=false", "-c", "core.fsync=none", *args], cwd=where,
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
        # Клон на том же диске берёт объекты ссылками, push пересжимал бы весь пакет.
        git_ok("clone", "-q", "--bare", str(source), str(remote), where=STAND)
        git_ok("remote", "add", "origin", str(remote), where=source)
        git_ok("fetch", "-q", "origin", where=source)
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
        # Красная постоянная: дерево судят ещё раз и при повторе (П13), и после снятия удержания.
        answers = [Counter()]
        return lambda **_: answers.pop(0) if answers else Counter(after)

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

    def run_update(lay, after: Counter = RED_AFTER, select=None) -> tuple:
        said = []
        result = поставить_без_падения(разложить=lay, перезапустить=lambda: True,
                                       проверить=gates(after), сказать=said.append, выбрать_хвост=select)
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

    def lay_base(base: str, fresh: bool) -> None:
        """База в проекте стенда. Раскладка — самый дорогой шаг случая, а версия A у всех случаев
        одна: раскладчик кладёт её раз на процесс, дальше — снимок проекта и каталога копий."""
        snapshot, places = STAND / "снимок-A", (STAND_PROJECT, STAND_BACKUPS)
        if not fresh and base == stand["a"] and snapshot.is_dir():
            for place in places:
                shutil.copytree(snapshot / place.name, place, symlinks=True, dirs_exist_ok=True)
            return
        done = lay_directly(stand["package"])
        if done.returncode != 0:
            raise StandBroken(f"раскладка базы в проект стенда: код {done.returncode}: {output_tail(done)}")
        if base == stand["a"] and not snapshot.is_dir():
            for place in places:
                shutil.copytree(place, snapshot / place.name, symlinks=True)

    def start_case(change_b=None, change_base=None, lay: bool = True, fresh: bool = False) -> str:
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
            lay_base(base, fresh)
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


def main(argv: list, all_cases: list) -> int:
    try:
        shard = argv[argv.index("--шард") + 1] if "--шард" in argv[:-1] else None
        if "--шард" in argv and shard is None:
            print("--шард: нужен довод i/N", file=sys.stderr)
            return 2
        cases = all_cases
        if shard is not None:
            try:
                cases = shard_of(all_cases, shard)
            except ValueError:
                print(f"--шард {shard}: нужен вид i/N, 1 <= i <= N", file=sys.stderr)
                return 2
        if "--случай" in argv:
            # Мутации одного случая: проба целиком дольше предела одного запуска (MUTATION_RUN_TIMEOUT_S).
            named = argv[argv.index("--случай") + 1:][:1]
            cases = [case for case in all_cases if case.__name__ in named]
            if not cases:
                print(f"--случай {' '.join(named)}: такого случая нет", file=sys.stderr)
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


