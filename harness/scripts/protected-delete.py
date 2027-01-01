#!/usr/bin/env -S python3 -I
"""Законная дверь: удалить файл или каталог в ЗАЩИЩЁННОМ корне по кнопке владельца.

СЛУЧАЙ (27–28.09.2026). Владелец увидел в секретах снимок настроек продукта и
сказал «Удаляй». Смена не смогла: `guard_bash.py` отменяет всякое `rm` в
`SECRETS_DIR` (И-1 — данные, бэкапы и секреты из сессии не удаляются) и не
различает решение ВЛАДЕЛЬЦА от решения агента. Файл провисел сутки, а его слово
осталось неисполненным — сторож без законной двери превращается в тупик.

Дверь узкая:
  • удаляется ОДНА цель — файл или каталог целиком — под корнем защиты (маски — нет,
    сам корень — нет). Корни — те же, что у сторожа `guard_bash.py`:
    door_subjects.protected_roots (SECRETS_DIR, BACKUP_DIR, PROTECTED_PATHS);
    файл, сам названный в PROTECTED_PATHS, — цель;
    вне корней — то, что сторож держит по имени (data, backups…): door_subjects.is_named_data,
    и то, что назвала лишним опись диска: disk_owners.offered;
  • перед удалением секрета (файла или дерева) делается копия в
    BACKUP_DIR/секреты-удалённые/ с датой: И-1 — «не терять данные», а не «не удалять файлы»;
  • требуется «Да» КНОПКОЙ на realpath цели (каталог — одна кнопка) в `$LOG_DIR/consent-buttons.jsonl`
    (его пишет диспетчер): текст владельца дверь не открывает, только закрывает
    отзывом. Судья ОДИН на все двери — `owner_word.судить_кнопкой`: своя копия
    правила здесь разъехалась бы с соседней дверью молча;
  • каждое удаление оставляет след в `$LOG_DIR/удаления-секретов.jsonl`: что,
    когда, по какому сообщению и куда положена копия.

Правила по виду корня. Для секретов копия перед удалением обязательна; для копий её
не делают — копия копии бессмысленна, поэтому там дверь требует, чтобы цель была
старше порога (SECRET_DELETE_MIN_AGE_DAYS, по умолчанию 14; снимает кнопка) и лежала
в корне каталога копий, а не внутри ежесуточного каталога. Под прочими корнями
(PROTECTED_PATHS) и у данных по имени — только кнопка.

    python3 scripts/protected-delete.py <имя файла или путь к файлу или каталогу>
    python3 scripts/protected-delete.py <путь> --спросить # спросить владельца кнопкой
    python3 scripts/protected-delete.py <путь> --сухо   # что будет сделано
    python3 scripts/protected-delete.py <путь1> … <путьN> --спросить   # одна кнопка на точный список
    python3 scripts/protected-delete.py <путь1> … <путьN>              # удалить его по этому «Да»
    python3 scripts/protected-delete.py --selftest
Один путь и список идут одной дорогой (delete_order): корни, ручки и след — по паспорту машины, а
изменённое после вопроса владельцу не удаляется — спроси заново (--спросить).
Список — от двух путей: согласие ложится на sha256 списка, негодный путь отказывает список целиком,
погашается каждый путь отдельно, и в копиях обязана остаться целая свежая ночная копия.
Код возврата: 0 — удалено (или сухой прогон), 1 — кнопки «Да» нет (дверь просит её сама), 2 — путь
не годится, 77 — корней защиты нет (мерить нечем).
"""
from __future__ import annotations

import dataclasses
import fnmatch
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import NamedTuple

КОРЕНЬ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(КОРЕНЬ / "scripts" / "lib"))
import config as конф                                      # noqa: E402
import delete_consent                                      # noqa: E402
import delete_list                                         # noqa: E402
import disk_owners                                         # noqa: E402
import door_subjects                                       # noqa: E402
import neighbor                                            # noqa: E402
import owner_word as слово_вл                              # noqa: E402

НЕ_ПРИМЕНИМО = 77
# Копию копии не делают: в каталоге копий дверь вместо этого требует возраст —
# свежая копия может быть единственной, из которой можно встать.
МИН_ВОЗРАСТ_ДНЕЙ = int(os.environ.get("SECRET_DELETE_MIN_AGE_DAYS", "14"))
# Правило ОДНО на все двери и живёт в библиотеке: имена здесь — ссылки на неё,
# а не вторая копия, которая разойдётся молча.
слова_владельца = слово_вл.слова_владельца
НетНосителя = слово_вл.НетНосителя


def почему_удалить(путь: Path) -> str:
    файлов, байт, последняя = обход(путь)
    возраст = (time.time() - последняя) / 86400
    что = f"каталог, {файлов} файл(ов)" if путь.is_dir() else "файл"
    return f"удалить {что}, {байт} байт, правка {возраст:.0f} дн назад"


def спросить_владельца(путь: Path, логи: Path) -> int:
    """Спросить владельца кнопками «Да / Нет» об одной цели (каталог — одна цель). 0 — ушло, 1 — нет.

    Текст вопроса строит диспетчер по записи запроса, а не сессия: сессия описала
    бы удаление как угодно. Кнопка привязана к realpath файла — это и есть слово
    владельца, которое дверь читает ниже. Просьба — ЕДИНАЯ функция owner_word.попросить_кнопку.
    """
    логи.mkdir(parents=True, exist_ok=True)
    код, итог = слово_вл.попросить_кнопку("удаление", os.path.realpath(путь), почему_удалить(путь),
                                         журнал_просьбы=логи)
    print(итог)
    print(f"[удаление секрета] {'спросил владельца кнопкой — жду нажатия' if код == 0 else 'кнопка не ушла'}")
    return 0 if код == 0 else 1


def machine_knobs_file() -> Path:
    """harness.conf машины: по HARNESS_CONF из окружения дамп живой базы сошёл бы за снятую."""
    return Path(конф.корень_машины()) / "harness.conf"


def живые_базы_копий() -> set[str] | None:
    """Имена баз, которые ещё снимаются в копии (ключи BACKUP_DBS).

    Три ответа, а не два: множество имён, пустое множество («список прочитан и
    пуст») и None («ПРОЧЕСТЬ НЕ УДАЛОСЬ»). Последний — отказ двери: «не смогли
    прочесть» ≠ «живых баз нет» ([[unreadable-source-turns-check-green]]).

    Значение читается ТЕМ ЖЕ способом, каким его пишут: в harness.conf ключ
    многострочный (одна строка = одна база), а построчный разбор конфига видел
    бы только первую — и все остальные базы стали бы «снятыми» (ревью кода
    28.09.2026, C-2). Поэтому здесь свой разбор значения в кавычках.
    """
    try:
        текст = machine_knobs_file().read_text(encoding="utf-8")
    except OSError:
        return None
    совпало = re.search(r'^\s*BACKUP_DBS=(?:"([^"]*)"|\'([^\']*)\'|([^\n#]*))',
                        текст, re.MULTILINE)
    if not совпало:
        return set()          # ключа нет вовсе — баз не снимают, это прочитано
    значение = next((г for г in совпало.groups() if г is not None), "")
    имена = set()
    for строка in значение.splitlines():
        строка = строка.strip()
        if строка and "=" in строка:
            имена.add(строка.split("=", 1)[0].strip())
    return имена


def корни_установки(установка: dict | None = None, ручки: dict | None = None) -> list[tuple[Path, str]]:
    """[(корень, вид)] — ТЕ ЖЕ корни, что судит сторож: door_subjects.protected_roots по файлам конфигов.

    Вид — «секреты» (SECRETS_DIR), «копии» (BACKUP_DIR) или «защищено» (прочие PROTECTED_PATHS).
    Свой разбор корней у двери разошёлся со сторожем (находка sample-29 delete-door-deadlock): дверь
    брала SECRETS_DIR из окружения поверх файла и BACKUP_DIR только из install.conf, и файл под
    корнем сторожа было не удалить ни с кнопкой, ни без неё. Конфиги по умолчанию читаются тем
    же путём, что у сторожа (HARNESS_INSTALL_CONF, HARNESS_CONF); ask-consent передаёт свои.
    """
    if установка is None:
        установка = конф.из_файла(конф.путь_install_conf())
    if ручки is None:
        ручки = конф.из_файла(конф.путь_harness_conf())
    корни, _над_рабочим = door_subjects.protected_roots(установка, ручки)

    def реальные(*значения: str) -> set[str]:
        return {os.path.realpath(os.path.expanduser(з)) for з in значения if з.startswith(("/", "~"))}

    секреты = реальные(установка.get("SECRETS_DIR", ""))
    копии = реальные(установка.get("BACKUP_DIR", ""), ручки.get("BACKUP_DIR", ""))
    return [(Path(к), "секреты" if к in секреты else "копии" if к in копии else "защищено")
            for к in корни]


def каталог_копий(корни: list[tuple[Path, str]]) -> Path | None:
    """Корень копий на диске; пропавший (не смонтирован) — None: слепок лёг бы не туда."""
    return next((к for к, вид in корни if вид == "копии" and к.is_dir()), None)


def _внутри(путь: Path, корень: Path) -> bool:
    return путь == корень or путь.is_relative_to(корень)


MOUNTED = "{} — внутри подключён другой диск: удаление стёрло бы и его. Сперва отключи"


def mounted_inside(path: Path) -> bool:
    """Подключено ли что-то на этом месте или внутри: rmtree границу дисков не видит. Не прочитано — подключено."""
    points = door_subjects.mount_points()
    return points is None or any(_внутри(Path(point), path) for point in points)


def цель(имя: str, корни: list[tuple[Path, str]],
         по_слову_владельца: bool = False) -> tuple[Path | None, str, str]:
    """(путь, вид корня, причина отказа). Цель — файл или каталог под одним из корней защиты.

    Корни — те же, что у сторожа (корни_установки), и правила по виду корня РАЗНЫЕ: у секретов
    перед удалением снимается копия, у копий — проверяется возраст, под прочими корнями —
    только кнопка. Одна функция вместо дверей по видам: иначе вторая через месяц разойдётся
    с первой в правилах. Каталог — одна цель и одна кнопка на его realpath: недоделанный
    каталог копий на 31 ГБ (находка sample-11) иначе не удалить ничем.

    `по_слову_владельца` снимает ТОЛЬКО порог возраста. Порог защищает от
    решения АГЕНТА («вдруг эта копия единственная, из которой можно встать»);
    против прямого слова владельца с названным предметом он становится тупиком,
    а тупик обходят, не соблюдают (17.10.2026: его «Снеси копию базы» про копию
    базы уехавшего продукта, ей два дня). Всё остальное дверь судит как прежде:
    корнем целиком, путём наружу, файлом внутри ежесуточной копии его слово не
    делает ничего.
    """
    if not имя or имя.startswith("-"):
        return None, "", "не назван файл или каталог"
    путь = Path(имя) if "/" in имя else None
    if путь is None:
        путь = next((к / имя for к, _вид in корни if (к / имя).exists()), None)
        if путь is None:
            return None, "", f"«{имя}» нет ни в одном корне защиты"
    try:
        путь = путь.resolve()
    except (OSError, ValueError):
        return None, "", f"путь не разобран: {имя}"
    # Самый глубокий корень: корень секретов внутри PROTECTED_PATHS судится как секреты.
    свои = sorted(((к.resolve(), вид) for к, вид in корни if _внутри(путь, к.resolve())),
                  key=lambda пара: len(пара[0].parts))
    if not свои:
        return _цель_по_имени(имя, путь, [os.path.realpath(к) for к, _вид in корни])
    корень, вид = свои[-1]
    # Файл, названный в PROTECTED_PATHS, — корень и цель сразу: внутри него удалять нечего.
    if путь == корень and путь.is_dir():
        return None, вид, f"{путь} — сам корень защиты: дверь удаляет то, что внутри, не корень"
    if not путь.exists():
        return None, вид, f"{путь} не существует"
    if путь.is_dir() and any(_внутри(к.resolve(), путь) for к, _вид in корни):
        return None, вид, f"{путь} — внутри лежит другой корень защиты: удаляй его своей кнопкой"
    if mounted_inside(путь):
        return None, вид, MOUNTED.format(путь)
    if вид == "копии":
        беда = _отказ_копии(путь, корень, по_слову_владельца)
        if беда:
            return None, вид, беда
    return путь, вид, ""


def _цель_по_имени(имя: str, путь: Path, корни: list[str]) -> tuple[Path | None, str, str]:
    """Цель вне корней: дверь берёт то, что сторож держит по имени (door_subjects.is_named_data).

    Без этого сторож просил бы кнопку, а дверь отвечала бы «не нужна»: удалить было бы нечем.
    Берёт и то, что опись диска посоветовала удалить: там кнопку просит весть, а не сторож.
    Каталог secrets и вне SECRETS_DIR — секреты: вид тот же, поэтому слепок обязателен.
    """
    if any(_внутри(Path(к), путь) for к in корни):
        return None, "", f"{путь} — внутри лежит корень защиты: целиком не удаляется, цели внутри корня — своей кнопкой"
    try:
        беречь = [*корни, *door_subjects.keep_places(слово_вл.конфиг_права("install.conf"),
                                                    слово_вл.конфиг_права("harness.conf"))]
    except НетНосителя as беда:
        return None, "", f"{путь} вне корней защиты, а рабочие места машины не прочитаны: {беда}"
    logs = слово_вл.носитель().папка
    listed, shown = disk_owners.offered(logs, str(путь), {**слово_вл.конфиг_права("harness.conf"),
                                                                      **слово_вл.конфиг_права("install.conf")}), disk_owners.was_shown(logs, str(путь))
    if not listed and not door_subjects.is_named_data(os.path.abspath(имя), беречь):
        if shown:
            return None, "", f"{путь} — опись удалить его больше не советует: его заняли или меняли"
        return None, "", (f"{путь} вне корней защиты, и по имени это не данные — кнопка не нужна: "
                          "rm полным путём, отдельной командой")
    user = neighbor.модуль("disk-owners").user_now(str(путь)) if listed or shown else ""
    if user:
        return None, "данные", f"{путь} — {user}: место может быть занято, не удаляю"
    return place_refusal(имя, путь, беречь)


def place_refusal(имя: str, путь: Path, беречь: list[str]) -> tuple[Path | None, str, str]:
    """Годится ли путь вне корней защиты в цели; тем же судом опись диска отбирает, что советовать удалить."""
    if os.path.islink(os.path.abspath(имя)):      # слэш и точка на конце ссылку не прячут
        return None, "данные", f"{имя} — ссылка: дверь удалила бы то, на что она ведёт"
    if not путь.exists():
        return None, "данные", f"{путь} не существует"
    if mounted_inside(путь):
        return None, "данные", MOUNTED.format(путь)
    if any(_внутри(Path(м), путь) for м in беречь):
        return None, "данные", f"{путь} — внутри корень защиты, проект, журналы или домашний каталог"
    if "secrets" in door_subjects.protected_names(f"{имя}/{путь}"):
        return путь, "секреты", ""
    внутри = next((к for к, каталоги, _ф in os.walk(путь) if any(д.lower() == "secrets" for д in каталоги)), None)
    if внутри:
        return None, "данные", f"{путь} — внутри каталог secrets ({внутри}): сперва удали его своей кнопкой, с него снимут слепок"
    return путь, "данные", ""


def _отказ_копии(путь: Path, корень_копий: Path, по_слову_владельца: bool) -> str:
    """Причина не отдавать цель в каталоге копий; пусто — отдать."""
    # Слепок, снятый ЭТОЙ ЖЕ дверью при удалении секрета. Порог возраста на
    # него не распространяется: он защищает «свежая копия может быть
    # единственной», а здесь оригинал уже удалён по слову владельца, и
    # слепок — след того удаления, а не источник восстановления. Случай
    # 28.09.2026: владелец велел убрать продукт с машины целиком и получил
    # ключ подписи себе в канал, а его слепки оставались на сервере, и
    # убрать их было нечем.
    свой_слепок = путь.parent.name == "секреты-удалённые" and путь.parent.parent == корень_копий
    # Дамп базы, которую больше не снимают: имя базы взято из BACKUP_DBS,
    # а не из имени продукта — вшитое имя увело бы правило на чужой
    # установке. Сирота внутри ежесуточной копии балласт: восстанавливать
    # ею нечего, а копию харнеса она не составляет.
    сирота = False
    совпало_дамп = re.fullmatch(r"db-(.+)\.dump", путь.name)
    if совпало_дамп and путь.is_file() and путь.parent.parent == корень_копий:
        живые = живые_базы_копий()
        # None — список прочесть не удалось. Тогда дверь НЕ открывается:
        # иначе нечитаемый конфиг делал бы сиротой любой дамп, включая
        # единственную свежую копию рабочей базы.
        сирота = живые is not None and совпало_дамп.group(1) not in живые
    # Цель — файл или каталог в КОРНЕ каталога копий (ежесуточная копия, недоделанный
    # каталог): по отдельности внутри ежесуточных каталогов лежат рабочие копии, и
    # открывать к ним дверь нельзя.
    if not свой_слепок and not сирота and путь.parent != корень_копий:
        return (f"{путь} лежит внутри каталога копий — дверь открыта только для файлов "
                "и каталогов в его корне и для слепков удалённых секретов")
    возраст_дней = (time.time() - правка(путь)) / 86400
    if (not свой_слепок and not сирота and not по_слову_владельца
            and возраст_дней < МИН_ВОЗРАСТ_ДНЕЙ):
        return (f"{путь.name} моложе {МИН_ВОЗРАСТ_ДНЕЙ} дн ({возраст_дней:.0f}) — свежая "
                "копия может быть единственной, из которой можно встать")
    return ""


def обход(путь: Path) -> tuple[int, int, float]:
    """(файлов, байт, последняя правка) файла или дерева; ссылки не разыменовываются."""
    if not путь.is_dir():
        st = путь.lstat()
        return 1, st.st_size, st.st_mtime
    файлов, байт, последняя = 0, 0, путь.lstat().st_mtime
    for каталог, _подкаталоги, имена in os.walk(путь):
        for имя in имена:
            try:
                st = os.lstat(os.path.join(каталог, имя))
            except OSError:
                continue
            файлов, байт, последняя = файлов + 1, байт + st.st_size, max(последняя, st.st_mtime)
    return файлов, байт, последняя


def правка(путь: Path) -> float:
    """Последняя правка: у каталога — самого свежего файла дерева, иначе пишущийся каталог «стар»."""
    return обход(путь)[2]


def копия_перед_удалением(цель_удаления: Path, куда: Path) -> Path:
    """Копия файла или дерева с отметкой времени. И-1 — «не терять», а не «не удалять»."""
    куда.mkdir(parents=True, exist_ok=True)
    имя = f"{цель_удаления.name}.{time.strftime('%Y%m%d-%H%M%S')}"
    цель_копии, номер = куда / имя, 1
    while цель_копии.exists():      # одноимённый секрет из другого каталога в ту же секунду
        номер += 1
        цель_копии = куда / f"{имя}-{номер}"
    if цель_удаления.is_dir():
        shutil.copytree(цель_удаления, цель_копии, symlinks=True)
        os.chmod(цель_копии, 0o700)
    else:
        shutil.copy2(цель_удаления, цель_копии)
        os.chmod(цель_копии, 0o600)
    return цель_копии


def mount_of(folder: int) -> str:
    """Номер подключения открытого каталога: у bind на том же диске номер устройства общий, а этот свой."""
    with open(f"/proc/self/fdinfo/{folder}", encoding="ascii") as info:
        return next(line for line in info if line.startswith("mnt_id:"))


def remove(path: Path) -> None:
    """Стереть файл или дерево, не выходя за одно подключение: диск могли подключить уже после проверки цели."""
    def fail(error: OSError) -> None:
        raise error

    if not path.is_dir():
        path.unlink()
        return
    top = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        home = mount_of(top)
    finally:
        os.close(top)
    for folder, folders, names, place in os.fwalk(path, topdown=False, onerror=fail):
        if mount_of(place) != home:
            raise OSError(f"{folder} — внутри подключён другой диск")
        for name in names:
            os.unlink(name, dir_fd=place)
        for name in folders:
            if stat.S_ISLNK(os.lstat(name, dir_fd=place).st_mode):
                os.unlink(name, dir_fd=place)
            else:
                os.rmdir(name, dir_fd=place)
    path.rmdir()


def след(запись: dict, каталог_логов: Path) -> None:
    журнал = каталог_логов / "удаления-секретов.jsonl"
    with open(журнал, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(запись, ensure_ascii=False) + "\n")


def list_refusal(paths: list[str], present: list[str], roots: list[tuple[Path, str]], knobs: dict) -> str:
    """Почему список не годится целиком; пусто — годится. present — пути, которые ещё предстоит удалить.

    Данные, защищённые только по имени, в список не идут: их место не названо ни одним корнем, и
    для них остаётся своя кнопка.
    """
    trouble = delete_list.shape_refusal(paths)
    if trouble:
        return trouble
    real_roots = [root.resolve() for root, _kind in roots]
    for path in paths:
        if not any(_внутри(Path(path), root) for root in real_roots):
            return f"{path} вне корней защиты — в списке ему не место"
    for path in present:
        trouble = цель(path, roots, по_слову_владельца=True)[2]
        if trouble:
            return trouble
    return no_copy_left(paths, roots, knobs)


def no_copy_left(paths: list[str], roots: list[tuple[Path, str]], knobs: dict) -> str:
    """Отказ, если без этих путей не останется целой свежей ночной копии; пусто — останется."""
    copies = каталог_копий(roots)
    try:
        fresh = copies and delete_list.fresh_copy_left(copies, paths, str(knobs.get("BACKUP_AGE_MAX_HOURS") or ""))
    except OSError as err:
        return f"каталог копий не читается ({err.strerror}) — остаётся ли свежая копия, неизвестно"
    return "" if fresh else "после удаления не осталось бы целой свежей ночной копии — сперва сними её"


def last_copy_refusal(path: str, roots: list[tuple[Path, str]], knobs: dict) -> str:
    """Ночная копия по одной: последнюю целую не отдаёт и «Да» владельца."""
    import backup_age  # поздний импорт, как в delete_list: нужен только цели-копии
    night = Path(path).is_dir() and fnmatch.fnmatchcase(Path(path).name, backup_age.OWN_COPY)
    return no_copy_left([path], roots, knobs) if night else ""


class Order(NamedTuple):
    """Что удалить по одной кнопке: один путь или список.

    NamedTuple, а не dataclass: ask-consent грузит дверь без записи в sys.modules, и dataclass там падает.
    names — прямой адрес → как его назвал зовущий: вид цели судится по названному, иначе секрет,
    названный через ссылку secrets, ушёл бы без слепка.
    """
    goal: str
    names: dict[str, str]
    roots: list[tuple[Path, str]]
    knobs: dict
    logs: Path

    @property
    def paths(self) -> list[str]:
        return list(self.names)

    @property
    def is_list(self) -> bool:
        return delete_list.is_list(self.goal)

    def say(self, text: str) -> None:
        print(f"[удаление {'списка' if self.is_list else 'секрета'}] {text}")

    def refusal(self, present: list[str], waived: bool) -> str:
        """Почему удалять нельзя, что бы ни нажал владелец; waived — порог возраста копии снят его словом."""
        if self.is_list:
            return list_refusal(self.paths, present, self.roots, self.knobs)
        for path in present:
            _target, kind, trouble = цель(self.names[path], self.roots, по_слову_владельца=waived)
            if trouble:
                return trouble
            if kind == "секреты" and каталог_копий(self.roots) is None:
                return NO_SNAPSHOT_PLACE
            if kind == "копии":
                trouble = last_copy_refusal(path, self.roots, self.knobs)
                if trouble:
                    return trouble
        return ""

    def ask(self) -> int:
        return ask_list(self.paths, self.logs) if self.is_list else спросить_владельца(Path(self.goal), self.logs)


NO_SNAPSHOT_PLACE = "корня копий нет — слепок секрета снять некуда"


def approved(goal: str) -> tuple[list[str], float]:
    """(что из предмета ещё не удаляли по его последнему «Да», когда задан вопрос под этим «Да»).

    Перемен после вопроса владелец не видел. Открыта ли дверь, судит судить_кнопкой.
    """
    folder, pressed = слово_вл.носитель().папка, слово_вл.последнее_решение("удаление", goal)
    return слово_вл.unspent(folder, goal, pressed["когда"]), delete_consent.asked_at(folder, goal, pressed.get("nonce"))


class Stop(Exception):
    """Дальше идти нельзя; текст — причина."""


def delete_order(order: Order, dry: bool, ask: bool) -> int:
    """Спросить об одном пути или списке либо удалить всё, что по его «Да» ещё не погашено."""
    opened, why = (False, "") if ask else слово_вл.судить_кнопкой("удаление", order.goal)
    # Исчезнувшее само (ротация копий) начатого списка не держит; спросить можно только о том, что есть.
    left, shown = approved(order.goal) if opened else (order.paths, 0.0)
    present = [path for path in left if os.path.lexists(path)] if opened else order.paths
    trouble = order.refusal(present, waived=opened or ask)
    if why and not opened:
        order.say(f"ОТКАЗ: {why}.")
    if trouble:
        order.say(f"ОТКАЗ: {trouble}")
        return 2 if opened or ask or not order.is_list else 1
    if not opened:
        if ask:
            return order.ask()
        if not dry and слово_вл.просить_ли(why):
            order.ask()
        return 1
    torn = [path for path in order.paths if path not in left and os.path.lexists(path)]
    if torn:
        order.say(f"по этому «Да» уже стирали, но на диске есть: {', '.join(torn)}. Не трогаю: на остаток нужно новое «Да»")
    linked: dict[tuple[int, int], tuple[int, int]] = {}
    changed = delete_consent.changed_since_asked(present, shown, linked)
    if changed:
        order.say(f"ОТКАЗ: {changed}")
        return 2
    if dry:
        order.say(f"сухо: удалил бы {len(present)} из {len(order.paths)} ({order.goal}), согласие — {why}")
        return 0
    return remove_order(order, left, lambda path: delete_list.drift(path, shown, linked))


def ask_list(paths: list[str], logs: Path) -> int:
    try:
        goal = delete_list.save(logs, paths)
    except (delete_list.ListError, OSError) as err:
        print(f"[удаление списка] ОТКАЗ: список не записан: {err}")
        return 1
    age = (time.time() - max(правка(Path(path)) for path in paths)) / 86400
    code, answer = слово_вл.попросить_кнопку("удаление", goal, f"самая свежая правка в списке — {age:.0f} дн назад",
                                             журнал_просьбы=logs)
    print(f"[удаление списка] {answer}\n  кнопка одна на список, путей {len(paths)}; после «Да» повтори команду с теми же путями")
    return 0 if code == 0 else 1


def remove_order(order: Order, left: list[str], changed) -> int:
    done = 0
    for path in left:
        try:
            done += remove_one(order, path, changed)
        except (Stop, OSError, shutil.Error) as err:
            order.say(f"СТОП на {path}: {err}. Удалено {done} из {len(left)}, дальше не пошёл")
            return 1
    order.say(f"удалено {done} из {len(left)} ({order.goal}), исчезли сами {len(left) - done}; след и место слепков — "
              f"{слово_вл.ЖУРНАЛ_УДАЛЕНИЙ}")
    return 0


def remove_one(order: Order, path: str, changed) -> bool:
    """Удалить один путь; False — его уже нет на диске.

    Согласие и цель судятся перед каждым путём: удаление долгое, и «стоп» владельца обязан остановить
    остаток. След ложится до стирания: сорванная попытка путь гасит, а не повторяет.
    """
    opened, why = слово_вл.судить_кнопкой("удаление", order.goal)
    if not opened:
        raise Stop(why)
    row = {"ts": now_iso(), "файл": path, **({"список": order.goal} if order.is_list else {}), "слово": why[:200],
           "источник": слово_вл.ЖУРНАЛ_КНОПОК}
    if not os.path.lexists(path):
        след({**row, "итог": "исчез сам"}, order.logs)
        return False
    target, kind, trouble = цель(order.names[path], order.roots, по_слову_владельца=True)
    if target is None or str(target) != path:
        raise Stop(trouble or "путь подменён ссылкой")
    saved = ""
    if kind == "секреты":
        copies = каталог_копий(order.roots)
        if copies is None:
            raise Stop(NO_SNAPSHOT_PLACE)
        saved = копия_перед_удалением(target, copies / "секреты-удалённые")
    # После слепка, вплотную к стиранию: слепок дерева долгий, и дописанное за это время в него не попало.
    trouble = changed(path)
    if trouble:
        raise Stop(trouble)
    след({**row, "вид": kind, "копия": str(saved)}, order.logs)
    try:
        remove(target)
    except (OSError, shutil.Error) as err:
        след({**row, "ts": now_iso(), "итог": f"стирание сорвалось: {err}"[:300]}, order.logs)
        raise Stop(f"стирание сорвалось: {err}. Это «Да» на {path} истрачено: на остаток нужно новое «Да» (--спросить)") from err
    return True


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def главная(аргументы: list[str]) -> int:
    if аргументы[:1] == ["--selftest"]:
        return селфтест()
    сухо = "--сухо" in аргументы
    # Сухой прогон ничего не просит: --сухо сильнее --спросить.
    спросить = "--спросить" in аргументы and not сухо
    имена = [а for а in аргументы if not а.startswith("-")]
    try:
        logs, knobs = слово_вл.носитель().папка, слово_вл.конфиг_права("harness.conf")
        roots = корни_установки(слово_вл.конфиг_права("install.conf"), knobs)
    except НетНосителя as err:
        print(f"[удаление секрета] ОТКАЗ: {err}")
        return 1
    if not roots:
        print("[удаление секрета] НЕ ПРИМЕНИМО: корней защиты нет")
        return НЕ_ПРИМЕНИМО
    if not knobs:
        print("[удаление секрета] ОТКАЗ: harness.conf машины пуст или не прочитан — корни из PROTECTED_PATHS неизвестны")
        return 1
    listed = delete_list.canonical(имена)
    if len(listed) > 1:
        return delete_order(Order(delete_list.subject_of(listed), {path: path for path in listed}, roots, knobs, logs),
                            сухо, спросить)
    if not имена:
        print("[удаление секрета] нужна цель — файл или каталог: python3 scripts/protected-delete.py <путь>")
        return 2
    # Кнопка судится ПОСЛЕ узнавания цели и только на неё; порог возраста копии судит уже delete_order.
    target, _kind, trouble = цель(имена[0], roots, по_слову_владельца=True)
    if target is None:
        print(f"[удаление секрета] ОТКАЗ: {trouble}")
        return 2
    return delete_order(Order(str(target), {str(target): имена[0]}, roots, knobs, logs), сухо, спросить)


def селфтест() -> int:
    import tempfile
    ok = True
    путей = 0

    def проба(условие: bool, имя: str) -> None:
        nonlocal ok, путей
        путей += 1
        print(f"  {'ок   ' if условие else 'ПЛОХО'} {имя}")
        if not условие:
            ok = False

    with tempfile.TemporaryDirectory() as врем:
        двор = Path(врем)
        секреты = двор / "secrets"
        секреты.mkdir()
        (секреты / "мусор.bak").write_text("старьё", encoding="utf-8")
        (секреты / "живой_токен").write_text("111:aaa", encoding="utf-8")
        (секреты / "подкаталог").mkdir()

        копии = двор / "backups"
        копии.mkdir()
        (копии / "старая.dump").write_text("x", encoding="utf-8")
        (копии / "свежая.dump").write_text("y", encoding="utf-8")
        сутки = копии / "2026-09-27_0400"
        сутки.mkdir()
        (сутки / "db.dump").write_text("z", encoding="utf-8")
        давно = time.time() - 40 * 86400
        import os as _os
        _os.utime(копии / "старая.dump", (давно, давно))
        # Файл внутри ежесуточного каталога делается СТАРЫМ нарочно. Молодой
        # отвергался порогом возраста, и проба каталога проходила по ЧУЖОЙ
        # причине: мутация «убрать проверку каталога» оставляла самотест
        # зелёным — дыра мутационной пробы 28.09.2026.
        _os.utime(сутки / "db.dump", (давно, давно))

        корни = [(секреты, "секреты"), (копии, "копии")]
        путь, вид, беда = цель("мусор.bak", корни)
        проба(путь is not None and вид == "секреты", "файл внутри секретов принят")
        проба(цель("подкаталог", корни)[0] is not None, "каталог в секретах принят — одна цель")
        проба(цель(str(секреты), корни)[0] is None, "БОЛЬНОЙ СЛУЧАЙ: сам корень секретов отвергнут")
        проба(цель("../наружу", корни)[0] is None,
              "БОЛЬНОЙ СЛУЧАЙ: путь наружу из защищённых каталогов отвергнут")
        проба(цель("нет-такого", корни)[0] is None, "несуществующий файл отвергнут")
        путь_к, вид_к, _ = цель("старая.dump", корни)
        проба(путь_к is not None and вид_к == "копии",
              "старый файл в корне каталога копий принят")
        проба(цель("свежая.dump", корни)[0] is None,
              f"БОЛЬНОЙ СЛУЧАЙ: копия моложе {МИН_ВОЗРАСТ_ДНЕЙ} дн не удаляется")
        # СЛУЧАЙ 17.10.2026. Владелец сказал «Снеси копию базы» — копия базы
        # продукта, уехавшего с машины, ей два дня. Порог возраста защищает от
        # решения АГЕНТА («вдруг эта копия единственная»), но против прямого
        # слова владельца с названным предметом он превращается в тупик, а
        # тупик обходят, а не соблюдают. Порог снимается ТОЛЬКО его словом, и
        # отказ по другим причинам (каталог, путь наружу) остаётся как был.
        проба(цель("свежая.dump", корни, по_слову_владельца=True)[0] is not None,
              "свежую копию отдаёт ТОЛЬКО прямое слово владельца с предметом")
        проба(цель(str(копии), корни, по_слову_владельца=True)[0] is None,
              "БОЛЬНОЙ СЛУЧАЙ: его слово не отдаёт корень копий целиком")
        проба(цель("../наружу", корни, по_слову_владельца=True)[0] is None,
              "БОЛЬНОЙ СЛУЧАЙ: его слово не выпускает дверь за защищённые корни")
        путь_с, _вид_с, беда_с = цель(str(сутки / "db.dump"), корни)
        проба(путь_с is None and "внутри каталога копий" in беда_с,
              "файл ВНУТРИ ежесуточного каталога копий дверь не открывает — "
              "и отказывает ИМЕННО поэтому, а не по возрасту")
        # Дамп снятой базы внутри ежесуточной копии: имя базы читается из
        # BACKUP_DBS живой установки. Стенд подсовывает свой конфиг — иначе
        # проба судила бы боевой список и молчала бы на чужой установке.
        живой = сутки / "db-нетбазы.dump"
        живой.write_text("дамп", encoding="utf-8")
        путь_сир, _в, _б = цель(str(живой), корни)
        проба(путь_сир is not None,
              "дамп базы, которой нет в BACKUP_DBS, дверь отдаёт: снимать её "
              "больше некому")
        # Больной случай СОЗДАЁТ своё условие: список живых баз подсовывается
        # стендом. Иначе на установке без продукта (BACKUP_DBS пуст) проба
        # молчала бы и правило про живую базу не проверялось вовсе.
        свой_конф = двор / "harness.conf"
        # Формат БОЕВОЙ: значение многострочное, одна строка — одна база.
        # Построчный разбор конфига видел бы только первую, и «отчёты» стали бы
        # сиротой (ревью кода 28.09.2026, C-2).
        свой_конф.write_text('BACKUP_DBS="лавка=pg_dump лавка\nотчёты=pg_dump отчёты"\n',
                             encoding="utf-8")
        global machine_knobs_file
        real_knobs_file = machine_knobs_file
        env_before = os.environ.get("HARNESS_CONF")
        os.environ["HARNESS_CONF"] = str(свой_конф)
        проба(machine_knobs_file() != свой_конф,
              "БОЛЬНОЙ СЛУЧАЙ: HARNESS_CONF в окружении список живых баз не подменяет")
        os.environ.pop("HARNESS_CONF")
        if env_before is not None:
            os.environ["HARNESS_CONF"] = env_before
        machine_knobs_file = lambda: свой_конф  # noqa: E731
        try:
            занятый = сутки / "db-лавка.dump"
            занятый.write_text("дамп", encoding="utf-8")
            проба(цель(str(занятый), корни)[0] is None,
                  "БОЛЬНОЙ СЛУЧАЙ: дамп ЖИВОЙ базы внутри копии дверь не отдаёт")
            вторая = сутки / "db-отчёты.dump"
            вторая.write_text("дамп", encoding="utf-8")
            проба(цель(str(вторая), корни)[0] is None,
                  "БОЛЬНОЙ СЛУЧАЙ: ВТОРАЯ строка многострочного BACKUP_DBS прочитана — "
                  "её база тоже живая")
            проба(цель(str(живой), корни)[0] is not None,
                  "при том же списке дамп снятой базы дверь по-прежнему отдаёт")
            machine_knobs_file = lambda: двор / "нет-такого.conf"  # noqa: E731
            проба(живые_базы_копий() is None,
                  "нечитаемый конфиг — это «прочесть не удалось», а не «баз нет»")
            проба(цель(str(живой), корни)[0] is None,
                  "БОЛЬНОЙ СЛУЧАЙ: при нечитаемом конфиге дверь дамп НЕ отдаёт")
        finally:
            machine_knobs_file = real_knobs_file

        # Копия делается ДО удаления и с правами 600.
        куда = копии / "секреты-удалённые"
        копия = копия_перед_удалением(секреты / "мусор.bak", куда)
        # Свой слепок дверь забирает назад: оригинал уже удалён по слову
        # владельца, и порог возраста тут охранял бы след, а не данные.
        путь_сл, вид_сл, _ = цель(str(копия), корни)
        проба(путь_сл is not None and вид_сл == "копии",
              "свежий слепок удалённого секрета дверь принимает (возраст не судит)")
        чужой = копии / "секреты-удалённые-чужие"
        чужой.mkdir(parents=True, exist_ok=True)
        (чужой / "x.bak").write_text("не наш", encoding="utf-8")
        проба(цель(str(чужой / "x.bak"), корни)[0] is None,
              "БОЛЬНОЙ СЛУЧАЙ: похожий по имени подкаталог копий дверь не открывает")
        проба(копия.exists() and копия.read_text(encoding="utf-8") == "старьё",
              "копия снята до удаления и содержит то же")
        проба(oct(копия.stat().st_mode)[-3:] == "600",
              "копия закрыта от чужих (600)")

        # ── Носитель слова владельца: МАШИННЫЙ журнал диспетчера ───────────
        # Прежде слово искалось в `inbox/*.txt` — файлах, которые пишет и
        # перекладывает сам агент, без единого признака авторства (ревью кода
        # 28.09.2026, C-1). Теперь читается только `inbox.jsonl`, и подмена его
        # каталога разрешена ТОЛЬКО ключом стенда: без ключа проба судила бы
        # боевой журнал, а боевой вызов — подставной.
        import datetime as _dt

        def строка_журнала(текст: str, минут_назад: float = 0,
                           message_id: str | None = "551") -> str:
            когда = _dt.datetime.now().astimezone() - _dt.timedelta(minutes=минут_назад)
            запись = {"ts": когда.isoformat(), "chat_id": "1000000001", "текст": текст}
            if message_id is not None:
                запись["message_id"] = message_id
            return json.dumps(запись, ensure_ascii=False) + "\n"

        логи = двор / "log"
        логи.mkdir(parents=True)
        журнал = логи / слово_вл.ЖУРНАЛ_ВХОДЯЩИХ

        def стенд_носителя(каталог: Path, окно_мин: int = 60, владелец: str = "4242"):
            """Носитель самотеста: судье в своём процессе даёт свой, окружение судью не касается."""
            return слово_вл.Носитель(папка=каталог, uid=None, паспорт={"TG_CHAT_ID": владелец},
                                     граница=каталог, окно_мин=окно_мин, срок_кнопки_мин=15,
                                     ручки={"CONSENT_BUTTON_TTL_MIN": "15"})

        # БОЛЬНОЙ СЛУЧАЙ ПЕРВЫМ: окружение судью не касается. LOG_DIR стенда в окружении, слово
        # лежит в журнале стенда, а судья без носителя его не видит (читает у машины или отказывает).
        журнал.write_text(строка_журнала("слово-только-в-журнале-самотеста"), encoding="utf-8")
        было_логи = os.environ.get("LOG_DIR")
        os.environ["LOG_DIR"] = str(логи)
        try:
            увидел = any("слово-только-в-журнале-самотеста" in з["текст"] for з in слова_владельца())
            причина_окружения = "слова из журнала окружения судья не видит"
        except НетНосителя as беда:
            увидел, причина_окружения = False, str(беда)
        finally:
            if было_логи is None:
                os.environ.pop("LOG_DIR", None)
            else:
                os.environ["LOG_DIR"] = было_логи
        проба(not увидел,
              f"БОЛЬНОЙ СЛУЧАЙ: LOG_DIR в окружении журнал судье не подменяет ({причина_окружения[:60]})")

        # БОЛЬНОЙ СЛУЧАЙ: журнала нет вовсе. Это «прочитать не смогли», а
        # не «слова нет»: дверь обязана ЗАКРЫТЬСЯ, а не открыться.
        журнал.unlink(missing_ok=True)
        try:
            слова_владельца(стенд_носителя(логи))
            путь_нет_журнала, отказ_текст = False, "журнала нет, а дверь не возразила"
        except НетНосителя as беда:
            путь_нет_журнала, отказ_текст = True, str(беда)
        проба(путь_нет_журнала,
              f"БОЛЬНОЙ СЛУЧАЙ: журнала нет — «прочитать не смогли», "
              f"дверь закрыта ({отказ_текст[:60]}…)")

        # БОЛЬНОЙ СЛУЧАЙ: запись БЕЗ message_id словом владельца не считается.
        журнал.write_text(строка_журнала("Удаляй этот снимок из секретов",
                                         message_id=None), encoding="utf-8")
        проба(слова_владельца(стенд_носителя(логи)) == [],
              "БОЛЬНОЙ СЛУЧАЙ: запись без message_id дверь не открывает — "
              "признак авторства ставит телеграм, а не агент")

        журнал.write_text(строка_журнала("Если ты точно уверен что это мусор, то удаляй"),
                          encoding="utf-8")
        проба(len(слова_владельца(стенд_носителя(логи))) == 1,
              "свежая запись журнала с message_id — слово найдено (для отзыва)")
        проба(слова_владельца(стенд_носителя(логи))[-1]["файл"].startswith(слово_вл.ЖУРНАЛ_ВХОДЯЩИХ),
              "источник слова назван журналом и номером сообщения")

        журнал.write_text(строка_журнала("Если ты точно уверен что это мусор, то удаляй",
                                         минут_назад=180), encoding="utf-8")
        проба(слова_владельца(стенд_носителя(логи)) == [],
              "БОЛЬНОЙ СЛУЧАЙ: слово трёхчасовой давности не считается свежим")
        проба(len(слова_владельца(стенд_носителя(логи, окно_мин=60 * 24))) == 1,
              "с большим окном то же слово снова годится — окно решает, не текст")

        # БОЛЬНОЙ СЛУЧАЙ: битая строка — тоже «прочитать не смогли».
        журнал.write_text("{это не json\n", encoding="utf-8")
        try:
            слова_владельца(стенд_носителя(логи))
            путь_битого = False
        except НетНосителя:
            путь_битого = True
        проба(путь_битого,
              "БОЛЬНОЙ СЛУЧАЙ: битая строка журнала — отказ, а не «слова нет»")

        # ── Дверь целиком: текст не открывает, «Да» кнопкой на файл открывает ──
        логи_д = двор / "log-door"
        логи_д.mkdir()
        (логи_д / слово_вл.ЖУРНАЛ_ВХОДЯЩИХ).write_text("", encoding="utf-8")
        # Владелец стенда: судья засчитывает «Да» только с from_id, равным TG_CHAT_ID паспорта.
        владелец = "4242"
        паспорт = {"SECRETS_DIR": str(секреты), "BACKUP_DIR": str(копии), "TG_CHAT_ID": владелец}
        # Дверь целиком судит носитель стенда: подмена в своём процессе самотеста.
        настоящий_носитель = слово_вл.носитель
        слово_вл.носитель = lambda: dataclasses.replace(стенд_носителя(логи_д), паспорт=паспорт)
        try:
            def дверь(*аргументы: str) -> tuple[int, str]:
                import contextlib
                import io
                вывод = io.StringIO()
                with contextlib.redirect_stdout(вывод):
                    код = главная(list(аргументы))
                return код, вывод.getvalue()

            цель_д = секреты / "живой_токен"
            предмет_д = os.path.realpath(цель_д)
            with open(логи_д / слово_вл.ЖУРНАЛ_ВХОДЯЩИХ, "a", encoding="utf-8") as поток:
                поток.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "message_id": "7",
                                        "text": "удаляй к вечеру " + предмет_д}, ensure_ascii=False) + "\n")
            код, вывод = дверь(str(цель_д), "--сухо")
            проба(код == 1 and "кнопк" in вывод,
                  "БОЛЬНОЙ СЛУЧАЙ: текст владельца с названным путём дверь НЕ открывает, отказ называет кнопку")

            def нажатие(событие: str, назад_с: float, журнал: str = слово_вл.ЖУРНАЛ_КНОПОК) -> None:
                конверт = {"v": 1, "ts": _dt.datetime.fromtimestamp(time.time() - назад_с).astimezone()
                           .isoformat(timespec="seconds"), "src": "самотест", "event": событие,
                           "outcome": "ok", "data": {"nonce": "n", "вид": "удаление", "цель": предмет_д,
                                                     "message_id": 5, "from_id": владелец}}
                with open(логи_д / журнал, "a", encoding="utf-8") as поток:
                    поток.write(json.dumps(конверт, ensure_ascii=False) + "\n")

            # Просьба ask-consent — не раньше последней правки файла: иначе дверь судила бы его изменённым.
            нажатие("consent.request", 0, слово_вл.ЖУРНАЛ_ЗАПРОСОВ)
            нажатие("consent.yes", 0)
            код, вывод = дверь(str(цель_д), "--сухо")
            проба(код == 0, "«Да» кнопкой на realpath файла дверь открывает")
            нажатие("consent.no", 0)
            код, вывод = дверь(str(цель_д), "--сухо")
            проба(код == 1 and "нажал „Нет“ в" in вывод, "«Нет» кнопкой после «Да» дверь закрывает")
        finally:
            слово_вл.носитель = настоящий_носитель

    print(f"SELFTEST: {'зелёный' if ok else 'КРАСНЫЙ'} ({путей} путей, "
          "первым — текст владельца дверь не открывает)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(главная(sys.argv[1:]))
